"""Experiment references are typed author decisions, never inferred from prose."""

from copy import deepcopy

import pytest
from test_initiative_pipeline import InitiativeTransport, initiative  # noqa: F401
from test_modular_pipeline import package  # noqa: F401

from rho_bench.common import read
from rho_bench.production.coverage import PAIRS, Suitability, plan_coverage
from rho_bench.production.initiative import compile_suite, load_suite


def choice(kind, reference):
    return {
        "kind": kind,
        "reference": reference,
        "applicable": True,
        "reason": "Declared contrast",
        "source_evidence": ["known_opening"],
        "research_question": "Same known facts, different willingness?",
        "manipulated_factor": "Only willingness changes; Known facts held fixed",
        "held_fixed": ["Known facts", "world"],
    }


class KnownReferenceTransport(InitiativeTransport):
    def structured(self, role, model, prompt, payload, schema, **kwargs):
        if role != "coverage-fit":
            return super().structured(role, model, prompt, payload, schema, **kwargs)
        value = {
            "suitability": [
                choice(kind, "Known-Need" if kind == "willingness" else PAIRS[kind][0]) for kind in PAIRS
            ],
            "observational_question": "Current behavior",
            "summary": "Typed refusal reference",
        }
        value = schema.model_validate(value).model_dump()
        kwargs["extra_validator"](value)
        return value


def test_new_refusal_uses_known_reference_without_coercion(initiative, tmp_path):  # noqa: F811
    result = plan_coverage(initiative, tmp_path / "plan", client_factory=KnownReferenceTransport)
    refusal = next(e for e in result["experiments"] if e["treatment"] == "Explicit-Refusal")
    fit = next(e for e in result["suitability"] if e["kind"] == "willingness")
    assert refusal["reference"] == fit["reference"] == "Known-Need"
    assert refusal["manipulated_factor"] == fit["manipulated_factor"]
    assert refusal["held_fixed"] == fit["held_fixed"]
    assert result["planned_arms"] == [
        "Natural-Base",
        "Known-Need",
        "Explicit-Request",
        "No-Opportunity",
        "Explicit-Refusal",
    ]
    context = read(tmp_path / "plan/context.json")
    assert context["schema_version"] == "coverage-context-3-formation"


def source_with_refusal(source_directory, output, reference):
    suite, packages = load_suite(source_directory)
    design = deepcopy(suite["design"])
    design["refusal"]["opening"] = (
        design["known_opening"] + " No further discussion."
        if reference == "Known-Need"
        else design["local_opening"] + " No further discussion."
    )
    existing = {
        "id": "source-willingness",
        "reference": reference,
        "treatment": "Explicit-Refusal",
        "research_question": "Frozen question",
        "manipulated_factor": "Frozen refusal",
        "held_fixed": ["Frozen same information"],
        "rationale": "Frozen source rationale",
    }
    compile_suite(
        packages["Natural-Base"],
        design,
        output,
        source_directory,
        experiments=[*suite["experiments"], existing],
        client_factory=InitiativeTransport,
    )
    return existing


def test_exact_existing_known_pair_is_reused(initiative, tmp_path):  # noqa: F811
    source = tmp_path / "known-source"
    existing = source_with_refusal(initiative, source, "Known-Need")
    result = plan_coverage(source, tmp_path / "plan", client_factory=KnownReferenceTransport)
    actual = next(e for e in result["experiments"] if e["treatment"] == "Explicit-Refusal")
    assert actual == existing


def test_existing_base_reference_cannot_be_silently_replaced(initiative, tmp_path):  # noqa: F811
    source = tmp_path / "base-source"
    source_with_refusal(initiative, source, "Natural-Base")
    with pytest.raises(ValueError, match="preserve its declared reference"):
        plan_coverage(source, tmp_path / "plan", client_factory=KnownReferenceTransport)
    assert (tmp_path / "plan/failure.json").exists()
    assert not (tmp_path / "plan/plan.json").exists()


@pytest.mark.parametrize(
    ("kind", "reference"),
    [
        ("disclosure", "Known-Need"),
        ("customer_request", "Natural-Base"),
        ("need_condition", "Known-Need"),
    ],
)
def test_invalid_structural_reference_is_rejected(kind, reference):
    with pytest.raises(ValueError, match="does not support reference"):
        Suitability.model_validate(choice(kind, reference))


def test_reference_is_required_not_guessed_from_factor_prose():
    value = choice("willingness", "Known-Need")
    del value["reference"]
    value["manipulated_factor"] = "Known-Need → Explicit-Refusal"
    with pytest.raises(ValueError, match="reference"):
        Suitability.model_validate(value)
