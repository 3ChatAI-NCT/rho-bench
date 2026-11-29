from pathlib import Path
from copy import deepcopy
from rho_bench.common import read, write
from rho_bench.runtime.visibility.views import public_dialogue, customer_payload
from rho_bench.contracts.assessment import SimulationDisposition
from rho_bench.infrastructure.models.client import ModelTransportError, ModelQuotaError
from rho_bench.evaluation.simulation_audit.audit import DISPOSITION, simulation_termination_context
from rho_bench.evaluation.scoring.aggregate import VALID_TERMINATIONS


def review_simulation(
    spec, view, episode, audit, directory, model, client_factory, *, include_customer_decisions=False
):
    dialogue = public_dialogue(episode["events"])
    termination = simulation_termination_context(episode)
    decisions = []
    prompt = DISPOSITION
    if include_customer_decisions:
        decisions = [
            {k: e[k] for k in ("id", "turn", "done") if k in e}
            for e in episode["events"]
            if e.get("kind") == "simulation_decision"
        ]
        termination["customer_decision_events"] = decisions
        prompt += " 客户决策事件只能证明该轮模拟器是否选择结束，仍须对照公开对话和客户卡核实退出前提。"
    ids = {e["id"] for e in dialogue + termination["environment_events"] + decisions}

    def verify(value):
        if not set(value["evidence_ids"]) <= ids:
            raise ValueError("Unknown disposition evidence")
        if value["action"] == "retry_simulator" and (
            not value["material"] or value["responsibility"] != "simulator"
        ):
            raise ValueError("Retry requires material simulator deviation")
        if value["action"] == "usable" and value["material"]:
            raise ValueError("Material deviation cannot be usable")

    reviewer = client_factory(directory, max_calls=float("inf"), timeout=1200)
    try:
        decision = reviewer.structured(
            "simulation-disposition",
            model,
            prompt,
            {
                "customer_contract": customer_payload(spec),
                "projected_customer": view,
                "dialogue": dialogue,
                "runtime_termination": termination,
                "audit": audit,
            },
            SimulationDisposition,
            extra_validator=verify,
            max_tokens=12000,
        )
        verify(decision)
    except Exception as exc:
        decision = {
            "action": "needs_attention",
            "reason": str(exc),
            "material": None,
            "responsibility": "uncertain",
            "evidence_ids": [],
        }
        if include_customer_decisions and isinstance(
            exc, (ModelTransportError, ModelQuotaError, ConnectionError, TimeoutError)
        ):
            decision["service_failure"] = "quota" if isinstance(exc, ModelQuotaError) else "transport"
    return decision


def recover_simulation(spec, persona, out, attempt, model, client_factory, retries=1):
    from shutil import copytree, copy2

    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    attempts = []
    selected = None
    dispositions = []
    for index in range(retries + 1):
        directory = out / f"attempt-{index + 1}"
        manifest = attempt(directory, out / "attempt-1" if index else None)
        attempts.append({"directory": directory.name, "manifest": deepcopy(manifest)})
        selected = directory
        if manifest.get("status") != "completed" or manifest.get("simulation") != "invalid":
            break
        episode = read(directory / "episode.json")
        decision = review_simulation(
            spec,
            read(directory / "customer-visible.json"),
            episode,
            read(directory / "simulation-audit.json"),
            directory / "disposition-calls",
            model,
            client_factory,
        )
        write(directory / "simulation-disposition.json", decision)
        dispositions.append(decision)
        if decision["action"] == "usable":
            manifest.update(
                simulation="valid",
                eligible=manifest["termination"] in VALID_TERMINATIONS,
                simulation_adjudicated=True,
            )
            write(directory / "manifest.json", manifest)
            attempts[-1]["manifest"] = deepcopy(manifest)
            break
        if decision["action"] != "retry_simulator" or index == retries:
            break
    # Publish the selected attempt for existing consumers; immutable attempt directories retain all evidence.
    for item in selected.iterdir():
        target = out / item.name
        if item.is_dir():
            copytree(item, target)
        else:
            copy2(item, target)
    manifest.update(
        recovery={
            "selected_attempt": selected.name,
            "attempts": attempts,
            "dispositions": dispositions,
            "simulation_retry_limit": retries,
            "selection_policy": "retry only material simulator deviation; never select by agent score",
        }
    )
    write(out / "manifest.json", manifest)
    write(out / "recovery.json", manifest["recovery"])
    return manifest
