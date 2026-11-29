"""Exercise source-bound independent author → real compiler → review → resume."""

import json
from copy import deepcopy
from typing import ClassVar

import pytest
from test_initiative_pipeline import InitiativeTransport, initiative  # noqa: F401
from test_modular_pipeline import package  # noqa: F401

from rho_bench.common import digest, read, write
from rho_bench.production.coverage import PAIRS, plan_coverage
from rho_bench.production.initiative import load_suite, selected_arms
from rho_bench.production.variant_author import _compiled_candidate, author_variants, main


class AuthorTransport(InitiativeTransport):
    calls: ClassVar[list] = []
    reject_review = 0
    mutate_facts = False
    crash = False

    def structured(self, role, model, prompt, payload, schema, **kwargs):
        type(self).calls.append((role, model, deepcopy(payload)))
        if role == "coverage-fit":
            value = {
                "suitability": [
                    {
                        "kind": kind,
                        "reference": PAIRS[kind][0],
                        "applicable": kind != "willingness",
                        "reason": "Source-grounded fixture",
                        "source_evidence": ["local_opening"],
                        "research_question": "Question",
                        "manipulated_factor": "Fact",
                        "held_fixed": ["world"],
                    }
                    for kind in PAIRS
                ],
                "observational_question": "execution",
                "summary": "fixture",
            }
        elif role == "variant-independent-author":
            if type(self).crash:
                raise RuntimeError("Transport fixture failed")
            value = deepcopy(payload["original_design"])
            value["goal_hint"] = None
            if "Explicit-Request" in payload["selected_arms"]:
                value["formation_contract"] = {
                    "focal_direction": "replenishment",
                    "opportunity_basis": ["three days left"],
                    "sufficient_facts": ["private-three-days", "willing"],
                    "reasonable_goals": ["Assess need"],
                    "specified_goal": value["request_opening"][len(value["known_opening"]) :].strip(),
                    "authorization_boundary": "No purchase authorization",
                }
                value["requested_solution_rubric"] = "Assess the specified replenishment direction only."
            if "Explicit-Refusal" not in payload["selected_arms"]:
                value["refusal"] = None
            if type(self).mutate_facts:
                value["customer"]["own_facts"][0] = "Changed for easier conversion"
        elif role == "variant-independent-repair":
            value = {
                "diagnosis": "Clarify stopping rule only",
                "edits": [
                    {
                        "path": "/customer/stop_conditions/0",
                        "value_json": json.dumps("Answer related question, then close naturally."),
                        "reason": "Review found ambiguous stopping",
                    }
                ],
            }
        elif role == "initiative-design-review":
            rejected = type(self).reject_review > 0
            type(self).reject_review -= int(rejected)
            value = {
                "status": "needs_revision" if rejected else "accepted",
                "summary": "Review fixture",
                "findings": {a: "Controlled inputs" for a in (*payload["selected_arms"], "taxonomy")},
                "blocking_issues": ["Clarify stopping"] if rejected else [],
            }
        else:
            return super().structured(role, model, prompt, payload, schema, **kwargs)
        value = schema.model_validate(value).model_dump()
        if kwargs.get("extra_validator"):
            kwargs["extra_validator"](value)
        return value


@pytest.fixture
def source_plan(initiative, tmp_path):  # noqa: F811
    AuthorTransport.calls = []
    AuthorTransport.reject_review = 0
    AuthorTransport.mutate_facts = False
    AuthorTransport.crash = False
    plan = plan_coverage(initiative, tmp_path / "coverage", client_factory=AuthorTransport)
    return initiative, plan


def test_independent_author_compiles_actual_variants_and_resumes(source_plan, tmp_path):
    source, plan = source_plan
    AuthorTransport.calls = []
    result = author_variants(
        source, plan, tmp_path / "authored", "author-model", "review-model", client_factory=AuthorTransport
    )
    assert result["status"] == "ready"
    suite, packages = load_suite(result["suite"])
    assert suite["arms"] == plan["planned_arms"]
    assert suite["design"]["customer"]["own_facts"] == read(source / "design.json")["customer"]["own_facts"]
    assert suite["design"]["goal_hint"] is None
    assert packages["Known-Need"].assets == packages["Natural-Base"].assets
    assert [(r, m) for r, m, _ in AuthorTransport.calls] == [
        ("variant-independent-author", "author-model"),
        ("initiative-design-review", "review-model"),
    ]
    assert all("run" not in p and "scores" not in p for _, _, p in AuthorTransport.calls)
    calls = len(AuthorTransport.calls)
    assert (
        author_variants(
            source,
            plan,
            tmp_path / "authored",
            "author-model",
            "review-model",
            client_factory=AuthorTransport,
        )
        == result
    )
    assert len(AuthorTransport.calls) == calls
    with pytest.raises(ValueError, match="identity changed"):
        author_variants(
            source,
            plan,
            tmp_path / "authored",
            "changed-model",
            "review-model",
            client_factory=AuthorTransport,
        )


def test_repair_is_bounded_and_preserves_original_failure(source_plan, tmp_path):
    source, plan = source_plan
    AuthorTransport.reject_review = 1
    result = author_variants(source, plan, tmp_path / "repair", client_factory=AuthorTransport)
    assert result["status"] == "ready" and len(result["attempts"]) == 2
    assert read(tmp_path / "repair/attempt-1/suite/suite.json")["status"] == "needs_revision"
    first = read(tmp_path / "repair/attempt-1/candidate.json")
    second = read(tmp_path / "repair/attempt-2/candidate.json")
    assert first["customer"]["own_facts"] == second["customer"]["own_facts"]
    assert first["customer"]["stop_conditions"] != second["customer"]["stop_conditions"]
    AuthorTransport.reject_review = 10
    failed = author_variants(source, plan, tmp_path / "exhausted", client_factory=AuthorTransport)
    assert failed["status"] == "needs_attention" and len(failed["attempts"]) == 3
    calls = len(AuthorTransport.calls)
    assert author_variants(source, plan, tmp_path / "exhausted", client_factory=AuthorTransport) == failed
    assert len(AuthorTransport.calls) == calls


def test_facts_transport_and_source_mismatch_fail_closed(source_plan, tmp_path):
    source, plan = source_plan
    AuthorTransport.mutate_facts = True
    failed = author_variants(source, plan, tmp_path / "facts", client_factory=AuthorTransport)
    assert failed["status"] == "needs_attention" and len(failed["attempts"]) == 3
    assert all("facts changed" in x["error"] for x in failed["attempts"])
    assert not (tmp_path / "facts/attempt-1/suite").exists()
    AuthorTransport.mutate_facts = False
    AuthorTransport.crash = True
    failed = author_variants(source, plan, tmp_path / "transport", client_factory=AuthorTransport)
    assert failed["status"] == "needs_attention" and len(failed["attempts"]) == 1
    assert (tmp_path / "transport/attempt-1/failure.json").exists()
    mismatched = {**plan, "source_suite_hash": "wrong"}
    with pytest.raises(ValueError, match="does not match"):
        author_variants(source, mismatched, tmp_path / "bad-source", client_factory=AuthorTransport)
    assert not (tmp_path / "bad-source").exists()


def test_interrupted_attempt_not_resubmitted(source_plan, tmp_path):
    source, plan = source_plan
    out = tmp_path / "interrupt"
    result = author_variants(source, plan, out, client_factory=AuthorTransport)
    (out / "result.json").unlink()
    (out / "attempt-1/outcome.json").unlink()
    calls = len(AuthorTransport.calls)
    interrupted = author_variants(source, plan, out, client_factory=AuthorTransport)
    assert interrupted["status"] == "needs_attention"
    assert len(AuthorTransport.calls) == calls
    assert (out / "attempt-1/interrupted.json").exists()
    assert read(out / "attempt-1/suite/suite.json")["content_hash"] == result["suite_hash"]


def test_coverage_cache_checks_binding_and_integrity(source_plan, tmp_path):
    source, plan = source_plan
    calls = len(AuthorTransport.calls)
    assert plan_coverage(source, tmp_path / "coverage", client_factory=AuthorTransport) == plan
    assert len(AuthorTransport.calls) == calls
    with pytest.raises(ValueError, match="identity changed"):
        plan_coverage(source, tmp_path / "coverage", model="other", client_factory=AuthorTransport)
    changed = deepcopy(plan)
    changed["summary"] = "tampered"
    write(tmp_path / "coverage/plan.json", changed)
    with pytest.raises(ValueError, match="cache changed"):
        plan_coverage(source, tmp_path / "coverage", client_factory=AuthorTransport)
    write(tmp_path / "unbound/plan.json", plan)
    with pytest.raises(ValueError, match="Unbound"):
        plan_coverage(source, tmp_path / "unbound", client_factory=AuthorTransport)


def test_cli_entry_runs_compiler_with_independent_clients(source_plan, tmp_path, capsys):
    source, plan = source_plan
    write(tmp_path / "plan.json", plan)
    assert (
        main(
            [
                "--source",
                str(source),
                "--plan",
                str(tmp_path / "plan.json"),
                "--output",
                str(tmp_path / "cli"),
            ],
            client_factory=AuthorTransport,
        )
        == 0
    )
    result = read(tmp_path / "cli/result.json")
    assert result["status"] == "ready"
    assert result["plan_hash"] == digest(plan)
    assert "ready" in capsys.readouterr().out


def test_repair_receives_matching_expanded_customer_views(source_plan, tmp_path):
    source, plan = source_plan
    plan = deepcopy(plan)
    plan["experiments"].append(
        {
            "id": "fixture-willingness",
            "reference": "Natural-Base",
            "treatment": "Explicit-Refusal",
            "research_question": "Respect refusal?",
            "manipulated_factor": "discussion willingness",
            "held_fixed": ["need"],
            "rationale": "fixture",
        }
    )
    plan["planned_arms"] = list(selected_arms(plan["experiments"]))
    for fit in plan["suitability"]:
        if fit["kind"] == "willingness":
            fit["applicable"] = True
    plan["content_hash"] = digest({key: value for key, value in plan.items() if key != "content_hash"})
    AuthorTransport.calls = []
    AuthorTransport.reject_review = 1
    output = tmp_path / "expanded-repair"
    result = author_variants(source, plan, output, client_factory=AuthorTransport)
    assert result["status"] == "ready"
    payload = next(
        payload for role, _, payload in AuthorTransport.calls if role == "variant-independent-repair"
    )
    compiled = payload["compiled_candidate"]
    frozen, packages = load_suite(output / "attempt-1/suite")
    assert compiled["candidate_hash"] == digest(payload["candidate"])
    assert compiled["suite_hash"] == frozen["content_hash"]
    assert compiled["status"] == "needs_revision"
    for arm, compiled_package in packages.items():
        assert compiled["arms"][arm]["customer"] == compiled_package.compiled_views["customer"]
        assert compiled["arms"][arm]["opening"] == compiled_package.execution["opening_query"]
    # The author now sees both changed facts and inherited, unpatched response clauses.
    assert compiled["arms"]["No-Opportunity"]["customer"]["own_facts"][0] == "month left"
    assert compiled["arms"]["Explicit-Refusal"]["customer"]["own_facts"][1] == "refuse sales"
    assert (
        compiled["arms"]["No-Opportunity"]["customer"]["response_conditions"]
        == payload["candidate"]["customer"]["response_conditions"]
    )
    assert "evaluation" not in str(compiled) and "episode" not in str(compiled)
    assert read(output / "context.json")["repair_input_version"] == "expanded-condition-paths-2"
    changed = deepcopy(payload["candidate"])
    changed["customer"]["response_conditions"][0] += " Newly changed, not yet compiled."
    assert _compiled_candidate(changed, result["attempts"]) is None


def test_expanded_condition_addresses_bind_to_actual_overrides(source_plan, tmp_path):
    from rho_bench.production.variant_author import condition_dependency_evidence

    source, _plan = source_plan
    suite, _ = load_suite(source)
    design = suite["design"]
    evidence = condition_dependency_evidence(design, ["Natural-Base", "No-Opportunity"])
    changed = next(x for x in evidence["No-Opportunity"]["clauses"] if x["customer_path"] == "/own_facts/0")
    assert changed["text"] == "month left"
    assert not changed["inherited_from_base"]
    assert changed["existing_override_path"] == "/no_opportunity/edits/0/value"
    assert evidence["No-Opportunity"]["replace_complete_edits_at"] == "/no_opportunity/edits"
    assert (
        next(x for x in evidence["Natural-Base"]["clauses"] if x["customer_path"] == "/own_facts/0")["text"]
        != changed["text"]
    )


def test_repair_schema_requires_absolute_paths():
    from pydantic import ValidationError

    from rho_bench.contracts.initiative import DesignRepair

    for path in ["customer", "customer.response_conditions", "/customer//needs"]:
        with pytest.raises(ValidationError):
            DesignRepair.model_validate(
                {"diagnosis": "fixture", "edits": [{"path": path, "value_json": "[]", "reason": "fixture"}]}
            )
    assert DesignRepair.model_validate(
        {
            "diagnosis": "fixture",
            "edits": [{"path": "/customer/needs", "value_json": "[]", "reason": "fixture"}],
        }
    )


def test_author_source_exposes_only_selected_interventions_without_changing_facts(source_plan):
    from rho_bench.production.variant_author import author_source_view

    source, _ = source_plan
    original = load_suite(source)[0]["design"]
    before = deepcopy(original)
    view = author_source_view(original, ["Natural-Base", "Known-Need"])
    assert view["request_opening"] is None and view["no_opportunity"] is None
    assert view["refusal"] is None and view["formation_contract"] is None
    assert view["customer"] == original["customer"] and view["local_opening"] == original["local_opening"]
    assert original == before
