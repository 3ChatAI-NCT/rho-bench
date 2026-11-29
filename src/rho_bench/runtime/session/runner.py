"""Scene-independent execution: fixed participant views, tools, and immutable episodes."""

from copy import deepcopy
from pathlib import Path

from rho_bench.common import EventLog, digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.contracts.episode import RunConfig
from rho_bench.evaluation.service import assess
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.runtime.harness.default import Agent
from rho_bench.runtime.simulator.customer import (
    DISCLOSURE_AND_CLOSURE,
    REVIEW,
    SIMULATE,
    RECONCILE,
    TRIGGER_GROUNDING,
    GroundedReply,
    CustomerContractError,
    CustomerSimulator,
)
from rho_bench.runtime.visibility.views import public_dialogue
from rho_bench.runtime.visibility.utterances import runtime_utterances, LITERAL_CUSTOMER_UTTERANCES
from rho_bench.scenes.registry import get_scene

VERSION = "modular-runtime-3"


def run_once(
    package,
    output,
    config=None,
    client_factory=RuntimeClient,
    *,
    assess_after_run=True,
    resolve_uncertain_reply=False,
    scene_adapter=None,
):
    package = CasePackage.model_validate(
        package.model_dump() if isinstance(package, CasePackage) else package
    )
    config = RunConfig.model_validate(config or {}) if not isinstance(config, RunConfig) else config
    if package.compiled_views is None:
        raise ValueError("Compile and freeze participant views before running")
    literal_utterances = runtime_utterances(package.compiled_views["customer"], package.compilation)
    out = Path(output)
    out.mkdir(parents=True, exist_ok=False)
    log = EventLog(out)
    clients = {}

    def client(role):
        if role not in clients:
            clients[role] = client_factory(out / (role + "-calls"), max_calls=float("inf"), timeout=1200)
            clients[role].content_repairs = 1
        return clients[role]

    manifest = {
        "version": VERSION,
        "case_hash": digest(package.specification()),
        "case_package_hash": package.content_hash,
        "customer_protocol_hash": digest([SIMULATE, TRIGGER_GROUNDING, GroundedReply.model_json_schema()])
        if config.reconcile_customer_reviews
        else digest(SIMULATE),
        "customer_response_review_protocol_hash": digest([REVIEW, RECONCILE, TRIGGER_GROUNDING])
        if config.reconcile_customer_reviews
        else digest(REVIEW),
        "execution_hash": package.execution_hash,
        "evaluation_hash": package.evaluation_hash,
        "seed_id": package.case_id,
        "scene_kind": package.scene_kind,
        "scene_version": package.scene_version,
        "source_hash": package.assets.get("source_hash"),
        "persona_hash": digest(package.persona),
        "model": config.models.agent,
        "config": config.model_dump(),
        "status": "running",
        "formal_score_ready": False,
        "limits": {
            "dialogue_turns": config.dialogue_turns,
            "internal_tool_steps_per_reply": config.internal_tool_steps,
            "protocol_retries": config.protocol_retries,
        },
    }
    if package.design.get("experiment"):
        manifest["experiment"] = deepcopy(package.design["experiment"])
    if resolve_uncertain_reply and config.reconcile_customer_reviews:
        manifest["customer_response_review_protocol_hash"] = digest(
            [manifest["customer_response_review_protocol_hash"], "reconcile-unsent-unknown-v1"]
        )
    if literal_utterances is not None:
        manifest["customer_protocol_hash"] = digest(
            [manifest["customer_protocol_hash"], LITERAL_CUSTOMER_UTTERANCES, literal_utterances]
        )
        manifest["customer_response_review_protocol_hash"] = digest(
            [
                manifest["customer_response_review_protocol_hash"],
                LITERAL_CUSTOMER_UTTERANCES,
                literal_utterances,
            ]
        )
    if config.review_customer_disclosure_and_closure:
        for field in ("customer_protocol_hash", "customer_response_review_protocol_hash"):
            manifest[field] = digest([manifest[field], DISCLOSURE_AND_CLOSURE])
    write(out / "manifest.json", manifest)
    write(out / "case-package.json", package.model_dump())
    write(out / "inputs.json", {"specification": package.specification(), "persona": package.persona})
    try:
        scene = (
            scene_adapter
            if scene_adapter is not None
            else get_scene(package.scene_kind, package.scene_version)
        )
        env = scene.create_environment(
            package.execution, package.assets, out, log, client, config.models.environment
        )
        write(out / "initial-state.json", env.initial)
        write(out / "tool-schemas.json", env.tool_schemas())
    except Exception as exc:  # noqa: BLE001 -- persist environment initialization evidence
        manifest.update(status="initialization_error", error=str(exc), error_type=type(exc).__name__)
        write(out / "manifest.json", manifest)
        return manifest
    termination = "MAX_TURNS"
    error = None
    try:
        view, entry = package.compiled_views["customer"], package.compiled_views["service_entry"]
        write(out / "customer-visible.json", view)
        write(out / "service-entry.json", entry)
        compilation = package.compilation or {}
        write(out / "input-isolation.json", compilation.get("input_isolation", {}))
        write(out / "customer-projection-draft.json", compilation.get("customer_projection_draft", view))
        agent_view = scene.agent_view(entry, package.execution)
        if package.schema_version == "case-package-2":
            agent_view["organization_instruction"] = package.execution["organization_instruction"]
        write(out / "agent-visible.json", agent_view)
        agent = Agent(
            agent_view,
            client("agent"),
            config.models.agent,
            config.internal_tool_steps,
            protocol_retries=config.protocol_retries,
        )
        customer = CustomerSimulator(
            view,
            package.persona,
            client("customer"),
            config.models.customer,
            reconcile_reviews=config.reconcile_customer_reviews,
            resolve_uncertain_reply=resolve_uncertain_reply,
            review_disclosure_and_closure=config.review_customer_disclosure_and_closure,
            business_time=package.execution.get("business_time"),
            **({"literal_customer_utterances": literal_utterances} if literal_utterances is not None else {}),
        )
        log.add("runtime_context", 0, content=entry["context"])
        pending = [package.execution["opening_query"]]
        log.add("message", 1, role="user", content=pending[0])
        closing_requested = False
        for turn in range(1, config.dialogue_turns + 1):
            for message in agent.respond(pending, env, log, turn):
                log.add("message", turn, role="assistant", content=message)
            if getattr(env, "termination_reason", None):
                termination = env.termination_reason
                log.add("environment_termination", turn, reason=termination)
                break
            reply = customer.respond(public_dialogue(log.events), closing_requested=closing_requested)
            log.add("simulation_decision", turn, **reply)
            for message in reply["messages"]:
                log.add("message", turn, role="user", content=message)
            if reply["done"] and (not reply["messages"] or turn == config.dialogue_turns):
                termination = "CUSTOMER_DONE"
                break
            closing_requested = reply["done"]
            pending = reply["messages"]
    except CustomerContractError as exc:
        manifest["error_type"] = type(exc).__name__
        termination = "SIMULATOR_CONTRACT_ERROR"
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 -- persist incomplete dialogue evidence
        manifest["error_type"] = type(exc).__name__
        termination = "RUNTIME_ERROR"
        error = str(exc)
    episode = {
        "events": log.events,
        "initial_state": env.initial,
        "final_state": deepcopy(env.state),
        "termination": termination,
        "error": error,
    }
    if termination in {"RUNTIME_ERROR", "SIMULATOR_CONTRACT_ERROR", "MAX_TURNS"}:
        episode["termination_event"] = {
            "id": f"E{len(log.events) + 1:04}",
            "kind": "termination",
            "termination": termination,
            "error": error,
            "after_event_id": log.events[-1]["id"] if log.events else None,
        }
    write(out / "episode.json", episode)
    write(out / "final-state.json", env.state)
    manifest.update(episode_hash=digest(episode), termination=termination)
    if termination in {"RUNTIME_ERROR", "SIMULATOR_CONTRACT_ERROR"}:
        from rho_bench.evaluation.state.checks import evaluate

        write(out / "state-checks.json", evaluate(package.evaluation["judge_rubric"], episode))
        manifest.update(
            status="simulation_error" if termination == "SIMULATOR_CONTRACT_ERROR" else "runtime_error",
            error=error,
        )
        if termination == "SIMULATOR_CONTRACT_ERROR":
            manifest.update(simulation="invalid", eligible=False)
    elif not assess_after_run:
        manifest.update(status="dialogue_completed", assessment_deferred=True)
    else:
        try:
            result = assess(package, episode, out / "assessment", config, client_factory)
            manifest.update(result, status="completed")
        except Exception as exc:  # noqa: BLE001 -- preserve completed dialogue for assessment recovery
            manifest.update(status="assessment_incomplete", error=str(exc))
        # Keep finished objective evidence visible even if a subsequent model request failed.
        for filename in ["judge.json", "llm-judge.json", "state-checks.json", "simulation-audit.json"]:
            if (out / "assessment" / filename).is_file():
                write(out / filename, read(out / "assessment" / filename))
    write(out / "usage.json", {k: c.usage for k, c in clients.items()})
    write(out / "manifest.json", manifest)
    return manifest


def run_package(package, output, config=None, client_factory=RuntimeClient):
    from rho_bench.orchestration.recovery.simulation import recover_simulation

    package = CasePackage.model_validate(
        package.model_dump() if isinstance(package, CasePackage) else package
    )
    config = RunConfig.model_validate(config or {}) if not isinstance(config, RunConfig) else config
    if package.compiled_views is None:
        raise ValueError("Compile and freeze participant views before running")

    def attempt(directory, frozen_inputs):
        return run_once(package, directory, config, client_factory)

    return recover_simulation(
        package.specification(),
        package.persona,
        output,
        attempt,
        config.models.audit,
        client_factory,
        retries=config.simulation_retries,
    )
