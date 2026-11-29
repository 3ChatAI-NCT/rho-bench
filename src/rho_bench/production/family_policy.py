"""Shared owner/variant production contract; cardinality is not semantic validity."""

from pathlib import Path
from typing import Literal
from pydantic import Field, model_validator
from rho_bench.contracts.base import Model

ARMS = ("Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal")
PROMPT = (Path(__file__).with_name("prompts") / "family-generation.md").read_text()


class FamilyPolicy(Model):
    min_members: int = Field(default=3, ge=3, le=5)
    target_members: int = Field(default=4, ge=3, le=5)
    max_members: int = Field(default=5, ge=3, le=5)

    @model_validator(mode="after")
    def order(self):
        if not self.min_members <= self.target_members <= self.max_members:
            raise ValueError("Invalid family cardinality ordering")
        return self


class ConditionAssessment(Model):
    arm: Literal["Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal"]
    status: Literal["selected", "unsupported"]
    evidence: list[str] = Field(min_length=1)
    reason: str


class FamilyPlan(Model):
    assessments: list[ConditionAssessment] = Field(min_length=4, max_length=4)
    target_members: int = Field(ge=3, le=5)
    shortfall_reason: str | None


def validate_coverage(family, policy):
    from rho_bench.production.initiative import selected_arms

    arms = selected_arms(family["experiments"])
    coverage = family["coverage"]
    if {x["arm"] for x in coverage} != set(ARMS) or len(coverage) != 4:
        raise ValueError("Assess each of the four intervention types exactly once")
    if {x["arm"] for x in coverage if x["status"] == "selected"} != set(arms) - {"Natural-Base"}:
        raise ValueError("Coverage declarations do not match generated arms")
    if not policy.min_members <= len(arms) <= policy.max_members:
        raise ValueError(
            f"Family requires {policy.min_members}–{policy.max_members} members including Natural-Base; got {len(arms)}. Do not invent conditions: explain source conflict if blocked."
        )
    return arms


def owner_plan_schema():
    schema = FamilyPlan.model_json_schema()
    definitions = schema.pop("$defs", {})
    return schema, definitions


def validate_owner_plan(value):
    plan = value.get("family_plan")
    if value["decision"] == "reject" and plan is None:
        return
    if plan is None:
        raise ValueError("Family-enabled owner must submit family_plan outside runtime artifact")
    parsed = FamilyPlan.model_validate(plan)
    if {a.arm for a in parsed.assessments} != set(ARMS):
        raise ValueError("Owner must assess all four intervention types")
    selected = {a.arm for a in parsed.assessments if a.status == "selected"}
    if "Explicit-Request" in selected and "Known-Need" not in selected:
        raise ValueError("Explicit-Request requires Known-Need")
    if len(selected) + 1 < 3 and not parsed.shortfall_reason:
        raise ValueError("Insufficient family plan needs evidence-bound shortfall reason")
