"""Portable immutable case; no production directory or job is required to run it."""

from typing import Any, Literal
from pydantic import Field, model_validator
from rho_bench.common import digest
from rho_bench.contracts.base import Model
from rho_bench.contracts.participants import CustomerView, ServiceEntry

CUSTOMER_FIELDS = (
    "customer_facts",
    "customer_needs",
    "opening_query",
    "customer_response_conditions",
    "customer_stop_conditions",
)
EXECUTION_FIELDS = ("business_time", "initial_environment", "runtime_entry", *CUSTOMER_FIELDS)
EVALUATION_FIELDS = ("judge_rubric", "expected_outcomes", "source_evidence")


class CasePackage(Model):
    schema_version: Literal["case-package-1", "case-package-2"] = "case-package-1"
    case_id: str
    scene_kind: str
    scene_version: str
    execution: dict[str, Any]
    evaluation: dict[str, Any]
    assets: dict[str, Any]
    persona: dict[str, Any] = Field(default_factory=dict)
    design: dict[str, Any] = Field(default_factory=dict)
    compiled_views: dict[str, Any] | None = None
    compilation: dict[str, Any] | None = None
    scoring_policy: Literal["owner-required-and-v1"] = "owner-required-and-v1"
    execution_hash: str
    evaluation_hash: str
    content_hash: str

    @model_validator(mode="after")
    def integrity(self):
        body = self.model_dump()
        actual = package_hashes(body)
        for key, value in actual.items():
            if getattr(self, key) != value:
                raise ValueError(f"Case package {key} mismatch")
        fields = set(EXECUTION_FIELDS)
        if self.schema_version == "case-package-2":
            fields.add("organization_instruction")
            instruction = self.execution.get("organization_instruction")
            if instruction is not None and (not isinstance(instruction, str) or not instruction.strip()):
                raise ValueError("Organization instruction must be nonempty text or null")
        if set(self.execution) != fields:
            raise ValueError("Execution contract fields mismatch")
        evaluation_fields = set(EVALUATION_FIELDS)
        if self.scene_kind == "saas" and {"expect_db", "expect_outcome"} & self.evaluation.keys():
            evaluation_fields.update({"expect_db", "expect_outcome"})
        if set(self.evaluation) != evaluation_fields:
            raise ValueError("Evaluation contract fields mismatch")
        from rho_bench.contracts.state_checks import validate_methods

        validate_methods(self.evaluation["judge_rubric"])
        if self.compiled_views is not None and set(self.compiled_views) != {"customer", "service_entry"}:
            raise ValueError("Compiled views require separate customer and service entry")
        if self.compiled_views is not None:
            CustomerView.model_validate(self.compiled_views["customer"])
            ServiceEntry.model_validate(self.compiled_views["service_entry"])
            if self.schema_version == "case-package-2":
                binding = (self.compilation or {}).get("view_binding", {})
                if (
                    binding.get("source_hash") != view_source_hash(self.execution)
                    or binding.get("views_hash") != digest(self.compiled_views)
                    or self.execution["opening_query"] not in binding.get("allowed_openings", [])
                ):
                    raise ValueError("Compiled views do not match their frozen source contract")
        return self

    def specification(self):
        return {**self.design, **self.execution, **self.evaluation, "seed_id": self.case_id}


def package_hashes(body):
    execution_body = {
        k: body.get(k)
        for k in ("scene_kind", "scene_version", "execution", "assets", "persona", "compiled_views")
    }
    utterances = (body.get("compilation") or {}).get("customer_utterance_contract")
    if utterances is not None:
        execution_body["customer_utterance_contract"] = utterances
    execution = digest(execution_body)
    evaluation = digest({"evaluation": body["evaluation"], "scoring_policy": body["scoring_policy"]})
    content = digest(
        {k: v for k, v in body.items() if k not in {"content_hash", "execution_hash", "evaluation_hash"}}
    )
    return dict(execution_hash=execution, evaluation_hash=evaluation, content_hash=content)


def view_source_hash(execution):
    """Opening variants are explicitly bound separately; organization instructions are agent-only."""
    return digest(
        {key: execution[key] for key in (*CUSTOMER_FIELDS, "runtime_entry") if key != "opening_query"}
    )


def bind_views(body, allowed_openings=None):
    body.setdefault("compilation", {})
    if body["compilation"] is None:
        body["compilation"] = {}
    body["compilation"]["view_binding"] = {
        "source_hash": view_source_hash(body["execution"]),
        "views_hash": digest(body["compiled_views"]),
        "allowed_openings": allowed_openings or [body["execution"]["opening_query"]],
    }
    return body


def seal_package(body):
    body = dict(body)
    body.setdefault("schema_version", "case-package-1")
    for key, default in [
        ("persona", {}),
        ("design", {}),
        ("compiled_views", None),
        ("compilation", None),
        ("scoring_policy", "owner-required-and-v1"),
    ]:
        body.setdefault(key, default)
    body.update(package_hashes(body))
    return CasePackage.model_validate(body)
