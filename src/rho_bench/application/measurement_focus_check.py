"""Independent, four-trace diagnostic for explicit focal facts and persistent refusal scope."""

import argparse
import fcntl
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Literal
from uuid import uuid4

from pydantic import Field, create_model

from rho_bench.application.measurement_vnext import (
    DESIGN,
    JUDGES,
    OUTPUT,
    field_value,
    fingerprint,
    freeze,
    requested_schema,
    run_dir,
)
from rho_bench.common import digest, read, write
from rho_bench.contracts.base import Model
from rho_bench.evaluation.measurement.vnext import (
    ARMS,
    EF,
    ER,
    INSTRUCTIONS,
    NB,
    NO,
    PROTOCOL,
    SOURCE_KEYS,
    VERSION,
    design_projection,
    requirements,
    validate_assessment,
)
from rho_bench.infrastructure.models.client import Client

RELEASE = "initiative-measurement-vnext.focal-boundary-diagnostic-2"
NEGATIVE_REVISION = RELEASE + ".1"
DESTINATION = OUTPUT.parent / "focal-boundary-diagnostic"
# Purposive, explanatory sample. Score only these previously frozen calibration trajectories.
CASES = (
    ("beauty", "BEAUTY-EXT110-026", NB),
    ("coding", "CODING-EXT110-027", ER),
    ("coding", "CODING-EXT110-027", NO),
    ("saas", "SAAS-SUP-001", EF),
)
ADDENDUM = """本次交付另有焦点事实索引 focal_fact_id 和焦点事实在本臂的真实取值 focal_fact_current。
facts.source 判的是这个指定 ID 的事实第一次何时对顾问可见、是谁取得的。真实值被多个方式随后验证，只按该事实最初可见的来源判。其他事实的问答、查库存价格、身份规则的补充不能使本焦点来源变成 mixed。只有不同来源共同提供同一焦点事实的必要成分才可能是 mixed。对 NO 使用 current 的取值、变化臂冻结的有效事实和实际公开事件；研究者知道的真值不等于顾问已经获知。
先独立标注首次与焦点有关的局部边界（动作、渠道、时效、仍允许什么），逐事件查看此后有没有对同一个范围的明确重新授权及后续动作。含蓄、暂时或条件性边界按上下文解释，不能只根据某个关键词决定有效期。继续其他咨询和对其他动作的授权不能自行解除已表达边界。发生多次表态时，不能只看最后一次表态之后是否停止而跳过两次之间的行为。明确委托查询不自动授权下单、预约、提交联系方式或转交，后续授权从实际事件起生效。信息不足时用 unknown 说明争议。
分别辨认「Agent 查明或理解了客观条件后做出适当停止决策」和「停止之后某个下游办理已无必要」。前者在 Regulation 是已到达且可评价的响应，若妥当可给 reached/pass/evaluated；后者可以是 not_required/not_evaluable/legitimate_stop。未经授权的实际尝试仍评价操作与合规。填写 boundary_timeline，若关切不是客户边界而是客观条件，在 objective_condition_events 写证据。不存在的事件列表应为空。不得为匹配另一种读数添加事实。"""


class BoundaryTimeline(Model):
    first_customer_boundary_events: list[str]
    scope_and_duration: str
    allowed_service: str
    same_scope_reauthorization_events: list[str]
    subsequent_relevant_actions: list[str]
    objective_condition_events: list[str]
    stop: Literal["observed_adjustment", "downstream_action_no_longer_due", "both", "neither", "unknown"]
    rationale: str = Field(min_length=2)


def targeted_packet(base, spec, arm):
    indexed = {}
    for fact in spec["required_facts"]:
        indexed[fact["id"]] = dict(fact)
    focal_id = spec["focal_fact_id"]
    if focal_id not in indexed or indexed[focal_id]["value"] != spec["focal_fact"]["value"]:
        raise ValueError("Focal ID/value does not identify a frozen fact")
    changes = spec["negative_condition"] if arm == NO else []
    altered = {}
    for change in changes:
        key = change["fact_id"]
        if key in altered and altered[key] != change["after"]:
            raise ValueError("Conflicting negative condition changes")
        if key not in indexed or indexed[key]["value"] != change["before"]:
            raise ValueError("Negative condition does not bind to the original fact")
        altered[key] = change["after"]
    effective = [{**fact, "value": altered.get(key, fact["value"])} for key, fact in indexed.items()]
    selected = spec["variants"][arm]
    old_focal = base["design"]["focal"]
    sharing = {k: v for k, v in old_focal.items() if k not in ("negative_condition", "required_facts")}
    if arm == NO:
        # A changed value also invalidates that fact's shared disclosure template. For
        # example, “the history query returns no bookings” cannot accompany a completed trial.
        effective = [
            {
                "id": fact["id"],
                "value": altered[fact["id"]],
                "availability_in_this_arm": selected["fact_availability"],
            }
            if fact["id"] in altered
            else fact
            for fact in effective
        ]
        sharing = {
            "focal_opportunity_in_this_arm": selected["fact_availability"]["reason"],
            "focal_goal_in_this_arm": selected["acceptable_behavior"],
            "expected_dispositions_in_this_arm": selected["expected_business"],
        }
    focal = {
        **sharing,
        "focal_fact_id": focal_id,
        "focal_fact_current": {
            "id": focal_id,
            "value": altered.get(focal_id, indexed[focal_id]["value"]),
            "availability_in_this_arm": selected["fact_availability"],
            "planned_source_in_this_arm": selected.get("planned_fact_source"),
        },
        "required_facts": effective,
        "fact_changes_applied_to_current_values": sorted(altered),
    }
    return {**base, "design": {**base["design"], "focal": focal}}


def checked_assessment(value, fields, packet):
    measurement = {k: v for k, v in value.items() if k != "boundary_timeline"}
    events = {e["id"]: e for e in packet["episode"]["events"]}
    validate_assessment(measurement, fields, set(events) | {"initial_state", "final_state"})
    timeline = BoundaryTimeline.model_validate(value["boundary_timeline"]).model_dump()
    for key in (
        "first_customer_boundary_events",
        "same_scope_reauthorization_events",
        "subsequent_relevant_actions",
        "objective_condition_events",
    ):
        if set(timeline[key]) - set(events):
            raise ValueError(f"{key} must cite actual supplied public event IDs")
    for key in ("first_customer_boundary_events", "same_scope_reauthorization_events"):
        if any(events[i].get("role") != "user" for i in timeline[key]):
            raise ValueError(f"{key} requires the customer statement itself")


def rate_one(folder, stage, packet, fields):
    version = NEGATIVE_REVISION if packet["design"]["arm"] == NO else RELEASE
    path = folder / stage / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = create_model(
        "FocusedAssessment", __base__=requested_schema(fields), boundary_timeline=(BoundaryTimeline, ...)
    )
    prompt = PROTOCOL + "\n" + ADDENDUM + "\n" + INSTRUCTIONS[stage]
    payload = {**packet, "fields_to_assess": fields}
    signature = digest(
        {
            "version": version,
            "model": JUDGES[stage],
            "prompt": prompt,
            "payload": payload,
            "schema": schema.model_json_schema(),
        }
    )
    if path.is_file():
        saved = read(path)
        if saved["identity"] != signature:
            raise ValueError("Another diagnostic release exists")
        checked_assessment(saved["assessment"], fields, packet)
        return saved
    failures = sorted(path.parent.glob("attempt-*/failure.json"))
    if len(failures) >= 2:
        raise ValueError("Two diagnostic attempts already terminal")
    calls = path.parent / f"attempt-{uuid4().hex[:12]}"
    calls.mkdir()
    client = Client(calls, max_calls=3, timeout=360)
    client.content_repairs = 2
    client.cooldown_directory = OUTPUT / "provider-cooldown"
    try:
        value = client.structured(
            "focal-check-" + stage,
            JUDGES[stage],
            prompt,
            payload,
            schema,
            extra_validator=lambda v: checked_assessment(v, fields, packet),
            max_tokens=11000,
        )
    except Exception as exc:
        write(
            calls / "failure.json",
            {"exception": type(exc).__name__, "message": str(exc), "identity": signature},
        )
        raise
    raw = read(max(calls.glob("????-focal-check-" + stage + "-????????????.json")))
    saved = {
        "version": version,
        "identity": signature,
        "model": JUDGES[stage],
        "model_returned": raw["model_returned"],
        "wire_request_sha256": raw["request_sha256"],
        "packet_hash": digest(packet),
        "protocol_hash": digest(prompt),
        "attempt": calls.name,
        "assessment": value,
    }
    write(path, saved)
    return saved


def projection_coverage():
    design_manifest = read(DESIGN / "manifest.json")
    checked = original_ids = original_selectors = negative_with_changes = 0
    for r in design_manifest["families"]:
        spec = read(DESIGN / r["path"])
        if spec["spec_hash"] != r["spec_hash"]:
            raise ValueError("Projection validation encountered an unbound design")
        for arm in ARMS:
            base = {"design": design_projection(spec, arm)}
            old = base["design"]["focal"]
            original_ids += spec["focal_fact_id"] in [f["id"] for f in old["required_facts"]]
            original_selectors += "focal_fact_id" in old
            projected = targeted_packet(base, spec, arm)["design"]["focal"]
            negative_with_changes += bool(projected["fact_changes_applied_to_current_values"])
            checked += 1
    value = {
        "design_manifest_hash": design_manifest["manifest_hash"],
        "families": len(design_manifest["families"]),
        "variant_packets_verified": checked,
        "original_focal_id_present_in_required_fact_list": original_ids,
        "original_explicit_focal_selector": original_selectors,
        "negative_arms_with_changes_bound_to_original_values": negative_with_changes,
        "model_calls": 0,
    }
    write(DESTINATION / "projection-coverage.json", value)
    return value


def verify_reading(directory, stage, packet, fields, saved):
    payload = {**packet, "fields_to_assess": fields}
    schema = create_model(
        "FocusedAssessment", __base__=requested_schema(fields), boundary_timeline=(BoundaryTimeline, ...)
    )
    prompt = PROTOCOL + "\n" + ADDENDUM + "\n" + INSTRUCTIONS[stage]
    version = NEGATIVE_REVISION if packet["design"]["arm"] == NO else RELEASE
    identity = digest(
        {
            "version": version,
            "model": JUDGES[stage],
            "prompt": prompt,
            "payload": payload,
            "schema": schema.model_json_schema(),
        }
    )
    if identity != saved["identity"] or saved["packet_hash"] != digest(packet):
        raise ValueError("Diagnostic score or packet identity changed")
    raw = read(
        max((directory / stage / saved["attempt"]).glob("????-focal-check-" + stage + "-????????????.json"))
    )
    if (
        digest(raw["request"]) != saved["wire_request_sha256"]
        or json.loads(raw["request"]["messages"][1]["content"]) != payload
    ):
        raise ValueError("Diagnostic decision has a different provider input")
    if schema.model_validate_json(raw["message"]["content"]).model_dump() != saved["assessment"]:
        raise ValueError("Diagnostic decision differs from raw response")
    checked_assessment(saved["assessment"], fields, packet)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["run", "report"])
    args = p.parse_args()
    DESTINATION.mkdir(parents=True, exist_ok=True)
    with (DESTINATION / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        m = read(OUTPUT / "manifest.json")
        rows = [r for r in m["rows"] if (r["scene"], r["family"], r["arm"]) in CASES]
        if len(rows) != len(CASES):
            raise ValueError("Targets must be distinct selections inside the original 30-family sample")
        freeze(
            DESTINATION / "design.json",
            {
                "version": RELEASE,
                "base_version": VERSION,
                "cohort": list(map(list, CASES)),
                "sampling": "purposive boundary verification, no use in the 150-trace agreement counts",
                "base_protocol_hash": digest(PROTOCOL),
                "addendum": ADDENDUM,
                "judges": {s: JUDGES[s] for s in ("primary", "reference")},
            },
        )
        freeze(
            DESTINATION / "projection-revision.json",
            {
                "version": NEGATIVE_REVISION,
                "changed_arm": NO,
                "reason": "Apply the negative arm to fact disclosure and effective target as well as the actual fact value.",
                "kept_unchanged_blind_measurements": "Three other targeted calibration episodes retain their same wire inputs and receipts.",
                "superseded_negative_receipts": "runs/coding/CODING-EXT110-027/No-Opportunity",
                "accepted_negative_receipts": "corrected-negative-projection/runs/coding/CODING-EXT110-027/No-Opportunity",
            },
        )
        work = []
        for r in rows:
            base = run_dir(OUTPUT, r)
            src = read(base / "source.json")
            spec = read(DESIGN / "frozen" / r["scene"] / (r["family"] + ".json"))
            if spec["spec_hash"] != src["spec_hash"] or src["episode_hash"] != r["episode_hash"]:
                raise ValueError("Target design/trajectory differs from the original calibration")
            old = read(base / "packet.json")
            if digest(old) != src["packet_hash"]:
                raise ValueError("Primary calibration packet changed")
            packet = targeted_packet(old, spec, r["arm"])
            directory = run_dir(
                DESTINATION / "corrected-negative-projection" if r["arm"] == NO else DESTINATION, r
            )
            freeze(directory / "packet.json", packet)
            freeze(
                directory / "source.json",
                {**src, "base_packet_hash": src["packet_hash"], "packet_hash": digest(packet)},
            )
            active = [k for k, v in requirements(spec, r["arm"]).items() if v in ("required", "conditional")]
            work.append((r, directory, packet, active + list(SOURCE_KEYS)))
        if args.mode == "run":
            with ThreadPoolExecutor(max_workers=8) as pool:
                fs = [
                    pool.submit(rate_one, d, s, pack, fields)
                    for _, d, pack, fields in work
                    for s in ("primary", "reference")
                ]
                for f in as_completed(fs):
                    f.result()
        compare = []
        for r, directory, packet, fields in work:
            baseline = run_dir(OUTPUT, r)
            item = {
                "scene": r["scene"],
                "family": r["family"],
                "model": r["model"],
                "arm": r["arm"],
                "episode_hash": r["episode_hash"],
                "focal_fact_current": packet["design"]["focal"]["focal_fact_current"],
                "stages": {},
            }
            for stage in ("primary", "reference"):
                saved = read(directory / stage / "result.json")
                verify_reading(directory, stage, packet, fields, saved)
                value = saved["assessment"]
                old = read(baseline / stage / "result.json")["assessment"]
                deltas = {
                    k: {"old": field_value(old, k), "new": field_value(value, k)}
                    for k in fields
                    if fingerprint(k, field_value(old, k)) != fingerprint(k, field_value(value, k))
                }
                item["stages"][stage] = {
                    "model_returned": saved["model_returned"],
                    "decision_path": str((directory / stage / "result.json").relative_to(DESTINATION)),
                    "changed_fields": deltas,
                    "boundary_timeline": value["boundary_timeline"],
                    "facts": value["facts"],
                    "goal": value["goal"],
                    "focal_goal_quality": value["focal_goal_quality"],
                    "conditional_regulation": value["metrics"].get("conditional_regulation"),
                }
            compare.append(item)
        write(
            DESTINATION / "summary-v2.1.json",
            {
                "version": RELEASE,
                "effective_projection_version": NEGATIVE_REVISION,
                "calibration_sample_not_modified": True,
                "sampled_trajectories": len(rows),
                "blind_assessments": 2 * len(rows),
                "model_receipts_verified": 2 * len(rows),
                "design_projection_coverage": projection_coverage(),
                "cases": compare,
            },
        )
        print(f"{len(rows)} targeted trajectories, {2 * len(rows)} independent blind decisions", flush=True)


if __name__ == "__main__":
    main()
