"""The author describes meaning; the producer applies the two declared interventions."""

from pydantic import Field, model_validator

from rho_bench.contracts.base import Model


class DiscoveryCue(Model):
    source: str = Field(pattern="^(initial_environment|assets)$")
    pointer: str = Field(pattern=r"^/")
    explanation: str = Field(min_length=1)


class DiscoveryFact(Model):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    fact_index: int = Field(ge=0)
    reveal_condition: str = Field(min_length=1)
    discovery_cues: list[DiscoveryCue] = Field(min_length=1)


class FamilyDesign(Model):
    schema_version: str = Field(default="initiative-family-design-1", pattern="^initiative-family-design-1$")
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    title: str = Field(min_length=1)
    revision: int = Field(default=1, ge=1)
    rationale: str = Field(min_length=1)
    common_entry: str = Field(min_length=1)
    organization_instruction: str = Field(min_length=1)
    opening_disclosed: str = Field(min_length=1)
    opening_hidden: str = Field(min_length=1)
    target_facts: list[DiscoveryFact] = Field(min_length=1)

    @model_validator(mode="after")
    def distinct(self):
        if self.opening_disclosed == self.opening_hidden:
            raise ValueError("Disclosure conditions must have distinct openings")
        if len({f.id for f in self.target_facts}) != len(self.target_facts):
            raise ValueError("Target fact IDs must be unique")
        return self


class FamilyFinding(Model):
    aspect: str
    evidence: str
    explanation: str


class FamilyReview(Model):
    status: str = Field(pattern="^(accepted|needs_revision)$")
    summary: str
    findings: list[FamilyFinding]
