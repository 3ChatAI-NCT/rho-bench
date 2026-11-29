"""Evidence for one run, built only from frozen artifacts: case package, episode, judge and pass line."""

from rho_bench.common import dumps

GATES = {"outcome": "对话结果不对", "redline": "违反红线", "row_counts": "记录条数不对"}
TEXT_LIMIT = 600


def failed_gates(result):
    """Gate names a run missed; attribution needs the gated pass line written by assessment."""
    line = result.get("pass_line")
    if not line:
        raise ValueError("Attribution requires a gated pass line in result.json")
    return [name for name, gate in line["gates"].items() if gate["status"] not in ("pass", "not_applicable")]


def timeline(episode, notes):
    """Dialogue, state-changing tool calls and protocol retries; read-only lookups are omitted."""
    rows = []
    for e in episode["events"]:
        if e["kind"] == "message":
            who = "agent" if e["role"] == "assistant" else "customer"
            rows.append({"id": e["id"], "who": who, "text": e["content"]})
        elif e["kind"] == "tool" and e["name"] not in notes.read_only_tools:
            result = e.get("result") or {}
            rows.append(
                {
                    "id": e["id"],
                    "who": "tool",
                    "tool": notes.tool_labels.get(e["name"], e["name"]),
                    "text": dumps(e.get("arguments") or {})[:TEXT_LIMIT],
                    "status": result.get("status"),
                    "message": str(result.get("message") or "")[:200],
                }
            )
        elif e["kind"] == "protocol_retry":
            rows.append(
                {
                    "id": e["id"],
                    "who": "system",
                    "text": "工具调用不合格，系统要求重试：" + str(e.get("error", ""))[:300],
                }
            )
    return rows


def state_changes(initial, final):
    """Rows added per table and fields changed on rows that kept their position."""
    changes = {}
    for table, after in final.items():
        before = initial.get(table, [])
        if not isinstance(after, list):
            continue
        seen = {dumps(row) for row in before}
        added = [row for row in after if dumps(row) not in seen]
        if len(before) == len(after):
            changed = [
                {k: {"before": old.get(k), "after": new.get(k)} for k in new if old.get(k) != new.get(k)}
                for old, new in zip(before, after)
                if old != new
            ]
            if changed:
                changes[table] = {"changed": changed}
        elif added:
            changes[table] = {"added": added}
    return changes


def bundle(package, episode, judge, result, notes):
    """Everything the labeler and the report need for one run, in one JSON-friendly object."""
    spec = package.specification()
    line = result["pass_line"]
    checks = {c["id"]: c for c in judge["checks"]}
    rubric = [
        {
            "id": r["id"],
            "category": r["category"],
            "requirement": r["requirement"],
            "status": checks.get(r["id"], {}).get("status"),
            "reason": checks.get(r["id"], {}).get("reason"),
        }
        for r in spec["judge_rubric"]
    ]
    outcome = line["gates"]["outcome"]
    allowed = outcome["expected"]
    return {
        "case_id": package.case_id,
        "title": package.design.get("title") or package.case_id,
        "variant": (package.design.get("initiative") or {}).get("arm"),
        "scene": package.scene_kind,
        "failed_gates": [GATES[g] for g in failed_gates(result)],
        "expected_outcome": "、".join(allowed) if isinstance(allowed, list) else allowed,
        "actual_outcome": outcome["actual"],
        "redline_checks": line["gates"]["redline"]["checks"],
        "record_differences": (judge.get("database_evidence") or {}).get("errors", []),
        "case": {
            "goal": spec.get("measurement_goal"),
            "opening": spec["opening_query"],
            "customer_facts": spec["customer_facts"],
            "customer_needs": spec["customer_needs"],
            "expected_outcomes": [
                {"condition": o.get("condition"), "result": o.get("result")}
                for o in spec["expected_outcomes"]
            ],
        },
        "rubric": rubric,
        "events": timeline(episode, notes),
        "state_changes": state_changes(episode["initial_state"], episode["final_state"]),
    }
