"""Run the published task set end to end: select tasks, freeze the run, evaluate, and report.

A run directory is frozen by ``run.json`` (dataset version, task selection, models, trials, evaluator,
per-model request parameters and rollout limits). Re-running the same command resumes it; any change to the frozen identity is refused.
"""

import hashlib
import re
import zipfile
from collections import defaultdict
from pathlib import Path

from rho_bench.common import ROOT, read, write
from rho_bench.contracts.episode import RunConfig, compose
from rho_bench.infrastructure.models.client import model_settings

SCHEMA = "rho-bench-run-1"
DEFAULT_DATA = ROOT / "data/rho-bench/v1.0.1"
DEFAULT_EVALUATOR = ROOT / "configs/evaluation/evaluator.json"
ROLLOUT = (
    "dialogue_turns",
    "internal_tool_steps",
    "protocol_retries",
    "simulation_retries",
    "reconcile_customer_reviews",
    "review_customer_disclosure_and_closure",
)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def checksums(data):
    rows = (line.split(None, 1) for line in (data / "SHA256SUMS").read_text().splitlines() if line.strip())
    return {path.strip(): value for value, path in rows}


def verified(data, relative, sums):
    path = data / relative
    if sums.get(relative) != sha256(path):
        raise ValueError(f"{relative} does not match SHA256SUMS; re-download the dataset")
    return path


def select(data, domains=("all",), variants=None, families=None, num_families=None):
    """Tasks in a stable order. Variants accept the short arm codes in manifest.json or full names."""
    sums = checksums(data)
    manifest = read(verified(data, "manifest.json", sums))
    arms = manifest["arms"]
    names = {**arms, **{v: v for v in arms.values()}}
    wanted = None if not variants else {names[v] if v in names else _unknown("variant", v) for v in variants}
    scenes = sorted(manifest["scene_counts"]) if "all" in domains else list(domains)
    chosen = []
    for scene in scenes:
        if scene not in manifest["scene_counts"]:
            _unknown("domain", scene)
        tasks = read(verified(data, f"domains/{scene}/tasks.json", sums))
        family_ids = sorted({t["family_id"] for t in tasks})
        if families:
            family_ids = [f for f in family_ids if f in set(families)]
        if num_families is not None:
            family_ids = family_ids[:num_families]
        keep = set(family_ids)
        chosen += [t for t in tasks if t["family_id"] in keep and (wanted is None or t["variant"] in wanted)]
    if not chosen:
        raise ValueError("The selection matched no tasks")
    short = {v: k for k, v in arms.items()}
    return (
        manifest,
        sums,
        sorted(
            (
                {
                    "id": t["id"],
                    "domain": t["domain"],
                    "family": t["family_id"],
                    "variant": short[t["variant"]],
                    "source": t["source"],
                }
                for t in chosen
            ),
            key=lambda t: (t["domain"], t["family"], t["variant"]),
        ),
    )


def _unknown(kind, value):
    raise ValueError(f"Unknown {kind}: {value}")


def package_file(data, task, sums, checked):
    """Extract one frozen CasePackage beside its archive once and verify its bytes."""
    source = task["source"]
    target = data / "packages" / task["domain"] / source["member"]
    if not target.exists():
        archive = source["package_archive"]
        if archive not in checked:
            verified(data, archive, sums)
            checked.add(archive)
        with zipfile.ZipFile(data / archive) as bundle:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bundle.read(source["member"]))
    if sha256(target) != source["sha256"]:
        raise ValueError(f"{target} does not match its published checksum")
    return target


def safe(name):
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def prepare(
    output,
    models,
    data=DEFAULT_DATA,
    domains=("all",),
    variants=None,
    families=None,
    num_families=None,
    trials=1,
    evaluator=DEFAULT_EVALUATOR,
):
    """Freeze the run and write the cohort plan plus one RunConfig per tested model."""
    if trials < 1 or not models or len(set(models)) != len(models):
        raise ValueError("Give at least one distinct tested model and one trial")
    data, output, evaluator = Path(data).resolve(), Path(output).resolve(), Path(evaluator)
    manifest, sums, tasks = select(data, domains, variants, families, num_families)
    roles = read(evaluator)
    rollout = {k: v for k, v in manifest.get("rollout_defaults", {}).items() if k in ROLLOUT}
    # 评测侧模型 = 评测配置中的各角色 + 数据集冻结的核心判分模型；它们一旦改了请求参数就不再是标准口径。
    judges = {m for r, m in roles.items() if r != "version" and isinstance(m, str)}
    if "core_judge" in manifest:
        judges.add(manifest["core_judge"]["model"])
    params = {m: model_settings(m).params for m in sorted(judges | set(models))}
    params = {m: p for m, p in params.items() if p}
    identity = {
        "schema": SCHEMA,
        "dataset": {"version": manifest["version"], "manifest_sha256": sums["manifest.json"]},
        "tasks": [t["id"] for t in tasks],
        "models": list(models),
        "trials": trials,
        "evaluator": roles,
        "model_params": params,
        "evaluator_standard": roles == read(DEFAULT_EVALUATOR) and not judges & set(params),
        "rollout": rollout,
        "all_variants": variants is None,
    }
    frozen = output / "run.json"
    if frozen.exists() and read(frozen)["identity"] != identity:
        raise ValueError(f"{output} holds a different run; use a new --output")
    checked, plan = set(), []
    for model in models:
        config = RunConfig.model_validate(compose(rollout, {"name": model, "agent": model}, roles))
        write(output / "configs" / f"{safe(model)}.json", config.model_dump())
    for task in tasks:
        path = package_file(data, task, sums, checked)
        case_id = read(path)["case_id"]
        for model in models:
            for trial in range(1, trials + 1):
                plan.append(
                    {
                        "scene": task["domain"],
                        "family": task["family"],
                        "variant": task["variant"],
                        "model": model,
                        "trial": trial,
                        "task_id": task["id"],
                        "case_id": case_id,
                        "case": str(path),
                        "config": f"configs/{safe(model)}.json",
                        "output": f"trials/{trial}/{safe(model)}/{task['id']}",
                    }
                )
    write(output / "plan.json", plan)
    write(frozen, {"identity": identity, "data": str(data)})
    return output / "plan.json"


def run(output, models, store, max_concurrency=20, client_factory=None, **selection):
    from rho_bench.orchestration.recovery.cohort import run_cohort

    plan = prepare(output, models, **selection)
    result = run_cohort(
        plan,
        store,
        max_concurrency,
        max_concurrency * len(models),
        client_factory,
        all_variants=selection.get("variants") is None,
    )
    return {"errors": result["errors"], "summary": report(output)}


def observe(base, item):
    directory = base / item["output"]
    if not (directory / "receipt.json").exists():
        return "needs_attention" if (directory / "repair-request.json").exists() else "pending", False, False
    receipt = read(directory / "receipt.json")
    if receipt["status"] != "scored":
        return "needs_attention", False, False
    episode = Path(receipt["selected_attempt"]) / "episode.json"
    max_turns = episode.exists() and read(episode).get("termination") == "MAX_TURNS"
    full = receipt.get("full_task_success_final", receipt["verdict"])
    return "scored", full == "pass", max_turns


def rate(part, whole):
    return round(100 * part / whole, 1) if whole else None


def report(output):
    """Read-only metrics. Pass rate counts every planned run; unfinished and turn-limit runs are failures.
    Business pass rate leaves turn-limit runs out of the denominator."""
    output = Path(output).resolve()
    frozen, plan = read(output / "run.json")["identity"], read(output / "plan.json")
    groups = defaultdict(lambda: {"runs": 0, "passed": 0, "max_turns": 0, "pending": 0, "needs_attention": 0})
    by_family = defaultdict(list)
    for item in plan:
        status, passed, max_turns = observe(output, item)
        for key in [
            (item["model"], item["scene"], item["variant"]),
            (item["model"], item["scene"], "all"),
            (item["model"], "all", "all"),
        ]:
            row = groups[key]
            row["runs"] += 1
            row["passed"] += passed
            row["max_turns"] += max_turns
            if status in ("pending", "needs_attention"):
                row[status] += 1
        by_family[(item["model"], item["scene"], item["variant"], item["family"])].append(passed)
    rows = []
    for (model, scene, variant), row in sorted(groups.items()):
        line = {
            "model": model,
            "domain": scene,
            "variant": variant,
            **row,
            "pass_rate": rate(row["passed"], row["runs"]),
            "business_pass_rate": rate(row["passed"], row["runs"] - row["max_turns"]),
        }
        k = frozen["trials"]
        if k > 1 and variant != "all":
            outcomes = [v for key, v in by_family.items() if key[:3] == (model, scene, variant)]
            line[f"pass@{k}"] = rate(sum(any(v) for v in outcomes), len(outcomes))
            line[f"pass^{k}"] = rate(sum(all(v) for v in outcomes), len(outcomes))
        rows.append(line)
    index = {(r["model"], r["domain"], r["variant"]): r for r in rows}
    paired = [
        {
            "model": m,
            "domain": d,
            "contrast": f"{arm}-NB",
            "delta_pp": round(index[(m, d, arm)]["pass_rate"] - index[(m, d, "NB")]["pass_rate"], 1),
        }
        for (m, d, v) in index
        if v == "NB"
        for arm in ("KN", "ER")
        if (m, d, arm) in index
    ]
    summary = {
        "schema": "rho-bench-report-1",
        "dataset": frozen["dataset"],
        "trials": frozen["trials"],
        "evaluator": frozen["evaluator"],
        "model_params": frozen["model_params"],
        "evaluator_standard": frozen["evaluator_standard"],
        "complete": all(r["pending"] == 0 and r["needs_attention"] == 0 for r in rows),
        "rows": rows,
        "paired_contrasts": paired,
    }
    write(output / "summary.json", summary)
    return summary


def table(summary):
    head = [
        "model",
        "domain",
        "variant",
        "runs",
        "pass_rate",
        "business_pass_rate",
        "max_turns",
        "pending",
        "needs_attention",
    ]
    extra = sorted({k for r in summary["rows"] for k in r if k.startswith("pass@") or k.startswith("pass^")})
    lines = [head + extra] + [[str(r.get(k, "")) for k in head + extra] for r in summary["rows"]]
    widths = [max(len(line[i]) for line in lines) for i in range(len(lines[0]))]
    text = "\n".join("  ".join(cell.ljust(w) for cell, w in zip(line, widths)) for line in lines)
    notes = (
        []
        if summary["evaluator_standard"]
        else ["note: non-standard evaluator; not comparable to published results"]
    )
    if not summary["complete"]:
        notes.append("note: run incomplete; pending and needs-attention runs count as failures")
    return "\n".join([text, *notes])
