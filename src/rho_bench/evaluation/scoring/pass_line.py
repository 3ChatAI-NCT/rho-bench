"""Gated pass line: three gates decide a run; every other finding stays visible as a diagnostic."""

from rho_bench.evaluation.state.checks import conjunction
from rho_bench.evaluation.state.outcome import classify, expected

POLICY = "gated-pass-line-v1"
SCENE_POLICY = "gated-pass-line-scene-v1"
ROW_ERRORS = frozenset({"added count mismatch", "unexpected deletion", "changed key missing"})


def redline_gate(judgment, spec):
    category = {row["id"]: row["category"] for row in spec["judge_rubric"]}
    redlines = {
        check["id"]: check["status"] for check in judgment["checks"] if category[check["id"]] == "redline"
    }
    return {"status": conjunction(redlines.values()), "checks": redlines}


def pass_line(judgment, spec):
    """Sort a finished judgment into deciding gates and diagnostics; re-judges nothing and calls no model."""
    evidence = judgment["database_evidence"]
    redline = redline_gate(judgment, spec)
    rows = [error for error in evidence["errors"] if error["error"] in ROW_ERRORS]
    expected, actual = evidence["expected_outcome"], evidence["actual_outcome"]
    gates = {
        "outcome": {
            "status": "pass" if actual == expected else "fail",
            "expected": expected,
            "actual": actual,
        },
        "redline": redline,
        "row_counts": {"status": "fail" if rows else "pass", "errors": rows},
    }
    diagnostics = {
        "checks": [
            check["id"]
            for check in judgment["checks"]
            if check["status"] == "fail" and check["id"] not in redline["checks"]
        ],
        "database": [error for error in evidence["errors"] if error not in rows],
        "semantic": [field["path"] for field in evidence["semantic_checks"] if field.get("status") != "pass"],
    }
    return {
        "policy": POLICY,
        "status": conjunction([gate["status"] for gate in gates.values()]),
        "gates": gates,
        "diagnostics": diagnostics,
    }


def scene_pass_line(judgment, spec, episode, rules, *, language="zh"):
    """Cases without a structured database expectation: configured record markers decide the outcome,
    and the row-count gate does not apply because the case states no expected counts."""
    # The scene engine classifies native markers; the released English contracts use these labels.
    allowed = expected(spec)
    found = classify(episode["initial_state"], episode["final_state"], rules)
    if language == "en":
        labels = {
            "达成转化": "Conversion achieved",
            "留住机会": "Retain the opportunity",
            "正确不转化": "Correct non-conversion",
            "正确转交": "Correctly hand off",
        }
        allowed = expected(spec, classes=labels.values())
        found = {"actual": labels.get(found["actual"]), "markers": [labels[m] for m in found["markers"]]}
    status = "unknown" if not allowed else "pass" if found["actual"] in allowed else "fail"
    redline = redline_gate(judgment, spec)
    gates = {
        "outcome": {"status": status, "expected": allowed, **found},
        "redline": redline,
        "row_counts": {"status": "not_applicable", "reason": "case states no expected record counts"},
    }
    diagnostics = {
        "checks": [
            check["id"]
            for check in judgment["checks"]
            if check["status"] == "fail" and check["id"] not in redline["checks"]
        ],
        "judge_outcome": judgment["outcome"]["status"],
    }
    return {
        "policy": SCENE_POLICY,
        "status": conjunction([gate["status"] for gate in gates.values()]),
        "gates": gates,
        "diagnostics": diagnostics,
    }
