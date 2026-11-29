"""One model-authored rule representation, mechanically assembled into a case."""

from copy import deepcopy
from jsonschema import Draft202012Validator
from rho_bench.common import digest
from .design import ASPECTS, FIELDS, obj, text, pointer, materialize


def blueprint_schema(case_schema, fixed):
    properties = case_schema["properties"]
    projected = [field for field in FIELDS if field in properties]
    skeleton = {
        key: deepcopy(value) for key, value in properties.items() if key not in projected and key not in fixed
    }
    bindings = []
    for field in projected:
        bindings.append(
            obj(
                {
                    "field": {"const": field},
                    "index": {"type": "integer", "minimum": 0},
                    "value": deepcopy(properties[field]["items"]),
                }
            )
        )
    rule = obj(
        {
            "id": text(),
            **{aspect: text() for aspect in ASPECTS},
            "source_pointers": {"type": "array", "minItems": 1, "items": text()},
            "bindings": {"type": "array", "minItems": 1, "items": {"anyOf": bindings}},
        }
    )
    schema = obj(
        {
            "skeleton": {
                "type": "object",
                "properties": skeleton,
                "required": [k for k in case_schema.get("required", []) if k in skeleton],
                "additionalProperties": False,
            },
            "rules": {"type": "array", "minItems": 1, "items": rule},
        }
    )
    schema["properties"]["rules"]["description"] = (
        "Bindings jointly assemble these original collections. Positions are global per field, "
        "not per rule. Preserve collection cardinalities: " + str(collection_contract(case_schema))
    )
    schema["$defs"] = deepcopy(case_schema.get("$defs", {}))
    return schema


def collection_contract(case_schema):
    return {
        field: {
            key: value
            for key, value in case_schema["properties"][field].items()
            if key in ("minItems", "maxItems", "description")
        }
        for field in FIELDS
        if field in case_schema["properties"]
    }


def assemble_blueprint(value, seed, case_schema, fixed):
    """Require exact field positions and sources; never infer semantic ownership."""
    Draft202012Validator(blueprint_schema(case_schema, fixed)).validate(value)
    fields = [field for field in FIELDS if field in case_schema["properties"]]
    locations = {}
    for ri, rule in enumerate(value["rules"]):
        for bi, binding in enumerate(rule["bindings"]):
            locations.setdefault((binding["field"], binding["index"]), []).append(
                f"/rules/{ri}/bindings/{bi}"
            )
    duplicates = [
        {"field": field, "index": index, "paths": paths}
        for (field, index), paths in locations.items()
        if len(paths) > 1
    ]
    if duplicates:
        raise ValueError(
            "Duplicate rule bindings; all conflicting submission paths: "
            + str(duplicates)
            + ". Indices are global per collection. Resolve ownership and renumber explicitly; no values removed."
        )
    rules, positions = {}, {field: {} for field in fields}
    for item in value["rules"]:
        rid = item["id"]
        if rid in rules:
            raise ValueError("Duplicate rule ID")
        for source in item["source_pointers"]:
            pointer(seed, source)
        rule = {k: deepcopy(v) for k, v in item.items() if k != "bindings"}
        rule["bindings"] = []
        for binding in item["bindings"]:
            field, index = binding["field"], binding["index"]
            if index in positions[field]:
                raise ValueError(f"Duplicate rule binding: {field}:{index}")
            key = f"{field}:{index}"
            positions[field][index] = key
            rule["bindings"].append({"key": key, "field": field, "value": deepcopy(binding["value"])})
        rules[rid] = rule
    order = []
    for field, indices in positions.items():
        if sorted(indices) != list(range(len(indices))):
            raise ValueError(
                f"Noncontiguous binding indices: {field}; actual={sorted(indices)}, expected={list(range(len(indices)))}; "
                + str({index: locations[(field, index)] for index in indices})
                + ". Fix these explicit indices; no automatic renumbering."
            )
        order.extend(indices[i] for i in range(len(indices)))
    canonical = {
        "version": "family-rules-1",
        "seed_hash": digest(seed),
        "skeleton": {**deepcopy(value["skeleton"]), **deepcopy(fixed)},
        "fields": fields,
        "binding_order": order,
        "rules": rules,
    }
    case, mapping = materialize(canonical)
    errors = list(Draft202012Validator(case_schema).iter_errors(case))
    if (
        "judge_rubric" in fields
        and case_schema["properties"]["judge_rubric"].get("items", {}).get("type") != "string"
    ):
        from rho_bench.contracts.state_checks import validate_methods, MethodValidationErrors

        try:
            validate_methods(case["judge_rubric"])
        except MethodValidationErrors as exc:
            issues = []
            for issue in exc.issues:
                parts = issue["path"].split("/")[1:]
                index = int(parts[1])
                for ri, rule in enumerate(value["rules"]):
                    for bi, binding in enumerate(rule["bindings"]):
                        if binding["field"] == "judge_rubric" and binding["index"] == index:
                            issues.append(
                                {
                                    **issue,
                                    "submission_target": f"/rules/{ri}/bindings/{bi}/value/"
                                    + "/".join(parts[2:]),
                                }
                            )
            raise ValueError(
                "Invalid state-check contract; repair the explicit binding paths. "
                "State/hybrid requires complete branches; do not weaken evidence mode to hide errors. "
                + str(issues)
            ) from exc
    if errors:
        issues = []
        for error in errors:
            path = list(error.absolute_path)
            target = "/skeleton/" + "/".join(map(str, path))
            if path and path[0] in fields:
                field = path[0]
                target = f"/rules/<owning-rule-index>/bindings (field={field})"
                if len(path) > 1 and isinstance(path[1], int):
                    for ri, rule in enumerate(value["rules"]):
                        for bi, binding in enumerate(rule["bindings"]):
                            if binding["field"] == field and binding["index"] == path[1]:
                                target = f"/rules/{ri}/bindings/{bi}/value"
                                if len(path) > 2:
                                    target += "/" + "/".join(map(str, path[2:]))
            issues.append(
                {
                    "assembled_path": "/" + "/".join(map(str, path)),
                    "submission_target": target,
                    "error": error.message,
                }
            )
        raise ValueError(
            "Assembled blueprint violates the full case contract. Repair the binding "
            "at submission_target, not an invented root collection. Missing collection "
            "items require explicit typed bindings owned by a relevant rule. Issues: " + str(issues)
        )
    return canonical, case, mapping
