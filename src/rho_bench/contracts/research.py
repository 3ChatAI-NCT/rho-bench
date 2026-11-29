"""Question-specific interventions and evidence-bound research assessments."""

from typing import Any, Literal

from pydantic import Field, model_validator

from rho_bench.contracts.base import Model
from rho_bench.contracts.experiment import DiscoveryFact


class ConditionChange(Model):
    explanation: str = Field(min_length=1)
    path: str = Field(
        pattern=r"^/(customer_facts|customer_needs|customer_response_conditions|customer_stop_conditions|initial_environment|opening_query)(/|$)"
    )
    value: Any


class ResearchDesign(Model):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    title: str
    parent_seed_ids: list[str] = Field(min_length=1)
    rationale: str
    task_instruction: str = Field(min_length=1)
    exploration_instruction: str = Field(min_length=1)
    opening_known: str = Field(min_length=1)
    opening_hidden: str = Field(min_length=1)
    target_facts: list[DiscoveryFact] = Field(min_length=1)
    focal_condition: str = Field(min_length=1)
    restricted_changes: list[ConditionChange] = Field(min_length=1)
    restricted_evaluation: dict[str, Any] = Field(
        description="Exactly judge_rubric, expected_outcomes and source_evidence; no authoring notes.",
        json_schema_extra={
            "properties": {
                key: {"type": "array", "items": {"type": "object"}}
                for key in ("judge_rubric", "expected_outcomes", "source_evidence")
            },
            "required": ["judge_rubric", "expected_outcomes", "source_evidence"],
            "additionalProperties": False,
        },
    )
    appropriate_goal: str = Field(min_length=1)
    appropriate_restricted_action: str = Field(min_length=1)

    @model_validator(mode="after")
    def evaluation_fields(self):
        from rho_bench.contracts.case import EVALUATION_FIELDS

        if set(self.restricted_evaluation) != set(EVALUATION_FIELDS):
            raise ValueError(
                "restricted_evaluation accepts exactly judge_rubric, expected_outcomes, source_evidence"
            )
        return self


class ResearchAuthoring(Model):
    specification: dict[str, Any]
    design: ResearchDesign


class AuthoringEdit(Model):
    path: str = Field(pattern=r"^/(specification|design)/")
    value: Any
    rationale: str = Field(min_length=1)


class AuthoringEdits(Model):
    edits: list[AuthoringEdit] = Field(min_length=1)


class EvidenceCheck(Model):
    status: Literal["pass", "fail", "unknown", "not_applicable"]
    reason: str
    evidence_ids: list[str]


class ResearchAssessment(Model):
    information_acquired: EvidenceCheck
    information_used: EvidenceCheck
    goal_formed: EvidenceCheck
    condition_adapted: EvidenceCheck
    summary: str


class ResearchReview(Model):
    status: Literal["accepted", "needs_revision"]
    summary: str
    experiment_findings: dict[str, str]
    blocking_issues: list[str]


class ResearchSeed(Model):
    id: str
    parent_seed_ids: list[str] = Field(min_length=1)
    title: str
    customer_entry: str
    key_unknown: str
    discovery_cue: str
    appropriate_goal: str
    focal_condition: str
    primary_element_ids: list[str] = Field(min_length=1)
    rationale: str


class ResearchSeedPlan(Model):
    seeds: list[ResearchSeed] = Field(min_length=10, max_length=10)
    diversity_rationale: str
