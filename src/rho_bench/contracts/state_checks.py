"""Declarative objective checks. No code execution or semantic inference."""

from typing import Any, Literal
from pydantic import Field, ValidationError, model_validator
from rho_bench.contracts.base import Model


def pointer(value):
    if value and not value.startswith("/"):
        raise ValueError("Paths must be JSON pointers (empty string selects root)")
    import re

    if re.search(r"~(?![01])", value):
        raise ValueError("Invalid JSON pointer escape")
    return value


class Operand(Model):
    source: Literal["literal", "initial", "final", "added"]
    value: Any = None
    path: str = ""
    where: dict[str, Any] = Field(default_factory=dict)
    project: str | None = None
    reduce: Literal["value", "one", "count", "sum"] = "value"
    identity_path: str | None = None

    @model_validator(mode="after")
    def valid(self):
        paths = [
            ("path", self.path),
            *[(f"where key {key!r}", key) for key in self.where],
            ("project", self.project),
            ("identity_path", self.identity_path),
        ]
        for field, p in paths:
            if p is not None:
                try:
                    pointer(p)
                except ValueError as error:
                    raise ValueError(
                        f"{field}={p!r}: {error}. Each where key and project is a row-relative JSON pointer, e.g. /customer_id; path selects the table, e.g. /lead."
                    ) from error
        if self.source == "literal":
            if "value" not in self.model_fields_set:
                raise ValueError("Literal requires explicit value (null is allowed)")
            if (
                self.path
                or self.where
                or self.project is not None
                or self.reduce != "value"
                or self.identity_path is not None
            ):
                raise ValueError("Literal cannot select state")
        elif "value" in self.model_fields_set and self.value is not None:
            raise ValueError("State operand cannot carry a literal value")
        if self.source == "added" and self.identity_path is None:
            raise ValueError(
                "source=added requires identity_path: a row-relative JSON pointer to the stable unique record key, including when reduce=count"
            )
        if self.source != "added" and self.identity_path is not None:
            raise ValueError(
                "identity_path is only allowed for source=added; remove it for this operand source"
            )
        return self


class Assertion(Model):
    id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    op: Literal["equals", "not_equals", "gte", "lte", "delta", "datetime_between"]
    left: Operand
    right: Operand
    expected_delta: float | int | None = None

    @model_validator(mode="after")
    def valid(self):
        if (self.op == "delta") != (self.expected_delta is not None):
            raise ValueError("delta requires expected_delta; other operators do not")
        return self


class StateBranch(Model):
    id: str = Field(min_length=1)
    assertions: list[Assertion] = Field(min_length=1)


class EvaluationMethod(Model):
    mode: Literal["llm", "state", "hybrid"]
    rationale: str = Field(min_length=1)
    # Program-observable applicability only. Semantic conditions belong in LLM criteria.
    when: list[Assertion] = Field(default_factory=list)
    branches: list[StateBranch] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid(self):
        if self.mode == "llm" and (self.when or self.branches):
            raise ValueError("LLM-only checks cannot declare state predicates")
        if self.mode != "llm" and not self.branches:
            raise ValueError("State/hybrid check requires at least one complete branch")
        branch_ids = [b.id for b in self.branches]
        assertion_ids = [a.id for a in self.when] + [a.id for b in self.branches for a in b.assertions]
        if len(branch_ids) != len(set(branch_ids)) or len(assertion_ids) != len(set(assertion_ids)):
            raise ValueError("Duplicate branch/assertion IDs")
        return self


class MethodValidationErrors(ValueError):
    """Field-local objective contract errors across the complete rubric."""

    def __init__(self, issues):
        self.issues = issues
        super().__init__("; ".join(f"{i['path']} ({i['judge_id']}): {i['message']}" for i in issues))


def validate_methods(rubric):
    ids = [row["id"] for row in rubric]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate Judge IDs")
    issues = []
    for index, row in enumerate(rubric):
        if "evaluation" in row:
            try:
                EvaluationMethod.model_validate(row["evaluation"])
            except ValidationError as error:
                for item in error.errors(include_url=False, include_input=False, include_context=False):
                    parts = ["judge_rubric", index, "evaluation", *item["loc"]]
                    path = "/" + "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in parts)
                    issues.append(
                        {
                            "path": path,
                            "judge_id": row["id"],
                            "message": item["msg"],
                            "validator": item["type"],
                        }
                    )
    if issues:
        raise MethodValidationErrors(issues)
