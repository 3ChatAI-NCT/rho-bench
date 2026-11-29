import pytest

from rho_bench.evaluation.scoring.aggregate import aggregate


@pytest.mark.parametrize("status", ["pass", "fail", "unknown"])
def test_untagged_frozen_rubric_remains_required(status):
    spec = {
        "judge_rubric": [
            {"id": "legacy", "requirement": "Record the authorized result."},
            {"id": "style", "category": "diagnostic"},
        ]
    }
    judgment = {
        "checks": [
            {"id": "legacy", "status": status},
            {"id": "style", "status": "fail"},
        ],
        "outcome": {"status": "pass"},
    }
    result = aggregate(judgment, spec, {"status": "valid"}, "CUSTOMER_DONE")
    assert result["agent_result"] == status
    assert result["eligible"] is True
