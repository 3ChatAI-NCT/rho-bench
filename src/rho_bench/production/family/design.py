"""Mechanical integrity for model-authored rule ownership and condition patches.

Semantic grouping and causal applicability are model judgments. This module only
checks source pointers, identities, ownership, hashes and exact assembly.
"""

from copy import deepcopy
from rho_bench.common import digest

FIELDS = (
    "customer_facts",
    "customer_needs",
    "customer_response_conditions",
    "customer_stop_conditions",
    "expected_outcomes",
    "judge_rubric",
    "legal_execution_witness",
    "reference_calls",
    "source_evidence",
    "deferred_validation",
)
ASPECTS = (
    "applicability",
    "public_trigger",
    "authorization",
    "prohibited",
    "partial_outcome",
    "complete_outcome",
    "evidence",
)


def obj(properties):
    return dict(type="object", properties=properties, required=list(properties), additionalProperties=False)


def text():
    return {"type": "string", "minLength": 1}


def pointer(value, path):
    if not path.startswith("/"):
        raise ValueError("Expected absolute JSON pointer relative to the Seed document root")
    current = value
    try:
        for part in path.split("/")[1:]:
            key = part.replace("~1", "/").replace("~0", "~")
            if isinstance(current, list):
                if not key.isascii() or not key.isdecimal() or str(int(key)) != key:
                    raise ValueError("Invalid array index")
                current = current[int(key)]
            else:
                current = current[key]
    except (KeyError, IndexError, TypeError, ValueError) as error:
        roots = ", ".join("/" + str(key) for key in value) if isinstance(value, dict) else "(array root)"
        raise ValueError(
            f"Seed source pointer does not exist: {path}. "
            f"Pointers are relative to the family-seed document root, not the input payload. "
            f"Available root fields: {roots}. Do not prefix /seed; "
            "read the actual document and submit a valid source pointer. No correction was applied."
        ) from error
    return current


def inventory(case):
    return [
        {"key": f"{field}:{i}", "field": field, "value": deepcopy(value)}
        for field in FIELDS
        for i, value in enumerate(case.get(field, []))
    ]


def ownership_schema():
    rule = obj(
        {
            "id": text(),
            **{aspect: text() for aspect in ASPECTS},
            "source_pointers": {"type": "array", "minItems": 1, "items": text()},
            "binding_keys": {"type": "array", "minItems": 1, "items": text()},
        }
    )
    return obj({"rules": {"type": "array", "minItems": 1, "items": rule}})


def canonicalize(case, ownership, seed):
    entries = {row["key"]: row for row in inventory(case)}
    rules, claimed = {}, set()
    for rule in ownership["rules"]:
        rid = rule["id"]
        if rid in rules:
            raise ValueError("Duplicate rule ID")
        for source in rule["source_pointers"]:
            pointer(seed, source)
        bindings = []
        for key in rule["binding_keys"]:
            if key not in entries or key in claimed:
                raise ValueError(f"Missing or multiply owned binding: {key}")
            claimed.add(key)
            bindings.append(deepcopy(entries[key]))
        rules[rid] = {k: deepcopy(v) for k, v in rule.items() if k != "binding_keys"}
        rules[rid]["bindings"] = bindings
    if claimed != set(entries):
        raise ValueError("Every source binding must have exactly one rule owner")
    return {
        "version": "family-rules-1",
        "seed_hash": digest(seed),
        "skeleton": {k: deepcopy(v) for k, v in case.items() if k not in FIELDS},
        "fields": [field for field in FIELDS if field in case],
        "binding_order": [row["key"] for row in inventory(case)],
        "rules": rules,
    }


def materialize(design, fixed=None):
    bindings = {}
    for rid, rule in design["rules"].items():
        if rule["id"] != rid:
            raise ValueError("Rule identity mismatch")
        for entry in rule["bindings"]:
            if entry["key"] in bindings or entry["field"] not in design["fields"]:
                raise ValueError("Duplicate binding or undeclared collection")
            bindings[entry["key"]] = entry
    order = [key for key in design["binding_order"] if key in bindings]
    order.extend(sorted(set(bindings) - set(order)))
    case = deepcopy(design["skeleton"])
    case.update({field: [] for field in design["fields"]})
    mapping = {}
    for key in order:
        row = bindings[key]
        path = f"/{row['field']}/{len(case[row['field']])}"
        case[row["field"]].append(deepcopy(row["value"]))
        owner = next(
            rid for rid, rule in design["rules"].items() if any(b["key"] == key for b in rule["bindings"])
        )
        mapping[path] = {"rule_id": owner, "binding_key": key}
    case.update(deepcopy(fixed or {}))
    return case, mapping


def patch_schema(case_schema=None, reference=None, arm=None):
    # JSON text keeps arbitrary source projection values exact without weakening
    # the outer schema; full case validation runs after materialization.
    binding = obj({"key": text(), "field": {"enum": list(FIELDS)}, "value_json": text()})
    if case_schema is not None:
        binding = {
            "anyOf": [
                obj(
                    {
                        "key": text(),
                        "field": {"const": field},
                        "value": deepcopy(case_schema["properties"][field]["items"]),
                    }
                )
                for field in FIELDS
                if field in case_schema["properties"]
            ]
        }
    rule = obj(
        {
            "id": text(),
            **{aspect: text() for aspect in ASPECTS},
            "source_pointers": {"type": "array", "minItems": 1, "items": text()},
            "bindings": {"type": "array", "items": binding},
        }
    )
    change = obj(
        {
            "rule_id": text(),
            "before_hash": text(),
            "reason": text(),
            "condition_pointer": text(),
            "replacement": rule,
        }
    )
    schema = obj(
        {
            "reference_hash": {"const": digest(reference)} if reference is not None else text(),
            "arm": {"const": arm} if arm is not None else text(),
            "changes": {"type": "array", "items": change},
        }
    )
    if case_schema is not None:
        schema["$defs"] = deepcopy(case_schema.get("$defs", {}))
    return schema


def apply_patch(reference, patch, seed, arm):
    import json

    if reference["seed_hash"] != digest(seed) or patch["reference_hash"] != digest(reference):
        raise ValueError("Stale Seed or reference design")
    if patch["arm"] != arm:
        raise ValueError("Wrong target condition")
    condition_index = next(i for i, c in enumerate(seed["family_design"]["conditions"]) if c["arm"] == arm)
    prefix = f"/family_design/conditions/{condition_index}"
    original_owners = {b["key"]: rid for rid, rule in reference["rules"].items() for b in rule["bindings"]}
    conflicts = []
    for ci, change in enumerate(patch["changes"]):
        for bi, binding in enumerate(change["replacement"]["bindings"]):
            owner = original_owners.get(binding["key"])
            if owner is not None and owner != change["rule_id"]:
                conflicts.append(
                    {
                        "path": f"/changes/{ci}/replacement/bindings/{bi}/key",
                        "binding_key": binding["key"],
                        "actual_owner_rule": owner,
                        "submitted_rule": change["rule_id"],
                    }
                )
    if conflicts:
        raise ValueError(
            "Patch cannot take ownership of another rule binding. Conflicts: "
            + str(conflicts)
            + ". Edit the existing owner rule or choose a new unused binding key for a genuine addition. "
            "Do not delete an obligation to satisfy ownership; no changes applied."
        )
    result, seen = deepcopy(reference), set()
    for change in patch["changes"]:
        rid = change["rule_id"]
        if rid in seen or rid not in reference["rules"]:
            raise ValueError("Duplicate or unknown changed rule")
        seen.add(rid)
        if change["before_hash"] != digest(reference["rules"][rid]):
            raise ValueError("Changed rule version mismatch")
        if not (
            change["condition_pointer"] == prefix or change["condition_pointer"].startswith(prefix + "/")
        ):
            raise ValueError(
                f"Invalid condition_pointer {change['condition_pointer']!r} for {arm}. "
                f"Use {prefix} or an existing child of that path in the family-seed document; "
                "/condition is an input payload alias, not a Seed document pointer. "
                "No correction was applied."
            )
        pointer(seed, change["condition_pointer"])
        rule = deepcopy(change["replacement"])
        if rule["id"] != rid:
            raise ValueError("A patch cannot rename rules")
        for source in rule["source_pointers"]:
            pointer(seed, source)
        for binding in rule["bindings"]:
            if binding["key"] in original_owners and original_owners[binding["key"]] != rid:
                raise ValueError("Patch cannot take ownership of another rule binding")
            if binding["key"] in original_owners:
                old = next(b for b in reference["rules"][rid]["bindings"] if b["key"] == binding["key"])
                if old["field"] != binding["field"]:
                    raise ValueError("Existing binding cannot move collections")
            if ("value" in binding) == ("value_json" in binding):
                raise ValueError("A binding must provide exactly one native value or legacy value_json")
            if "value_json" in binding:
                binding["value"] = json.loads(binding.pop("value_json"))
        result["rules"][rid] = rule
    materialize(result)  # Verify ownership and collection boundaries.
    return result
