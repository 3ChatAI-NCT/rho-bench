"""Stream independent family production with bounded global model concurrency.

CLI needs only a frozen source batch; no per-family edits, selected scores, or
Codex-authored repair instructions enter this production run.
"""

import argparse
import fcntl
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, UTC
from pathlib import Path
from threading import Condition, Lock
from collections import deque
from time import monotonic

from rho_bench.common import read, write, digest
from rho_bench.application.initiative_scale import scale
from rho_bench.application.initiative_closure import close_measurements
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.production.initiative import load_suite


class CallBudget:
    """One global request pool, round-robin among families with queued work."""

    def __init__(self, limit, path):
        self.condition = Condition()
        self.path = path
        self.queues = {}
        self.order = deque()
        self.data = {
            "limit": limit,
            "active": 0,
            "peak": 0,
            "started": 0,
            "finished": 0,
            "failed": 0,
            "model_seconds": 0.0,
            "queue_wait_seconds": 0.0,
            "pending": 0,
            "served_by_family": {},
            "scheduler": "ready-request-global-pool-family-round-robin",
        }

    @staticmethod
    def family(directory):
        parts = Path(directory).parts
        for marker in ("families", "pair-reviews", "replans"):
            if marker in parts:
                index = parts.index(marker)
                if index + 1 < len(parts):
                    return parts[index + 1]
        return "shared"

    def enter(self, family):
        ticket = object()
        queued = monotonic()
        with self.condition:
            if family not in self.queues:
                self.queues[family] = deque()
                self.order.append(family)
            self.queues[family].append(ticket)
            self.data["pending"] += 1
            while not (
                self.data["active"] < self.data["limit"]
                and self.order[0] == family
                and self.queues[family][0] is ticket
            ):
                self.condition.wait()
            self.queues[family].popleft()
            self.order.popleft()
            if self.queues[family]:
                self.order.append(family)
            else:
                del self.queues[family]
            self.data["pending"] -= 1
            self.data["active"] += 1
            self.data["started"] += 1
            self.data["peak"] = max(self.data["peak"], self.data["active"])
            self.data["queue_wait_seconds"] += monotonic() - queued
            self.data["served_by_family"][family] = self.data["served_by_family"].get(family, 0) + 1
            write(self.path, self.data)
            self.condition.notify_all()

    def leave(self, elapsed, failed):
        with self.condition:
            self.data["active"] -= 1
            self.data["finished"] += 1
            self.data["failed"] += int(failed)
            self.data["model_seconds"] += elapsed
            write(self.path, self.data)
            self.condition.notify_all()

    def client(self, base=RuntimeClient):
        budget = self

        class BudgetedClient(base):
            def __init__(self, directory, **kwargs):
                self.budget_family = budget.family(directory)
                super().__init__(directory, **{**kwargs, "timeout": min(kwargs.get("timeout", 300), 300)})

            def call(self, *args, **kwargs):
                budget.enter(self.budget_family)
                started = monotonic()
                failed = False
                try:
                    return super().call(*args, **kwargs)
                except Exception:
                    failed = True
                    raise
                finally:
                    budget.leave(monotonic() - started, failed)

        return BudgetedClient


def factory(
    source_batch,
    output,
    family_workers=10,
    condition_workers=None,
    max_model_calls=30,
    client_factory=RuntimeClient,
):
    if not all(isinstance(v, int) and 1 <= v <= 30 for v in (family_workers, max_model_calls)):
        raise ValueError("Concurrency must be 1..30")
    source = read(source_batch)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    # Explicitly discard old scores and Codex-assisted recovery decisions from author input.
    sources = {}
    for identity, item in source["families"].items():
        suite, _ = load_suite(item["suite"])
        if suite["id"] != identity or suite["status"] != "ready":
            raise ValueError("Invalid frozen source family")
        sources[identity] = {"suite": str(Path(item["suite"]).resolve()), "suite_hash": suite["content_hash"]}
    from rho_bench.production.variant_author import AUTHOR, REPAIR
    from rho_bench.production.coverage import PROMPT
    from rho_bench.application.initiative import CAPABILITY_PROTOCOL, POST_PROTOCOL
    from rho_bench.production.initiative import MANDATE, PRE_REVIEW
    from rho_bench.evaluation.judge.assess import JUDGE
    from rho_bench.runtime.simulator.customer import SIMULATE, REVIEW

    context = {
        "version": "initiative-factory-2-global-ready-pool",
        "sources": sources,
        "scheduling": "all-ready-variants-global-model-pool",
        "family_workers": family_workers,
        "condition_workers": condition_workers,
        "model_call_limit": max_model_calls,
        "protocols": {
            k: digest(v)
            for k, v in {
                "author": AUTHOR,
                "repair": REPAIR,
                "coverage": PROMPT,
                "capability": CAPABILITY_PROTOCOL,
                "post_review": POST_PROTOCOL,
                "pre_review": PRE_REVIEW,
                "mandate": MANDATE,
                "business": JUDGE,
                "simulator": SIMULATE,
                "customer_review": REVIEW,
            }.items()
        },
        "simulation_retries": 1,
        "author_repairs": 2,
        "measurement_repairs": 1,
        "generation_replanning_cycles": 1,
    }
    with (output / "factory.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (output / "context.json").exists() and read(output / "context.json") != context:
            raise ValueError("Source/protocol/config changed: use a fresh factory output")
        write(output / "context.json", context)
        if (output / "batch.json").exists():
            cached = read(output / "batch.json")
            if cached.get("context_hash") != digest(context):
                raise ValueError("Completed factory cache changed")
            for item in cached["families"].values():
                if item.get("suite"):
                    frozen, _ = load_suite(item["suite"])
                    if item.get("suite_hash") != frozen["content_hash"]:
                        raise ValueError("Completed suite changed")
                if item.get("review_path"):
                    run = read(Path(item["suite"]) / "runs" / item["run_id"] / "run.json")
                    if read(item["review_path"])["run_hash"] != digest(run):
                        raise ValueError("Completed review changed")
            return cached
        budget = CallBudget(max_model_calls, output / "concurrency.json")
        client = budget.client(client_factory)
        progress_lock = Lock()
        start = monotonic()
        progress = {
            "status": "running",
            "started_at": datetime.now(UTC).isoformat(),
            "families": {},
            "context_hash": digest(context),
        }
        write(output / "progress.json", progress)

        def checkpoint(identity, stage, value):
            with progress_lock:
                progress["families"][identity] = {"stage": stage, **value}
                progress["elapsed_seconds"] = monotonic() - start
                write(output / "progress.json", progress)
            print(identity, stage, value.get("status", ""), flush=True)

        def one(identity, item):
            root = output / "families" / identity
            final = root / "result.json"
            if final.exists():
                result = read(final)
                if result["context_hash"] != digest(context):
                    raise ValueError("Family cache changed")
                checkpoint(identity, "cached", result)
                return result
            source_path = root / "source.json"
            write(source_path, {"families": {identity: item}})
            timing_path = root / "timings.json"
            timings = read(timing_path) if timing_path.exists() else {}
            result = {"family_id": identity, "context_hash": digest(context)}
            for phase in ("generate", "run", "review"):
                t = monotonic()
                checkpoint(identity, phase, {"status": "running"})
                scaled = scale(
                    source_path,
                    root / "scale",
                    phase,
                    1,
                    1,
                    client_factory=client,
                    condition_workers=condition_workers,
                    simulation_retries=1,
                )
                current = scaled["families"][identity]
                if phase not in timings:
                    timings[phase] = {
                        "seconds": monotonic() - t,
                        "start_offset_seconds": t - start,
                        "end_offset_seconds": monotonic() - start,
                    }
                    write(timing_path, timings)
                result.update(current, timings=timings)
                if (
                    current.get("generation_status") != "ready"
                    or phase != "generate"
                    and current.get("runtime_status") != "completed"
                ):
                    break
            if result.get("generation_status") == "needs_attention":
                from rho_bench.application.initiative_replan import replan_failed

                t_replan = monotonic()
                checkpoint(identity, "generation_replan", {"status": "running"})
                initial = {k: v for k, v in result.items() if k != "timings"}
                try:
                    rep = replan_failed(
                        result, output / "replans" / identity, client, condition_workers=condition_workers
                    )
                    result.update(
                        {k: v for k, v in rep.items() if k not in ("identity", "wall_seconds")},
                        generation_replan=rep,
                        initial_generation=initial,
                    )
                    timings["generate"]["seconds"] += rep["replan_generation_seconds"]
                    timings["generate"]["end_offset_seconds"] = (
                        t_replan - start + rep["replan_generation_seconds"]
                    )
                    write(timing_path, timings)
                except Exception as exc:
                    result["replan_error"] = str(exc)
            if result.get("review_path") and not result.get("generation_replan"):
                t = monotonic()
                checkpoint(identity, "measurement_closure", {"status": "running"})
                try:
                    closure = close_measurements(
                        result["suite"],
                        result["run_id"],
                        result["review_path"],
                        client,
                        workers=condition_workers,
                    )
                    result.update(closure, measurement_closure=closure)
                    result["review_status"] = read(result["review_path"])["status"]
                except Exception as exc:
                    result["closure_error"] = str(exc)
                    write(root / "closure-error.json", {"error": str(exc)})
                timings["measurement_closure"] = {"seconds": monotonic() - t}
                write(timing_path, timings)
            result["status"] = "completed" if result.get("review_status") == "accepted" else "needs_attention"
            write(final, result)
            checkpoint(identity, "finished", result)
            return result

        results = {}
        with ThreadPoolExecutor(max_workers=family_workers) as pool:
            pending = {pool.submit(one, i, item): i for i, item in sources.items()}
            for future in as_completed(pending):
                i = pending[future]
                try:
                    results[i] = future.result()
                except Exception as exc:
                    results[i] = {
                        "family_id": i,
                        "status": "needs_attention",
                        "error": str(exc),
                        "context_hash": digest(context),
                    }
                    write(output / "families" / i / "orchestration-error.json", results[i])
                    checkpoint(i, "error", results[i])
        batch = {
            "families": results,
            "simulator_hash": digest(SIMULATE),
            "response_review_hash": digest(REVIEW),
            "context_hash": digest(context),
            "automation": "independent model generation/review/repair; no per-case Codex edits",
            "wall_seconds": monotonic() - start,
            "concurrency": budget.data,
        }
        durations = [x["timings"]["generate"] for x in results.values() if "generate" in x.get("timings", {})]
        if durations:
            batch["generation_timing"] = {
                "family_count": len(durations),
                "batch_wall_seconds": max(x["end_offset_seconds"] for x in durations)
                - min(x["start_offset_seconds"] for x in durations),
                "longest_family_seconds": max(x["seconds"] for x in durations),
                "sum_family_seconds_serial_estimate": sum(x["seconds"] for x in durations),
                "note": "Observed concurrent family durations; serial sum is an estimate, not an independently rerun serial control.",
            }
        write(output / "batch.json", batch)
        progress.update(status="completed_with_findings", elapsed_seconds=batch["wall_seconds"])
        write(output / "progress.json", progress)
        return batch


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source-batch", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--family-workers", type=int, default=10)
    p.add_argument("--max-model-calls", type=int, default=30)
    p.add_argument(
        "--report-output", help="Defaults to OUTPUT/report; rendered automatically after execution"
    )
    a = p.parse_args()
    b = factory(a.source_batch, a.output, a.family_workers, None, a.max_model_calls)
    from rho_bench.application.reporting.initiative_factory import build

    report_budget = CallBudget(a.max_model_calls, Path(a.output) / "report-concurrency.json")
    build(
        Path(a.output) / "batch.json",
        a.report_output or Path(a.output) / "report",
        pair_workers=min(a.family_workers, a.max_model_calls),
        client_factory=report_budget.client(),
    )
    print(
        {
            "families": len(b["families"]),
            "seconds": b["wall_seconds"],
            "generation_timing": b.get("generation_timing"),
        }
    )
    return 0 if all(v.get("status") == "completed" for v in b["families"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
