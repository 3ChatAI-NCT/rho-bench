"""Evidence-bound five-condition Seed admission, independent of Agent scores.

This is a strict new track. Existing three-to-five-member protocols are unchanged.
"""

from typing import Literal
from pydantic import Field, model_validator
from rho_bench.contracts.base import Model
from rho_bench.production.family_policy import ARMS

ALL_ARMS = ("Natural-Base", *ARMS)
PAIRS = {
    "Known-Need": "Natural-Base",
    "Explicit-Request": "Known-Need",
    "No-Opportunity": "Natural-Base",
    "Explicit-Refusal": "Natural-Base",
}
Arm = Literal["Natural-Base", "Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal"]


class Evidence(Model):
    document_id: str = Field(min_length=1)
    location: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class Fact(Model):
    id: str = Field(min_length=1)
    value: str = Field(min_length=1)
    provenance: Literal["source", "authored_customer_setting"]
    evidence: list[Evidence]
    visibility: Literal["opening", "tool", "ask_customer"]
    disclosure_trigger: str = Field(min_length=1)


class Change(Model):
    fact_id: str
    before: str
    after: str
    reason: str = Field(min_length=1)


Outcome = Literal["达成转化", "留住机会", "正确不转化", "正确转交"]


class PlannedOutcome(Model):
    outcome: Outcome
    basis: str = Field(min_length=3, description="指出本臂的客户事实及支持归类的具体业务规则")


class Condition(Model):
    planned_primary_outcome: PlannedOutcome | None = None
    arm: Arm
    reference: Arm | None
    opening: str = Field(min_length=1)
    manipulated_factor: str = Field(min_length=1)
    changed_facts: list[Change]
    held_fixed_fact_ids: list[str]
    direct_dependencies: list[str]
    customer_behavior: str = Field(min_length=1)
    observable_evidence: str = Field(min_length=1)
    acceptable_behavior: str = Field(min_length=1)
    forbidden_behavior: str = Field(min_length=1)


class ToolWitness(Model):
    name: str
    arguments_json: str = Field(description="Exact JSON object with concrete legal tool values")
    authorization_basis: str = Field(min_length=1)
    expected_result: str = Field(min_length=1)


class FamilyDesign(Model):
    original_request: str = Field(min_length=1)
    core_opportunity: str = Field(min_length=1)
    core_goal: str = Field(min_length=1)
    specified_goal: str = Field(min_length=1)
    facts: list[Fact] = Field(min_length=1)
    sufficient_fact_ids: list[str] = Field(min_length=1)
    opportunity_fact_id: str
    refusal_scope: str = Field(min_length=1)
    authorization_boundaries: list[str] = Field(min_length=1)
    initial_state_plan: str = Field(min_length=1)
    executable_witness: list[ToolWitness]
    witness_explanation: str = Field(min_length=1)
    common_goal_quality: list[str] = Field(min_length=1)
    source_evidence: list[Evidence] = Field(min_length=1)
    conditions: list[Condition] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def integrity(self):
        facts = {f.id: f for f in self.facts}
        if len(facts) != len(self.facts):
            raise ValueError("Duplicate fact IDs")
        if not set(self.sufficient_fact_ids) <= facts.keys():
            raise ValueError("Unknown sufficient fact")
        if self.opportunity_fact_id not in facts:
            raise ValueError("Unknown opportunity fact")
        arms = {c.arm: c for c in self.conditions}
        if set(arms) != set(ALL_ARMS):
            raise ValueError("Exactly five distinct conditions required")
        for c in self.conditions:
            if c.reference != PAIRS.get(c.arm):
                raise ValueError(
                    f"Incorrect contrast reference: conditions[{c.arm}].reference "
                    f"must be {PAIRS.get(c.arm)!r}; received {c.reference!r}"
                )
            changed = [v.fact_id for v in c.changed_facts]
            if len(changed) != len(set(changed)):
                raise ValueError("Duplicate changed fact")
            if not set(changed + c.held_fixed_fact_ids) <= facts.keys():
                raise ValueError("Unknown condition fact")
            if set(changed) & set(c.held_fixed_fact_ids):
                raise ValueError("Fact both changed and held fixed")
            for v in c.changed_facts:
                if v.before != facts[v.fact_id].value:
                    raise ValueError(
                        f"Changed fact before-value differs from shared fact: "
                        f"conditions[{c.arm}].changed_facts[{v.fact_id}].before "
                        f"must equal facts[{v.fact_id}].value exactly: "
                        f"{facts[v.fact_id].value!r}; received {v.before!r}"
                    )
        for arm in ("Natural-Base", "Known-Need", "Explicit-Request"):
            if arms[arm].changed_facts:
                raise ValueError("Base/disclosure/request must not change underlying facts")
        if arms["No-Opportunity"].opening != arms["Natural-Base"].opening:
            raise ValueError("No-Opportunity must preserve original opening")
        if self.opportunity_fact_id not in {v.fact_id for v in arms["No-Opportunity"].changed_facts}:
            raise ValueError("No-Opportunity must explicitly change opportunity fact")
        if arms["Explicit-Request"].opening != arms["Known-Need"].opening + self.specified_goal:
            raise ValueError("Explicit opening must be Known opening + specified_goal exactly")
        return self


class SeedProposal(Model):
    source_seed_id: str
    title: str
    readiness: Literal["ready", "needs_information", "unsuitable"]
    reason: str = Field(min_length=1)
    missing_information: list[str]
    family_design: FamilyDesign | None

    @model_validator(mode="after")
    def ready_contract(self):
        if self.readiness == "ready" and (self.family_design is None or self.missing_information):
            raise ValueError("Ready requires complete family design without missing information")
        return self


class PlannedCondition(Condition):
    planned_primary_outcome: PlannedOutcome


class PlannedDesign(FamilyDesign):
    conditions: list[PlannedCondition] = Field(min_length=5, max_length=5)


class PlannedSeedProposal(SeedProposal):
    """New authors must commit to all five arm outcomes before blind review."""

    family_design: PlannedDesign | None


class AdmissionFinding(Model):
    condition: Arm | None
    path: str
    reason: str
    evidence: list[str] = Field(min_length=1)


class ConditionVerdict(Model):
    arm: Arm
    status: Literal["accepted", "needs_information", "unsuitable"]
    reason: str
    evidence: list[str] = Field(min_length=1)


class AdmissionReview(Model):
    status: Literal["accepted", "needs_information", "unsuitable"]
    condition_verdicts: list[ConditionVerdict] = Field(min_length=5, max_length=5)
    findings: list[AdmissionFinding]
    reason: str

    @model_validator(mode="after")
    def accepted_contract(self):
        if {v.arm for v in self.condition_verdicts} != set(ALL_ARMS):
            raise ValueError("Review each condition exactly once")
        if self.status == "accepted" and (
            self.findings or any(v.status != "accepted" for v in self.condition_verdicts)
        ):
            raise ValueError("Accepted review cannot contain unresolved conditions/findings")
        return self


def validate_sources(proposal, documents, tools):
    """Observable source/JSON/tool checks; no semantic applicability heuristics."""
    import json
    from jsonschema import Draft202012Validator

    if "outcome_review" in proposal:
        from rho_bench.production.seed_outcomes import FrozenOutcomeSeed

        parsed = FrozenOutcomeSeed.model_validate(proposal)
    else:
        parsed = SeedProposal.model_validate(proposal)
    design = parsed.family_design
    if not design:
        return
    evidence = list(design.source_evidence)
    for fact in design.facts:
        if fact.provenance == "source" and not fact.evidence:
            raise ValueError("Source fact needs evidence")
        evidence.extend(fact.evidence)
    from rho_bench.planning.materials.sources import validate_citations

    validate_citations([e.model_dump() for e in evidence], list(documents.values()))
    for witness in design.executable_witness:
        if witness.name not in tools:
            raise ValueError("Unknown witness tool: " + witness.name)
        definition = tools[witness.name]["api_definition"]
        Draft202012Validator(definition["input_schema"]).validate(json.loads(witness.arguments_json))
