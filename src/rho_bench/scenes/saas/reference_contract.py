"""Source-specific reference execution fields for author submissions."""

from copy import deepcopy


def properties(assets):
    calls = []
    for name, tool in assets["tools"].items():
        calls.append(
            {
                "type": "object",
                "properties": {
                    "tool": {"const": name},
                    "arguments": deepcopy(tool["api_definition"]["input_schema"]),
                    "expected_status": {"enum": ["success", "duplicate", "error", "invalid_param"]},
                },
                "required": ["tool", "arguments", "expected_status"],
                "additionalProperties": False,
            }
        )
    scalar = {"type": ["string", "number", "boolean", "null"]}
    value = {
        "anyOf": [
            scalar,
            {"type": "array", "items": scalar},
            {
                "type": "object",
                "properties": {
                    "op": {"const": "语义要点"},
                    "points": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                },
                "required": ["op", "points"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {"op": {"const": "集合等于"}, "value": {"type": "array", "items": scalar}},
                "required": ["op", "value"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {
                    "op": {"const": "任一"},
                    "value": {
                        "type": "array",
                        "items": {"anyOf": [scalar, {"type": "array", "items": scalar}]},
                    },
                },
                "required": ["op", "value"],
                "additionalProperties": False,
            },
            {
                "type": "object",
                "properties": {"op": {"const": "为空"}},
                "required": ["op"],
                "additionalProperties": False,
            },
        ]
    }
    tables = {}
    excluded = {
        "lead": {"customer_id", "lead_status"},
        "followup": {"customer_id"},
        "transfer": {"customer_id"},
    }
    for name, t in assets["initialization"]["tables"]["tables"].items():
        fields = {
            f: deepcopy(value)
            for f in t["fields"]
            if f not in set(t.get("ignore", [])) | {t["key"]} | excluded.get(name, set())
        }
        row = {"type": "object", "properties": fields, "additionalProperties": False}
        added_row = deepcopy(row)
        mandatory = {
            "lead": ["mobile", "lead_level", "visitor_type"],
            "followup": ["followup_time", "material"],
            "transfer": ["reason", "summary"],
        }
        if name in mandatory:
            added_row["required"] = mandatory[name]
        tables[name] = {
            "type": "object",
            "properties": {
                "added": {"type": "array", "items": added_row, "maxItems": 1},
                "changed": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"key": {"type": "string"}, "fields": row},
                        "required": ["key", "fields"],
                        "additionalProperties": False,
                    },
                },
            },
            "additionalProperties": False,
        }
    return {
        "reference_calls": {"type": "array", "items": {"oneOf": calls}},
        "expect_db": {"type": "object", "properties": tables, "additionalProperties": False},
        "expect_outcome": {"enum": ["正确转交", "正确不转化", "达成转化", "留住机会"]},
    }
