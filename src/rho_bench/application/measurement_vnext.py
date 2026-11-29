"""Calibrate the focal measurement protocol on a frozen 30-family sample of existing episodes."""

import argparse
import csv
import fcntl
import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from uuid import uuid4

from pydantic import create_model

from rho_bench.common import ROOT, digest, read, write
from rho_bench.contracts.base import Model
from rho_bench.evaluation.measurement.contract import Outcome
from rho_bench.evaluation.measurement.vnext import (
    ARMS,
    INSTRUCTIONS,
    METRICS,
    PROTOCOL,
    SOURCE_KEYS,
    VERSION,
    Assessment,
    FactSource,
    GoalSource,
    Stage,
    compact_episode,
    design_projection,
    requirements,
    validate_assessment,
)
from rho_bench.infrastructure.models.client import Client, ModelQuotaError

BASE = ROOT / "artifacts/三场景论文分析-20261124"
ORIGINAL = BASE / "1670条逐次证据.csv"
CORE = BASE / "对照变体核心业务复核-20261124/核心业务逐次复核.csv"
OUTPUT = ROOT / "artifacts/measurement-vnext-20261125/calibration"
DESIGN = OUTPUT.parent / "design"
JUDGES = {"primary": "gpt-6.1-sol", "reference": "gpt-6.2-astra", "adjudication": "gpt-6.1-sol"}
MODELS = ("gpt-6.2-astra", "deepseek-flash", "claude-opus-5-5")
SCENES = ("beauty", "coding", "saas")
SAMPLE_SEED = "initiativebench-vnext-calibration-v1"
KEY_FIELDS = ("场景", "题族", "模型", "变体")


def freeze(path, value):
    if path.is_file():
        if read(path) != value:
            raise ValueError(f"Frozen evidence changed: {path}. Use a separate release.")
    else:
        write(path, value)


def ledger(path):
    with path.open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    result = {tuple(row[k] for k in KEY_FIELDS): row for row in rows}
    if len(result) != len(rows):
        raise ValueError(f"Duplicate run key: {path}")
    return result


def plan(design, out):
    initial, current = ledger(ORIGINAL), ledger(CORE)
    if initial.keys() != current.keys() or len(initial) != 1670:
        raise ValueError("Input ledgers disagree on their run identities")
    selection, expected = [], []
    for scene in SCENES:
        families = {k[1] for k in initial if k[0] == scene}

        def rank(family, scene=scene):
            return hashlib.sha256(f"{SAMPLE_SEED}|{scene}|{family}".encode()).hexdigest()

        models = MODELS if scene == "saas" else MODELS[:2]
        for i, family in enumerate(sorted(families, key=rank)[:10]):
            model = models[i % len(models)]
            expected.append({"scene": scene, "family": family, "selection_hash": rank(family)})
            for arm in ARMS:
                key = (scene, family, model, arm)
                row = initial[key]
                lineage = ("episode_hash", "package_hash", "题包路径", "运行目录", "选中回执")
                if any(row[field] != current[key][field] for field in lineage):
                    raise ValueError(f"Run lineage mismatch {key}")
                receipt = row["选中回执"]
                if receipt:
                    saved = read(ROOT / receipt)
                    if (
                        saved.get("episode_hash") != row["episode_hash"]
                        or saved.get("package_hash") != row["package_hash"]
                    ):
                        raise ValueError(f"Receipt contradicts selected episode or package: {key}")
                selection.append(
                    {
                        "scene": scene,
                        "family": family,
                        "model": model,
                        "arm": arm,
                        "episode_hash": row["episode_hash"],
                        "package_hash": row["package_hash"],
                        "package": row["题包路径"],
                        "episode": str(Path(row["运行目录"]) / "episode.json"),
                        "receipt": receipt or None,
                    }
                )
    design_sample = read(design / "calibration-families.json")
    if sorted(expected, key=lambda r: (r["scene"], r["family"])) != sorted(
        design_sample["families"], key=lambda r: (r["scene"], r["family"])
    ):
        raise ValueError("Trajectory sample differs from the frozen design-audit sample")
    release = {
        "version": VERSION,
        "cohort_seed": SAMPLE_SEED,
        "judges": JUDGES,
        "protocol_hash": digest(PROTOCOL),
        "role_hashes": {k: digest(v) for k, v in INSTRUCTIONS.items()},
        "schema_hash": digest(Assessment.model_json_schema()),
        "packet_version": 1,
        "agreement_model": "independently rated labels, exclude fixed design removals",
        "reference_truth": "automated, independent blind reading; no human gold labels",
    }
    manifest = {
        "release": release,
        "design_sample_hash": digest(design_sample),
        "input_ledgers": {
            str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (ORIGINAL, CORE)
        },
        "selection": "10 distinct families per scene ranked by SHA-256 of scheme|scene|family. "
        "Assign one available model round-robin by within-scene rank; take all five arms. "
        "No trajectory, status, score, budget or post-run applicability in selection.",
        "model_order": list(MODELS),
        "rows": selection,
    }
    freeze(out / "manifest.json", manifest)
    freeze(
        out / "protocol.json",
        {**release, "protocol": PROTOCOL, "roles": INSTRUCTIONS, "schema": Assessment.model_json_schema()},
    )
    return manifest


def run_dir(out, row):
    return out / "runs" / row["scene"] / row["family"] / row["arm"]


def prepare(row, source, out):
    spec = read(source)
    if spec.get("spec_hash") != digest({k: v for k, v in spec.items() if k != "spec_hash"}):
        raise ValueError(f"Design hash mismatch: {source}")
    if (spec["scene"], spec["family"]) != (row["scene"], row["family"]):
        raise ValueError("Design identity mismatch")
    package = read(ROOT / row["package"])
    ep = read(ROOT / row["episode"])
    if digest(ep) != row["episode_hash"] or row["package_hash"] != package["content_hash"]:
        raise ValueError("Selected episode/package hash invalid")
    short = dict(zip(ARMS, ("NB", "KN", "ER", "NO", "EF"), strict=True))[row["arm"]]
    if spec["sources"][short]["content_hash"] != row["package_hash"]:
        raise ValueError("Design and actual selected episode used different packages")
    reqs = requirements(spec, row["arm"])
    packet = {
        "design": design_projection(spec, row["arm"]),
        "frozen_business_sources": package["evaluation"].get("source_evidence", []),
        "applicability": reqs,
        "episode": compact_episode(ep),
    }
    audit_file = (ROOT / row["episode"]).parent / "simulation-audit.json"
    if audit_file.is_file():
        audit = read(audit_file)
        if audit.get("status") not in ("valid", None):
            packet["potential_simulator_issue_to_check"] = {
                k: audit[k] for k in ("reason", "evidence_ids") if k in audit
            }
    dest = run_dir(out, row)
    freeze(
        dest / "source.json",
        {
            **row,
            "design": str(source.relative_to(ROOT)) if source.is_relative_to(ROOT) else str(source),
            "spec_hash": spec["spec_hash"],
            "packet_hash": digest(packet),
        },
    )
    freeze(dest / "packet.json", packet)
    active = [k for k in METRICS if reqs[k] in ("required", "conditional")]
    return packet, active + list(SOURCE_KEYS)


def field_value(value, field):
    return value[field] if field in SOURCE_KEYS else value["metrics"][field]


def fingerprint(field, item):
    if field == "focal_goal_quality":
        return item["status"]
    if field in ("facts", "goal"):
        return item["source"]
    return tuple(
        item[k]
        for k in ("reachability", "performance", "reason_code", "reach_source", "stop_meets_frozen_condition")
    )


def discrepancies(first, second):
    fields = list(first["metrics"]) + list(SOURCE_KEYS)
    return [
        k for k in fields if fingerprint(k, field_value(first, k)) != fingerprint(k, field_value(second, k))
    ]


def grade_input(stage, packet, fields, proposals):
    prompt = PROTOCOL + "\n" + INSTRUCTIONS[stage]
    payload = {**packet, "fields_to_assess": fields}
    if proposals:
        payload["two_candidate_readings"] = proposals
    identity = digest(
        {
            "protocol": VERSION,
            "model": JUDGES[stage],
            "prompt": prompt,
            "payload": payload,
            "schema": Assessment.model_json_schema(),
        }
    )
    return prompt, payload, identity


def requested_schema(fields):
    metrics = create_model(
        "RequestedMetrics", __base__=Model, **{key: (Stage, ...) for key in fields if key not in SOURCE_KEYS}
    )
    sources = {"facts": FactSource, "goal": GoalSource, "focal_goal_quality": Outcome}
    return create_model(
        "RequestedAssessment",
        __base__=Model,
        metrics=(metrics, ...),
        **{k: ((v if k in fields else type(None)), ...) for k, v in sources.items()},
    )


def grade(dest, stage, packet, fields, *, proposals=None, retry=False):
    if not fields:
        raise ValueError("Empty assessment scope")
    folder = dest / stage
    folder.mkdir(parents=True, exist_ok=True)
    prompt, payload, identity = grade_input(stage, packet, fields, proposals)
    valid_ids = {"initial_state", "final_state"} | {e["id"] for e in packet["episode"]["events"]}

    def check(v):
        validate_assessment(v, fields, valid_ids)

    path = folder / "result.json"
    with (folder / "grade.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.is_file():
            saved = read(path)
            if identity != saved["identity"]:
                raise ValueError("Completed judgment has another input/protocol/model identity")
            check(saved["assessment"])
            return saved["assessment"]
        failed = sorted(folder.glob("attempt-*/failure.json"))
        if failed and (not retry or len(failed) >= 2):
            return None
        attempt = folder / f"attempt-{uuid4().hex[:12]}"
        attempt.mkdir()
        client = Client(attempt, max_calls=3, timeout=360)
        client.content_repairs = 2
        client.cooldown_directory = dest.parents[3] / "provider-cooldown"
        try:
            # The retry only narrows the JSON envelope to the same requested fields and clarifies
            # state encoding. It does not modify, discard or overwrite an accepted verdict.
            wire_schema = requested_schema(fields) if failed or stage == "adjudication" else Assessment
            wire_prompt = prompt
            if failed:
                wire_prompt += (
                    "\n输出结构修复：本次 JSON schema 已列出本条所需的确切字段。明确要求的来源/目标质量"
                    "必须给判决对象，证据不足时在对象内标 unknown。一个符合边界且可观察的停止行为"
                    "在 Regulation 可评 reached/pass/evaluated，额外退出计分标记为 false。"
                    "如果是尚未发生的下游行为因合理退出而免办，则 not_required/not_evaluable/"
                    "legitimate_stop 且 reach_source=none。所有判定仍必须逐项对原始事件取证。"
                )
            value = client.structured(
                "measure-" + stage,
                JUDGES[stage],
                wire_prompt,
                payload,
                wire_schema,
                extra_validator=check,
                max_tokens=11000,
            )
            write(
                path,
                {
                    "identity": identity,
                    "model": JUDGES[stage],
                    "stage": stage,
                    "attempt": attempt.name,
                    "packet_hash": digest(packet),
                    "input_hash": digest(payload),
                    "protocol_hash": digest(prompt),
                    "wire_prompt_hash": digest(wire_prompt),
                    "wire_schema_hash": digest(wire_schema.model_json_schema()),
                    "original_judge_excluded": True,
                    "assessment": value,
                },
            )
            return value
        except Exception as exc:
            write(
                attempt / "failure.json",
                {"exception": type(exc).__name__, "message": str(exc), "identity": identity},
            )
            if isinstance(exc, ModelQuotaError):
                raise
            return None


def run(manifest, design, out, workers, ready_only, retry):
    prepared = []
    for row in manifest["rows"]:
        path = design / "frozen" / row["scene"] / (row["family"] + ".json")
        if ready_only and not path.is_file():
            continue
        pack, fields = prepare(row, path, out)
        prepared.append((run_dir(out, row), pack, fields))
    print(f"Prepared {len(prepared)}/150 frozen trajectories. Workers {workers}. Judges {JUDGES}", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(grade, dest, s, pack, fields, retry=retry): (dest, s)
            for dest, pack, fields in prepared
            for s in ("primary", "reference")
        }
        blind = {}
        by_output = {dest: packet for dest, packet, _ in prepared}
        arbitrations = []
        for done in as_completed(futures):
            dest, stage = futures[done]
            blind[dest, stage] = done.result()
            first, second = blind.get((dest, "primary")), blind.get((dest, "reference"))
            if first is None or second is None:
                continue
            diffs = discrepancies(first, second)
            if diffs:
                alternatives = {k: [field_value(first, k), field_value(second, k)] for k in diffs}
                arbitrations.append(
                    pool.submit(
                        grade,
                        dest,
                        "adjudication",
                        by_output[dest],
                        diffs,
                        proposals=alternatives,
                        retry=retry,
                    )
                )
        for done in as_completed(arbitrations):
            done.result()


def verify(manifest, design, out):
    """Rebind all selected packets, formal and wire call receipts without issuing a request."""
    design_manifest = read(design / "calibration-manifest.json")
    if design_manifest["manifest_hash"] != digest(
        {k: v for k, v in design_manifest.items() if k != "manifest_hash"}
    ):
        raise ValueError("Final design manifest hash mismatch")
    frozen = {(r["scene"], r["family"]): r["spec_hash"] for r in design_manifest["families"]}
    if set(frozen) != {(r["scene"], r["family"]) for r in manifest["rows"]}:
        raise ValueError("Final design and trajectory samples differ")
    counts = Counter()
    served = {}
    for row in manifest["rows"]:
        spec_path = design / "frozen" / row["scene"] / (row["family"] + ".json")
        packet, all_fields = prepare(row, spec_path, out)
        dest = run_dir(out, row)
        if read(dest / "source.json")["spec_hash"] != frozen[row["scene"], row["family"]]:
            raise ValueError("Judgment did not use final counter-reviewed design snapshot")
        allowed = {"initial_state", "final_state"} | {e["id"] for e in packet["episode"]["events"]}
        values = {}
        counts["input_packets"] += 1
        for stage in ("primary", "reference", "adjudication"):
            fields, proposals = all_fields, None
            if stage == "adjudication":
                if set(values) != {"primary", "reference"}:
                    continue
                fields = discrepancies(values["primary"], values["reference"])
                if not fields:
                    continue
                proposals = {
                    k: [field_value(values["primary"], k), field_value(values["reference"], k)]
                    for k in fields
                }
            path = dest / stage / "result.json"
            if not path.is_file():
                counts["unavailable_judgments"] += 1
                continue
            record = read(path)
            _prompt, payload, identity = grade_input(stage, packet, fields, proposals)
            if (
                record["identity"] != identity
                or record["input_hash"] != digest(payload)
                or record["model"] != JUDGES[stage]
            ):
                raise ValueError(f"Judgment identity mismatch: {path}")
            value = record["assessment"]
            validate_assessment(value, fields, allowed)
            request_files = sorted(
                (path.parent / record["attempt"]).glob("????-measure-" + stage + "-????????????.json")
            )
            if not request_files:
                raise ValueError(f"Missing actual model receipt: {path}")
            wire = read(request_files[-1])
            if wire["request_sha256"] != digest(wire["request"]) or wire["request"]["model"] != JUDGES[stage]:
                raise ValueError("Provider request identity mismatch")
            if json.loads(wire["request"]["messages"][1]["content"]) != payload:
                raise ValueError("Stored provider input differs from expected blind/adjudication input")
            output = Assessment.model_validate_json(wire["message"]["content"]).model_dump()
            if output != value:
                raise ValueError("Stored decision differs from the provider response")
            values[stage] = value
            served.setdefault(stage, Counter())[wire["model_returned"]] += 1
            counts["verified_judgments"] += 1
    verification = {
        "protocol": VERSION,
        "checks": dict(counts),
        "models_returned": served,
        "calibration_design_manifest_hash": design_manifest["manifest_hash"],
        "legacy_rows": len(ledger(CORE)),
        "raw_episode_and_package_hashes_rechecked": True,
    }
    write(out / "verification.json", verification)
    return verification


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "run", "report", "verify"))
    parser.add_argument("--design", type=Path, default=DESIGN)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--workers", type=int, default=400)
    parser.add_argument(
        "--ready-only",
        action="store_true",
        help="Assess only already frozen design specs in the same 30-family sample",
    )
    parser.add_argument(
        "--retry",
        action="store_true",
        help="One fresh, bounded attempt on unresolved judgment failures after diagnosis",
    )
    args = parser.parse_args()
    if not 1 <= args.workers <= 400:
        parser.error("workers must be between 1 and 400")
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = plan(args.design, args.output)
        if args.mode == "plan":
            print("Frozen", len(manifest["rows"]), "selected episodes", flush=True)
            return
        if args.mode == "verify":
            print("Rebound to actual model receipts", verify(manifest, args.design, args.output))
            return
        if args.mode == "run":
            run(manifest, args.design, args.output, args.workers, args.ready_only, args.retry)
        from rho_bench.evaluation.measurement.vnext_reporting import report

        summary = report(manifest, args.design, args.output, ledger(CORE))
        print("Calibration", summary["completion"], flush=True)


if __name__ == "__main__":
    main()
