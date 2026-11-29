"""V4.1 Seed-only freeze gate. Legacy Seed drafts remain readable."""

from typing import Literal

from pydantic import Field, model_validator

from rho_bench.contracts.base import Model
from rho_bench.production.five_condition_seed import (
    ALL_ARMS,
    Arm,
    Condition,
    FamilyDesign,
    SeedProposal,
    Outcome,
)

LABELS = ("达成转化", "留住机会", "正确不转化", "正确转交")


class ExpectedOutcome(Model):
    outcome: Outcome
    seed_quote: str = Field(min_length=2)
    basis: str = Field(min_length=3)


class DatabaseScoringField(Model):
    field: str = Field(min_length=1)
    value: str


class DatabaseScoringConstraint(Model):
    fields: list[DatabaseScoringField] = Field(min_length=1)
    how: str = Field(min_length=1)


class DialogueScoringConstraint(Model):
    requirement: str = Field(min_length=1)
    evidence_to_inspect: str = Field(min_length=1)
    failure_example: str = Field(min_length=1)


class SeedScoringConstraint(Model):
    id: str = Field(min_length=1)
    branch_ids: list[str]
    db: DatabaseScoringConstraint | None = None
    judge: DialogueScoringConstraint | None = None

    @model_validator(mode="after")
    def has_scoring_method(self):
        if self.db is None and self.judge is None:
            raise ValueError("Scoring constraints require database or dialogue evidence")
        return self


class FrozenCondition(Condition):
    expected_primary_outcome: ExpectedOutcome
    scoring_constraints: list[SeedScoringConstraint] = Field(default_factory=list)


class FrozenDesign(FamilyDesign):
    conditions: list[FrozenCondition] = Field(min_length=5, max_length=5)


class FrozenOutcomeSeed(SeedProposal):
    family_design: FrozenDesign
    outcome_review: dict[str, str]
    readiness: Literal["ready"]


class ArmAssessment(Model):
    arm: Arm
    outcome: Outcome | None
    seed_quote: str = Field(min_length=2)
    basis: str = Field(min_length=3, description="事实和政策成立条件，或待补的确切条件")


class Assessment(Model):
    arms: list[ArmAssessment] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def complete(self):
        if {item.arm for item in self.arms} != set(ALL_ARMS):
            raise ValueError("Expected five distinct Seed arms")
        return self


def blind_design(design):
    return {
        **design,
        "conditions": [
            {k: v for k, v in c.items() if k not in ("planned_primary_outcome", "expected_primary_outcome")}
            for c in design["conditions"]
        ],
    }


def freeze_seed(proposal, reviewed, provenance):
    """Publish only complete families. Keep labels outside customer-facing views."""
    import copy

    by_arm = {r["arm"]: r for r in reviewed}
    if set(by_arm) != set(ALL_ARMS) or len(reviewed) != 5:
        raise ValueError("Missing or duplicate outcome review")
    import json
    from rho_bench.common import digest

    if provenance.get("seed_hash") != digest(proposal) or not provenance.get("policy_hash"):
        raise ValueError("Missing or stale Seed/policy binding")
    result = copy.deepcopy(proposal)
    conditions = result["family_design"]["conditions"]
    if len(conditions) != 5 or {c["arm"] for c in conditions} != set(by_arm):
        raise ValueError("Seed arms differ from review")
    visible = blind_design(result["family_design"])
    has_plan = any(c.get("planned_primary_outcome") is not None for c in conditions)
    for condition, facts in zip(conditions, visible["conditions"]):
        row = by_arm[condition["arm"]]
        if row["outcome"] not in LABELS:
            raise ValueError("Unresolved outcome for " + condition["arm"])
        shared = {k: v for k, v in proposal["family_design"].items() if k != "conditions"}
        if has_plan:
            plan = condition.get("planned_primary_outcome")
            if not plan or plan["outcome"] != row["outcome"]:
                raise ValueError(
                    "Revise Seed: design plan and independent result differ for " + condition["arm"]
                )
        text = json.dumps([shared, facts], ensure_ascii=False)
        if not row["basis"].strip() or not row["seed_quote"].strip() or row["seed_quote"] not in text:
            raise ValueError("Missing supporting evidence for " + condition["arm"])
        condition["expected_primary_outcome"] = {k: row[k] for k in ("outcome", "seed_quote", "basis")}
    result["outcome_review"] = provenance
    FrozenOutcomeSeed.model_validate(result)
    return result


def check_seed_batch(seeds, targets, tolerance_pp):
    """Selection gate for a single scene, counting all five conditions once per family."""
    from collections import Counter

    if set(targets) != set(LABELS) or sum(targets.values()) != 100 or min(targets.values()) < 0:
        raise ValueError("Scene target percentages must sum to 100")
    if not 0 <= tolerance_pp <= 100:
        raise ValueError("Invalid tolerance in percentage points")
    ids = set()
    counts = Counter()
    for seed in seeds:
        parsed = FrozenOutcomeSeed.model_validate(seed)
        if parsed.source_seed_id in ids:
            raise ValueError("Duplicate family")
        ids.add(parsed.source_seed_id)
        counts.update(c.expected_primary_outcome.outcome for c in parsed.family_design.conditions)
    total = sum(counts.values())
    delta = {k: 100 * counts[k] / total - targets[k] for k in LABELS} if total else {}
    return dict(
        total=total,
        delta_pp=delta,
        tolerance_pp=tolerance_pp,
        accepted=bool(total) and all(abs(v) <= tolerance_pp for v in delta.values()),
    )
