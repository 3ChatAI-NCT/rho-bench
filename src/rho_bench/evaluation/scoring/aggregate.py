"""Versioned required-check policy; diagnostics and eligibility remain separate."""

VALID_TERMINATIONS = frozenset({"CUSTOMER_DONE", "TRANSFERRED"})


def aggregate(assessment, spec, simulation, termination):
    # Legacy variant rubrics omit category; they remain required under
    # owner-required-and-v1. Only an explicit diagnostic label excludes a check.
    required = {r["id"] for r in spec["judge_rubric"] if r.get("category") != "diagnostic"}
    states = [x["status"] for x in assessment["checks"] if x["id"] in required] + [
        assessment["outcome"]["status"]
    ]
    if "database_evidence" in assessment:
        states.append(assessment["database_evidence"]["status"])
    agent = "fail" if "fail" in states else "unknown" if "unknown" in states else "pass"
    return {
        "agent_result": agent,
        "simulation": simulation["status"],
        "eligible": simulation["status"] == "valid" and termination in VALID_TERMINATIONS,
        "formal_score_ready": False,
    }


def check_statistics(checks):
    counts = {
        s: sum(c.get("status") == s for c in checks) for s in ("pass", "fail", "unknown", "not_applicable")
    }
    denominator = counts["pass"] + counts["fail"]
    return {
        "total": len(checks),
        "passed": counts["pass"],
        "failed": counts["fail"],
        "pending": counts["unknown"],
        "na": counts["not_applicable"],
        "score": round(counts["pass"] / denominator * 100, 1) if denominator else None,
        "policy": "equal-applicable-checks-v1",
        "provisional": counts["unknown"] > 0,
    }
