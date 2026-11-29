"""Planning handoff. Semantic feasibility belongs to the author, not these checks."""

from typing import Any
from pydantic import Field, model_validator
from rho_bench.contracts.base import Model


class CaseSlot(Model):
    id: str
    seed_ids: list[str] = Field(min_length=1)
    design: dict[str, Any]
    reason: str


class BatchPlan(Model):
    id: str
    scene_hash: str
    blueprint_hash: str
    preferences: str
    target_count: int = Field(ge=1)
    slots: list[CaseSlot]
    shortages: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_slots(self):
        if len({s.id for s in self.slots}) != len(self.slots):
            raise ValueError("Duplicate slot IDs")
        if len(self.slots) > self.target_count:
            raise ValueError("More slots than requested")
        if len(self.slots) < self.target_count and not self.shortages:
            raise ValueError("Missing slots require a declared shortage")
        return self
