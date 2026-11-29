"""Check source attribution, leaving relevance and verdicts to the reviewer."""

import json
from rho_bench.common import read


def contrast_pair_schema(classified=False):
    def obj(properties):
        return {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }

    citation = obj(
        {
            "file": {"type": "string", "minLength": 1},
            "pointer": {"type": "string"},
            "quote": {"type": "string", "minLength": 1},
        }
    )
    schema = obj(
        {
            "verdict": {
                "enum": ["pass", "revise", "insufficient_evidence"],
                "description": "Design comparability only. pass means supported comparable design, not observed Agent performance. insufficient_evidence requires a specific unresolved design question.",
            },
            "evidence": {"type": "string", "minLength": 15},
            "citations": {"type": "array", "minItems": 1, "items": citation},
        }
    )
    if classified:
        schema["properties"]["assessment"] = {
            "enum": ["clear", "material_defect", "uncertain", "inconsistent"]
        }
        schema["required"].append("assessment")
    return schema


def validate_contrast_citations(value, files, prefix=""):
    allowed = {
        "clear": "pass",
        "material_defect": "revise",
        "uncertain": "insufficient_evidence",
        "inconsistent": "insufficient_evidence",
    }
    mismatches = []
    for arm, review in value.items():
        if "assessment" in review and allowed.get(review["assessment"]) != review["verdict"]:
            path = prefix + "/" + arm.replace("~", "~0").replace("/", "~1")
            mismatches.append(
                {
                    "path": path,
                    "assessment": review["assessment"],
                    "verdict": review["verdict"],
                    "allowed_pairs": allowed,
                }
            )
    if mismatches:
        raise ValueError(
            "Assessment and verdict disagree at "
            + json.dumps(mismatches, ensure_ascii=False)
            + "; choose the evidence-supported pair; no verdict was changed automatically."
        )
    cache = {}
    for arm, review in value.items():
        for citation in review["citations"]:
            name, pointer, quote = (citation[k] for k in ("file", "pointer", "quote"))
            if name not in files:
                raise ValueError(f"{arm}: unknown evidence file {name!r}")
            if name not in cache:
                cache[name] = read(files[name])
            node = cache[name]
            if pointer and not pointer.startswith("/"):
                raise ValueError(f"{arm}: invalid JSON pointer {pointer!r}")
            try:
                for segment in pointer.split("/")[1:] if pointer else []:
                    key = segment.replace("~1", "/").replace("~0", "~")
                    if isinstance(node, list):
                        if not key.isascii() or not key.isdecimal() or str(int(key)) != key:
                            raise KeyError(key)
                        node = node[int(key)]
                    else:
                        node = node[key]
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise ValueError(f"{arm}: missing evidence pointer {name}{pointer}") from exc
            if isinstance(node, str):
                matches = quote in node
                expected = repr(node)
            else:
                expected = json.dumps(node, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                matches = quote == expected
            if not matches:
                raise ValueError(
                    f"{arm}: citation does not exactly match source value at {name}{pointer}. "
                    f"For strings quote a verbatim substring; for non-string JSON quote the exact compact value {expected}."
                )
