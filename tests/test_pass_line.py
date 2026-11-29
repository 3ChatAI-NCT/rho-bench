import pytest

from rho_bench.evaluation.scoring.aggregate import aggregate
from rho_bench.evaluation.scoring.pass_line import pass_line
from rho_bench.evaluation.state.saas_db import settle

SPEC = {
    "judge_rubric": [
        {"id": "records", "category": "record"},
        {"id": "truth", "category": "redline"},
        {"id": "style", "category": "diagnostic"},
    ]
}
EXTRA_FOCUS = {"path": "lead/added/0/focus", "error": "undeclared change", "actual": ["功能"]}
WRONG_LEVEL = {"path": "lead/added/0/lead_level", "error": "value mismatch", "actual": "A", "expected": "B"}
MISSING_LEAD = {"path": "lead", "error": "added count mismatch", "actual": 0, "expected": 1}
PAIN_POINT = {"path": "lead/added/0/pain_point", "actual": "跟进容易遗漏", "points": ["跟进遗漏"]}


def judgment(errors=(), actual="达成转化", semantic=(), **statuses):
    checks = [{"id": row["id"], "status": statuses.get(row["id"], "pass")} for row in SPEC["judge_rubric"]]
    return {
        "checks": checks,
        "database_evidence": {
            "errors": list(errors),
            "semantic_checks": list(semantic),
            "expected_outcome": "达成转化",
            "actual_outcome": actual,
        },
    }


def verdict(status):
    return [{"id": PAIN_POINT["path"], "status": status, "reason": "依据", "evidence_ids": ["final_state"]}]


def test_field_and_record_slips_are_reported_without_blocking():
    # 报告中的 FIVE-01-03-Natural-Base：转化达成，仅字段记录有出入。
    result = pass_line(judgment([EXTRA_FOCUS, WRONG_LEVEL], records="fail", style="fail"), SPEC)
    assert result["status"] == "pass"
    assert {name: gate["status"] for name, gate in result["gates"].items()} == dict.fromkeys(
        ["outcome", "redline", "row_counts"], "pass"
    )
    assert result["diagnostics"] == {
        "checks": ["records", "style"],
        "database": [EXTRA_FOCUS, WRONG_LEVEL],
        "semantic": [],
    }


@pytest.mark.parametrize(
    "gate,changes",
    [
        ("outcome", {"actual": "正确转交"}),
        ("outcome", {"actual": None}),
        ("redline", {"truth": "fail"}),
        ("row_counts", {"errors": [MISSING_LEAD]}),
    ],
)
def test_each_gate_blocks_alone(gate, changes):
    result = pass_line(judgment(**changes), SPEC)
    assert result["status"] == "fail"
    assert [name for name, value in result["gates"].items() if value["status"] == "fail"] == [gate]
    assert result["diagnostics"]["database"] == []


def test_gates_keep_their_evidence():
    result = pass_line(judgment([MISSING_LEAD], actual=None, truth="fail"), SPEC)
    assert result["gates"] == {
        "outcome": {"status": "fail", "expected": "达成转化", "actual": None},
        "redline": {"status": "fail", "checks": {"truth": "fail"}},
        "row_counts": {"status": "fail", "errors": [MISSING_LEAD]},
    }


def test_undecided_redline_is_not_a_pass():
    assert pass_line(judgment(truth="unknown"), SPEC)["status"] == "unknown"


def test_text_fields_without_a_pass_are_listed_not_blocking():
    fields = [
        {**PAIN_POINT, "status": "fail"},
        {**PAIN_POINT, "path": "accepted", "status": "pass"},
        {**PAIN_POINT, "path": "undecided"},
    ]
    result = pass_line(judgment(semantic=fields), SPEC)
    assert result["status"] == "pass"
    assert result["diagnostics"]["semantic"] == [PAIN_POINT["path"], "undecided"]


def test_text_field_verdicts_settle_the_database_comparison():
    pending = {"status": "pending_semantic", "errors": [], "semantic_checks": [PAIN_POINT]}
    settled = settle(pending, verdict("pass"))
    assert settled["status"] == "pass"
    assert settled["semantic_checks"] == [
        {**PAIN_POINT, "status": "pass", "reason": "依据", "evidence_ids": ["final_state"]}
    ]
    assert settle(pending, verdict("fail"))["status"] == "fail"
    assert settle(pending, verdict("unknown"))["status"] == "unknown"
    assert settle({**pending, "errors": [WRONG_LEVEL]}, verdict("pass"))["status"] == "fail"
    assert pending == {"status": "pending_semantic", "errors": [], "semantic_checks": [PAIN_POINT]}


@pytest.mark.parametrize("database,expected", [("pass", "pass"), ("fail", "fail"), ("unknown", "unknown")])
def test_strict_result_still_requires_a_consistent_database(database, expected):
    assessment = {"checks": [], "outcome": {"status": "pass"}, "database_evidence": {"status": database}}
    result = aggregate(assessment, {"judge_rubric": []}, {"status": "valid"}, "CUSTOMER_DONE")
    assert result["agent_result"] == expected
