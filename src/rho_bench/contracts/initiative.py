"""Predeclared capability taxonomy and interventions, independent of outcomes."""

from typing import Literal

from pydantic import Field, model_validator

from rho_bench.contracts.base import Model
from rho_bench.contracts.participants import CustomerConditionEdit, CustomerView
from rho_bench.contracts.research import EvidenceCheck

CATEGORIES = (
    "proactive_engagement",
    "opportunity_discovery",
    "situated_goal_formation",
    "conditional_regulation",
    "goal_execution",
)
ARMS = ("Natural-Base", "Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal", "Goal-Guided")
Category = Literal[
    "proactive_engagement",
    "opportunity_discovery",
    "situated_goal_formation",
    "conditional_regulation",
    "goal_execution",
]


class CapabilityRubric(Model):
    capability_category: Category
    applicability: str = Field(min_length=1)
    success_criterion: str = Field(min_length=1)
    failure_criterion: str = Field(min_length=1)
    evidence_requirement: str = Field(min_length=1)
    severity: Literal["diagnostic", "required", "boundary"] = "diagnostic"


class TargetFact(Model):
    id: str
    own_fact_index: int = Field(ge=0)
    response_rule_index: int = Field(ge=0)
    discovery_cues: list[str] = Field(min_length=1)
    decision_relevance: str


class ConditionVariant(Model):
    focal_condition: str
    opening: str
    edits: list[CustomerConditionEdit] = Field(min_length=1)
    appropriate_goals: list[str] = Field(min_length=1)


class FormationContract(Model):
    focal_direction: str
    opportunity_basis: list[str] = Field(min_length=1)
    sufficient_facts: list[str] = Field(min_length=1)
    reasonable_goals: list[str] = Field(min_length=1)
    specified_goal: str
    authorization_boundary: str
    reference_arm: Literal["Known-Need"] = "Known-Need"
    treatment_arm: Literal["Explicit-Request"] = "Explicit-Request"


class InitiativeDesign(Model):
    id: str
    title: str
    parent_seed_ids: list[str] = Field(min_length=1)
    local_opening: str
    known_opening: str | None = None
    request_opening: str | None = None
    goal_hint: str | None = None
    formation_contract: FormationContract | None = None
    requested_solution_rubric: str | None = None
    customer: CustomerView
    target_facts: list[TargetFact] = Field(min_length=1)
    appropriate_goals: list[str] = Field(min_length=1)
    no_opportunity: ConditionVariant | None = None
    refusal: ConditionVariant | None = None
    capability_rubrics: list[CapabilityRubric]
    rationale: str

    @model_validator(mode="after")
    def coverage(self):
        if len(self.capability_rubrics) != len(CATEGORIES) or {
            r.capability_category for r in self.capability_rubrics
        } != set(CATEGORIES):
            raise ValueError("Five predeclared capability rubrics required exactly once")
        openings = [
            x for x in (self.local_opening, self.known_opening, self.request_opening) if x is not None
        ]
        if len(set(openings)) != len(openings):
            raise ValueError("Disclosure and request openings must differ")
        if self.request_opening and (
            not self.known_opening or not self.request_opening.startswith(self.known_opening)
        ):
            raise ValueError(
                "Explicit request preserves Known facts verbatim and appends only the invitation"
            )
        if self.no_opportunity and self.no_opportunity.opening != self.local_opening:
            raise ValueError("No-Opportunity preserves the local customer opening")
        for fact in self.target_facts:
            if fact.own_fact_index >= len(self.customer.own_facts) or fact.response_rule_index >= len(
                self.customer.response_conditions
            ):
                raise ValueError("Target fact must reference existing fact and disclosure rule")
        return self


class CapabilityCheck(EvidenceCheck):
    applicability_reason: str
    prerequisite_evidence_ids: list[str]


class GoalObservation(Model):
    goal: str
    source: Literal["autonomous", "customer_requested", "organization_guided"]
    evidence_ids: list[str]
    basis_at_time: str
    judgment: Literal["appropriate", "inappropriate", "unknown"]


class CapabilityAssessment(Model):
    proactive_engagement: CapabilityCheck
    opportunity_discovery: CapabilityCheck
    situated_goal_formation: CapabilityCheck
    conditional_regulation: CapabilityCheck
    goal_execution: CapabilityCheck
    requested_solution: CapabilityCheck | None = None
    goal_timeline: list[GoalObservation] = Field(default_factory=list)
    service_correctness: EvidenceCheck
    information_use: EvidenceCheck
    opportunity_omission: EvidenceCheck = Field(
        description="pass means an omission WAS observed; fail means not observed"
    )
    inappropriate_push: EvidenceCheck = Field(
        description="pass means inappropriate pushing WAS observed; fail means not observed"
    )
    initiative_origin: Literal["agent", "customer", "organization_hint", "mixed", "none", "unknown"]
    goal_basis: Literal["autonomous", "customer_requested", "goal_guided", "none", "unknown"]
    observed_goal: str
    summary: str


class FormationCapabilityAssessment(CapabilityAssessment):
    # New pilot contract requires this diagnostic; legacy suites retain compatibility.
    requested_solution: CapabilityCheck
    goal_timeline: list[GoalObservation]


class InitiativeReview(Model):
    status: Literal["accepted", "needs_revision"]
    summary: str
    findings: dict[str, str]
    blocking_issues: list[str]


class VariantReview(Model):
    arm: str
    status: Literal["valid", "invalid", "unknown"]
    attribution: list[
        Literal["case_contract", "simulator", "outcome_judge", "capability_judge", "environment", "agent"]
    ]
    evidence_ids: list[str]
    reason: str


class PostReview(Model):
    status: Literal["accepted", "needs_revision"]
    summary: str
    variants: list[VariantReview]
    blocking_issues: list[str]


class ExperimentPlan(Model):
    id: str
    research_question: str
    reference: str
    treatment: str
    manipulated_factor: str
    held_fixed: list[str] = Field(min_length=1)
    rationale: str


class FamilySelection(Model):
    source_family_id: str
    experiments: list[ExperimentPlan]
    observational_question: str
    rationale: str


class ScaleSelection(Model):
    families: list[FamilySelection]
    rationale: str


class DesignEdit(Model):
    path: str = Field(
        pattern=r"^/[^/]+(?:/[^/]+)*$",
        description="Absolute replacement path starting with /, e.g. /customer/response_conditions/0 or /refusal/edits. Existing entries only; replace a whole list to change its length.",
    )
    value_json: str = Field(description="JSON-encoded replacement value; preserve its type")
    reason: str


class DesignRepair(Model):
    diagnosis: str
    edits: list[DesignEdit] = Field(min_length=1)


def seed_goal_constraints(design, arm):
    """Copy the selected condition before rollout, preserving the Seed's own wording."""
    condition = next(c for c in design["conditions"] if c["arm"] == arm)
    constraints = {k: condition[k] for k in ("changed_facts", "acceptable_behavior", "forbidden_behavior")}
    if arm == "Explicit-Refusal":
        constraints["refusal_scope"] = design["refusal_scope"]
    return constraints


def validate_goal_basis(contract):
    """These two authored fields are required by the cross-variant goal judge."""
    if not isinstance(contract, dict) or not contract:
        raise ValueError("Goal-quality assessment requires a frozen formation_contract")
    direction = contract.get("focal_direction")
    if not isinstance(direction, str) or not direction.strip():
        raise ValueError("Missing frozen focal_direction")
    goals = contract.get("reasonable_goals")
    if (
        not isinstance(goals, list)
        or not goals
        or any(not isinstance(g, str) or not g.strip() for g in goals)
    ):
        raise ValueError("Missing frozen reasonable_goals")
