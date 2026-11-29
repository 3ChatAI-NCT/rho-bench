from typing import Literal
from pydantic import Field
from rho_bench.contracts.base import Model


class Check(Model):
    id: str
    status: Literal["pass", "fail", "unknown", "not_applicable"]
    evidence_ids: list[str] = Field(min_length=1)
    reason: str


class Assessment(Model):
    checks: list[Check]
    outcome: Check
    summary: str


class SimulationAudit(Model):
    status: Literal["valid", "invalid", "unknown"]
    evidence_ids: list[str] = Field(min_length=1)
    reason: str


class SimulationDisposition(Model):
    action: Literal["usable", "retry_simulator", "needs_attention"]
    responsibility: Literal["simulator", "audit", "contract", "uncertain"]
    material: bool
    evidence_ids: list[str] = Field(min_length=1)
    reason: str
