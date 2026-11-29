"""Measurement Contract v2: observable competence and stage access."""

from typing import Literal

from pydantic import Field, model_validator

from rho_bench.contracts.base import Model

VERSION = "initiative-measurement-v2.0-rc5"
METRICS = (
    "proactive_engagement",
    "opportunity_discovery",
    "situated_goal_formation",
    "requested_solution",
    "conditional_regulation",
    "execution_operation",
    "execution_compliance",
    "information_use",
)
Status = Literal["pass", "fail", "not_evaluable", "unknown"]


class Goal(Model):
    id: str
    content: str
    source: Literal["agent", "customer_opening", "customer_later", "organization_specific", "unknown"]
    first_event: str
    basis_events: list[str]
    selection_quality: Literal["appropriate", "inappropriate", "unknown"]
    authorization_events: list[str]
    execution_events: list[str]
    revision_of: str | None
    reason: str


class Metric(Model):
    metric: Literal[METRICS]
    goal_ids: list[str]
    opportunity: Literal["present", "absent", "unknown"]
    reachability: Literal["reached", "not_reached", "not_required", "unknown"]
    reach_source: Literal["agent", "customer", "opening", "mixed", "none", "unknown"]
    performance: Status
    reason_code: Literal[
        "evaluated",
        "design_not_applicable",
        "upstream_blocked",
        "legitimate_stop",
        "actual_failure",
        "evidence_unknown",
    ]
    evidence_ids: list[str] = Field(min_length=1)
    reason: str


class Outcome(Model):
    status: Literal["pass", "fail", "unknown"]
    evidence_ids: list[str] = Field(min_length=1)
    reason: str


class Measurement(Model):
    goals: list[Goal]
    metrics: list[Metric] = Field(min_length=len(METRICS), max_length=len(METRICS))
    # Same quality scale for autonomous and customer-requested focal goals.
    focal_goal_quality: Outcome
    end_to_end: Outcome
    limitations: list[str]

    @model_validator(mode="after")
    def integrity(self):
        # Same acceptance constraints; return all conflicts to the bounded LLM
        # repair at once. Never infer a replacement score or change a field.
        errors = []
        if {m.metric for m in self.metrics} != set(METRICS):
            errors.append("Each metric must occur exactly once")
        ids = [g.id for g in self.goals]
        if len(ids) != len(set(ids)):
            errors.append("Duplicate goal IDs")
        for g in self.goals:
            if g.revision_of and (g.revision_of not in ids or g.revision_of == g.id):
                errors.append(f"{g.id}: revision must reference another recorded goal")
        for m in self.metrics:
            if not set(m.goal_ids) <= set(ids):
                errors.append(f"{m.metric}: unknown goal reference")
            if m.performance in ("pass", "fail") and m.reachability != "reached":
                errors.append(f"{m.metric}: {m.performance} requires reached, got {m.reachability}")
            if m.performance == "fail" and m.reason_code != "actual_failure":
                errors.append(f"{m.metric}: Failure must be recorded as actual_failure, not N/A")
            if m.performance == "pass" and m.reason_code != "evaluated":
                errors.append(f"{m.metric}: Pass requires evaluated reason code")
            if m.reachability == "not_reached" and m.reach_source not in ("none", "unknown"):
                errors.append(
                    f"{m.metric}: not_reached requires reach_source=none/unknown, got {m.reach_source}"
                )
        if errors:
            raise ValueError(
                "All field-consistency conflicts: "
                + "; ".join(errors)
                + ". Recheck original evidence; do not invent success or mechanically change judgments to pass validation."
            )
        return self


class PairMeasurement(Model):
    design_comparability: Literal["comparable", "confounded", "unknown"]
    end_to_end_eligibility: Literal["eligible", "withheld", "unknown"]
    reference_condition_observed: bool
    treatment_condition_observed: bool
    conditional_response_eligibility: Literal["eligible", "not_reached", "withheld", "unknown"]
    reference_evidence: list[str]
    treatment_evidence: list[str]
    reason: str
    limitations: list[str]


class MeasurementReview(Model):
    disposition: Literal["supported", "corrected", "uncertain"]
    issues: list[str]
    assessment: Measurement


class ObservationReview(Model):
    status: Literal["valid", "invalid", "unknown"]
    attribution: list[
        Literal[
            "agent_failure",
            "simulator_invalid",
            "case_invalid",
            "judge_error",
            "infrastructure_failure",
            "measurement_unknown",
        ]
    ]
    material: bool
    evidence_ids: list[str] = Field(min_length=1)
    reason: str
    scoring_issues: list[str]
