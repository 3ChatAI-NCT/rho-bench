"""Fixed-panel generation, overall Pi review, one dialogue and postrun Pi QA per case."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import socket
import sys
from threading import Lock
from rho_bench.common import read, write, digest
from rho_bench.production.five_condition_seed import ALL_ARMS
from .family_benchmark import verify_panel, percentile
from .family_worker import run_family, supervise
from .family_runtime import freeze_runtime
from .family_review_worker import invoke


def now():
    return datetime.now(timezone.utc).isoformat()


def verify_gate():
    import json

    address = os.environ.get("RHO_BENCH_MODEL_GATE")
    if not address:
        raise ValueError("Shared model gate required for generation, Pi, runtime and QA")
    host, port = address.rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=5) as connection:
        connection.sendall(b"status\n")
        stats = json.loads(connection.makefile("rb").readline())
    if not 1 <= stats["limit"] <= 300:
        raise ValueError("Model concurrency must be <=300")
    return stats


def active_directory(origin):
    index = origin / "recovery-index.json"
    if index.exists():
        attempts = read(index)["attempts"]
        if attempts:
            return Path(attempts[-1]["directory"])
    return origin


def report(output):
    output = Path(output)
    rows = read(output / "cases.json")
    families = read(output / "families.json")
    generation = []
    usable = 0
    runtime_completed = 0
    post_completed = 0
    postrun_owners = Counter()
    jointly_cleared = []
    simulation_counts = Counter()
    for row in families.values():
        if row.get("generation_seconds") is not None and row.get("generated"):
            generation.append(row["generation_seconds"])
    for row in rows.values():
        result = Path(row["qa_directory"]) / "result.json"
        if result.exists():
            data = read(result)
            post_completed += 1
            runtime_completed += data["run_status"] == "completed"
            usable += data["review"]["case_quality"] == "usable"
            postrun_owners[data["review"]["failure_owner"]] += 1
            audit_path = Path(row["qa_directory"]) / "rollout/simulation-audit.json"
            audit = read(audit_path) if audit_path.exists() else {}
            simulation_status = audit.get("status", "unobserved")
            simulation_counts[simulation_status] += 1
            family = families[row["family"]]
            if (
                family.get("design_accepted") is True
                and data["run_status"] == "completed"
                and simulation_status == "valid"
                and data["review"]["case_quality"] == "usable"
            ):
                jointly_cleared.append(data["case_id"])
    model_routes = Counter()
    node_requests = 0
    python_requests = 0
    revision_calls = 0
    # Root snapshot includes source only; operational records live in family dirs.
    for path in output.glob("families/**/route.json"):
        model_routes[read(path).get("executor", "unknown")] += 1
    import json

    for scope in (output / "families", output / "qa"):
        for path in scope.rglob("events.jsonl"):
            for line in path.read_text().splitlines():
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                node_requests += event.get("type") == "http_request_start"
                revision_calls += (
                    event.get("type") == "tool_execution_start" and event.get("toolName") == "revise_artifact"
                )
        for path in scope.rglob("*.json"):
            if not path.name[:4].isdigit():
                continue
            value = read(path)
            if (
                isinstance(value, dict)
                and value.get("request_sha256")
                and ("message" in value or path.name.endswith(".error.json"))
            ):
                python_requests += 1
    data = {
        "observed_at": now(),
        "expected_cases": len(rows),
        "expected_families": len(families),
        "generated_cases": sum(bool(r.get("generated")) for r in families.values()) * 5,
        "design_pass_cases": sum(bool(r.get("design_accepted")) for r in families.values()) * 5,
        "dialogue_completed": runtime_completed,
        "postrun_completed": post_completed,
        "postrun_usable": usable,
        "usable_fraction_of_selected": usable / len(rows) if rows else None,
        "case_statuses": dict(Counter(r["status"] for r in rows.values())),
        "family_statuses": dict(Counter(r["status"] for r in families.values())),
        "generation_seconds": {
            "samples": len(generation),
            "p50": percentile(generation, 0.5),
            "p90": percentile(generation, 0.9),
        },
        "executor_routes": dict(model_routes),
        "gate": verify_gate(),
        "requests": {
            "node_http_attempts": node_requests,
            "python_http_attempts": python_requests,
            "explicit_revision_tools": revision_calls,
        },
        "postrun_failure_owners": dict(postrun_owners),
        "simulation_audit_counts": dict(simulation_counts),
        "design_and_runtime_cleared_cases": len(jointly_cleared),
        "design_and_runtime_cleared_case_ids": jointly_cleared,
        "release_note": "Joint clearance is observed design pass + completed run + valid simulation + usable postrun label; no training approval and no claim all reviews are error-free.",
        "first_attempt_generated_cases": sum(
            (Path(row["directory"]) / "generation-complete.json").exists() for row in families.values()
        )
        * 5,
        "failures": [
            {
                "family": fid,
                "status": row["status"],
                "error_type": row.get("error_type"),
                "error": row.get("error"),
                "directory": row["directory"],
            }
            for fid, row in families.items()
            if "failed" in row["status"]
        ],
        "interpretation": "Failed/pending remain in denominator. Completion latency excludes missing observations. "
        "A single-run usability assessment is not proof of model performance noninferiority.",
        "training_approved": False,
    }
    write(output / "experiment-report.json", data)
    return data


def run(
    panel_path,
    output,
    mode="field-contract",
    family_workers=20,
    qa_workers=20,
    model="gpt-6.1-sol",
    review_workers=10,
    generation_seconds=7200,
    stage_seconds=1500,
    qa_seconds=3600,
):
    import time

    if (
        min(family_workers, qa_workers, review_workers) < 1
        or min(generation_seconds, stage_seconds, qa_seconds) <= 0
    ):
        raise ValueError("Worker counts and stage budgets must be positive")
    panel = read(panel_path)
    verify_panel(panel)
    gate = verify_gate()
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    with (output / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        selection = {
            "panel_identity": panel["identity"],
            "mode": mode,
            "model": model,
            "cases": len(panel["jobs"]) * 5,
            "generation_seconds": generation_seconds,
            "stage_seconds": stage_seconds,
            "qa_seconds": qa_seconds,
            "family_workers": family_workers,
            "review_workers": review_workers,
            "qa_workers": qa_workers,
            "gate_limit": gate["limit"],
            "semantic_repair": "field-once-v1",
        }
        if (output / "experiment.json").exists() and read(output / "experiment.json") != selection:
            raise ValueError("Experiment inputs differ; preserve old output")
        write(output / "experiment.json", selection)
        write(output / "panel.json", panel)
        runtime = freeze_runtime(output)
        families = read(output / "families.json") if (output / "families.json").exists() else {}
        cases = read(output / "cases.json") if (output / "cases.json").exists() else {}
        for job in panel["jobs"]:
            fid = job["family"]
            origin = output / "families" / job["scene"] / fid
            families.setdefault(fid, {"status": "queued", "scene": job["scene"], "directory": str(origin)})
            for arm in ALL_ARMS:
                cid = f"{fid}-{arm}"
                cases.setdefault(
                    cid,
                    {"status": "queued", "family": fid, "arm": arm, "qa_directory": str(output / "qa" / cid)},
                )
        mutex = Lock()

        def save():
            write(output / "families.json", families)
            write(output / "cases.json", cases)

        def family_update(fid, **values):
            with mutex:
                families[fid].update(values, updated_at=now())
                save()

        def case_update(cid, **values):
            with mutex:
                cases[cid].update(values, updated_at=now())
                save()

        save()

        def generate(job):
            fid = job["family"]
            origin = Path(families[fid]["directory"])
            active = active_directory(origin)
            if not (active / "generation-complete.json").exists():
                family_update(fid, status="generating", started_at=now())
                started = time.monotonic()
                run_family(
                    Path(job["seed"]),
                    Path(job["template"]),
                    origin,
                    design_mode=mode,
                    resume=True,
                    family_seconds=generation_seconds,
                    stage_seconds=stage_seconds,
                    runtime_root=runtime,
                )
                active = active_directory(origin)
                family_update(
                    fid,
                    generated=True,
                    generation_seconds=time.monotonic() - started,
                    active_directory=str(active),
                )
            else:
                family_update(fid, generated=True, active_directory=str(active))
            manifest = read(active / "generation-complete.json")
            if manifest["seed_hash"] != digest(read(job["seed"])) or manifest["packages"] != {
                a: digest(read(active / a / "case-package.json")) for a in ALL_ARMS
            }:
                raise ValueError("Completed generation changed")
            return active

        def review(fid, active):
            family_update(fid, status="reviewing")
            accepted = invoke(active, runtime, "review", timeout=5400)
            original_accepted = accepted
            if mode == "field-contract" and not accepted:
                from .family_semantic_repair import eligible, repair_once

                if eligible(active):
                    family_update(fid, status="field_repair", original_accepted=accepted)
                    try:
                        revision = repair_once(active, Path(jobs[fid]["template"]), runtime_root=runtime)
                        if revision is not None:
                            family_update(fid, status="repair_review", repair_directory=str(revision))
                            revised_accepted = invoke(revision, runtime, "review", timeout=5400)
                            family_update(
                                fid, repair_status="accepted" if revised_accepted else "not_accepted"
                            )
                            if revised_accepted:
                                active, accepted = revision, True
                        else:
                            family_update(fid, repair_status="abstained_or_budget_used")
                    except Exception as exc:
                        family_update(fid, repair_status="failed", repair_error=str(exc))
            family_update(
                fid,
                status="design_pass" if accepted else "design_needs_revision",
                original_accepted=original_accepted,
                design_accepted=accepted,
                active_directory=str(active),
            )
            return active

        def qa(cid, active, seed, standard=None):
            target = Path(cases[cid]["qa_directory"])
            package = active / cases[cid]["arm"] / "case-package.json"
            if (target / "result.json").exists():
                return read(target / "result.json")
            case_update(cid, status="running", started_at=now(), package=str(package))
            cmd = [
                sys.executable,
                "-m",
                "rho_bench.application.case_postrun",
                str(package),
                seed,
                str(target),
                "--model",
                model,
            ]
            if standard:
                cmd.extend(["--standard", str(standard)])
            supervise(
                cmd,
                target.parent / (target.name + ".worker"),
                qa_seconds,
                env={**os.environ, "PYTHONPATH": str(runtime / "src"), "RHO_BENCH_STAGE_POLICY": "pi"},
                cwd=runtime,
            )
            return read(target / "result.json")

        jobs = {j["family"]: j for j in panel["jobs"]}
        with (
            ThreadPoolExecutor(max_workers=family_workers) as generators,
            ThreadPoolExecutor(max_workers=review_workers) as reviewers,
            ThreadPoolExecutor(max_workers=qa_workers) as runs,
        ):
            pending = {
                generators.submit(generate, j): ("generation", j["family"], None) for j in panel["jobs"]
            }
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    kind, identity, active = pending.pop(future)
                    try:
                        result = future.result()
                        if kind == "generation":
                            pending[reviewers.submit(review, identity, result)] = ("review", identity, result)
                        elif kind == "review":
                            for arm in ALL_ARMS:
                                cid = identity + "-" + arm
                                case_update(
                                    cid,
                                    status="awaiting_runtime",
                                    diagnostic_only=not families[identity]["design_accepted"],
                                )
                                pending[
                                    runs.submit(
                                        qa,
                                        cid,
                                        result,
                                        jobs[identity]["seed"],
                                        jobs[identity].get("standard"),
                                    )
                                ] = ("qa", cid, result)
                        else:
                            case_update(
                                identity,
                                status="postrun_" + result["review"]["case_quality"],
                                finished_at=now(),
                                run_status=result["run_status"],
                                failure_owner=result["review"]["failure_owner"],
                            )
                    except Exception as exc:
                        if kind == "qa":
                            case_update(
                                identity, status="qa_failed", error=str(exc), error_type=type(exc).__name__
                            )
                        else:
                            family_update(
                                identity,
                                status=kind + "_failed",
                                error=str(exc),
                                error_type=type(exc).__name__,
                                finished_at=now(),
                            )
                            for arm in ALL_ARMS:
                                case_update(identity + "-" + arm, status=kind + "_failed")
                report(output)
        return report(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", choices=("field-contract", "rules-first"), default="field-contract")
    parser.add_argument("--family-workers", type=int, default=20)
    parser.add_argument("--review-workers", type=int, default=10)
    parser.add_argument("--qa-workers", type=int, default=20)
    parser.add_argument("--generation-seconds", type=float, default=7200)
    parser.add_argument("--stage-seconds", type=float, default=1500)
    parser.add_argument("--qa-seconds", type=float, default=3600)
    args = parser.parse_args()
    run(
        args.panel,
        args.output,
        args.mode,
        args.family_workers,
        args.qa_workers,
        review_workers=args.review_workers,
        generation_seconds=args.generation_seconds,
        stage_seconds=args.stage_seconds,
        qa_seconds=args.qa_seconds,
    )
