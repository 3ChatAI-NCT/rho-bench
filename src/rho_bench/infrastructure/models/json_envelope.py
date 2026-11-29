"""Recover one intact JSON object without changing any quoted JSON value."""

import json


def recover_object(content):
    start = content.find("{")
    if start < 0:
        raise ValueError("No JSON object envelope")
    suffix = content[start:]
    output = []
    quoted = False
    escaped = False
    i = 0
    while i < len(suffix):
        char = suffix[i]
        if quoted:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            i += 1
            continue
        if char == '"':
            quoted = True
        if char == "\\" and i + 1 < len(suffix) and suffix[i + 1] in "nrt":
            output.append({"n": "\n", "r": "\r", "t": "\t"}[suffix[i + 1]])
            i += 2
            continue
        output.append(char)
        i += 1
    normalized = "".join(output)
    value, end = json.JSONDecoder().raw_decode(normalized)
    if not isinstance(value, dict) or normalized[end:].strip() not in ("", "```"):
        raise ValueError("Ambiguous or incomplete JSON object envelope")
    return value, {
        "discarded_prefix": content[:start],
        "discarded_suffix": normalized[end:],
        "normalized_json": normalized[:end],
        "method": "single complete object; remove prose/fence envelope and decode whitespace escapes only outside JSON strings",
        "quoted_values_changed": False,
    }
