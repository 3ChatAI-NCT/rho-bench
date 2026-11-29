from copy import deepcopy
import json
import pytest
from rho_bench.production.parallel_family_author import validate_member_evaluation


def variant(evaluation, encoded=False):
    rubric = [{"id": "J01", "evaluation": evaluation}]
    return {
        "evaluation_edits": [
            {"field": "judge_rubric", "value_json": json.dumps(rubric) if encoded else rubric}
        ]
    }


def test_valid_llm_criteria_are_preserved_for_author_and_reviewer():
    value = variant({"mode": "llm", "rationale": "Judge authorization from the public episode"})
    before = deepcopy(value)
    validate_member_evaluation(value)
    assert value == before


@pytest.mark.parametrize("encoded", [False, True])
def test_extra_capability_fields_fail_before_reference_replay(encoded):
    value = variant(
        {"mode": "llm", "rationale": "Judge from public evidence", "capability_criteria": ["x"]}, encoded
    )
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        validate_member_evaluation(value)
