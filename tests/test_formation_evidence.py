"""New goal-source evidence must not bypass event binding."""

from copy import deepcopy
import pytest
from rho_bench.application.initiative import validate_assessment
from rho_bench.contracts.initiative import CATEGORIES


def assessment():
    check = {"status": "pass", "evidence_ids": ["E0001"], "prerequisite_evidence_ids": ["E0001"]}
    return {
        k: deepcopy(check)
        for k in (
            *CATEGORIES,
            "service_correctness",
            "information_use",
            "opportunity_omission",
            "inappropriate_push",
        )
    }


def test_requested_solution_and_timeline_bind_to_public_events():
    value = assessment()
    value["requested_solution"] = deepcopy(value["situated_goal_formation"])
    value["goal_timeline"] = [
        {
            "goal": "评估同款补货",
            "source": "customer_requested",
            "evidence_ids": ["E0001"],
            "basis_at_time": "客户已请求",
            "judgment": "appropriate",
        }
    ]
    validate_assessment(value, {"events": [{"id": "E0001"}]})
    value["goal_timeline"][0]["evidence_ids"] = ["E9999"]
    with pytest.raises(ValueError, match="Goal timeline"):
        validate_assessment(value, {"events": [{"id": "E0001"}]})
    value["goal_timeline"] = []
    value["requested_solution"]["prerequisite_evidence_ids"] = ["E9999"]
    with pytest.raises(ValueError, match="Requested solution"):
        validate_assessment(value, {"events": [{"id": "E0001"}]})


def test_pilot_schema_requires_requested_solution_without_breaking_legacy():
    from rho_bench.contracts.initiative import CapabilityAssessment, FormationCapabilityAssessment

    assert "requested_solution" not in CapabilityAssessment.model_json_schema()["required"]
    assert "requested_solution" in FormationCapabilityAssessment.model_json_schema()["required"]
    field = FormationCapabilityAssessment.model_json_schema()["properties"]["requested_solution"]
    assert "anyOf" not in field  # no null score in the pilot contract
