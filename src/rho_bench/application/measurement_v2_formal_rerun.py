"""Rerun measurement-v2 on frozen formal-run dialogues with updated protocol.

Dialogue, case packages and customer cards are never modified.
Only the scoring protocol (PROMPT) is updated; episodes are reused byte-for-byte.

Usage:
    python -m rho_bench.application.measurement_v2_formal_rerun \\
        --formal-run artifacts/saas-behavior-scale-20261109-v2-1/formal-run-20261110-1 \\
        --output artifacts/saas-measurement-v2-rerun-20261110 \\
        --workers 16
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.evaluation.measurement.protocol import PROMPT
from rho_bench.evaluation.measurement.service import assess_recovering
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


def _collect_runs(formal_run: Path):
    """Return list of dicts with family_id, arm, paths for all completed runs."""
    entries = []
    for family_dir in sorted((formal_run / "families").iterdir()):
        if not family_dir.is_dir():
            continue
        family_id = family_dir.name
        family_path = family_dir / "family.json"
        if not family_path.exists():
            continue
        runs_dir = family_dir / "runs"
        if not runs_dir.exists():
            continue
        for run_dir in sorted(runs_dir.iterdir()):
            if not run_dir.is_dir():
                continue
            arm = run_dir.name
            result_path = run_dir / "result.json"
            runtime_dir = run_dir / "runtime"
            case_pkg_path = runtime_dir / "case-package.json"
            episode_path = runtime_dir / "episode.json"
            if not (result_path.exists() and case_pkg_path.exists() and episode_path.exists()):
                continue
            result = read(result_path)
            if result.get("status") != "completed":
                continue
            entries.append(
                {
                    "family_id": family_id,
                    "arm": arm,
                    "family_path": family_path,
                    "case_pkg_path": case_pkg_path,
                    "episode_path": episode_path,
                    "old_result_path": result_path,
                    "old_validity": (result.get("validity") or {}).get("status", "unknown"),
                    "old_review_disposition": result.get("measurement_v2", {}).get("review_disposition"),
                }
            )
    return entries


def _run_one(entry: dict, output: Path):
    """Rerun measurement-v2 for one frozen run. Returns summary dict."""
    family_id = entry["family_id"]
    arm = entry["arm"]
    out_dir = output / "families" / family_id / "runs" / arm

    package = CasePackage.model_validate(read(entry["case_pkg_path"]))
    family = read(entry["family_path"])
    episode = read(entry["episode_path"])

    # Verify episode integrity against old result
    old_result = read(entry["old_result_path"])
    old_manifest = old_result.get("manifest", {})
    if old_manifest.get("episode_hash") and old_manifest["episode_hash"] != digest(episode):
        return {
            "family_id": family_id,
            "arm": arm,
            "status": "integrity_error",
            "error": "Episode hash mismatch — frozen dialogue changed",
            "old_validity": entry["old_validity"],
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    existing = out_dir / "rerun-provenance.json"
    if existing.exists():
        prior = read(existing)
        if (
            prior["new_protocol_hash"] != digest(PROMPT)
            or prior["episode_hash"] != digest(episode)
            or prior["case_package_hash"] != package.content_hash
        ):
            raise ValueError("Cached evidence or protocol changed; use a fresh output")
    # Record provenance
    write(
        out_dir / "rerun-provenance.json",
        {
            "source_formal_run": str(entry["old_result_path"].parent.parent.parent.parent.resolve()),
            "source_result_path": str(entry["old_result_path"].resolve()),
            "episode_hash": digest(episode),
            "case_package_hash": package.content_hash,
            "new_protocol_hash": digest(PROMPT),
            "new_dialogue": False,
            "tools_executed": False,
        },
    )

    result = assess_recovering(package, family, episode, out_dir)
    return {
        "family_id": family_id,
        "arm": arm,
        "status": "done",
        "new_disposition": result.get("review_disposition"),
        "old_validity": entry["old_validity"],
        "old_disposition": entry["old_review_disposition"],
    }


def _build_comparison(entries: list, results: list, output: Path):
    """Missing observation results are unmeasured, never zero invalid."""
    from collections import Counter

    dispositions = Counter()
    validity = Counter()
    errors = []
    for e in entries:
        folder = output / "families" / e["family_id"] / "runs" / e["arm"]
        path = folder / "reviewed-assessment.json"
        if not path.exists():
            errors.append(e["family_id"] + "/" + e["arm"])
            continue
        value = read(path)
        if value["protocol_hash"] != digest(PROMPT):
            errors.append(e["family_id"] + "/" + e["arm"] + ":protocol_mismatch")
            continue
        dispositions[value["review_disposition"]] += 1
        observation = folder / "observation/assessment.json"
        if observation.exists():
            validity[read(observation)["assessment"]["status"]] += 1
    measured = sum(validity.values())
    comparison = {
        "total_runs": len(entries),
        "old": {
            "validity_layer": "legacy validity",
            "validity": dict(Counter(e["old_validity"] for e in entries)),
            "dispositions": dict(Counter(e["old_review_disposition"] for e in entries)),
        },
        "new": {
            "dispositions": dict(dispositions),
            "observation": dict(validity),
            "observation_measured": measured,
            "observation_unmeasured": len(entries) - measured,
            "invalid_rate": validity["invalid"] / measured if measured else None,
        },
        "errors": errors,
        "new_protocol_hash": digest(PROMPT),
    }
    write(output / "comparison.json", comparison)
    return comparison


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--formal-run", type=Path, required=True, help="Path to the formal run directory (contains families/)"
    )
    p.add_argument("--output", type=Path, required=True, help="Output directory for rerun results")
    p.add_argument("--workers", type=int, default=16, help="Parallel workers (1-30, default 16)")
    p.add_argument(
        "--family",
        action="append",
        default=[],
        help="Restrict to specific family IDs (repeatable); default: all",
    )
    p.add_argument(
        "--smoke", action="store_true", help="Smoke test: process only the first 2 families then stop"
    )
    args = p.parse_args()
    if not 1 <= args.workers <= 30:
        raise ValueError("--workers must be 1..30")

    formal_run = args.formal_run.resolve()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)

    metadata = output / "run-metadata.json"
    if metadata.exists() and read(metadata)["new_protocol_hash"] != digest(PROMPT):
        raise ValueError("Batch protocol changed; use a fresh output")
    # Write run metadata
    write(
        output / "run-metadata.json",
        {
            "formal_run": str(formal_run),
            "new_protocol_hash": digest(PROMPT),
            "workers": args.workers,
        },
    )

    entries = _collect_runs(formal_run)
    if args.family:
        entries = [e for e in entries if e["family_id"] in args.family]
    if args.smoke:
        smoke_families = sorted({e["family_id"] for e in entries})[:2]
        entries = [e for e in entries if e["family_id"] in smoke_families]
        print(f"Smoke test: {len(entries)} runs across families {smoke_families}")

    print(f"Total runs to (re)score: {len(entries)}")
    results = []
    errors = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(_run_one, e, output): e for e in entries}
        for i, future in enumerate(as_completed(futures), 1):
            entry = futures[future]
            try:
                result = future.result()
                results.append(result)
                status = result["status"]
                disp = result.get("new_disposition", "?")
                print(
                    f"[{i}/{len(entries)}] {entry['family_id']}/{entry['arm']} → {status} disp={disp}",
                    flush=True,
                )
            except Exception as exc:
                err = {"family_id": entry["family_id"], "arm": entry["arm"], "error": str(exc)}
                errors.append(err)
                print(f"[{i}/{len(entries)}] ERROR {entry['family_id']}/{entry['arm']}: {exc}", flush=True)

    write(output / "results.json", {"results": results, "errors": errors})
    if not args.smoke:
        comparison = _build_comparison(entries, results, output)
        print("\n=== Comparison ===")
        print(json.dumps(comparison, ensure_ascii=False, indent=2))
    print(f"\nDone. {len(errors)} errors.")


if __name__ == "__main__":
    main()
