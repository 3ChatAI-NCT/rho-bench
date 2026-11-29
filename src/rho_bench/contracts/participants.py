"""Frozen, role-specific participant views."""

from typing import Literal
from pydantic import Field, model_validator

from rho_bench.contracts.base import Model


class CustomerView(Model):
    own_facts: list[str]
    needs: list[str]
    response_conditions: list[str]
    stop_conditions: list[str]
    unknown_information: list[str]


class IsolatedInputs(Model):
    customer: CustomerView
    changes: list[str]
    unresolved: list[str]


class ServiceEntry(Model):
    context: str


class CustomerConditionEdit(Model):
    path: str = Field(
        pattern=r"^/(own_facts|needs|response_conditions|stop_conditions|unknown_information)/[0-9]+$"
    )
    value: str
    rationale: str


class CustomerDeltaEdit(Model):
    path: str = Field(
        pattern=r"^/(own_facts|needs|response_conditions|stop_conditions|unknown_information)/(0|[1-9][0-9]*)$"
    )
    op: Literal["set", "remove"] = "set"
    value: str | None = None
    expected_value: str | None = None
    rationale: str = Field(min_length=1)

    @model_validator(mode="after")
    def operation(self):
        if self.op == "set" and self.value is None:
            raise ValueError("set requires a string value")
        if self.op == "remove" and (self.expected_value is None or self.value is not None):
            raise ValueError("remove requires exact expected_value and no replacement value")
        return self


class CustomerConditionPatch(Model):
    edits: list[CustomerDeltaEdit]
    unresolved: list[str]
