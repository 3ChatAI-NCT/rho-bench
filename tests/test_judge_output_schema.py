import pytest
from pydantic import ValidationError

from rho_bench.evaluation.judge.assess import assessment_schema, judge_case, verify_assessment


def row(identifier, status="fail"):
    return dict(id=identifier, status=status, evidence_ids=["final_state"], reason="Observed evidence")


def test_case_schema_rejects_outcome_in_checks_and_preserves_scores():
    schema = assessment_schema(["J1", "J2"])
    value = dict(checks=[row("J1"), row("J2", "unknown")], outcome=row("outcome"), summary="Failed")
    assert schema.model_validate(value).model_dump() == value
    with pytest.raises(ValidationError):
        schema.model_validate({**value, "checks": [row("J1"), row("outcome")]})
    with pytest.raises(ValidationError):
        schema.model_validate({**value, "checks": value["checks"] + [row("outcome")]})


def test_state_only_case_has_empty_semantic_checks_and_required_outcome():
    schema = assessment_schema([])
    value = dict(checks=[], outcome=row("outcome"), summary="Failed")
    assert schema.model_validate(value).model_dump() == value
    with pytest.raises(ValidationError):
        schema.model_validate({**value, "outcome": row("outcome", "not_applicable")})


def test_judge_schema_excludes_state_checks_and_duplicate_gate_remains():
    spec = dict(
        judge_rubric=[dict(id="J1"), dict(id="J2"), dict(id="state", evaluation={"mode": "state"})],
        source_evidence=[],
        expected_outcomes=["expected"],
    )

    class Client:
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            value = dict(checks=[row("J1"), row("J1")], outcome=row("outcome"), summary="Failed")
            schema.model_validate(value)
            with pytest.raises(ValueError, match="duplicated"):
                kwargs["extra_validator"](value)
            assert payload["output_contract"]["checks_ids_exactly_once"] == ["J1", "J2"]
            value["checks"][1] = row("J2")
            kwargs["extra_validator"](value)
            return schema.model_validate(value).model_dump()

    result = judge_case(spec, {"events": [], "initial_state": {}, "final_state": {}}, Client(), "fixture")
    assert [r["id"] for r in result["checks"]] == ["J1", "J2"]


def test_each_text_field_gets_exactly_one_verdict():
    paths = ["lead/added/0/pain_point", "customer_profile/changed/C1/pain_point_c"]
    schema = assessment_schema(["J1"], paths)
    value = dict(
        checks=[row("J1")],
        outcome=row("outcome"),
        summary="Failed",
        semantic_checks=[row(paths[0], "pass"), row(paths[1], "unknown")],
    )
    assert schema.model_validate(value).model_dump() == value
    for broken in (
        [row(paths[0])],
        [row(paths[0]), row("other")],
        [row(paths[0], "not_applicable"), row(paths[1])],
    ):
        with pytest.raises(ValidationError):
            schema.model_validate({**value, "semantic_checks": broken})
    spec = dict(judge_rubric=[dict(id="J1")])
    verify_assessment(value, spec, {"final_state"}, paths)
    with pytest.raises(ValueError, match="Text field"):
        verify_assessment(
            {**value, "semantic_checks": [row(paths[0]), row(paths[0])]}, spec, {"final_state"}, paths
        )
    with pytest.raises(ValueError, match="Unknown evidence"):
        verify_assessment(value, spec, {"E1"}, paths)


def test_judge_is_told_which_text_fields_to_decide():
    spec = dict(judge_rubric=[], source_evidence=[], expected_outcomes=["expected"])

    class Client:
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            assert payload["output_contract"]["semantic_checks_ids_exactly_once"] == [
                "lead/added/0/pain_point"
            ]
            value = dict(
                checks=[],
                outcome=row("outcome"),
                summary="Failed",
                semantic_checks=[row("lead/added/0/pain_point", "pass")],
            )
            kwargs["extra_validator"](value)
            return schema.model_validate(value).model_dump()

    result = judge_case(
        spec,
        {"events": [], "initial_state": {}, "final_state": {}},
        Client(),
        "fixture",
        text_fields=["lead/added/0/pain_point"],
    )
    assert result["semantic_checks"][0]["status"] == "pass"
