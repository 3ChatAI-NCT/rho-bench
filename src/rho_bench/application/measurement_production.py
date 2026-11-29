"""Run the frozen vNext.1 protocol on selected archive episodes, with independent reader receipts."""

import argparse
import fcntl
import hashlib
import json
import math
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path
from threading import BoundedSemaphore
from uuid import uuid4

from rho_bench.application.measurement_focus_check import targeted_packet
from rho_bench.application.measurement_vnext import CORE, ORIGINAL, freeze, ledger
from rho_bench.common import ROOT, digest, read, write
from rho_bench.contracts.case import package_hashes
from rho_bench.evaluation.measurement import production as rules
from rho_bench.evaluation.measurement import production_boundary as boundary
from rho_bench.evaluation.measurement import production_challenge as challenge
from rho_bench.evaluation.measurement.vnext import (
    ARMS,
    METRICS,
    compact_episode,
    design_projection,
    requirements,
)
from rho_bench.infrastructure.models.client import Client

OUT = ROOT / "artifacts/measurement-vnext1-production-20261125"
DESIGN = OUT / "design"
ARM_NAME = dict(zip(ARMS, ("NB", "KN", "ER", "NO", "EF"), strict=True))
ROLES = ("primary", "reference")
WIRE_GATE = BoundedSemaphore(400)
LINEAGE = ("episode_hash", "package_hash", "题包路径", "运行目录", "选中回执")


def hashfile(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def families(manifest):
    return {(row["scene"], row["family"]): row for row in manifest["families"]}


def plan():
    original, current = ledger(ORIGINAL), ledger(CORE)
    if original.keys() != current.keys() or len(original) != 1670:
        raise ValueError("Core and source ledgers do not contain the same 1,670 identities")
    design = read(DESIGN / "manifest.json")
    sample = read(DESIGN / "bootstrap9.json")
    tier0 = families(sample)
    if len(tier0) != 9 or sorted(Counter(k[0] for k in tier0).values()) != [3, 3, 3]:
        raise ValueError("Bootstrap requires nine families, three per scene")
    previous = read(OUT.parent / "measurement-vnext-20261125/calibration/manifest.json")
    if set(tier0) & {(r["scene"], r["family"]) for r in previous["rows"]}:
        raise ValueError("Bootstrap overlaps the old calibration families")
    cohort = families(design)
    if any(cohort[k]["spec_hash"] != v["spec_hash"] for k, v in tier0.items()):
        raise ValueError("Bootstrap and complete design hashes disagree")
    if design["manifest_hash"] != digest({k: v for k, v in design.items() if k != "manifest_hash"}):
        raise ValueError("Design manifest digest mismatch")
    if sample["manifest_hash"] != design["manifest_hash"] or sample["selection_hash"] != digest(
        {k: v for k, v in sample.items() if k != "selection_hash"}
    ):
        raise ValueError("Bootstrap manifest digest mismatch")
    release = rules.protocol()
    freeze(OUT / "protocol.json", release)
    first = []
    rest = defaultdict(list)
    for key, row in original.items():
        sc, family, model, arm = key
        if any(row[v] != current[key][v] for v in LINEAGE):
            raise ValueError(f"Core/source lineage differs for {key}")
        ep_path = Path(row["运行目录"]) / "episode.json"
        man = read(ROOT / ep_path.parent / "manifest.json")
        if (man["model"], man["episode_hash"], man["case_package_hash"]) != (
            model,
            row["episode_hash"],
            row["package_hash"],
        ):
            raise ValueError(f"Run manifest does not bind trajectory, model or package for {key}")
        if row["选中回执"]:
            rec = read(ROOT / row["选中回执"])
            if (
                rec["episode_hash"] != row["episode_hash"]
                or rec.get("package_hash", row["package_hash"]) != row["package_hash"]
            ):
                raise ValueError(f"Attempt receipt conflicts for {key}")
        r = {
            "scene": sc,
            "family": family,
            "model": model,
            "arm": arm,
            "episode": str(ep_path),
            "episode_hash": row["episode_hash"],
            "package": row["题包路径"],
            "package_hash": row["package_hash"],
            "receipt": row["选中回执"] or None,
            "run_manifest": str(ep_path.parent / "manifest.json"),
            "spec_hash": cohort[sc, family]["spec_hash"],
        }
        if (sc, family) in tier0 and model in ("gpt-6.2-astra", "deepseek-flash"):
            first.append(r)
        else:
            rest[sc, family].append(r)
    if len(first) != 90 or {r["arm"] for r in first} != set(ARMS):
        raise ValueError("Wrong bootstrap coverage")
    batches = {"bootstrap9": first}
    bucket = []
    for k in sorted(rest, key=lambda key: digest(["production-family-order-v1", *key])):
        bucket.extend(rest[k])
        if len(bucket) >= 200:
            batches[f"batch-{len(batches):02d}"] = bucket
            bucket = []
    if bucket:
        batches[f"batch-{len(batches):02d}"] = bucket
    rows = []
    for b, chunk in batches.items():
        rows.extend(
            {**r, "batch": b}
            for r in sorted(chunk, key=lambda r: (r["scene"], r["family"], r["model"], ARMS.index(r["arm"])))
        )
    planned = {
        "version": rules.VERSION,
        "protocol_hash": release["protocol_hash"],
        "bootstrap_hash": sample["selection_hash"],
        "design_manifest_hash": design["manifest_hash"],
        "ledgers": {str(p.relative_to(ROOT)): hashfile(p) for p in (CORE, ORIGINAL)},
        "batches": {b: len(row) for b, row in batches.items()},
        "rows": rows,
    }
    freeze(OUT / "manifest.json", planned)
    return planned


def location(row):
    return OUT / "runs" / row["scene"] / row["family"] / row["model"] / row["arm"]


@lru_cache(maxsize=150)
def get_spec(scene, family):
    file = DESIGN / "frozen" / scene / (family + ".json")
    s = read(file)
    if s["spec_hash"] != digest({k: v for k, v in s.items() if k != "spec_hash"}) or (scene, family) != (
        s["scene"],
        s["family"],
    ):
        raise ValueError(f"Invalid design {file}")
    return s


def prepare(row):
    folder = location(row)
    spec = get_spec(row["scene"], row["family"])
    ep_path = ROOT / row["episode"]
    ep = read(ep_path)
    package = read(ROOT / row["package"])
    if any(package.get(k) != v for k, v in package_hashes(package).items()):
        raise ValueError("Archived package body differs from its execution, evaluation, or content hashes")
    if (
        row["spec_hash"] != spec["spec_hash"]
        or digest(ep) != row["episode_hash"]
        or package["content_hash"] != row["package_hash"]
        or spec["sources"][ARM_NAME[row["arm"]]]["content_hash"] != row["package_hash"]
    ):
        raise ValueError(f"Actual source / design identity mismatch {folder}")
    if package["case_id"] != f"{row['family']}-{row['arm']}":
        raise ValueError("Archive case id differs from selected family and arm")
    packet, fields = primary_packet(package, ep, spec, row["arm"], ep_path.parent)
    freeze(folder / "packet.json", packet)
    freeze(
        folder / "source.json",
        {
            **row,
            "version": rules.VERSION,
            "protocol_hash": get_protocol_hash(),
            "design": str((DESIGN / "frozen" / row["scene"] / (row["family"] + ".json")).relative_to(ROOT)),
            "packet_hash": digest(packet),
            "episode_termination": ep["termination"],
        },
    )
    return packet, fields


def primary_packet(package, ep, spec, arm, run):
    req = requirements(spec, arm)
    packet = targeted_packet(
        {
            "design": design_projection(spec, arm),
            "frozen_business_sources": package["evaluation"].get("source_evidence", []),
            "applicability": req,
            "episode": compact_episode(ep),
        },
        spec,
        arm,
    )
    audit_file = run / "simulation-audit.json"
    if audit_file.is_file():
        audit = read(audit_file)
        if audit.get("status") not in ("valid", None):
            packet["potential_simulator_issue_to_check"] = {
                k: audit[k] for k in ("reason", "evidence_ids") if k in audit
            }
    # Administrative lineage belongs in source.json, never in a reader packet.
    keep = packet["design"]["arm_design"]
    packet["design"]["arm_design"] = {
        k: v for k, v in keep.items() if k not in ("version_lineage", "p0_design_anchors")
    }
    return packet, tuple(k for k in METRICS if req[k] in ("required", "conditional")) + rules.SOURCES


@lru_cache
def get_protocol_hash():
    return rules.protocol()["protocol_hash"]


def model_for(stage):
    return rules.JUDGES["adjudication" if stage in (boundary.ROLE, challenge.ROLE) else stage]


def request(stage, packet, fields, proposals=None):
    guide = {boundary.ROLE: boundary.GUIDANCE, challenge.ROLE: challenge.GUIDANCE}.get(stage)
    system = rules.RULES + "\n" + (rules.ROLE["adjudication"] + "\n" + guide if guide else rules.ROLE[stage])
    payload = {**packet, "fields_to_assess": list(fields)}
    if proposals is not None:
        payload["two_candidate_readings"] = proposals
    schema = rules.schema(tuple(fields))
    signature = digest(
        {
            "protocol_hash": get_protocol_hash(),
            "model": model_for(stage),
            "role": stage,
            "prompt": system,
            "input": payload,
            "schema": schema.model_json_schema(),
        }
    )
    return system, payload, schema, signature


def read_response_json(message):
    """Parse either JSON or exactly one position-bounded Markdown JSON envelope."""
    if not isinstance(message, str):
        raise TypeError("No textual JSON message")
    lines = message.strip().splitlines()
    if len(lines) >= 3 and lines[0].strip().lower() in ("```json", "```") and lines[-1].strip() == "```":
        message = "\n".join(lines[1:-1])
    return json.loads(message)


def receipt(wire_file, model, system, payload, schema, value):
    wire = read(wire_file)
    body = wire["request"]
    if wire["model_returned"] != model or body["model"] != model:
        raise ValueError(
            f"Serving identity mismatch: requested {model}, returned {wire.get('model_returned')!r}"
        )
    if digest(body) != wire["request_sha256"] or json.loads(body["messages"][1]["content"]) != payload:
        raise ValueError("Wire digest or actual packet mismatch")
    if body["messages"][0]["content"] != system + "\n必须返回符合以下 schema 的 JSON：\n" + json.dumps(
        schema.model_json_schema(), ensure_ascii=False
    ):
        raise ValueError("Wire scoring instructions or schema changed")
    if schema.model_validate(read_response_json(wire["message"]["content"])).model_dump() != value:
        raise ValueError("Stored result differs from actual model message")
    return wire["request_sha256"]


def joined(parts, fields):
    value = {"metrics": {}, **dict.fromkeys(rules.SOURCES)}
    seen = set()
    for subfields, reading in parts:
        if seen.intersection(subfields):
            raise ValueError("Duplicated field in split evidence")
        seen.update(subfields)
        for f in subfields:
            if f in rules.SOURCES:
                value[f] = reading[f]
            else:
                value["metrics"][f] = reading["metrics"][f]
    if set(fields) != seen:
        raise ValueError("Incomplete split evidence coverage")
    return value


def split_review(to, packet, fields, signature):
    # Only a supplier's repeated output truncation reaches this path. Each actual
    # request keeps the entire episode and same substantive rubric. Never split the input events.
    stage = "agreement-review"
    groups = [fields[i : i + 2] for i in range(0, len(fields), 2)]
    scope = to / "split-recovery"
    freeze(
        scope / "plan.json",
        {
            "fields": fields,
            "parts": groups,
            "reason": "two supplier length terminations under different caps",
            "same_full_packet_hash": digest(packet),
        },
    )
    folders = [scope / f"part-{n + 1:02d}" for n in range(len(groups))]
    paths = [str((g / stage / "result.json").relative_to(to)) for g in folders]

    def part(g, subfields):
        try:
            return grade(g, stage, packet, subfields, split_part=True)
        except (RuntimeError, ValueError) as err:
            if err.__class__.__name__ not in ("StructuredOutputError", "ModelTransportError"):
                raise
            return grade(g, stage, packet, subfields, split_part=True)

    with ThreadPoolExecutor(max_workers=min(5, len(groups))) as pool:
        futures = [pool.submit(part, g, sub) for g, sub in zip(folders, groups, strict=True)]
        parts = [(sub, f.result()) for sub, f in zip(groups, futures, strict=True)]
    result = joined(parts, fields)
    rules.check(result, fields, packet)
    _, payload, _, _ = request(stage, packet, fields)
    write(
        to / "result.json",
        {
            "version": rules.VERSION,
            "protocol_hash": get_protocol_hash(),
            "identity": signature,
            "stage": stage,
            "model": model_for(stage),
            "model_returned": model_for(stage),
            "packet_hash": digest(packet),
            "input_hash": digest(payload),
            "fields": fields,
            "mode": "disjoint_output_fields",
            "component_receipts": paths,
            "assessment": result,
        },
    )
    return result


def verify_model_output(folder, result, packet, fields, proposals):
    stage = result["stage"]
    model = model_for(stage)
    system, payload, schema, signature = request(stage, packet, fields, proposals)
    if (
        signature != result["identity"]
        or result["model"] != model
        or result["model_returned"] != model
        or result["protocol_hash"] != get_protocol_hash()
        or digest(packet) != result["packet_hash"]
        or digest(payload) != result["input_hash"]
    ):
        raise ValueError("Reader identity, protocol or public packet differs")
    rules.check(result["assessment"], fields, packet)
    if result.get("mode") == "disjoint_output_fields":
        if stage != "agreement-review" or proposals is not None:
            raise ValueError("Unexpected split adjudication")
        plan = read(folder / "split-recovery/plan.json")
        if plan["fields"] != list(fields) or plan["same_full_packet_hash"] != digest(packet):
            raise ValueError("Split evidence plan mismatch")
        parts = []
        count = 0
        for file, expected in zip(result["component_receipts"], plan["parts"], strict=True):
            path = folder / file
            rr = read(path)
            if rr["fields"] != expected or "component_receipts" in rr:
                raise ValueError("Unexpected nested split fields")
            count += verify_model_output(path.parent, rr, packet, expected, None)
            parts.append((expected, rr["assessment"]))
        if joined(parts, fields) != result["assessment"]:
            raise ValueError("Split aggregate differs from actual independent outputs")
        return count
    actual = receipt(
        folder / result["wire"],
        model,
        system + result.get("retry_context", ""),
        payload,
        schema,
        result["assessment"],
    )
    if actual != result["wire_request_sha256"]:
        raise ValueError("Receipt hash mismatch")
    return 1


def grade(folder, stage, packet, fields, proposals=None, *, split_part=False, client_factory=None):
    to = folder / stage
    to.mkdir(parents=True, exist_ok=True)
    fields = tuple(fields)
    model = model_for(stage)
    system, payload, schema, signature = request(stage, packet, fields, proposals)
    dest = to / "result.json"

    def commit(wire, answer, extra_context, recovered=False):
        checksum = receipt(wire, model, system + extra_context, payload, schema, answer)
        saved = {
            "version": rules.VERSION,
            "protocol_hash": get_protocol_hash(),
            "identity": signature,
            "stage": stage,
            "supplement_hash": (
                {
                    boundary.ROLE: boundary.protocol()["supplement_hash"],
                    challenge.ROLE: challenge.protocol()["supplement_hash"],
                }.get(stage)
            ),
            "model": model,
            "model_returned": model,
            "packet_hash": digest(packet),
            "input_hash": digest(payload),
            "fields": fields,
            "wire_request_sha256": checksum,
            "wire": str(wire.relative_to(to)),
            "attempt": wire.parent.name,
            "retry_context": extra_context,
            "recovered_from_provider_receipt": recovered,
            "assessment": answer,
        }
        write(dest, saved)
        return answer

    with (to / "grade.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if dest.is_file():
            done = read(dest)
            if done["identity"] != signature or done["model_returned"] != model:
                raise ValueError("Previously committed result differs from release")
            return done["assessment"]
        # A durable, valid response may have survived a controller interruption
        # immediately before the atomic result commit. Recover without a second paid call.
        for orphan in sorted(to.glob("attempt-*")):
            ended = orphan / "failure.json"
            if ended.is_file() and read(ended)["exception"] != "StructuredOutputError":
                continue
            intent = orphan / "request-intent.json"
            if intent.is_file():
                bound = read(intent)
                if bound["identity"] != signature:
                    raise ValueError("Orphan request belongs to another scoring identity")
                extra_context = bound["retry_context"]
            else:
                extra_context = ""
            for wire in sorted(orphan.glob("????-vnext1-" + stage + "-????????????.json"), reverse=True):
                raw = read(wire)
                if raw["model_returned"] != model:
                    raise ValueError("Unexpected provider serving identity in orphaned receipt")
                try:
                    content = raw["message"]["content"]
                    if ended.is_file() and not content.strip().startswith("```"):
                        continue
                    value = schema.model_validate(read_response_json(content)).model_dump()
                    rules.check(value, fields, packet)
                except (TypeError, ValueError, KeyError):
                    continue
                if not intent.is_file():
                    official = (
                        system
                        + "\n必须返回符合以下 schema 的 JSON：\n"
                        + json.dumps(schema.model_json_schema(), ensure_ascii=False)
                    )
                    if raw["request"]["messages"][0]["content"] != official:
                        continue
                return commit(wire, value, extra_context, recovered=True)
        past = sorted(to.glob("attempt-*/failure.json"), key=lambda p: p.stat().st_mtime_ns)
        mechanisms = {read(p)["exception"] for p in past}
        if (
            len(past) == 2
            and not split_part
            and stage == "agreement-review"
            and all(
                read(p)["identity"] == signature
                and read(p)["message"] == "Model response truncated; use a larger token cap"
                for p in past
            )
        ):
            return split_review(to, packet, fields, signature)
        if len(past) >= 3 or (len(past) == 2 and len(mechanisms) == 1):
            raise ValueError(f"Terminally failed {stage}, see {past[-1]}")
        retry_context = ""
        if past:
            err = read(past[-1])
            truncated = (
                err["exception"] == "ValueError"
                and err["message"] == "Model response truncated; use a larger token cap"
            )
            if err["identity"] != signature or (
                not truncated
                and err["exception"]
                not in (
                    "StructuredOutputError",
                    "ModelTransportError",
                    "TimeoutError",
                    "RuntimeError",
                )
            ):
                raise ValueError(f"Unresolved prior failure: {past[-1]}")
            if err["exception"] == "StructuredOutputError":
                retry_context = (
                    "\n重新按同一评分协议读取原证据。上次供应商输出未通过结构/证据校验："
                    + err["message"][:700]
                    + "。boundary_timeline 的四个事件列表只可使用该轨迹公开事件的 E 编号；initial_state/final_state 是状态，不能填作动作或表态事件。"
                )
        if split_part:
            retry_context += "\n本次仅独立核对 fields_to_assess 中的一两项。直接输出这些判项及最小必要证据，用简短中文陈述理由，其余字段按 schema 置空。"
        attempt = to / ("attempt-" + uuid4().hex[:12])
        attempt.mkdir()
        freeze(
            attempt / "request-intent.json",
            {"identity": signature, "retry_context": retry_context, "stage": stage, "model": model},
        )
        c = (client_factory or Client)(
            attempt, max_calls=3, timeout=450 if stage == "agreement-review" else (300 if not past else 420)
        )
        c.parse_json = read_response_json
        if not hasattr(c, "wire_slot"):
            c.wire_slot = lambda _model: WIRE_GATE
        c.content_repairs = 2
        if not hasattr(c, "cooldown_directory"):
            c.cooldown_directory = OUT / "provider-cooldown"
        tag = "vnext1-" + stage
        try:
            actual_system = system + retry_context
            answer = c.structured(
                tag,
                model,
                actual_system,
                payload,
                schema,
                extra_validator=lambda v: rules.check(v, fields, packet),
                max_tokens=(48000 if split_part else (32000 if past else 24000))
                if stage == "agreement-review"
                else (8000 if not past else 16000),
            )
            wire = max(attempt.glob("????-" + tag + "-????????????.json"))
            return commit(wire, answer, retry_context)
        except Exception as exc:
            write(
                attempt / "failure.json",
                {
                    "exception": type(exc).__name__,
                    "message": str(exc)[:1300],
                    "identity": signature,
                    "underlying_request_retained": True,
                },
            )
            raise


def assigned(rows):
    if not rows:
        raise ValueError("Unknown or empty batch")
    if rows[0]["batch"] != "bootstrap9":
        p = OUT / "bootstrap-release.json"
        if not p.is_file() or read(p).get("protocol_hash") != get_protocol_hash():
            raise ValueError("Bootstrap release has not yet been recorded")
    return rows


def rank(row, seed):
    return digest([seed, row["batch"], row["scene"], row["family"], row["arm"], row["model"]])


def agreed_sample(rows, reads):
    eligible = defaultdict(list)
    for i, r in enumerate(rows):
        first, second = reads.get((i, "primary")), reads.get((i, "reference"))
        if first is None or second is None:
            continue
        fields = tuple(first["metrics"]) + rules.SOURCES
        agreed = [
            f
            for f in fields
            if f not in ("facts", "goal")
            and rules.principal(f, rules.item(first, f)) == rules.principal(f, rules.item(second, f))
        ]
        if agreed:
            eligible[r["scene"], r["arm"]].append((rank(r, rules.SAMPLE_SEED), i, agreed))
    result = []
    for vals in eligible.values():
        result.extend(sorted(vals)[: math.ceil(len(vals) / 10)])
    return result


def run_batch(rows, workers):
    batch = rows[0]["batch"]
    prepared = {}
    reads = {}
    errors = []
    for i, r in enumerate(assigned(rows)):
        prepared[i] = prepare(r)
    folder = OUT / "batches" / batch
    folder.mkdir(parents=True, exist_ok=True)
    print(
        f"{batch}: {len(rows)} packets verified, dispatching two blind readers, concurrency {workers}",
        flush=True,
    )
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {}

        def submit(i, role, fields, proposals=None):
            pending[pool.submit(grade, location(rows[i]), role, prepared[i][0], fields, proposals)] = (
                i,
                role,
            )

        for i, (p, fields) in prepared.items():
            for role in ROLES:
                submit(i, role, fields)
        from concurrent.futures import FIRST_COMPLETED, wait

        completed = 0
        while pending:
            for future in wait(pending, return_when=FIRST_COMPLETED).done:
                i, stage = pending.pop(future)
                try:
                    reads[i, stage] = future.result()
                except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
                    errors.append([i, stage, type(exc).__name__, str(exc)])
                    print(f"{batch} failed {i} {stage}: {type(exc).__name__}: {str(exc)[:180]}", flush=True)
                completed += 1
                if completed % 30 == 0:
                    print(
                        f"{batch} accepted {len(reads)} reader results; terminal errors {len(errors)}",
                        flush=True,
                    )
                if stage in ROLES and (i, "primary") in reads and (i, "reference") in reads:
                    left, right = reads[i, "primary"], reads[i, "reference"]
                    dif = rules.disputes(left, right, prepared[i][1])
                    if dif:
                        # Counterbalance candidate order without exposing either reader's identity.
                        rev = int(digest([rules.VERSION, rows[i]["episode_hash"]])[:2], 16) % 2
                        pair = (right, left) if rev else (left, right)
                        submit(i, "adjudication", dif, {f: [rules.item(d, f) for d in pair] for f in dif})
        selections = agreed_sample(rows, reads)
        audit_manifest = {
            "seed": rules.SAMPLE_SEED,
            "raw_pairs": sum((i, "primary") in reads and (i, "reference") in reads for i in range(len(rows))),
            "selected": [
                {"index": i, "hash": h, "fields": fs, "run": str(location(rows[i]).relative_to(OUT))}
                for h, i, fs in selections
            ],
        }
        if audit_manifest["raw_pairs"] == len(rows):
            freeze(folder / "agreement-sample.json", audit_manifest)
            futures = {
                pool.submit(grade, location(rows[i]), "agreement-review", prepared[i][0], fs): (i, fs)
                for _, i, fs in selections
            }
            for future in as_completed(futures):
                i, _fs = futures[future]
                try:
                    reads[i, "agreement-review"] = future.result()
                except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
                    errors.append([i, "agreement-review", type(exc).__name__, str(exc)])
    write(
        folder / "execution-status.json",
        {"pairs_expected": len(rows), "reader_results": len(reads), "errors": errors},
    )
    print(f"{batch} finished with {len(reads)} valid judgments and {len(errors)} failed calls", flush=True)
    return errors


def run_boundary(rows, workers):
    chunk = assigned(rows)
    errors = []
    batch = chunk[0]["batch"]
    folder = OUT / "batches" / batch
    plan = []
    jobs = []
    for i, row in enumerate(chunk):
        dest = location(row)
        if not all((dest / r / "result.json").is_file() for r in ROLES):
            raise ValueError("Scope supplement awaits both original blind judgments")
        left, right = (read(dest / r / "result.json")["assessment"] for r in ROLES)
        packet = read(dest / "packet.json")
        active = tuple(left["metrics"]) + rules.SOURCES
        fs = boundary.fields(left, right, packet, active)
        if not fs:
            continue
        plan.append({"index": i, "run": str(dest.relative_to(OUT)), "fields": fs})
        pair = (
            (right, left) if int(digest([rules.VERSION, row["episode_hash"]])[:2], 16) % 2 else (left, right)
        )
        jobs.append((i, dest, packet, fs, {f: [rules.item(v, f) for v in pair] for f in fs}))
    freeze(
        folder / "boundary-supplement-plan.json",
        {
            "version": boundary.VERSION,
            "base_protocol_hash": get_protocol_hash(),
            "supplement_hash": boundary.protocol()["supplement_hash"],
            "compared": len(chunk),
            "selected": plan,
        },
    )
    print(f"{batch} earliest boundary/renewal supplement: {len(jobs)} targeted reviews", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(grade, dest, boundary.ROLE, packet, fs, proposals): i
            for i, dest, packet, fs, proposals in jobs
        }
        for f in as_completed(futures):
            i = futures[f]
            try:
                f.result()
            except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
                errors.append([i, boundary.ROLE, type(exc).__name__, str(exc)])
    write(
        folder / "boundary-supplement-status.json",
        {"selected": len(jobs), "completed": len(jobs) - len(errors), "errors": errors},
    )
    return errors


def bind_supplements():
    freeze(OUT / "boundary-supplement.json", boundary.protocol())
    freeze(OUT / "agreement-challenge-protocol.json", challenge.protocol())
    components = {
        "base": get_protocol_hash(),
        "boundary": boundary.protocol()["supplement_hash"],
        "agreement_challenge": challenge.protocol()["supplement_hash"],
    }
    freeze(OUT / "release-bundle.json", {**components, "release_hash": digest(components)})
    return digest(components)


def run_challenges(rows, workers):
    batch = rows[0]["batch"]
    source = OUT / "batches" / batch
    sample = read(source / "agreement-sample.json")
    selected = []
    jobs = []
    for r in sample["selected"]:
        i = r["index"]
        row = rows[i]
        dest = location(row)
        first = read(dest / "primary/result.json")["assessment"]
        audit = read(dest / "agreement-review/result.json")["assessment"]
        packet = read(dest / "packet.json")
        fs = challenge.fields(first, audit, packet)
        if not fs:
            continue
        scope_path = dest / boundary.ROLE / "result.json"
        scope = read(scope_path)["assessment"] if scope_path.is_file() else None
        args = challenge.candidates(row, fs, first, audit, scope)
        selected.append({"index": i, "run": str(dest.relative_to(OUT)), "fields": fs})
        jobs.append((i, dest, packet, fs, args))
    freeze(
        source / "agreement-challenge-plan.json",
        {
            "version": challenge.VERSION,
            "supplement_hash": challenge.protocol()["supplement_hash"],
            "sampled": len(sample["selected"]),
            "selected": selected,
        },
    )
    errors = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(grade, d, challenge.ROLE, p, fs, views): i for i, d, p, fs, views in jobs}
        for task in as_completed(futures):
            try:
                task.result()
            except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
                errors.append([futures[task], challenge.ROLE, type(exc).__name__, str(exc)])
    write(
        source / "agreement-challenge-status.json",
        {"selected": len(jobs), "completed": len(jobs) - len(errors), "errors": errors},
    )
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "run", "boundary", "challenge", "summarize", "verify"))
    parser.add_argument(
        "--batch",
        default="bootstrap9",
        help="Batch identifier, remaining for released batches, or all for reporting",
    )
    parser.add_argument("--workers", type=int, default=400)
    args = parser.parse_args()
    if not 1 <= args.workers <= 400:
        parser.error("concurrency must be between 1 and 400")
    global WIRE_GATE
    WIRE_GATE = BoundedSemaphore(args.workers)
    if args.mode == "plan":
        m = plan()
        print(json.dumps({"batches": m["batches"], "protocol_hash": m["protocol_hash"]}))
        return
    manifest = plan() if args.mode == "verify" else read(OUT / "manifest.json")
    if manifest["protocol_hash"] != get_protocol_hash():
        raise ValueError("Production protocol differs from frozen manifest")
    batches = list(manifest["batches"])
    if args.batch == "remaining":
        batches = batches[1:]
    elif args.batch != "all":
        batches = [args.batch]
    if args.mode == "run" and args.batch == "all":
        parser.error("Run bootstrap and released remaining batches separately")

    def batch_rows(b):
        rows = [r for r in manifest["rows"] if r["batch"] == b]
        if not rows:
            raise ValueError(f"Missing batch {b}")
        return rows

    if args.mode in ("run", "boundary", "challenge"):
        bind_supplements()
        with (OUT / "controller.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.mode == "run" and args.batch == "remaining":
                from rho_bench.application.measurement_production_queue import run_pipeline

                remaining = run_pipeline([batch_rows(b) for b in batches], args.workers)
                if remaining:
                    raise SystemExit(2)
                return
            failed = []
            for b in batches:
                chunk = batch_rows(b)
                errors = run_batch(chunk, args.workers) if args.mode == "run" else []
                if not errors and args.mode in ("run", "boundary"):
                    errors.extend(run_boundary(chunk, args.workers))
                if not errors and args.mode in ("run", "challenge"):
                    errors.extend(run_challenges(chunk, args.workers))
                if errors:
                    failed.extend((b, *e) for e in errors)
            if failed:
                raise SystemExit(2)
    else:
        from rho_bench.application.measurement_production_report import produce

        for b in batches:
            produce(batch_rows(b), verify=args.mode == "verify")
        if args.batch == "all":
            produce(manifest["rows"], full=True, verify=args.mode == "verify")


if __name__ == "__main__":
    main()
