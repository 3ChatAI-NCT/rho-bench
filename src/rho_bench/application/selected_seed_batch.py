"""Schedule selected five-condition families, preserving all prior attempts."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
from pathlib import Path
from threading import Lock
from datetime import datetime, timezone
from rho_bench.common import digest, read, write
from rho_bench.application.independent_seed_batch import generate
from rho_bench.production.seed_outcomes import FrozenOutcomeSeed


def selected_jobs(selection_dir, template_root):
    selection = read(selection_dir / "seed-selection.json")
    freeze = read(selection_dir / "seed-freeze.json")
    if digest(freeze) != selection["freeze_hash"]:
        raise ValueError("Selected freeze hash mismatch")
    jobs = []
    for scene, group in selection["scenes"].items():
        templates = sorted((template_root / scene).glob("*/primary-1.spec.json"))
        if not templates:
            raise FileNotFoundError(f"Missing scene resources for {scene}")
        ids = group["selected_families"]
        if len(set(ids)) != len(ids):
            raise ValueError(f"Duplicate family in {scene}")
        for fid in ids:
            record = freeze["scenes"][scene]["families"][fid]
            seed_path = selection_dir / record["path"]
            seed = read(seed_path)
            if digest(seed) != record["hash"] or seed["source_seed_id"] != fid:
                raise ValueError(f"Selected seed mismatch: {fid}")
            FrozenOutcomeSeed.model_validate(seed)
            jobs.append((scene, fid, seed_path, templates[0]))
    return jobs


def select_wave(jobs, family_ids=None):
    """Keep the frozen inputs; choose an explicitly ordered production wave."""
    if family_ids is None:
        return jobs
    if not family_ids or len(family_ids) != len(set(family_ids)):
        raise ValueError("A wave requires unique family IDs")
    by_id = {job[1]: job for job in jobs}
    if len(by_id) != len(jobs):
        raise ValueError("Family IDs must be unique across scenes")
    missing = set(family_ids) - by_id.keys()
    if missing:
        raise ValueError("Families not in frozen selection: " + ", ".join(sorted(missing)))
    return [by_id[fid] for fid in family_ids]


def run(selection_dir, template_root, output, concurrency, family_ids=None, recover_incomplete=False):
    if concurrency < 5 or concurrency > 200:
        raise ValueError("Shared concurrency must be in [5,200]")
    jobs = select_wave(selected_jobs(selection_dir, template_root), family_ids)
    output.mkdir(parents=True, exist_ok=True)
    with (output / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = dict(
            selection_hash=digest(read(selection_dir / "seed-selection.json")),
            selected=[[scene, fid] for scene, fid, _, _ in jobs],
        )
        if (output / "manifest.json").exists() and read(output / "manifest.json") != manifest:
            raise ValueError("This batch belongs to another selection")
        write(output / "manifest.json", manifest)

        rows = read(output / "families.json") if (output / "families.json").exists() else {}
        for scene, fid, _, _ in jobs:
            rows.setdefault(fid, {"status": "queued", "scene": scene, "directory": str(output / scene / fid)})
        rows_lock = Lock()

        def record(fid, **changes):
            with rows_lock:
                rows[fid].update(changes, updated_at=datetime.now(timezone.utc).isoformat())
                # Atomic replacement prevents readers seeing a partial checkpoint.
                temporary = output / "families.pending.json"
                write(temporary, rows)
                temporary.replace(output / "families.json")

        write(output / "families.json", rows)

        def produce(job):
            scene, fid, seed, template = job
            directory = output / scene / fid
            if directory.exists():
                if (directory / "result.json").is_file():
                    return read(directory / "result.json")["accepted"]
                if recover_incomplete:
                    from rho_bench.application.family_recovery import recover_family

                    record(fid, status="recovering")
                    return recover_family(seed, template, directory)
                raise ValueError("Preserved incomplete attempt; inspect before recovery")
            record(fid, status="running", started_at=datetime.now(timezone.utc).isoformat())
            print(f"START {scene}/{fid}", flush=True)
            try:
                return generate(seed, template, directory)
            except Exception as exc:
                if not recover_incomplete:
                    raise
                write(
                    directory / "generation-failure.json",
                    {
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                        "at": datetime.now(timezone.utc).isoformat(),
                    },
                )
                from rho_bench.application.family_recovery import recover_family

                record(fid, status="recovering")
                return recover_family(seed, template, directory)

        with ThreadPoolExecutor(max_workers=concurrency // 5) as pool:
            pending = {pool.submit(produce, j): j[1] for j in jobs}
            for future in as_completed(pending):
                fid = pending[future]
                try:
                    record(fid, status="accepted" if future.result() else "needs_revision")
                except Exception as exc:
                    record(fid, status="blocked", reason=str(exc), error_type=type(exc).__name__)
                origin = Path(rows[fid]["directory"])
                if (origin / "recovery-index.json").exists():
                    attempts = read(origin / "recovery-index.json")["attempts"]
                    if attempts:
                        record(
                            fid, active_directory=attempts[-1]["directory"], recovery_attempts=len(attempts)
                        )
                print(f"DONE {fid}: {rows[fid]['status']}", flush=True)
        return all(row["status"] == "accepted" for row in rows.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("selection", "scene_templates", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--concurrency", type=int, default=25)
    parser.add_argument(
        "--design-mode",
        choices=("field-contract", "rules-first", "canonical"),
        default="field-contract",
        help="Generation route (default: field-contract)",
    )
    parser.add_argument("--family-seconds", type=float, default=7200)
    parser.add_argument("--stage-seconds", type=float, default=1200)
    parser.add_argument(
        "--family-workers",
        type=int,
        help="Explicit generation worker count, independent of model request limit",
    )
    parser.add_argument("--review-workers", type=int, default=1)
    parser.add_argument(
        "--release-policy",
        choices=("strict", "balanced"),
        default="strict",
        help="Balanced keeps original review verdicts and adds bounded purpose-limited release",
    )
    parser.add_argument(
        "--resume-incomplete",
        action="store_true",
        help="Reuse verified stages in fresh attempts; at most two diagnosed transient recoveries",
    )
    parser.add_argument(
        "--family",
        action="append",
        dest="family_ids",
        help="Frozen family ID; repeat to select a bounded wave in this order",
    )
    args = parser.parse_args()
    from rho_bench.application.production_queue import run_pipeline

    accepted = run_pipeline(
        args.selection.resolve(),
        args.scene_templates.resolve(),
        args.output.resolve(),
        args.concurrency,
        args.family_ids,
        args.resume_incomplete,
        args.review_workers,
        release_policy=args.release_policy,
        family_workers=args.family_workers,
        design_mode=args.design_mode,
        family_seconds=args.family_seconds,
        stage_seconds=args.stage_seconds,
    )
    raise SystemExit(0 if accepted else 1)
