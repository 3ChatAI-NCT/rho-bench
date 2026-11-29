"""Record evidence-bound LLM judgments for reference replay text, without guessing meaning."""

from copy import deepcopy


def review_schema(base, replay):
    schema = deepcopy(base)
    paths = [c["path"] for c in replay.get("comparison", {}).get("semantic_checks", [])]
    if not paths:
        return schema
    if len(paths) != len(set(paths)):
        raise ValueError("Duplicate reference semantic evidence paths")
    schema["properties"]["reference_semantics"] = {
        "type": "array",
        "minItems": len(paths),
        "maxItems": len(paths),
        "items": {
            "type": "object",
            "properties": {
                "path": {"enum": paths},
                "status": {"enum": ["pass", "fail", "unknown"]},
                "reason": {"type": "string", "minLength": 1},
            },
            "required": ["path", "status", "reason"],
            "additionalProperties": False,
        },
    }
    schema["required"].append("reference_semantics")
    return schema


def validate_review(value, replay):
    expected = {c["path"] for c in replay.get("comparison", {}).get("semantic_checks", [])}
    rows = value.get("reference_semantics", [])
    actual = [r["path"] for r in rows]
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise ValueError("Reference semantic review must cover each observed path exactly once")
    if any(r["status"] != "pass" for r in rows) and value["verdict"] == "no_blockers":
        raise ValueError("Unresolved reference semantics cannot declare no blockers")
    blocking = any(f["severity"] == "blocking" for f in value.get("findings", []))
    if value["verdict"] == "no_blockers" and blocking:
        raise ValueError("No-blockers verdict contradicts blocking findings")
    if value["verdict"] == "issues" and not blocking and all(r["status"] == "pass" for r in rows):
        raise ValueError(
            "Issues verdict requires an actual blocking finding or unresolved reference semantics; suggestions alone do not block. Reassess the verdict or severity from evidence, never invent a blocker to satisfy the schema."
        )
    return {
        "replay_identity": replay["identity"],
        "status": "pass" if all(r["status"] == "pass" for r in rows) else "needs_attention",
        "checks": deepcopy(rows),
        "evidence": deepcopy(replay.get("comparison", {}).get("semantic_checks", [])),
        "scope": "independent LLM review of actual reference values against authored semantic points",
    }
