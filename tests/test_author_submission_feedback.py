import json
import subprocess
import sys

from rho_bench.production.author.loop import owner_schema


def test_submission_cli_batches_errors_and_preserves_rejection_gate(tmp_path):
    schema = owner_schema({"type": "object"})
    schema_path = tmp_path / "schema.json"
    schema_path.write_text(json.dumps(schema))
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "schema": str(schema_path),
                "validator": {"kind": "owner_measurement", "context": {"source_id": "unused-for-rejection"}},
            }
        )
    )
    candidate = tmp_path / "candidate.json"

    def invoke(value):
        candidate.write_text(json.dumps(value))
        result = subprocess.run(
            [sys.executable, "-m", "rho_bench.production.submission", str(spec), str(candidate)],
            capture_output=True,
            text=True,
        )
        return result.returncode, json.loads(result.stdout)

    code, feedback = invoke({"decision": "reject"})
    assert code == 1
    assert len(feedback["validation_issues"]) > 1
    assert "inspect_output_schema" in feedback["instruction"]
    value = dict(
        decision="reject",
        reason="conflicting fixed conditions",
        evidence=["seed"],
        self_check="checked",
        change_summary="none",
        adjudications=[],
        artifact=None,
    )
    code, accepted = invoke(value)
    assert code == 0 and accepted["artifact"] == value
    value["evidence"] = []
    code, rejected = invoke(value)
    assert code == 1 and not rejected["valid"]


def test_planning_revision_uses_full_schema_without_owner_validator(tmp_path):
    schema = tmp_path / "schema.json"
    schema.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"ids": {"type": "array", "items": {"enum": ["valid"]}}},
                "required": ["ids"],
                "additionalProperties": False,
            }
        )
    )
    # Deferring the model-facing tool schema must not defer server-side validation.
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"schema": str(schema), "submission_tool_schema": "deferred"}))
    candidate = tmp_path / "candidate.json"
    for value, expected_code in [({"ids": ["invented"]}, 1), ({"ids": ["valid"]}, 0), ({}, 1)]:
        candidate.write_text(json.dumps(value))
        result = subprocess.run(
            [sys.executable, "-m", "rho_bench.production.submission", str(spec), str(candidate)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == expected_code
        assert json.loads(result.stdout)["valid"] == (expected_code == 0)


def test_misplaced_owner_fields_report_exact_paths_without_mutating_draft(tmp_path):
    from copy import deepcopy
    from rho_bench.production.submission import check, validation_feedback, SubmissionStructureErrors
    import pytest

    schema = owner_schema(
        {
            "type": "object",
            "properties": {"expect_db": {"type": "object"}},
            "required": ["expect_db"],
            "additionalProperties": False,
        }
    )
    path = tmp_path / "schema.json"
    path.write_text(json.dumps(schema))
    value = dict(
        decision="review",
        reason="draft",
        evidence=["source"],
        self_check="checked",
        change_summary="draft",
        adjudications=[],
        artifact={},
        expect_db={"lead": {}},
    )
    before = deepcopy(value)
    with pytest.raises(SubmissionStructureErrors) as caught:
        check({"schema": str(path)}, value)
    feedback = validation_feedback(caught.value)
    assert value == before and not feedback["valid"]
    assert [(x["from"], x["to"]) for x in feedback["misplaced_fields"]] == [
        ("/expect_db", "/artifact/expect_db")
    ]
    assert not any(x["message"] == "Expected type: null" for x in feedback["validation_issues"])
    value["artifact"]["expect_db"] = value.pop("expect_db")
    assert check({"schema": str(path)}, value) == value
    value["expect_db"] = {"conflicting": "value"}
    with pytest.raises(SubmissionStructureErrors) as caught:
        check({"schema": str(path)}, value)
    assert validation_feedback(caught.value)["misplaced_fields"] == []


def test_state_method_errors_identify_all_judges_and_owner_paths():
    from rho_bench.contracts.state_checks import validate_methods, MethodValidationErrors
    from rho_bench.production.submission import validation_feedback

    rubric = []
    for judge_id in ["first", "second"]:
        rubric.append(
            {
                "id": judge_id,
                "evaluation": {
                    "mode": "state",
                    "rationale": "Check additions",
                    "branches": [
                        {
                            "id": "branch",
                            "assertions": [
                                {
                                    "id": "count",
                                    "description": "No additions",
                                    "op": "equals",
                                    "left": {"source": "added", "path": "/lead", "reduce": "count"},
                                    "right": {"source": "literal", "value": 0},
                                }
                            ],
                        }
                    ],
                },
            }
        )
    try:
        validate_methods(rubric)
    except MethodValidationErrors as error:
        feedback = validation_feedback(error)
    else:
        raise AssertionError("Missing stable identity must still fail")
    assert [i["path"] for i in feedback["validation_issues"]] == [
        f"/artifact/judge_rubric/{n}/evaluation/branches/0/assertions/0/left" for n in range(2)
    ]
    assert [i["judge_id"] for i in feedback["validation_issues"]] == ["first", "second"]
    assert all("source=added requires identity_path" in i["message"] for i in feedback["validation_issues"])
    for row in rubric:
        row["evaluation"]["branches"][0]["assertions"][0]["left"]["identity_path"] = "/lead_id"
    validate_methods(rubric)
