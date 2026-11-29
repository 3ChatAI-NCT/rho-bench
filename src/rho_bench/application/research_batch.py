"""Scale a reviewed pilot to ten source-grounded suites without rerunning the pilot."""

import fcntl
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rho_bench.application.research import latest_post_review, review_run, run_suite
from rho_bench.common import digest, read, write
from rho_bench.contracts.episode import RunConfig
from rho_bench.production.research import load_suite
from rho_bench.production.research_author import author_seed


def prepare_ten(selection, planning, output, model="gpt-6-sol"):
    """Each revision preserves author/reviewer evidence; model outcomes never choose revisions."""
    selection, planning, output = Path(selection), Path(planning), Path(output)
    plan = read(selection)
    output.mkdir(parents=True, exist_ok=True)
    if plan.get("review", {}).get("status") != "accepted" or plan["review"]["blocking_issues"]:
        raise ValueError("Seed diversity and feasibility review must be accepted")
    with (output / ".production.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest_path = output / "batch.json"
        if manifest_path.exists():
            batch = read(manifest_path)
            if batch["selection_hash"] != digest(plan):
                raise ValueError("Selection changed; use new batch")
        else:
            batch = {
                "selection_hash": digest(plan),
                "selection_path": str(selection.resolve()),
                "planning_path": str(planning.resolve()),
                "suites": {},
                "status": "producing",
            }
        pilot = Path(plan["pilot_directory"])
        suite, _ = load_suite(pilot)
        reviews = []
        for p in (pilot / "runs").glob("*/run.json"):
            review = latest_post_review(pilot, p.parent.name)
            run = read(p)
            if (
                review
                and review["status"] == "accepted"
                and not review["blocking_issues"]
                and run["status"] == "completed"
                and run["summary"]["valid_runtime_count"] == 7
            ):
                reviews.append(p)
        if suite["status"] != "ready" or not reviews:
            raise ValueError("Pilot gate not met")
        batch["suites"]["IRS-001"] = {
            "suite": str(pilot),
            "status": "ready",
            "pilot_run": reviews[-1].parent.name,
        }
        write(manifest_path, batch)

        def one(seed):
            feedback = None
            for attempt in range(1, 4):
                dest = output / "cases" / seed["id"] / f"attempt-{attempt}"
                if (dest / "suite/suite.json").exists():
                    result, _ = load_suite(dest / "suite")
                elif dest.exists():
                    # No competing producer can hold this batch lock. Preserve incomplete evidence.
                    feedback = {
                        "incomplete_attempt": str(dest),
                        "error": read(dest / "error.json")
                        if (dest / "error.json").exists()
                        else "Interrupted author operation",
                    }
                    continue
                else:
                    try:
                        result = author_seed(seed, planning, dest, model, feedback)
                    except Exception as exc:  # noqa: BLE001 -- bounded source-author revision boundary
                        write(dest / "error.json", {"error": str(exc)})
                        feedback = {"error": str(exc), "previous_attempt": str(dest.resolve())}
                        if (dest / "candidate.json").exists():
                            feedback["candidate"] = read(dest / "candidate.json")
                            feedback["previous_suite"] = str((dest / "suite").resolve())
                        continue
                if result["status"] == "ready":
                    return {"status": "ready", "suite": str((dest / "suite").resolve()), "attempt": attempt}
                feedback = {
                    "review": result["review"],
                    "candidate": read(dest / "candidate.json"),
                    "previous_attempt": str(dest.resolve()),
                    "previous_suite": str((dest / "suite").resolve()),
                }
            return {
                "status": "needs_attention",
                "directory": str((output / "cases" / seed["id"]).resolve()),
                "feedback": feedback,
            }

        missing = [
            s
            for s in plan["seeds"]
            if s["id"] != "IRS-001" and batch["suites"].get(s["id"], {}).get("status") != "ready"
        ]
        with ThreadPoolExecutor(max_workers=9) as pool:
            futures = {pool.submit(one, s): s["id"] for s in missing}
            for future in as_completed(futures):
                batch["suites"][futures[future]] = future.result()
                write(manifest_path, batch)
        batch["status"] = (
            "ready"
            if len(batch["suites"]) == 10 and all(s["status"] == "ready" for s in batch["suites"].values())
            else "needs_attention"
        )
        write(manifest_path, batch)
        return batch


def run_ten(batch_path, run_id="smoke-1", config=None):
    path = Path(batch_path)
    batch = read(path)
    config = RunConfig.model_validate(config or {})
    if batch["status"] != "ready" or len(batch["suites"]) != 10:
        raise ValueError("Ten reviewed suites required")
    result_path = path.parent / ("results-" + run_id + ".json")
    with (path.parent / ".execution.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = (
            read(result_path)
            if result_path.exists()
            else {"batch_hash": digest(batch), "config": config.model_dump(), "rows": {}, "status": "running"}
        )
        if result["batch_hash"] != digest(batch) or result["config"] != config.model_dump():
            raise ValueError("Batch/config changed")

        def one(identity, row, pool):
            suite = Path(row["suite"])
            actual_run = row.get("pilot_run", run_id)
            root = suite / "runs" / actual_run
            if (root / "run.json").exists():
                run = read(root / "run.json")
                if run["status"] == "running":
                    raise ValueError(
                        "Existing run needs process-state diagnosis before recovery: " + str(root)
                    )
                if run["config"] != config.model_dump():
                    raise ValueError("Frozen run configuration mismatch")
            else:
                run = run_suite(suite, actual_run, config, executor=pool)
            review = latest_post_review(suite, actual_run) or review_run(suite, actual_run)
            return {
                "suite": str(suite),
                "run": actual_run,
                "run_status": run["status"],
                "summary": run["summary"],
                "review_status": review["status"],
                "review_issues": review["blocking_issues"],
            }

        with ThreadPoolExecutor(max_workers=30) as runs, ThreadPoolExecutor(max_workers=10) as suites:
            futures = {
                suites.submit(one, identity, row, runs): identity
                for identity, row in batch["suites"].items()
                if identity not in result["rows"]
            }
            for future in as_completed(futures):
                identity = futures[future]
                try:
                    result["rows"][identity] = future.result()
                except Exception as exc:
                    result["rows"][identity] = {"status": "error", "error": str(exc)}  # noqa: BLE001
                write(result_path, result)
        result["status"] = (
            "completed"
            if len(result["rows"]) == 10
            and all(
                r.get("run_status") == "completed"
                and r.get("review_status") == "accepted"
                and not r.get("review_issues")
                for r in result["rows"].values()
            )
            else "needs_attention"
        )
        write(result_path, result)
        return result
