import pytest
from jsonschema import Draft202012Validator, ValidationError
from rho_bench.production.author.loop import REVIEW
from rho_bench.production.review.reference import review_schema, validate_review


def test_semantic_review_requires_actual_paths_and_records_llm_decision():
    replay = {
        "identity": "immutable-evidence",
        "comparison": {
            "semantic_checks": [
                {"path": "lead/added/0/pain_point", "actual": "跟进遗漏", "points": ["跟进遗漏"]},
                {
                    "path": "customer_profile/changed/CU/pain_point_c",
                    "actual": "跟进遗漏",
                    "points": ["跟进遗漏"],
                },
            ]
        },
    }
    schema = review_schema(REVIEW, replay)
    validator = Draft202012Validator(schema)
    review = {"verdict": "no_blockers", "summary": "已按实际值逐项核对", "findings": []}
    with pytest.raises(ValidationError):
        validator.validate(review)
    review["reference_semantics"] = [
        {"path": r["path"], "status": "pass", "reason": "审核者判断实际值满足对应要点"}
        for r in replay["comparison"]["semantic_checks"]
    ]
    validator.validate(review)
    recorded = validate_review(review, replay)
    assert recorded["status"] == "pass" and recorded["evidence"] == replay["comparison"]["semantic_checks"]
    review["reference_semantics"][1]["path"] = review["reference_semantics"][0]["path"]
    with pytest.raises(ValueError, match="exactly once"):
        validate_review(review, replay)
    review["reference_semantics"][1]["path"] = replay["comparison"]["semantic_checks"][1]["path"]
    review["reference_semantics"][1]["status"] = "unknown"
    with pytest.raises(ValueError, match="no blockers"):
        validate_review(review, replay)
    review["verdict"] = "issues"
    assert validate_review(review, replay)["status"] == "needs_attention"


def test_suggestions_cannot_contradict_gate_verdict():
    replay = {"identity": "source", "comparison": {"semantic_checks": []}}
    review = {"verdict": "issues", "findings": [{"severity": "suggestion"}]}
    with pytest.raises(ValueError, match="suggestions alone do not block"):
        validate_review(review, replay)
    review["verdict"] = "no_blockers"
    assert validate_review(review, replay)["status"] == "pass"
    review["findings"][0]["severity"] = "blocking"
    with pytest.raises(ValueError, match="contradicts blocking"):
        validate_review(review, replay)
