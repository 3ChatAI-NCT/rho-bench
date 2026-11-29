"""Persistent source snapshot → independent variants → dialogues → measurement review."""

import argparse
import fcntl
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rho_bench.application.initiative import (
    CAPABILITY_PROTOCOL,
    POST_PROTOCOL,
    review_suite_isolated,
    run_many,
)
from rho_bench.common import digest, read, write
from rho_bench.evaluation.judge.assess import JUDGE
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.infrastructure.paths import safe_id
from rho_bench.production.coverage import PROMPT as COVERAGE_PROMPT
from rho_bench.production.coverage import plan_coverage
from rho_bench.production.initiative import DESIGN_DOCUMENT, PRE_REVIEW, load_suite, selected_arms
from rho_bench.production.variant_author import AUTHOR, REPAIR, author_variants
from rho_bench.runtime.simulator.customer import REVIEW, SIMULATE


def _sealed_write(path, value):
    value = {k: v for k, v in value.items() if k != "content_hash"}
    value["content_hash"] = digest(value)
    write(path, value)
    return value


def _sealed_read(path):
    value = read(path)
    if value.get("content_hash") != digest({k: v for k, v in value.items() if k != "content_hash"}):
        raise ValueError("Progress artifact changed: " + str(path))
    return value


def _once(root, phase, identity, operation, recover=None):
    """Never resubmit a terminal failure or an unresolved interrupted operation."""
    target = root / (phase + ".json")
    if target.exists():
        cached = _sealed_read(target)
        if cached["input_hash"] != identity:
            raise ValueError("Phase cache identity changed")
        return cached["value"]
    started = root / (phase + "-started.json")
    if started.exists():
        if read(started)["input_hash"] != identity:
            raise ValueError("Started phase identity changed")
        try:
            recovered = recover() if recover else None
        except Exception as exc:  # noqa: BLE001 -- persist diagnosis without duplicate submissions
            recovered = {"status": "needs_attention", "error": "Recovery validation failed: " + str(exc)}
        value = recovered or {
            "status": "needs_attention",
            "error": "Interrupted phase preserved; diagnose before a fresh attempt",
        }
    else:
        write(started, {"input_hash": identity})
        try:
            value = operation()
        except Exception as exc:  # noqa: BLE001 -- independent family failures remain visible
            value = {"status": "needs_attention", "error": str(exc), "error_type": type(exc).__name__}
            write(root / (phase + "-failure.json"), value)
    _sealed_write(target, {"input_hash": identity, "value": value})
    return value


def _generate(item, root, context, client_factory):
    def operation():
        plan = plan_coverage(item["source_suite"], root / "coverage", context["author_model"], client_factory)
        result = author_variants(
            item["source_suite"],
            plan,
            root / "author",
            context["author_model"],
            context["reviewer_model"],
            context["max_repairs"],
            client_factory,
        )
        return {
            "status": result["status"],
            "suite": result["suite"],
            "suite_hash": result["suite_hash"],
            "title": result["title"],
            "experiments": plan["experiments"],
            "planned_arms": plan["planned_arms"],
            "coverage": plan,
            "coverage_status": "completed",
            "attempts": [a["directory"] for a in result["attempts"]],
            "skip_reasons": [
                {"kind": x["kind"], "reason": x["reason"], "source_evidence": x["source_evidence"]}
                for x in plan["suitability"]
                if not x["applicable"]
            ],
            "author_result": str((root / "author/result.json").resolve()),
            "error": result.get("error"),
        }

    result = _once(
        root,
        "generate",
        digest([context, item["source_suite_hash"]]),
        operation,
        lambda: operation() if (root / "author/result.json").exists() else None,
    )
    # Preserve a completed plan even if authoring failed before returning a result.
    if (root / "coverage/plan.json").exists() and "coverage" not in result:
        plan = read(root / "coverage/plan.json")
        result = {
            **result,
            "coverage": plan,
            "coverage_status": "completed",
            "experiments": plan["experiments"],
            "planned_arms": plan["planned_arms"],
            "skip_reasons": [
                {"kind": x["kind"], "reason": x["reason"], "source_evidence": x["source_evidence"]}
                for x in plan["suitability"]
                if not x["applicable"]
            ],
        }
    return {**item, **result, "generation_status": result["status"]}


def _run(item, root, context, client_factory):
    suite, _ = load_suite(item["suite"])
    if suite["content_hash"] != item["suite_hash"] or suite["status"] != "ready":
        raise ValueError("Generated suite changed or is not ready")
    run_id = safe_id(item["run_id"])
    run_path = Path(item["suite"]) / "runs" / run_id / "run.json"
    if item.get("prepared_run_hash") and (
        not run_path.exists() or digest(read(run_path)) != item["prepared_run_hash"]
    ):
        raise ValueError("Prepared runtime differs from declared recovery evidence")

    def operation():
        runs = run_many(
            [item["suite"]],
            run_id=run_id,
            workers=context["condition_workers"] or len(suite["arms"]),
            config={"simulation_retries": context["simulation_retries"]},
            client_factory=client_factory,
        )
        run = runs[0]
        return {
            "status": run["status"],
            "runtime_status": run["status"],
            "run_hash": digest(run),
            "run_id": run_id,
            "runtime_rows": len(run["rows"]),
        }

    def recover():
        if not run_path.exists():
            return None
        run = read(run_path)
        if run["suite_hash"] != suite["content_hash"] or run.get("run_id") != run_id:
            raise ValueError("Runtime source suite mismatch")
        if run["status"] == "completed":
            return operation()  # run_many validates its completed caches, with no model calls.
        if run["status"] == "needs_attention":
            return {
                "status": "needs_attention",
                "runtime_status": "needs_attention",
                "run_hash": digest(run),
                "run_id": run_id,
                "runtime_rows": len(run["rows"]),
            }
        return None

    value = _once(
        root, "run", digest([context, item["suite_hash"], run_id]), lambda: recover() or operation(), recover
    )
    return {**item, **value, "runtime_status": value.get("runtime_status", "needs_attention")}


def _review(item, root, context, client_factory):
    suite, _ = load_suite(item["suite"])
    run_id = safe_id(item["run_id"])
    run_root = Path(item["suite"]) / "runs" / run_id
    run = read(run_root / "run.json")
    if (
        run["status"] != "completed"
        or run.get("run_id") != run_id
        or digest(run) != item["run_hash"]
        or suite["content_hash"] != item["suite_hash"]
    ):
        raise ValueError("Review requires unchanged completed runtime evidence")

    def read_final():
        path = run_root / "review-1/review.json"
        if not path.exists():
            return None
        review = read(path)
        if review["suite_hash"] != suite["content_hash"] or review["run_hash"] != digest(run):
            raise ValueError("Existing review does not match frozen evidence")
        if review.get("aggregation", {}).get("method") != "one-independent-scoped-review-per-arm-1":
            raise ValueError("Existing review is not an isolated per-condition aggregate")
        return {
            "status": "completed",
            "review_status": review["status"],
            "review_hash": digest(review),
            "review_path": str(path.resolve()),
            "measurement_counts": dict(Counter(r["status"] for r in review["variants"])),
        }

    def operation():
        previous = read_final()
        if previous:
            return previous
        if (run_root / "review-1").exists():
            raise ValueError("Incomplete review directory preserved; no duplicate review submitted")
        review_suite_isolated(
            item["suite"],
            run_id,
            "review-1",
            context["reviewer_model"],
            client_factory,
            workers=context["condition_workers"] or len(suite["arms"]),
        )
        return read_final()

    def recover():
        previous = read_final()
        if previous:
            return previous
        if (run_root / "isolated-review-1/context.json").exists():
            return operation()  # Scoped terminal calls are cached; only unstarted arms can submit.
        return None

    value = _once(
        root, "review", digest([context, item["suite_hash"], run_id, item["run_hash"]]), operation, recover
    )
    if value["status"] == "needs_attention":
        return {**item, "review_status": "needs_attention", "review_error": value["error"]}
    return {**item, **value}


def _save_progress(path, batch, phase):
    batch["last_phase"] = phase
    batch["stage_counts"] = {
        field: dict(Counter(item.get(field, "pending") for item in batch["families"].values()))
        for field in ("generation_status", "runtime_status", "review_status")
    }
    problems = any(
        item.get("status") == "needs_attention"
        or item.get("review_status") in ("needs_revision", "needs_attention")
        for item in batch["families"].values()
    )
    completed = all(
        item.get("runtime_status") == "completed" and item.get("review_status") == "accepted"
        for item in batch["families"].values()
    )
    batch["status"] = "completed" if completed else "needs_attention" if problems else "in_progress"
    sealed = _sealed_write(path, batch)
    batch.update(sealed)


def _validate_progress(batch):
    for item in batch["families"].values():
        if item.get("generation_status") != "ready":
            continue
        suite, _ = load_suite(item["suite"])
        if suite["content_hash"] != item["suite_hash"]:
            raise ValueError("Generated suite changed after checkpoint")
        if item.get("run_hash"):
            run = read(Path(item["suite"]) / "runs" / item["run_id"] / "run.json")
            if digest(run) != item["run_hash"] or run["suite_hash"] != item["suite_hash"]:
                raise ValueError("Runtime changed after checkpoint")
        if item.get("review_hash"):
            review = read(item["review_path"])
            if digest(review) != item["review_hash"] or review["run_hash"] != item["run_hash"]:
                raise ValueError("Review changed after checkpoint")


def scale(
    source_batch,
    output,
    phase="all",
    generation_workers=2,
    runtime_workers=4,
    author_model="gpt-6-sol",
    reviewer_model="gpt-6-sol",
    max_repairs=2,
    client_factory=RuntimeClient,
    *,
    adopt_prepared=False,
    condition_workers=1,
    simulation_retries=0,
):
    if (condition_workers is not None and not 1 <= condition_workers <= 30) or simulation_retries not in (
        0,
        1,
    ):
        raise ValueError("condition_workers must be 1..30; simulation_retries 0 or 1")
    if phase not in ("generate", "run", "review", "all"):
        raise ValueError("Unknown phase")
    if not 1 <= generation_workers <= 30 or not 1 <= runtime_workers <= 30:
        raise ValueError("Worker counts must be 1..30")
    if not isinstance(max_repairs, int) or not 0 <= max_repairs <= 2:
        raise ValueError("max_repairs must be 0..2")
    if not isinstance(adopt_prepared, bool):
        raise TypeError("adopt_prepared must be an explicit boolean")
    source_batch, output = Path(source_batch), Path(output)
    source = read(source_batch)
    if not source.get("families"):
        raise ValueError("Source batch must contain frozen families")
    index = {}
    for family_id, item in source["families"].items():
        safe_id(family_id)
        suite, _ = load_suite(item["suite"])
        if suite["status"] != "ready" or suite["id"] != family_id:
            raise ValueError("Source family must identify a ready frozen suite")
        if adopt_prepared:
            if item.get("suite_hash", suite["content_hash"]) != suite["content_hash"]:
                raise ValueError("Prepared source suite hash differs from declared artifact")
            if item.get("experiments", suite["experiments"]) != suite["experiments"]:
                raise ValueError("Prepared source experiments differ from frozen suite")
            if item.get("planned_arms", suite["arms"]) != suite["arms"]:
                raise ValueError("Prepared source arms differ from frozen suite")
        index[family_id] = {
            "source_suite": str(Path(item["suite"]).resolve()),
            "source_suite_hash": suite["content_hash"],
            "title": suite["design"]["title"],
            "experiments": suite["experiments"],
            "planned_arms": list(selected_arms(suite["experiments"])),
        }
        if adopt_prepared:
            declared_run_id = item.get("run_id", "scale-1")
            if not isinstance(declared_run_id, str):
                raise TypeError("Prepared run_id must be a string")
            index[family_id]["run_id"] = safe_id(declared_run_id)
            if item.get("run_hash"):
                run_path = Path(item["suite"]) / "runs" / declared_run_id / "run.json"
                if not run_path.exists() or digest(read(run_path)) != item["run_hash"]:
                    raise ValueError("Prepared run hash does not match declared run_id")
                index[family_id]["prepared_run_hash"] = item["run_hash"]
    context = {
        "schema_version": "initiative-scale-context-1",
        "source_batch_hash": digest(source),
        "adopt_prepared": adopt_prepared,
        "condition_workers": condition_workers,
        "simulation_retries": simulation_retries,
        "source_index_hash": digest(index),
        "author_model": author_model,
        "reviewer_model": reviewer_model,
        "max_repairs": max_repairs,
        "run_id": "scale-1",
        "simulator_hash": digest(SIMULATE),
        "response_review_hash": digest(REVIEW),
        "coverage_protocol_hash": digest(COVERAGE_PROMPT),
        "author_protocol_hash": digest(AUTHOR),
        "repair_protocol_hash": digest(REPAIR),
        "pre_review_protocol_hash": digest(PRE_REVIEW),
        "post_review_protocol_hash": digest(POST_PROTOCOL),
        "business_judge_protocol_hash": digest(JUDGE),
        "capability_protocol_hash": digest(CAPABILITY_PROTOCOL),
        "research_protocol_hash": digest(DESIGN_DOCUMENT.read_text()),
    }
    output.mkdir(parents=True, exist_ok=True)
    with (output / "scale.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (output / "context.json").exists():
            if read(output / "context.json") != context or read(output / "source-batch.json") != source:
                raise ValueError("Scale source/protocol context changed; use a fresh output directory")
            if read(output / "source-index.json") != index:
                raise ValueError("Frozen source index changed")
        elif any(p.name != "scale.lock" for p in output.iterdir()):
            raise ValueError("Unbound scale output directory")
        else:
            write(output / "context.json", context)
            write(output / "source-batch.json", source)
            write(output / "source-index.json", index)
        families = {}
        for identity, item in index.items():
            metadata = {}
            if adopt_prepared:
                metadata = {
                    key: value
                    for key, value in source["families"][identity].items()
                    if key
                    not in (
                        "run_hash",
                        "review_hash",
                        "review_path",
                        "measurement_counts",
                        "runtime_rows",
                        "error",
                        "review_error",
                        "measurement_recovery_error",
                        "generation_error",
                    )
                }
            families[identity] = {
                **metadata,
                **item,
                "suite": item["source_suite"] if adopt_prepared else None,
                "status": "ready" if adopt_prepared else "planned",
                "generation_status": "ready" if adopt_prepared else "pending",
                "runtime_status": "pending",
                "review_status": "pending",
                "run_id": item["run_id"] if adopt_prepared else context["run_id"],
            }
            if adopt_prepared:
                families[identity].update(
                    suite_hash=item["source_suite_hash"],
                    adoption={
                        "method": "explicit-ready-suite-handoff-1",
                        "source_batch_hash": digest(source),
                        "source_item_hash": digest(source["families"][identity]),
                        "suite_hash": item["source_suite_hash"],
                        "run_id": item["run_id"],
                        "generation_performed": False,
                    },
                )
        path = output / "batch.json"
        batch = (
            _sealed_read(path)
            if path.exists()
            else {
                "schema_version": "initiative-batch-2",
                "context_hash": digest(context),
                "source_batch": str(source_batch.resolve()),
                "source_batch_hash": digest(source),
                "scope": (
                    "Explicit handoff of reviewed prepared suites; original generation provenance retained, no reauthoring."
                    if adopt_prepared
                    else "Independent variant generation and one run per selected condition; uncertain measurements remain excluded."
                ),
                "adopt_prepared": adopt_prepared,
                "simulator_hash": context["simulator_hash"],
                "response_review_hash": context["response_review_hash"],
                "families": families,
            }
        )
        if batch["context_hash"] != digest(context) or set(batch["families"]) != set(index):
            raise ValueError("Scale batch identity changed")
        _validate_progress(batch)
        _save_progress(path, batch, phase)
        for current in ("generate", "run", "review") if phase == "all" else (phase,):
            if current == "generate":
                eligible = {i: v for i, v in batch["families"].items() if v["generation_status"] == "pending"}
                operation, workers = _generate, generation_workers
            elif current == "run":
                eligible = {
                    i: v
                    for i, v in batch["families"].items()
                    if v["generation_status"] == "ready" and v["runtime_status"] == "pending"
                }
                operation, workers = _run, runtime_workers
            else:
                eligible = {
                    i: v
                    for i, v in batch["families"].items()
                    if v["runtime_status"] == "completed" and v["review_status"] == "pending"
                }
                operation, workers = _review, min(runtime_workers, 2)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pending = {
                    pool.submit(
                        operation, item, output / "families" / identity, context, client_factory
                    ): identity
                    for identity, item in eligible.items()
                }
                for future in as_completed(pending):
                    identity = pending[future]
                    try:
                        batch["families"][identity] = future.result()
                    except Exception as exc:  # noqa: BLE001 -- checkpoint each independent family outcome
                        item = batch["families"][identity]
                        field = {
                            "generate": "generation_status",
                            "run": "runtime_status",
                            "review": "review_status",
                        }[current]
                        item.update({field: "needs_attention", "error": str(exc)})
                        if current != "review":
                            item["status"] = "needs_attention"
                        else:
                            item["review_error"] = str(exc)
                        write(
                            output / "families" / identity / (current + "-orchestration-failure.json"),
                            {"error": str(exc)},
                        )
                    _save_progress(path, batch, current)
                    print(identity, current, batch["families"][identity]["status"], flush=True)
            _save_progress(path, batch, current)
        return batch


def main(argv=None, client_factory=RuntimeClient):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-batch", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--phase", choices=("generate", "run", "review", "all"), default="all")
    parser.add_argument("--generation-workers", type=int, default=2)
    parser.add_argument("--runtime-workers", type=int, default=4)
    parser.add_argument("--author-model", default="gpt-6-sol")
    parser.add_argument("--reviewer-model", default="gpt-6-sol")
    parser.add_argument("--max-repairs", type=int, default=2)
    parser.add_argument(
        "--adopt-prepared",
        action="store_true",
        help="Execute already reviewed source suites without planning or authoring; binds a fresh execution context",
    )
    args = parser.parse_args(argv)
    result = scale(
        args.source_batch,
        args.output,
        args.phase,
        args.generation_workers,
        args.runtime_workers,
        args.author_model,
        args.reviewer_model,
        args.max_repairs,
        client_factory,
        adopt_prepared=args.adopt_prepared,
    )
    print({"status": result["status"], "stage_counts": result["stage_counts"]})
    return 1 if result["status"] == "needs_attention" else 0


if __name__ == "__main__":
    raise SystemExit(main())
