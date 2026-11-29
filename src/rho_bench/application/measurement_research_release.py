"""Publish derived estimates and independently reproducible quality diagnostics from verified batches."""

import argparse
import json
from pathlib import Path

from rho_bench.application.measurement_vnext import CORE, ledger
from rho_bench.application.measurement_vnext import OUTPUT as PILOT
from rho_bench.common import ROOT, digest, read, write
from rho_bench.evaluation.measurement.production_agreement import (
    agreement,
    judge_sensitivity,
    judgments,
    run_key,
)
from rho_bench.evaluation.measurement.production_review import import_review, make_review
from rho_bench.evaluation.measurement.production_study import study
from rho_bench.evaluation.measurement.vnext_reporting import paper_stage

OUTPUT = ROOT / "artifacts/measurement-vnext1-production-20261125"


def rows_at(path):
    with path.open() as stream:
        return [json.loads(line) for line in stream if line.strip()]


def read_release(batch):
    manifest = read(OUTPUT / "manifest.json")
    directory = OUTPUT if batch == "all" else OUTPUT / "batches" / batch
    if not (directory / "verification.json").is_file():
        raise ValueError(f"{batch} has no completed original-receipt verification")
    rows = rows_at(directory / "run-ledger.jsonl")
    selected = {run_key(r): r for r in manifest["rows"] if batch == "all" or r["batch"] == batch}
    if len(rows) != len(selected) or {run_key(r) for r in rows} != set(selected):
        raise ValueError("Ledger is incomplete or repeated")
    source = ledger(CORE)
    effective = read(OUTPUT / "bootstrap-release.json")["effective_release_hash"]
    for r in rows:
        if (
            r.get("pending_fields")
            or r.get("protocol_hash") != manifest["protocol_hash"]
            or r.get("effective_protocol_hash") != effective
        ):
            raise ValueError("Unfinished or differently versioned reader decisions cannot enter the release")
        planned, original = selected[run_key(r)], source[run_key(r)]
        if any(r[k] != planned[k] for k in ("episode_hash", "package_hash", "spec_hash", "batch")):
            raise ValueError("Release mixed an episode, package, design or batch")
        if r["core"]["status"] != original["核心业务"] or r["core"]["model_budget_failure"] != (
            original["模型上限计失败"] == "1"
        ):
            raise ValueError("A pre-existing core outcome was replaced")
        if original["模型上限计失败"] == "1" and r["core"]["status"] != "fail":
            raise ValueError("Model budget exhaustion was dropped")
        if any(r["metrics"][k].get("accepted_stop") for k in ("execution_operation", "execution_compliance")):
            raise ValueError("Waived execution was credited as completed execution")
    return manifest, rows


def publish(batch):
    dest = OUTPUT / "reporting"
    if batch == "pilot":
        readings = judgments(PILOT, rows_at(PILOT / "run-ledger.jsonl"))
        results = agreement(readings)
        assert results["components"]["performance"] == {"agree": 714, "n": 902}
        write(dest / "calibration-raw-agreement.json", results)
        return
    manifest, rows = read_release(batch)
    readings = list(judgments(OUTPUT, rows))
    raw = agreement(readings)
    blind = make_review(OUTPUT, readings, batch)
    prior = {run_key(r): r for r in rows_at(PILOT / "run-ledger.jsonl")}
    repeated = [r for r in rows if run_key(r) in prior]
    expected_repeated = 150 if batch == "all" else 0
    if len(repeated) != expected_repeated:
        raise ValueError("Previous calibration coverage does not match the released sampling plan")
    for r in repeated:
        old = prior[run_key(r)]
        if (old["episode_hash"], old["package_hash"]) != (r["episode_hash"], r["package_hash"]):
            raise ValueError("A calibration run was resimulated or rebound to another task")
        for stage in ("primary", "reference"):
            original = read(PILOT / old["judgments_folder"] / stage / "result.json")
            current = read(OUTPUT / r["judgments_folder"] / stage / "result.json")
            if (
                current["identity"] == original["identity"]
                or current["protocol_hash"] == original["protocol_hash"]
            ):
                raise ValueError("A historical rating was counted as a production reread")
    results = {
        "protocol": manifest["version"],
        "protocol_hash": manifest["protocol_hash"],
        "effective_protocol_hash": read(OUTPUT / "bootstrap-release.json")["effective_release_hash"],
        "design_hash": manifest["design_manifest_hash"],
        "batch": batch,
        "identities_hash": digest([run_key(r) for r in rows]),
        "calibration_trajectories_rejudged": len(repeated),
        "agreement": raw,
        "fixed_population_rater_sensitivity": judge_sensitivity(OUTPUT, readings),
        "independent_human_review": blind,
        "study": study(rows),
    }
    write(dest / (batch + "-research.json"), results)
    if batch == "all":
        traces = []
        for r, sol, astra in readings:
            stages = []
            for cap in ("proactive", "discovery", "formation", "regulation", "execution"):
                stage = paper_stage(r, cap)
                stages.append([stage["performance"], stage["reachability"], stage["reason_code"]])
            q = r["focal_goal_quality"]
            readers = {
                "focal_goal_quality": [source["focal_goal_quality"]["status"] for source in (sol, astra, r)]
            }
            for field in sol["metrics"]:
                readers[field] = [source["metrics"][field]["performance"] for source in (sol, astra, r)]
            traces.append(
                [
                    list(run_key(r)),
                    r["judgments_folder"],
                    q["status"],
                    q["reason"],
                    q["evidence_ids"],
                    stages,
                    readers,
                ]
            )
        write(dest / "trace-index.json", traces)
    print(
        f"{batch}: {len(rows)} selected trajectories verified; {blind['n']} independent human review assignments"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", choices=("pilot", "bootstrap9", "all"))
    parser.add_argument(
        "--human", type=Path, help="An exported independent human review, checked before import"
    )
    args = parser.parse_args()
    if args.human:
        if args.batch == "pilot":
            parser.error("Human packets are versioned to the production batches")
        print(import_review(OUTPUT, args.batch, args.human))
    publish(args.batch)
