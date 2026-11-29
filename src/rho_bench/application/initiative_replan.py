"""One score-blind replanning cycle after bounded authoring failure."""

from pathlib import Path
from time import monotonic
from rho_bench.common import read, write, digest
from rho_bench.production.coverage import plan_coverage
from rho_bench.production.variant_author import author_variants
from rho_bench.application.initiative_scale import scale
from rho_bench.application.initiative_closure import close_measurements
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


def replan_failed(item, root, client_factory=RuntimeClient, condition_workers=None):
    root = Path(root)
    identity = {
        "source_suite_hash": item["source_suite_hash"],
        "original_author_result": item.get("author_result"),
        "original_generation_hash": digest(item),
        "cycles": 1,
        "author_repairs": 1,
    }
    if (root / "result.json").exists():
        result = read(root / "result.json")
        if result["identity"] != identity:
            raise ValueError("Replan cache identity mismatch")
        return result
    if (root / "started.json").exists():
        raise ValueError("Interrupted replan retained; no duplicate cycle")
    write(root / "started.json", identity)
    start = monotonic()
    # Only generation evidence is exposed; never include any runtime or scores.
    evidence = {"error": item.get("error"), "coverage": item.get("coverage"), "reviews": []}
    for path in item.get("attempts", []):
        p = Path(path) / "outcome.json"
        if p.exists():
            evidence["reviews"].append(read(p).get("feedback"))
    plan = plan_coverage(
        item["source_suite"], root / "coverage", client_factory=client_factory, revision_feedback=evidence
    )
    authored = author_variants(
        item["source_suite"], plan, root / "author", max_repairs=1, client_factory=client_factory
    )
    generation_seconds = monotonic() - start
    result = {
        "identity": identity,
        "generation_status": authored["status"],
        "suite": authored.get("suite"),
        "suite_hash": authored.get("suite_hash"),
        "experiments": plan["experiments"],
        "planned_arms": plan["planned_arms"],
        "coverage": plan,
        "skip_reasons": [x for x in plan["suitability"] if not x["applicable"]],
        "attempts": [x["directory"] for x in authored["attempts"]],
        "error": authored.get("error"),
        "replan_generation_seconds": generation_seconds,
        "status": "needs_attention",
    }
    if authored["status"] == "ready":
        handoff = root / "source.json"
        write(
            handoff,
            {
                "families": {
                    plan["family_id"]: {"suite": authored["suite"], "suite_hash": authored["suite_hash"]}
                }
            },
        )
        scaled = scale(
            handoff,
            root / "execution",
            "all",
            1,
            1,
            client_factory=client_factory,
            adopt_prepared=True,
            condition_workers=condition_workers,
            simulation_retries=1,
        )
        run_item = scaled["families"][plan["family_id"]]
        for key in ["run_id", "run_hash", "runtime_status", "review_status", "review_path"]:
            if key in run_item:
                result[key] = run_item[key]
        if result.get("review_path"):
            try:
                closure = close_measurements(
                    result["suite"],
                    result["run_id"],
                    result["review_path"],
                    client_factory,
                    workers=condition_workers,
                )
                result.update(closure, measurement_closure=closure)
                result["review_status"] = read(result["review_path"])["status"]
            except Exception as exc:
                result["closure_error"] = str(exc)
        result["status"] = "completed" if result.get("review_status") == "accepted" else "needs_attention"
    result["wall_seconds"] = monotonic() - start
    write(root / "result.json", result)
    return result


def merge_replans(batch, recovered):
    from copy import deepcopy

    batch = deepcopy(batch)
    batch["generation_replanning"] = {}
    for identity, rep in recovered.items():
        old = batch["families"][identity]
        batch["generation_replanning"][identity] = rep
        if rep.get("generation_status") != "ready":
            continue
        original = deepcopy(old)
        old.update(
            {
                k: v
                for k, v in rep.items()
                if k not in ("identity", "wall_seconds", "replan_generation_seconds")
            }
        )
        old["initial_generation"] = original
        if "generate" in old.get("timings", {}):
            old["timings"]["generate"]["seconds"] += rep["replan_generation_seconds"]
            old["timings"]["generate"]["end_offset_seconds"] += rep["replan_generation_seconds"]
    durations = [
        x["timings"]["generate"] for x in batch["families"].values() if "generate" in x.get("timings", {})
    ]
    if durations:
        batch["generation_timing"] = {
            "family_count": len(durations),
            "sum_family_seconds_serial_estimate": sum(v["seconds"] for v in durations),
            "longest_family_seconds": max(v["seconds"] for v in durations),
            "batch_wall_seconds": max(v["end_offset_seconds"] for v in durations)
            - min(v["start_offset_seconds"] for v in durations),
            "note": "Includes one automatic replanning cycle for failed families; serial total is an estimate.",
        }
    return batch


def watch(factory_root):
    """Migration helper for a batch already running when replanning was enabled.

    A finished failed family releases >=3 model slots; this helper executes
    at most one replacement family with two slots. Original artifacts stay intact.
    """
    import time
    from rho_bench.application.initiative_factory import CallBudget

    root = Path(factory_root)
    budget = CallBudget(2, root / "replan-concurrency.json")
    client = budget.client()
    recovered = {}
    while True:
        for path in root.glob("families/*/result.json"):
            item = read(path)
            identity = item["family_id"]
            if item.get("generation_status") == "needs_attention" and identity not in recovered:
                try:
                    recovered[identity] = replan_failed(item, root / "replans" / identity, client)
                except Exception as exc:
                    recovered[identity] = {"status": "needs_attention", "error": str(exc)}
                    write(root / "replans" / identity / "orchestration-error.json", recovered[identity])
                print(identity, "replan", recovered[identity].get("generation_status"), flush=True)
        if (root / "batch.json").exists():
            break
        time.sleep(5)
    batch = merge_replans(read(root / "batch.json"), recovered)
    batch["replan_concurrency"] = budget.data
    batch["wall_seconds"] = (
        time.time()
        - __import__("datetime")
        .datetime.fromisoformat(read(root / "progress.json")["started_at"])
        .timestamp()
    )
    write(root / "published-batch.json", batch)
    print("published-batch", len(batch["families"]), flush=True)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--factory", required=True)
    watch(p.parse_args().factory)
