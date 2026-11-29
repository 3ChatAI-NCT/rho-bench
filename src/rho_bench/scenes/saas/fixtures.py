"""Deterministic SaaS initial tables; semantic applicability stays with authors/reviewers."""

from copy import deepcopy
from datetime import datetime
import re
from jsonschema import Draft202012Validator


def local_time(value):
    now = datetime.fromisoformat(value)
    if now.tzinfo is not None:
        raise ValueError("SaaS business timestamps are local without timezone offsets")
    return now


def contract(assets):
    from .reference_contract import properties

    lead = assets["initialization"]["tables"]["tables"]["lead"]
    fields = {k: {} for k in lead["fields"]}
    fields.update(
        lead_id={"type": "string"},
        mobile={"type": "string", "pattern": "^1990000[0-9]{4}$"},
        lead_level={"enum": ["A", "B"]},
        lead_status={"const": "进行中"},
        created_at={"type": "string"},
    )
    schema = {
        "type": "object",
        "properties": {
            "customer_id": {"type": "string", "minLength": 1},
            "lead": {
                "type": "array",
                "maxItems": 1,
                "items": {
                    "type": "object",
                    "properties": fields,
                    "required": ["lead_id", "mobile", "lead_level", "lead_status", "created_at"],
                    "additionalProperties": False,
                },
            },
            "tool_faults": {
                "type": "array",
                "maxItems": 1,
                "items": {
                    "type": "object",
                    "properties": {"tool": {"const": "submit_lead"}, "result": {"const": "error"}},
                    "required": ["tool", "result"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["customer_id"],
        "additionalProperties": False,
    }
    return {
        "schema": schema,
        "case_properties": properties(assets),
        "business_time_schema": {
            "type": "string",
            "pattern": r"^2026-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?$",
            "description": "SaaS V4 本地时间，无时区后缀；范围 2026-09-15 至 2026-11-15。",
        },
        "instructions": "只提供首次咨询 customer_id，可选一条已有进行中线索和 submit_lead/error 故障；其余档案字段由程序填默认值。最终状态为 customer_profile/lead/followup/transfer 四个数组。客户信息不能预置。",
    }


def build_initial(fixtures, assets, business_time):
    Draft202012Validator(contract(assets)["schema"]).validate(fixtures)
    now = local_time(business_time)
    if not datetime(2026, 9, 15) <= now <= datetime(2026, 11, 15, 23, 59, 59):
        raise ValueError("Business time outside SaaS V4 window")
    tables = assets["initialization"]["tables"]["tables"]
    profile = deepcopy(tables["customer_profile"]["defaults"])
    profile["customer_id"] = fixtures["customer_id"]
    leads = []
    for original in fixtures.get("lead", []):
        created = local_time(original["created_at"])
        if not datetime(2026, 6, 1) <= created < now:
            raise ValueError("Existing lead timestamp outside allowed history")
        if not re.fullmatch("LD" + created.strftime("%Y%m%d") + "[0-9]{3}", original["lead_id"]):
            raise ValueError("Existing lead ID date differs from created_at")
        row = {k: None for k in tables["lead"]["fields"]}
        row["focus"] = []
        row.update(deepcopy(original))
        leads.append(row)
    return {"customer_profile": [profile], "lead": leads, "followup": [], "transfer": []}
