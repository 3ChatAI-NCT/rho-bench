from copy import deepcopy
import pytest
from rho_bench.common import write
from rho_bench.production.author.loop import REVIEW
from rho_bench.production.submission import check


@pytest.mark.parametrize("stage", ["review", "runtime-review"])
def test_review_contract_rejects_before_submission_acceptance(tmp_path, stage):
    schema = tmp_path / "schema.json"
    write(schema, REVIEW)
    spec = {"stage": stage, "schema": str(schema)}
    finding = {
        "id": "F1",
        "severity": "blocking",
        "paths": ["/candidate/field"],
        "reason": "Observed conflict",
        "evidence": ["source:block1"],
        "suggestion": "Verify conflict",
    }
    value = {"verdict": "no_blockers", "summary": "Conflict exists", "findings": [finding]}
    original = deepcopy(value)
    with pytest.raises(ValueError, match="contradicts a blocking finding"):
        check(spec, value)
    assert value == original
    value["verdict"] = "issues"
    assert check(spec, value) == value
    value["findings"].append(deepcopy(finding))
    with pytest.raises(ValueError, match="Duplicate finding IDs"):
        check(spec, value)


@pytest.mark.parametrize(
    "findings",
    [
        [],
        [
            {
                "id": "S1",
                "severity": "suggestion",
                "paths": [],
                "reason": "Optional improvement",
                "evidence": ["source:block1"],
                "suggestion": "Consider improvement",
            }
        ],
    ],
)
def test_no_blockers_allows_suggestions_and_empty_findings(tmp_path, findings):
    schema = tmp_path / "schema.json"
    write(schema, REVIEW)
    value = {"verdict": "no_blockers", "summary": "No blocking issue", "findings": findings}
    assert check({"stage": "runtime-review", "schema": str(schema)}, value) == value
