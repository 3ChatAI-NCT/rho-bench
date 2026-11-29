"""Independent generation/acceptance pools with durable, conservative resume."""

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
import fcntl
from pathlib import Path
from threading import Lock

from rho_bench.common import read, write, digest


def run_pipeline(
    selection,
    templates,
    output,
    concurrency,
    family_ids=None,
    recover_incomplete=False,
    review_workers=1,
    design_mode="rules-first",
    generator=None,
    reviewer=None,
    release_policy="strict",
    releaser=None,
    family_workers=None,
    family_seconds=7200,
    stage_seconds=1200,
    semantic_repair=True,
):
    from rho_bench.application.independent_seed_batch import generate
    from rho_bench.application.selected_seed_batch import selected_jobs, select_wave
    from rho_bench.application.family_acceptance import review_generated
    from rho_bench.application.family_recovery import recover_family

    if not 5 <= concurrency <= 200 or not 1 <= review_workers <= 200:
        raise ValueError("Generation concurrency must be 5..200; review workers 1..200")
    if family_workers is not None and not 1 <= family_workers <= 200:
        raise ValueError("Family workers must be 1..200")
    if family_seconds <= 0 or stage_seconds <= 0:
        raise ValueError("Family and stage budgets must be positive")
    if release_policy not in ("strict", "balanced"):
        raise ValueError("Unknown release policy")
    from rho_bench.application.family_release import release_family

    release_fn = releaser or release_family
    generate_fn, review_fn = generator or generate, reviewer or review_generated
    jobs = select_wave(selected_jobs(selection, templates), family_ids)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with (output / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = {
            "selection_hash": digest(read(selection / "seed-selection.json")),
            "selected": [[s, f] for s, f, _, _ in jobs],
            "pipeline": "decoupled-1",
            "design_mode": design_mode,
        }
        if design_mode in ("rules-first", "field-contract"):
            manifest["budgets"] = {"family_seconds": family_seconds, "stage_seconds": stage_seconds}
            manifest["semantic_repair"] = bool(semantic_repair)
        if release_policy != "strict":
            manifest["release_policy"] = release_policy
        if (output / "manifest.json").exists() and read(output / "manifest.json") != manifest:
            raise ValueError("Batch selection or generation mode differs; use a new output")
        write(output / "manifest.json", manifest)
        rows = read(output / "families.json") if (output / "families.json").exists() else {}
        mutex = Lock()
        for scene, fid, _, _ in jobs:
            rows.setdefault(
                fid,
                {
                    "status": "queued",
                    "generation": "queued",
                    "acceptance": "not_ready",
                    "directory": str(output / scene / fid),
                    "scene": scene,
                },
            )
        write(output / "families.json", rows)

        def record(fid, **fields):
            with mutex:
                rows[fid].update(fields, updated_at=datetime.now(timezone.utc).isoformat())
                write(output / "families.json", rows)

        def active_directory(origin):
            if (origin / "recovery-index.json").exists():
                attempts = read(origin / "recovery-index.json")["attempts"]
                if attempts:
                    return Path(attempts[-1]["directory"])
            return origin

        runtime_root = None
        if generator is None and design_mode in ("rules-first", "field-contract"):
            from rho_bench.application.family_runtime import freeze_runtime

            runtime_root = freeze_runtime(output)
            from rho_bench.application.family_review_worker import invoke

            if reviewer is None:
                review_fn = lambda directory: invoke(directory, runtime_root, "review")
            if releaser is None:
                release_fn = lambda directory: invoke(directory, runtime_root, "release")

        def produce(job):
            scene, fid, seed, template = job
            origin = output / scene / fid
            active = active_directory(origin)
            if (active / "generation-complete.json").exists():
                return active
            if rows[fid].get("generation") == "failed" and not origin.exists():
                raise ValueError("Previous launch failed before checkpoint; diagnose before restarting")
            record(
                fid,
                status="generating",
                generation="running",
                generation_started_at=rows[fid].get("generation_started_at")
                or datetime.now(timezone.utc).isoformat(),
            )
            if generator is None and design_mode in ("rules-first", "field-contract"):
                from rho_bench.application.family_worker import run_family

                run_family(
                    seed,
                    template,
                    origin,
                    design_mode=design_mode,
                    resume=recover_incomplete,
                    family_seconds=family_seconds,
                    stage_seconds=stage_seconds,
                    runtime_root=runtime_root,
                )
            elif origin.exists():
                if not recover_incomplete:
                    raise ValueError("Incomplete family preserved; enable diagnosed recovery")
                record(fid, status="recovering")
                recover_family(seed, template, origin, design_mode=design_mode, defer_review=True)
            else:
                try:
                    generate_fn(seed, template, origin, design_mode=design_mode, defer_review=True)
                except Exception as exc:
                    if not recover_incomplete:
                        raise
                    write(
                        origin / "generation-failure.json",
                        {"error": str(exc), "error_type": type(exc).__name__},
                    )
                    record(fid, status="recovering")
                    recover_family(seed, template, origin, design_mode=design_mode, defer_review=True)
            active = active_directory(origin)
            if not (active / "generation-complete.json").exists():
                raise ValueError("Generation returned without a completed package checkpoint")
            return active

        templates_by_id = {fid: template for _, fid, _, template in jobs}

        def review(fid, directory):
            record(
                fid,
                status="reviewing",
                acceptance="running",
                acceptance_started_at=datetime.now(timezone.utc).isoformat(),
            )
            accepted = review_fn(directory)
            result = {"accepted": accepted}
            if release_policy != "strict":
                record(
                    fid, status="classifying_release", acceptance="passed" if accepted else "needs_revision"
                )
                result["release"] = release_fn(directory)
            if semantic_repair and design_mode in ("rules-first", "field-contract") and generator is None:
                from rho_bench.application.family_semantic_repair import eligible, repair_once

                if eligible(directory, result.get("release")):
                    record(fid, status="repairing", original_accepted=accepted)
                    try:
                        revision = repair_once(directory, templates_by_id[fid], runtime_root=runtime_root)
                        if revision is not None:
                            revised = {"accepted": review_fn(revision)}
                            if release_policy != "strict":
                                revised["release"] = release_fn(revision)
                            # Adopt only a fully standard revision, preserving any partial
                            # original release if the single repair remains disputed.
                            if (
                                revised["accepted"]
                                or revised.get("release", {}).get("release_status") == "standard"
                            ):
                                revised.update(original_accepted=accepted, repaired=True)
                                record(
                                    fid,
                                    active_directory=str(revision),
                                    repair_status="accepted",
                                    repair_directory=str(revision),
                                )
                                return revised
                            record(fid, repair_status="not_accepted", repair_directory=str(revision))
                        else:
                            record(fid, repair_status="abstained_or_budget_used")
                    except Exception as exc:
                        record(fid, repair_status="failed", repair_error=str(exc))
            return result

        # A finished generator releases its slot immediately. Review waits never
        # consume that slot, including when the review queue is much slower.
        with (
            ThreadPoolExecutor(max_workers=family_workers or concurrency // 5) as generators,
            ThreadPoolExecutor(max_workers=review_workers) as reviewers,
        ):
            pending = {generators.submit(produce, job): ("generation", job[1], None) for job in jobs}
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    kind, fid, directory = pending.pop(future)
                    try:
                        result = future.result()
                        if kind == "generation":
                            record(
                                fid,
                                status="awaiting_review",
                                generation="completed",
                                acceptance="queued",
                                active_directory=str(result),
                                generation_finished_at=rows[fid].get("generation_finished_at")
                                or datetime.now(timezone.utc).isoformat(),
                            )
                            pending[reviewers.submit(review, fid, result)] = ("acceptance", fid, result)
                        else:
                            record(fid, acceptance_finished_at=datetime.now(timezone.utc).isoformat())
                            accepted = result["accepted"]
                            if "release" in result:
                                release = result["release"]
                                status = {
                                    "standard": "released_standard",
                                    "limited": "released_limited",
                                    "quarantined": "quarantined",
                                }[release["release_status"]]
                                record(
                                    fid,
                                    status=status,
                                    acceptance="passed" if accepted else "needs_revision",
                                    original_accepted=result.get("original_accepted", accepted),
                                    release_status=release["release_status"],
                                    released_arms=release["arms"],
                                    allowed_formal_comparisons=release["allowed_formal_comparisons"],
                                    excluded_formal_comparisons=release["excluded_formal_comparisons"],
                                )
                            else:
                                record(
                                    fid,
                                    status="accepted" if accepted else "quarantined",
                                    acceptance="passed" if accepted else "needs_revision",
                                    original_accepted=result.get("original_accepted", accepted),
                                )
                    except Exception as exc:
                        record(
                            fid,
                            status="blocked" if kind == "generation" else "quarantined",
                            **{kind: "failed"},
                            reason=str(exc),
                            error_type=type(exc).__name__,
                        )
        counts = {"generated_candidates": 0, "standard": 0, "limited": 0, "quarantined": 0}
        for row in rows.values():
            if row.get("generation") != "completed":
                continue
            from rho_bench.production.five_condition_seed import ALL_ARMS

            counts["generated_candidates"] += len(ALL_ARMS)
            if "released_arms" in row:
                for status in row["released_arms"].values():
                    counts[status] += 1
            else:
                counts["standard" if row["status"] == "accepted" else "quarantined"] += len(ALL_ARMS)
        write(
            output / "release-counts.json",
            {"policy": release_policy, **counts, "actual_dialogue": "not_evaluated", "training_approved": 0},
        )
        return all(
            row["status"] in ("accepted", "released_standard", "released_limited") for row in rows.values()
        )
