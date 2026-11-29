"""Authoring envelope for source-defined V4.1 database seeds.

The database contract remains a separate source document, not JSON Schema.
Row semantics and defaults are enforced by each scene's initializer.
"""

from copy import deepcopy


def fixture_contract(assets, required_bindings):
    tables = assets["schema"]["tables"]
    seed_tables = {
        name: {"type": "array", "items": {"type": "object"}}
        for name in tables
        if name not in {"product", "activity"}
    }
    if assets["version"] == "coding-v41-assets-1":
        seed_tables = {
            "customer_profile": {"type": "object"},
            "booking": {"type": "array", "items": {"type": "object"}},
            "session_seats": {
                "type": "object",
                "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 8},
            },
        }
    return {
        "schema": {
            "type": "object",
            "properties": {
                "bindings": {
                    "type": "object",
                    "properties": {name: {"type": "string", "minLength": 1} for name in required_bindings},
                    "required": list(required_bindings),
                    "additionalProperties": True,
                },
                "db_seed": {"type": "object", "properties": seed_tables, "additionalProperties": False},
                "tool_faults": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["bindings", "db_seed"],
            "additionalProperties": False,
        },
        "database_schema": deepcopy(assets["schema"]),
        "initialization": deepcopy(assets["initialization"]),
        "business_time_schema": {
            "type": "string",
            "minLength": 1,
            "description": "Asia/Shanghai business time, YYYY-MM-DD HH:MM",
        },
    }
