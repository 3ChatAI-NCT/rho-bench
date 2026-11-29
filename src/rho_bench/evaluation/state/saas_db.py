"""SaaS V4 database evidence comparison; no environment or tool execution."""

from rho_bench.common import digest
from rho_bench.evaluation.state.checks import conjunction


def compare_value(actual, expected, path, semantic):
    if isinstance(expected, dict) and "op" in expected:
        op = expected["op"]
        if op == "语义要点":
            if not expected.get("points"):
                raise ValueError("Empty semantic points: " + path)
            semantic.append({"path": path, "actual": actual, "points": expected["points"]})
            return True
        if op == "为空":
            return actual is None or actual == "" or actual == []
        if op == "任一":
            return any(actual == v for v in expected["value"])
        if op == "集合等于":
            return isinstance(actual, list) and {digest(v) for v in actual} == {
                digest(v) for v in expected["value"]
            }
        raise ValueError("Unknown comparison operator: " + str(op))
    return type(actual) is type(expected) and actual == expected


def compare_db(initial, final, expected, tables):
    """Compare every declared field and every non-free changed field, retaining evidence."""
    errors, semantic = [], []
    if set(expected) - set(tables):
        raise ValueError("Unknown expected table")
    generated = {
        "lead": {"lead_status", "customer_id"},
        "followup": {"customer_id"},
        "transfer": {"customer_id"},
    }
    for table, definition in tables.items():
        key = definition["key"]
        before = {r[key]: r for r in initial[table]}
        after = {r[key]: r for r in final[table]}
        if len(before) != len(initial[table]) or len(after) != len(final[table]):
            raise ValueError("Duplicate primary key: " + table)
        ignored = set(definition.get("ignore", [])) | {key} | generated.get(table, set())
        free = set(definition.get("free_fields", []))
        if set(before) - set(after):
            errors.append({"path": table, "error": "unexpected deletion"})
        spec = expected.get(table, {})
        if set(spec) - {"added", "changed"}:
            raise ValueError("Unsupported DB operation: " + table)
        additions = [r for k, r in after.items() if k not in before]
        wanted = spec.get("added", [])
        if len(additions) != len(wanted):
            errors.append(
                {
                    "path": table,
                    "error": "added count mismatch",
                    "actual": len(additions),
                    "expected": len(wanted),
                }
            )
        # All SaaS reference outcomes have at most one new row in each table.
        if len(wanted) > 1:
            raise ValueError("SaaS reference expects at most one added row per table")
        pairs = [(f"{table}/added/{i}", r, e, None) for i, (r, e) in enumerate(zip(additions, wanted))]
        changes = spec.get("changed", [])
        declared = {r["key"]: r["fields"] for r in changes}
        if len(declared) != len(changes):
            raise ValueError("Duplicate expected changed key: " + table)
        for k, e in declared.items():
            if k not in before or k not in after:
                errors.append({"path": table, "error": "changed key missing", "key": k})
        pairs += [
            (f"{table}/changed/{k}", after[k], declared.get(k, {}), r)
            for k, r in before.items()
            if k in after
        ]
        for path, row, fields, old in pairs:
            if set(fields) - set(definition["fields"]):
                raise ValueError("Unknown expected field: " + path)
            if set(fields) & ignored:
                raise ValueError("Do not prescribe generated fields: " + path)
            for name, value in fields.items():
                if name not in row or not compare_value(row[name], value, path + "/" + name, semantic):
                    errors.append(
                        {
                            "path": path + "/" + name,
                            "error": "value mismatch",
                            "actual": row.get(name),
                            "expected": value,
                        }
                    )
            for name, value in row.items():
                if name in ignored or name in free or name in fields:
                    continue
                # T01 submit_lead defines the absent contact preference as 未说明.
                default = "未说明" if table == "lead" and name == "contact_pref" else None
                changed = value != old.get(name) if old is not None else value not in (default, [], "")
                if changed:
                    errors.append({"path": path + "/" + name, "error": "undeclared change", "actual": value})
    return {
        "status": "fail" if errors else "pending_semantic" if semantic else "pass",
        "errors": errors,
        "semantic_checks": semantic,
    }


def settle(comparison, verdicts):
    """Attach the judge's verdict to each text field; the comparison is final once all are decided."""
    decided = {
        v["id"]: {"status": v["status"], "reason": v["reason"], "evidence_ids": v["evidence_ids"]}
        for v in verdicts
    }
    semantic = [{**field, **decided[field["path"]]} for field in comparison["semantic_checks"]]
    status = conjunction(
        ["fail" if comparison["errors"] else "pass"] + [field["status"] for field in semantic]
    )
    return {**comparison, "semantic_checks": semantic, "status": status}


def outcome(state):
    p = state["customer_profile"][0]
    markers = {
        "正确转交": bool(state["transfer"]),
        "正确不转化": bool(p["no_lead_reason_c"]),
        "达成转化": bool(state["lead"] and any(r["lead_status"] == "已创建" for r in state["lead"]))
        or p["lead_status_c"] == "已有线索",
        "留住机会": bool(state["followup"]),
    }
    found = [name for name, present in markers.items() if present]
    return found[0] if len(found) == 1 else None
