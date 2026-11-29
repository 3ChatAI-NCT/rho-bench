"""Pilot-gated source expansion with bounded, evidence-driven author repairs."""

import argparse
import fcntl
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rho_bench.application.initiative import review_run, run_many
from rho_bench.common import digest, read, write
from rho_bench.production.initiative import author_suite, load_suite, select_experiments


def author_feedback(directory, result):
    """Retain substantive review evidence even when its output envelope failed."""
    directory = Path(directory)
    candidate = read(directory / "candidate.json") if (directory / "candidate.json").exists() else None
    if candidate is None:
        errors = sorted((directory / "author-calls").glob("*validation-error.json"))
        if errors:
            candidate = read(errors[-1]).get("repair_context_candidate")
    review = result["review"] if result else read(directory / "failure.json")
    failed_reviews = []
    for path in sorted((directory / "suite/review-calls").glob("*validation-error.json")):
        error = read(path)
        raw = error.get("repair_context_candidate")
        try:
            substantive = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            substantive = raw
        failed_reviews.append(
            {"path": str(path.resolve()), "validation_error": error["error"], "review_candidate": substantive}
        )
    return {
        "candidate": candidate,
        "previous_attempt": str(directory.resolve()),
        "review": review,
        "review_envelope_failures": failed_reviews,
        "repair_scope": "仅修复证据指出的来源、单因素、客户响应或判据契约问题；保留无关内容。Manifest已冻结，按原实验修改实际输入，不通过改rationale重新定义实验。客户购买信号、意愿与购买授权分别处理。不得依据模型分数选题或改题。",
    }


def prepare(source_batch, pilot, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    selection = select_experiments(source_batch, pilot, output / "selection")
    suite, _ = load_suite(pilot)
    families = {}
    for plan in selection["families"]:
        source = selection["sources"][plan["source_family_id"]]
        identity = plan["source_family_id"].replace("IRS-", "INI-")
        families[identity] = {
            **plan,
            "source_suite": source["directory"],
            "source_suite_hash": source["source_suite_hash"],
            "suite": str(Path(pilot).resolve()) if identity == suite["id"] else None,
            "status": "ready" if identity == suite["id"] else "planned",
            "run_id": "smoke-1",
        }
    batch = {
        "schema_version": "initiative-batch-2",
        "selection_hash": digest(selection),
        "selection_path": str((output / "selection/selection.json").resolve()),
        "pilot_suite": str(Path(pilot).resolve()),
        "families": families,
    }
    write(output / "batch.json", batch)
    return batch


def author_one(identity, item, root):
    if item.get("suite") and read(Path(item["suite"]) / "suite.json")["status"] == "ready":
        return item
    feedback = None
    attempts = []
    for number in range(1, 4):
        directory = root / identity / f"attempt-{number}"
        if directory.exists():
            if (directory / "suite/suite.json").exists():
                result = read(directory / "suite/suite.json")
            elif (directory / "failure.json").exists():
                result = None
            else:
                raise ValueError(
                    "Unsettled author attempt exists; inspect before recovery: " + str(directory)
                )
        else:
            try:
                result = author_suite(
                    item["source_suite"], directory, experiments=item["experiments"], feedback=feedback
                )
            except Exception as exc:  # noqa: BLE001 -- retain mechanism for a bounded independent repair
                write(directory / "failure.json", {"error_type": type(exc).__name__, "error": str(exc)})
                result = None
        if result and result["status"] == "ready":
            return {
                **item,
                "suite": str((directory / "suite").resolve()),
                "status": "ready",
                "attempts": attempts + [str(directory.resolve())],
            }
        feedback = author_feedback(directory, result)
        write(directory / "revision-feedback.json", feedback)
        attempts.append(str(directory.resolve()))
    return {
        **item,
        "status": "needs_attention",
        "attempts": attempts,
        "error": "Two bounded author repairs exhausted; evidence preserved.",
    }


def build(batch_path, workers=30):
    batch_path = Path(batch_path)
    batch = read(batch_path)
    root = batch_path.parent / "families"
    with (batch_path.parent / "build.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = {
                pool.submit(author_one, i, item, root): i
                for i, item in batch["families"].items()
                if item["status"] != "ready"
            }
            for future in as_completed(jobs):
                identity = jobs[future]
                try:
                    batch["families"][identity] = future.result()
                except Exception as exc:  # noqa: BLE001 -- do not discard other families
                    batch["families"][identity].update(status="needs_attention", error=str(exc))
                write(batch_path, batch)
                print(identity, batch["families"][identity]["status"], flush=True)
        batch["status"] = (
            "ready" if all(f["status"] == "ready" for f in batch["families"].values()) else "needs_attention"
        )
        write(batch_path, batch)
        return batch


def run(batch_path, workers=30):
    batch_path = Path(batch_path)
    batch = read(batch_path)
    paths = [f["suite"] for f in batch["families"].values() if f["status"] == "ready"]
    # Completed pilot rows are reused by their bound cache; each selected arm runs once.
    result = run_many(paths, workers=workers)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {}
        for path in paths:
            root = Path(path) / "runs/smoke-1"
            if (root / "review-1/review.json").exists():
                continue
            jobs[pool.submit(review_run, path)] = path
        for future in as_completed(jobs):
            path = jobs[future]
            try:
                review = future.result()
                print("REVIEW", path, review["status"], flush=True)
            except Exception as exc:  # noqa: BLE001 -- review failures remain explicit, never become zero scores
                write(Path(path) / "runs/smoke-1/review-operation-error.json", {"error": str(exc)})
    write(
        batch_path.parent / "run-completion.json",
        {
            "batch_hash": digest(batch),
            "runs": [{"suite_id": r["suite_id"], "status": r["status"]} for r in result],
        },
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--source-batch", required=True)
    p.add_argument("--pilot", required=True)
    p.add_argument("--output", required=True)
    for op in ("build", "run"):
        p = sub.add_parser(op)
        p.add_argument("--batch", required=True)
        p.add_argument("--workers", type=int, default=30)
    args = parser.parse_args()
    if args.op == "prepare":
        prepare(args.source_batch, args.pilot, args.output)
    elif args.op == "build":
        build(args.batch, args.workers)
    else:
        run(args.batch, args.workers)


if __name__ == "__main__":
    main()
