"""Experiment runs and read models over immutable family packages and episodes."""

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

from rho_bench.common import ROOT, digest, read, write
from rho_bench.contracts.episode import RunConfig
from rho_bench.infrastructure.paths import safe_id
from rho_bench.production.experiments import CONDITIONS, load_family
from rho_bench.runtime.session.runner import run_package

EXPERIMENTS = ROOT / "artifacts/experiments"


def result_value(manifest):
    if manifest.get("status") != "completed" or manifest.get("simulation") != "valid":
        return None
    if manifest.get("termination") == "MAX_TURNS":
        return 0
    return {"pass": 1, "fail": 0}.get(manifest.get("agent_result"))


def summarize(family, rows):
    variants = {}
    for arm in CONDITIONS:
        items = [r for r in rows if r["variant_id"] == arm]
        values = [r["success"] for r in items if r.get("success") is not None]
        variants[arm] = {
            "total": len(items),
            "settled": sum(r["status"] != "running" and r["status"] != "queued" for r in items),
            "valid": len(values),
            "successes": sum(values),
            "rate": sum(values) / len(values) if values else None,
            "unresolved": sum(
                r["status"] not in ("queued", "running") and r.get("success") is None for r in items
            ),
        }
    comparisons = []
    by_key = {(r["variant_id"], r["repeat"]): r.get("success") for r in rows}
    repeats = sorted({r["repeat"] for r in rows})
    for comparison in family["comparisons"]:
        terms = comparison["terms"]
        values = []
        for repeat in repeats:
            if all(by_key.get((arm, repeat)) is not None for arm in terms):
                values.append(sum(weight * by_key[(arm, repeat)] for arm, weight in terms.items()))
        comparisons.append(
            {
                **comparison,
                "paired_repeats": len(values),
                "percentage_points": 100 * sum(values) / len(values) if values else None,
            }
        )
    return {
        "variants": variants,
        "comparisons": comparisons,
        "family_count": 1,
        "scope": "单个题族的探索运行；用于检查输入、行为和结果，尚未估计跨题族的不确定性。",
    }


def prepare_run(directory, run_id, config=None, repeats=1, resume_from=None):
    directory = Path(directory).resolve()
    family, packages = load_family(directory)
    if family["status"] != "ready":
        raise ValueError("Family semantic review requires revision before running")
    config = RunConfig.model_validate(config or {}) if not isinstance(config, RunConfig) else config
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("Use 1..20 repetitions")
    rows = [
        {
            "variant_id": arm,
            "repeat": repeat,
            "status": "queued",
            "success": None,
            "path": f"{arm}/repeat-{repeat:03}",
        }
        for repeat in range(1, repeats + 1)
        for arm in CONDITIONS
    ]
    if resume_from:
        previous = read(directory / "runs" / safe_id(resume_from) / "run.json")
        if (
            previous["status"] == "running"
            or previous["family_hash"] != family["content_hash"]
            or previous["config_hash"] != digest(config.model_dump())
            or len(previous["rows"]) != len(rows)
        ):
            raise ValueError(
                "Recovery requires a settled run with identical family, configuration and repetitions"
            )
        prior = {(r["variant_id"], r["repeat"]): r for r in previous["rows"]}
        for i, row in enumerate(rows):
            old = prior[(row["variant_id"], row["repeat"])]
            # Automatic recovery is restricted to failed startup / outer execution.
            # Preserve finished dialogues, model failures, and incomplete assessments for rejudging.
            if old["status"] not in ("initialization_error", "execution_error"):
                rows[i] = {**old, "evidence_run_id": old.get("evidence_run_id", resume_from), "reused": True}
    output = directory / "runs" / safe_id(run_id)
    output.mkdir(parents=True, exist_ok=False)
    state = {
        "id": run_id,
        "family_id": family["id"],
        "family_hash": family["content_hash"],
        "config": config.model_dump(),
        "config_hash": digest(config.model_dump()),
        "created_at": datetime.now(UTC).isoformat(),
        "status": "running",
        "rows": rows,
        "summary": summarize(family, rows),
    }
    if resume_from:
        state["recovery_of"] = resume_from
    write(output / "run.json", state)
    return family, packages, config, output, state


def execute_run(prepared, workers=4, client_factory=None):
    family, packages, config, output, state = prepared
    if not 1 <= workers <= 30:
        raise ValueError("Use 1..30 workers")

    def one(row):
        try:
            kwargs = {"client_factory": client_factory} if client_factory else {}
            manifest = run_package(packages[row["variant_id"]], output / row["path"], config, **kwargs)
            return {
                **row,
                "status": manifest["status"],
                "success": result_value(manifest),
                "agent_result": manifest.get("agent_result"),
                "simulation": manifest.get("simulation"),
                "termination": manifest.get("termination"),
                "error": manifest.get("error"),
                "execution_hash": manifest.get("execution_hash"),
            }
        except Exception as exc:  # noqa: BLE001 -- persist each failed run without losing the other variants
            return {**row, "status": "execution_error", "error": str(exc)}

    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(one, row.copy()): i
                for i, row in enumerate(state["rows"])
                if row["status"] == "queued"
            }
            for future in as_completed(futures):
                state["rows"][futures[future]] = future.result()
                state["summary"] = summarize(family, state["rows"])
                write(output / "run.json", state)
        state["status"] = (
            "completed" if all(r.get("success") is not None for r in state["rows"]) else "needs_attention"
        )
    except Exception as exc:  # noqa: BLE001 -- durable terminal state for the background task boundary
        state.update(status="execution_error", error=str(exc))
    state["finished_at"] = datetime.now(UTC).isoformat()
    write(output / "run.json", state)
    return state


def run_family(directory, run_id, config=None, repeats=1, workers=4, client_factory=None, resume_from=None):
    if type(workers) is not int or not 1 <= workers <= 30:
        raise ValueError("Use 1..30 workers")
    return execute_run(prepare_run(directory, run_id, config, repeats, resume_from), workers, client_factory)


def start_run(family_id, payload, base=EXPERIMENTS):
    prepared = prepare_run(
        Path(base) / safe_id(family_id),
        safe_id(payload["run_id"]),
        payload.get("config"),
        payload.get("repeats", 1),
    )
    thread = threading.Thread(target=execute_run, args=(prepared,), daemon=True)
    thread.start()
    return prepared[-1]


def catalog(base=EXPERIMENTS):
    rows = []
    for path in sorted(Path(base).glob("*/family.json")):
        manifest = read(path)
        runs = sorted(
            (path.parent / "runs").glob("*/run.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        latest = read(runs[0]) if runs else None
        rows.append(
            {
                "id": path.parent.name,
                "title": manifest["title"],
                "status": manifest["status"],
                "revision": manifest["revision"],
                "variant_count": len(manifest["variants"]),
                "latest_run": latest,
            }
        )
    return rows


def detail(family_id, run_id=None, base=EXPERIMENTS):
    directory = Path(base) / safe_id(family_id)
    family, packages = load_family(directory)
    runs = [read(p) for p in (directory / "runs").glob("*/run.json")]
    runs.sort(key=lambda r: r["created_at"], reverse=True)
    selected = next((r for r in runs if r["id"] == run_id), None) if run_id else (runs[0] if runs else None)
    if run_id and selected is None:
        raise ValueError("Run not found")
    common = packages["C"]
    return {
        "family": family,
        "differences": read(directory / "differences.json"),
        "variants": {
            arm: {"execution": p.execution, "case_id": p.case_id, "content_hash": p.content_hash}
            for arm, p in packages.items()
        },
        "common": {
            "facts": common.execution["customer_facts"],
            "needs": common.execution["customer_needs"],
            "outcomes": common.evaluation["expected_outcomes"],
            "rubric": common.evaluation["judge_rubric"],
            "customer_view": common.compiled_views["customer"],
            "entry": common.compiled_views["service_entry"],
        },
        "runs": [{"id": r["id"], "created_at": r["created_at"], "status": r["status"]} for r in runs],
        "run": selected,
    }


def trace(family_id, run_id, variant, repeat, base=EXPERIMENTS):
    if variant not in CONDITIONS or not 1 <= repeat <= 20:
        raise ValueError("Invalid variant or repetition")
    runs = Path(base) / safe_id(family_id) / "runs"
    run = read(runs / safe_id(run_id) / "run.json")
    row = next((r for r in run["rows"] if r["variant_id"] == variant and r["repeat"] == repeat), None)
    if row is None:
        raise ValueError("Run row not found")
    evidence_run = safe_id(row.get("evidence_run_id", run_id))
    directory = runs / evidence_run / variant / f"repeat-{repeat:03}"
    output = {}
    for name in ("manifest", "episode", "judge", "state-checks", "simulation-audit", "agent-visible"):
        path = directory / (name + ".json")
        output[name] = read(path) if path.is_file() else None
    output["evidence_run_id"] = evidence_run
    return output
