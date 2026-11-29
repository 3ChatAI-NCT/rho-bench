"""Evidence-bound edits to canonical fields and individual rule bindings."""

from copy import deepcopy
import json

from rho_bench.common import digest
from .design import ASPECTS, FIELDS, materialize, obj, pointer, text


def patch_schema():
    edit = obj(
        {
            "rule_id": text(),
            "binding_key": {"type": ["string", "null"]},
            "path": {"type": "string"},
            "before_hash": text(),
            "value_json": text(),
            "reason": text(),
            "condition_pointer": text(),
        }
    )
    operation = obj(
        {
            "action": {"enum": ["add", "remove"]},
            "rule_id": text(),
            "binding_key": text(),
            "field": {"enum": list(FIELDS)},
            "before_hash": text(),
            "after_key": {"type": ["string", "null"]},
            "value_json": {"type": ["string", "null"]},
            "reason": text(),
            "condition_pointer": text(),
        }
    )
    schema = obj(
        {
            "arm": text(),
            "reference_hash": text(),
            "edits": {"type": "array", "items": edit},
            "binding_operations": {"type": "array", "items": operation},
            "recompile_view": {"type": "boolean"},
        }
    )
    schema["required"] = ["arm", "reference_hash", "edits"]
    return schema


def tokens(path):
    if path == "":
        return []
    if not path.startswith("/"):
        raise ValueError("Field path must be an absolute JSON pointer or empty for the binding value")
    parts = path[1:].split("/")
    for part in parts:
        remaining = part.replace("~0", "").replace("~1", "")
        if "~" in remaining:
            raise ValueError("Invalid JSON pointer escape")
    return [part.replace("~1", "/").replace("~0", "~") for part in parts]


def resolve(value, parts):
    for key in parts:
        if isinstance(value, list):
            if not key.isascii() or not key.isdecimal() or str(int(key)) != key:
                raise ValueError("Noncanonical array index")
            key = int(key)
        elif not isinstance(value, dict):
            raise ValueError("Cannot traverse a scalar field")
        try:
            value = value[key]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Repair field does not exist") from exc
    return value


def apply_patch(reference, patch, seed, arm):
    if reference["seed_hash"] != digest(seed) or patch["reference_hash"] != digest(reference):
        raise ValueError("Stale Seed or reference design")
    if patch["arm"] != arm:
        raise ValueError("Wrong target condition")
    index = next(i for i, c in enumerate(seed["family_design"]["conditions"]) if c["arm"] == arm)
    prefix = f"/family_design/conditions/{index}"
    result = deepcopy(reference)
    seen = []
    for edit in patch["edits"]:
        rid, key, path = edit["rule_id"], edit["binding_key"], edit["path"]
        if rid not in reference["rules"]:
            raise ValueError("Unknown rule")
        condition = edit["condition_pointer"]
        if condition != prefix and not condition.startswith(prefix + "/"):
            raise ValueError("Repair must cite the target arm condition")
        pointer(seed, condition)
        parts = tokens(path)
        location = (rid, key)
        for previous, previous_parts in seen:
            if previous == location and (
                parts[: len(previous_parts)] == previous_parts or previous_parts[: len(parts)] == parts
            ):
                raise ValueError("Duplicate or overlapping field edits")
        seen.append((location, parts))
        old_rule, new_rule = reference["rules"][rid], result["rules"][rid]
        if key is None:
            if len(parts) != 1 or parts[0] not in (*ASPECTS, "source_pointers"):
                raise ValueError("Only explicit rule metadata fields may be edited")
            old_root, new_root = old_rule, new_rule
        else:
            bindings = [i for i, b in enumerate(old_rule["bindings"]) if b["key"] == key]
            if len(bindings) != 1:
                raise ValueError("Unknown or ambiguous binding key")
            offset = bindings[0]
            old_root = old_rule["bindings"][offset]["value"]
            new_root = new_rule["bindings"][offset]["value"]
        before = resolve(old_root, parts)
        if digest(before) != edit["before_hash"]:
            raise ValueError("Field value hash mismatch")
        after = json.loads(edit["value_json"])
        if digest(before) == digest(after):
            raise ValueError("No-op field repair")
        if key is None:
            if parts[0] == "source_pointers":
                if not isinstance(after, list) or not after or any(not isinstance(p, str) for p in after):
                    raise ValueError("Source pointers must be a nonempty list of Seed paths")
                for source in after:
                    pointer(seed, source)
            elif not isinstance(after, str) or not after.strip():
                raise ValueError("Rule metadata must be nonempty text")
        if not parts:
            new_rule["bindings"][offset]["value"] = after
        else:
            parent = resolve(new_root, parts[:-1])
            leaf = int(parts[-1]) if isinstance(parent, list) else parts[-1]
            parent[leaf] = after
    apply_binding_operations(result, reference, patch.get("binding_operations", []), seed, prefix, seen)
    materialize(result)
    return result


def apply_binding_operations(result, reference, operations, seed, prefix, edits):
    if not operations:
        return
    owners = {b["key"]: (rid, b) for rid, rule in reference["rules"].items() for b in rule["bindings"]}
    order = [key for key in reference["binding_order"] if key in owners]
    order.extend(sorted(set(owners) - set(order)))
    result["binding_order"] = order
    original_orders = binding_orders(reference)
    touched = {key for (_, key), _ in edits}
    for operation in operations:
        rid, key, field = (operation[name] for name in ("rule_id", "binding_key", "field"))
        if rid not in reference["rules"] or key in touched or field not in reference["fields"]:
            raise ValueError("Unknown rule, undeclared collection or overlapping binding operation")
        condition = operation["condition_pointer"]
        if condition != prefix and not condition.startswith(prefix + "/"):
            raise ValueError("Binding operation must cite the target arm condition")
        pointer(seed, condition)
        current = result["rules"][rid]["bindings"]
        anchor = operation["after_key"]
        if operation["action"] == "remove":
            owner, binding = owners.get(key, (None, {}))
            if (
                owner != rid
                or binding.get("field") != field
                or digest(binding["value"]) != operation["before_hash"]
                or anchor is not None
                or operation["value_json"] is not None
            ):
                raise ValueError("Removal must match the exact owned binding")
            current[:] = [entry for entry in current if entry["key"] != key]
            if not current:
                raise ValueError("A structural repair cannot remove a whole rule")
            result["binding_order"].remove(key)
        else:
            field_keys = original_orders[field]
            if (
                key in owners
                or not key.startswith(field + ":")
                or digest(field_keys) != operation["before_hash"]
                or operation["value_json"] is None
            ):
                raise ValueError(
                    "Addition requires an unused field key and the exact original field order hash"
                )
            order = result["binding_order"]
            if anchor is None:
                offset = len(order)
            elif anchor in order and any(
                entry["key"] == anchor and entry["field"] == field
                for rule in result["rules"].values()
                for entry in rule["bindings"]
            ):
                offset = order.index(anchor) + 1
            else:
                raise ValueError("Insertion anchor must be a current binding in the same field")
            current.append({"key": key, "field": field, "value": json.loads(operation["value_json"])})
            order.insert(offset, key)
        touched.add(key)


def field_inventory(designs):
    """Supply stable keys and hashes; nested edits still bind their exact old value."""
    return {
        arm: {
            rid: {
                "metadata": {
                    name: {"value": rule[name], "hash": digest(rule[name])}
                    for name in (*ASPECTS, "source_pointers")
                },
                "bindings": [
                    {"key": b["key"], "field": b["field"], "value": b["value"], "hash": digest(b["value"])}
                    for b in rule["bindings"]
                ],
            }
            for rid, rule in design["rules"].items()
        }
        for arm, design in designs.items()
    }


def nested_field_hashes(designs):
    """Expose exact hashes for JSON pointer edits without model-side hash computation."""

    def children(value, paths, base=""):
        if isinstance(value, dict):
            entries = value.items()
        elif isinstance(value, list):
            entries = ((str(index), child) for index, child in enumerate(value))
        else:
            return
        for name, child in entries:
            path = base + "/" + name.replace("~", "~0").replace("/", "~1")
            paths[path] = digest(child)
            children(child, paths, path)

    result = {}
    for arm, design in designs.items():
        for rule in design["rules"].values():
            for binding in rule["bindings"]:
                paths = {}
                children(binding["value"], paths)
                if paths:
                    result.setdefault(arm, {})[binding["key"]] = paths
    return result


def binding_orders(design):
    fields = {
        binding["key"]: binding["field"] for rule in design["rules"].values() for binding in rule["bindings"]
    }
    order = [key for key in design["binding_order"] if key in fields]
    order.extend(sorted(set(fields) - set(order)))
    return {field: [key for key in order if fields[key] == field] for field in design["fields"]}
