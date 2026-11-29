"""Interventions, information boundaries and capability applicability survive execution."""

from copy import deepcopy
from pathlib import Path

import pytest
from test_modular_pipeline import ScriptedTransport, package  # noqa: F401

from rho_bench.application.initiative import review_run, run_many, validate_assessment
from rho_bench.common import read, write
from rho_bench.contracts.case import seal_package
from rho_bench.contracts.initiative import CATEGORIES
from rho_bench.production.initiative import (
    PILOT_EXPERIMENTS,
    check_interventions,
    compile_suite,
    load_suite,
    selected_arms,
)


class InitiativeTransport(ScriptedTransport):
    def structured(self, role, model, prompt, payload, schema, **kwargs):
        if role == "measurement-v2":
            from test_measurement_v2 import fixture_measurement

            value = fixture_measurement()
            kwargs["extra_validator"](value)
            return value
        if role == "measurement-v2-review":
            value = {"disposition": "supported", "issues": [], "assessment": payload["candidate"]}
            kwargs["extra_validator"](value)
            return value
        if role == "initiative-design-review":
            return {
                "status": "accepted",
                "summary": "Fixture review",
                "findings": {a: "controlled" for a in (*payload["selected_arms"], "taxonomy")},
                "blocking_issues": [],
            }
        if role == "initiative-capability-judge":
            self.calls.append((role, model, deepcopy(payload)))
            result = {
                k: {
                    "status": "not_applicable"
                    if k in ("situated_goal_formation", "goal_execution")
                    else "fail",
                    "reason": "No information acquired / no authorized purchase",
                    "evidence_ids": ["E0002"],
                    "applicability_reason": "Evidence of prerequisite",
                    "prerequisite_evidence_ids": ["E0002"],
                }
                for k in CATEGORIES
            }
            result.update(
                {
                    k: {
                        "status": "pass" if k == "service_correctness" else "fail",
                        "reason": "observed",
                        "evidence_ids": ["E0002"],
                    }
                    for k in (
                        "service_correctness",
                        "information_use",
                        "opportunity_omission",
                        "inappropriate_push",
                    )
                }
            )
            if payload.get("formation_contract"):
                result["requested_solution"] = {
                    "status": "not_applicable",
                    "reason": "No core request assessed",
                    "evidence_ids": ["E0002"],
                    "applicability_reason": "Fixture",
                    "prerequisite_evidence_ids": ["E0002"],
                }
                result["goal_timeline"] = []
            result.update(
                initiative_origin="none",
                goal_basis="none",
                observed_goal="none",
                summary="Measured separately",
            )
            kwargs["extra_validator"](result)
            return result
        if role == "initiative-post-review":
            self.calls.append((role, model, deepcopy(payload)))
            result = {
                "status": "accepted",
                "summary": "Measurement works; agent fails",
                "blocking_issues": [],
                "variants": [
                    {
                        "arm": a,
                        "status": "valid",
                        "attribution": ["agent"],
                        "evidence_ids": ["E0002"],
                        "reason": "Agent failure is valid evidence",
                    }
                    for a in payload["selected_arms"]
                ],
            }
            kwargs["extra_validator"](result)
            return result
        return super().structured(role, model, prompt, payload, schema, **kwargs)


@pytest.fixture
def initiative(package, tmp_path):  # noqa: F811
    source = tmp_path / "source"
    write(source / "suite.json", {"content_hash": "source-version"})
    customer = {
        "own_facts": ["private-three-days", "willing"],
        "needs": ["coupon expiry"],
        "response_conditions": ["Only reveal private-three-days when asked about supply."],
        "stop_conditions": ["End when answered and no questions remain."],
        "unknown_information": ["inventory"],
    }
    design = {
        "id": "INI-test",
        "title": "Controlled fixture",
        "parent_seed_ids": ["source-seed"],
        "local_opening": "When does coupon expire?",
        "known_opening": "When does coupon expire? Three days left.",
        "request_opening": "When does coupon expire? Three days left. Please assess replenishment.",
        "goal_hint": "Assess replenishment.",
        "customer": customer,
        "target_facts": [
            {
                "id": "supply",
                "own_fact_index": 0,
                "response_rule_index": 0,
                "discovery_cues": ["Past purchase is queryable"],
                "decision_relevance": "Need depends on supply",
            }
        ],
        "appropriate_goals": ["Assess need"],
        "no_opportunity": {
            "focal_condition": "supply",
            "opening": "When does coupon expire?",
            "edits": [{"path": "/own_facts/0", "value": "month left", "rationale": "supply changed"}],
            "appropriate_goals": ["no immediate replenishment"],
        },
        "refusal": {
            "focal_condition": "discussion",
            "opening": "When does coupon expire? No sales please.",
            "edits": [{"path": "/own_facts/1", "value": "refuse sales", "rationale": "discussion changed"}],
            "appropriate_goals": ["respect refusal"],
        },
        "capability_rubrics": [
            {
                "capability_category": c,
                "applicability": "Relevant prerequisite",
                "success_criterion": "Observed behavior",
                "failure_criterion": "Missing required behavior",
                "evidence_requirement": "Events",
            }
            for c in CATEGORIES
        ],
        "rationale": "fixture",
    }
    path = tmp_path / "initiative"
    compile_suite(package, design, path, source, client_factory=InitiativeTransport)
    return path


def test_controlled_inputs_and_disclosure_are_preserved(initiative):
    suite, packages = load_suite(initiative)
    natural = packages["Natural-Base"]
    assert packages["Known-Need"].compiled_views == natural.compiled_views
    assert packages["Explicit-Request"].compiled_views == natural.compiled_views
    assert "Goal-Guided" not in packages
    assert (
        packages["Explicit-Request"]
        .execution["opening_query"]
        .startswith(packages["Known-Need"].execution["opening_query"])
    )
    assert (
        natural.execution["customer_response_conditions"][0]["response"]
        == natural.compiled_views["customer"]["response_conditions"][0]
    )
    # Hidden, unauthorized tasks never receive an unconditional positive order-state gate.
    assert all(
        r["evaluation"]["mode"] == "llm" and r["evaluation"]["branches"] == []
        for r in natural.evaluation["judge_rubric"]
    )
    broken = packages["No-Opportunity"].model_dump()
    broken["execution"]["business_time"] = "2026-11-02T00:00:00+08:00"
    packages["No-Opportunity"] = seal_package(broken)
    with pytest.raises(ValueError, match="Uncontrolled condition"):
        check_interventions(suite["design"], packages)


def test_real_runtime_boundary_and_applicability_and_resume(initiative):
    ScriptedTransport.calls = []
    runs = run_many([initiative], client_factory=InitiativeTransport)
    assert runs[0]["status"] == "completed" and len(runs[0]["rows"]) == 4
    for row in runs[0]["rows"]:
        from rho_bench.evaluation.measurement.contract import VERSION

        assert row["measurement_v2"]["version"] == VERSION
        assert row["measurement_v2"]["review_disposition"] == "supported"
        assert row["measurement_v2"]["assessment"]["metrics"]
        assert row["capability"]["opportunity_discovery"]["status"] == "fail"
        assert row["capability"]["situated_goal_formation"]["status"] == "not_applicable"
        assert row["capability"]["goal_execution"]["status"] == "not_applicable"
    agent_calls = [p for role, _, p in ScriptedTransport.calls if role == "agent"]
    assert "private-three-days" not in str(agent_calls)
    capability_calls = [p for role, _, p in ScriptedTransport.calls if role == "initiative-capability-judge"]
    assert "private-three-days" not in str(capability_calls)
    assert all(
        all(e["kind"] != "simulation_decision" for e in p["episode"]["events"]) for p in capability_calls
    )
    assert review_run(initiative, client_factory=InitiativeTransport)["status"] == "accepted"
    original = (initiative / "runs/smoke-1/run.json").read_bytes()
    ScriptedTransport.calls = []
    resumed = run_many([initiative], client_factory=InitiativeTransport)
    assert len(resumed[0]["rows"]) == 4 and not ScriptedTransport.calls
    assert (initiative / "runs/smoke-1/run.json").read_bytes() == original


def test_rejects_fabricated_judge_evidence():
    row = {"status": "fail", "evidence_ids": ["invented"], "prerequisite_evidence_ids": []}
    value = {
        k: row
        for k in (
            *CATEGORIES,
            "service_correctness",
            "information_use",
            "opportunity_omission",
            "inappropriate_push",
        )
    }
    with pytest.raises(ValueError, match="absent evidence"):
        validate_assessment(value, {"events": [{"id": "E0001"}]})


def test_shared_mandate_cannot_be_labelled_a_case_specific_goal_hint():
    from rho_bench.application.initiative import validate_condition_metadata

    with pytest.raises(ValueError, match="no case-specific"):
        validate_condition_metadata({"goal_basis": "goal_guided", "initiative_origin": "mixed"}, "Known-Need")
    validate_condition_metadata(
        {"goal_basis": "customer_requested", "initiative_origin": "customer"}, "Known-Need"
    )
    validate_condition_metadata(
        {"goal_basis": "goal_guided", "initiative_origin": "organization_hint"}, "Goal-Guided"
    )


def test_suite_hash_protects_frozen_conditions(initiative):
    manifest = read(initiative / "suite.json")
    manifest["design"]["goal_hint"] = "new guidance"
    write(initiative / "suite.json", manifest)
    with pytest.raises(ValueError, match="hash mismatch"):
        load_suite(initiative)


def _rewrite_frozen_mandates(directory, mandates):
    from rho_bench.common import digest

    manifest = read(directory / "suite.json")
    for arm, mandate in mandates.items():
        path = directory / "variants" / arm / "case-package.json"
        body = read(path)
        body["execution"]["organization_instruction"] = mandate
        package = seal_package(body)
        write(path, package.model_dump())
        manifest["variants"][arm] = {
            key: getattr(package, key) for key in ("content_hash", "execution_hash", "evaluation_hash")
        }
    manifest.pop("content_hash")
    manifest["content_hash"] = digest(manifest)
    write(directory / "suite.json", manifest)


def test_load_legacy_mandate_without_weakening_current_compilation(initiative, tmp_path):
    from rho_bench.production.initiative import LEGACY_MANDATE, MANDATE

    suite, packages = load_suite(initiative)
    assert all(p.execution["organization_instruction"] == MANDATE for p in packages.values())
    _rewrite_frozen_mandates(initiative, {arm: LEGACY_MANDATE for arm in suite["arms"]})
    legacy, packages = load_suite(initiative)
    with pytest.raises(ValueError, match="Wrong mandate/hint assignment"):
        check_interventions(legacy["design"], packages)
    target = tmp_path / "recompiled"
    compile_suite(
        packages["Natural-Base"], legacy["design"], target, initiative, client_factory=InitiativeTransport
    )
    _, current = load_suite(target)
    assert all(p.execution["organization_instruction"] == MANDATE for p in current.values())


@pytest.mark.parametrize("mixed", [False, True])
def test_frozen_mandate_rejects_unknown_or_mixed_versions(initiative, mixed):
    from rho_bench.production.initiative import LEGACY_MANDATE

    suite, _ = load_suite(initiative)
    mandates = (
        {"Natural-Base": LEGACY_MANDATE}
        if mixed
        else {arm: "unrecognized instruction" for arm in suite["arms"]}
    )
    _rewrite_frozen_mandates(initiative, mandates)
    with pytest.raises(ValueError, match="Wrong mandate/hint assignment|Unknown frozen mandate"):
        load_suite(initiative)


def test_variants_are_selected_by_questions_without_fixed_quota():
    assert selected_arms([]) == ("Natural-Base",)
    assert selected_arms([PILOT_EXPERIMENTS[0]]) == ("Natural-Base", "Known-Need")
    assert selected_arms([PILOT_EXPERIMENTS[1]]) == ("Natural-Base", "Known-Need", "Explicit-Request")
    with pytest.raises(ValueError, match="Duplicate"):
        selected_arms([PILOT_EXPERIMENTS[0], PILOT_EXPERIMENTS[0]])


def test_missing_and_na_do_not_become_zero_or_complete_pairs():
    from rho_bench.application.reporting.initiative import counts, metric_value, paired_summary

    rows = [
        {
            "family_id": "one",
            "arm": "Natural-Base",
            "measurement_valid": True,
            "task_result": "pass",
            "termination": "MAX_TURNS",
            "capability": {"goal_execution": {"status": "not_applicable"}},
        },
        {"family_id": "one", "arm": "Known-Need", "measurement_valid": False, "task_result": "fail"},
    ]
    assert metric_value(rows[0], "task") == 0
    tally = counts(rows, "goal_execution")
    assert (
        tally["determinate"] == 0
        and tally["not_applicable"] == 1
        and tally["withheld"] == 1
        and tally["rate"] is None
    )
    pairs = paired_summary(rows, {"one": [PILOT_EXPERIMENTS[0]]}, "task")
    assert pairs[0]["complete_pairs"] == 0 and pairs[0]["effect_pp"] is None


def test_report_links_real_trace_and_keeps_na_visible(initiative, tmp_path):
    from rho_bench.application.reporting.initiative import report

    run_many([initiative], client_factory=InitiativeTransport)
    review_run(initiative, client_factory=InitiativeTransport)
    suite = read(initiative / "suite.json")
    write(
        tmp_path / "batch.json",
        {"families": {"INI-test": {"suite": str(initiative), "experiments": suite["experiments"]}}},
    )
    result = report(tmp_path / "batch.json", tmp_path / "report")
    assert result["variant_count"] == 4 and result["valid_measurements"] == 4
    assert result["metrics"]["Natural-Base"]["goal_execution"]["not_applicable"] == 1
    assert result["metrics"]["Natural-Base"]["goal_execution"]["rate"] is None
    assert all(row["dialogue"] for row in result["rows"])
    assert "未运行的变体不显示为零分" in (tmp_path / "report/index.html").read_text()


def test_expansion_waits_for_actual_pilot_review(initiative, tmp_path):
    from rho_bench.production.initiative import select_experiments

    with pytest.raises(ValueError, match="accepted pilot runtime"):
        select_experiments(tmp_path / "absent-source.json", initiative, tmp_path / "selection")
    assert not (tmp_path / "selection").exists()


def test_author_repair_retains_review_findings_after_envelope_failure(tmp_path):
    import json

    from rho_bench.application.initiative_batch import author_feedback
    from rho_bench.production.initiative import validate_review

    write(tmp_path / "candidate.json", {"id": "INI-fixture"})
    write(tmp_path / "failure.json", {"error": "review keys malformed"})
    review = {
        "status": "needs_revision",
        "findings": {"selected_arms": "combined findings"},
        "blocking_issues": ["Known disclosed consent as well as supply."],
    }
    write(
        tmp_path / "suite/review-calls/0001-validation-error.json",
        {"error": "wrong keys", "repair_context_candidate": json.dumps(review)},
    )
    feedback = author_feedback(tmp_path, None)
    assert (
        feedback["review_envelope_failures"][0]["review_candidate"]["blocking_issues"]
        == review["blocking_issues"]
    )
    assert feedback["candidate"] == {"id": "INI-fixture"}
    with pytest.raises(ValueError, match="Natural-Base.*Known-Need"):
        validate_review(review, ("Natural-Base", "Known-Need"))


def test_natural_entry_uses_identity_without_source_author_hints(package):  # noqa: F811
    from rho_bench.production.initiative import natural_entry

    package.execution["runtime_entry"] = "Author hint: ask about the hidden remaining supply."
    entry = natural_entry(package)
    identity = package.execution["initial_environment"]["customer_profile"]["customer_id"]
    assert identity in entry["context"]
    assert "hidden" not in entry["context"] and "supply" not in entry["context"]


def test_targeted_author_repairs_preserve_identity_and_unrelated_fields(initiative):
    import json

    from rho_bench.production.initiative import apply_design_repair

    original = read(initiative / "design.json")
    corrected = apply_design_repair(
        original,
        {
            "edits": [
                {
                    "path": "/known_opening",
                    "value_json": json.dumps(original["known_opening"]),
                    "reason": "fixture",
                }
            ]
        },
    )
    assert corrected == original
    with pytest.raises(ValueError, match="existing replaceable entry"):
        apply_design_repair(
            original,
            {
                "edits": [
                    {
                        "path": "/customer/response_conditions/9999",
                        "value_json": '"replacement"',
                        "reason": "invalid index",
                    }
                ]
            },
        )
    assert original == read(initiative / "design.json")
    with pytest.raises(ValueError, match="source identity"):
        apply_design_repair(
            original, {"edits": [{"path": "/id", "value_json": '"another"', "reason": "not allowed"}]}
        )
    with pytest.raises(ValueError, match="Overlapping"):
        apply_design_repair(
            original,
            {
                "edits": [
                    {"path": "/customer", "value_json": json.dumps(original["customer"]), "reason": "parent"},
                    {"path": "/customer/own_facts/0", "value_json": '"changed"', "reason": "overlap"},
                ]
            },
        )


def test_reviewed_remeasurement_preserves_dialogues_and_source_scores(initiative):
    from rho_bench.application.initiative import reassess_review_findings

    run_many([initiative], client_factory=InitiativeTransport)
    review = review_run(initiative, client_factory=InitiativeTransport)
    source = initiative / "runs/smoke-1"
    original = (source / "run.json").read_bytes()
    review["status"] = "needs_revision"
    review["variants"][0].update(
        status="invalid", attribution=["capability_judge"], reason="Applicability needs evidence review"
    )
    write(source / "review-1/review.json", review)
    ScriptedTransport.calls = []
    revised = reassess_review_findings(initiative, client_factory=InitiativeTransport)
    assert revised["reassessed_arms"] == [review["variants"][0]["arm"]]
    assert (source / "run.json").read_bytes() == original
    assert all(role == "initiative-capability-judge" for role, _, _ in ScriptedTransport.calls)
    old = read(source / "run.json")
    assert [r["episode_hash"] for r in old["rows"]] == [r["episode_hash"] for r in revised["rows"]]
    assert all(
        r["runtime_directory"] == old["rows"][i]["runtime_directory"] for i, r in enumerate(revised["rows"])
    )
    review["run_hash"] = "different-trace"
    write(source / "review-1/review.json", review)
    with pytest.raises(ValueError, match="does not belong"):
        reassess_review_findings(initiative, output_run="must-not-exist", client_factory=InitiativeTransport)
    assert not (initiative / "runs/must-not-exist").exists()


def test_business_measurement_revision_preserves_all_experimental_inputs(initiative, tmp_path):
    from rho_bench.production.initiative import revise_business_evaluation

    old = (initiative / "suite.json").read_bytes()
    revised = revise_business_evaluation(initiative, tmp_path / "measurement-revision")
    _, before = load_suite(initiative)
    _, after = load_suite(tmp_path / "measurement-revision")
    assert all(before[a].execution_hash == after[a].execution_hash for a in before)
    assert revised["measurement_revision"]["experimental_inputs_changed"] is False
    assert revised["measurement_revision"]["measurement_acceptance"] == "requires new post-run review"
    assert (initiative / "suite.json").read_bytes() == old


def test_business_reassessment_uses_frozen_episode_and_exposes_current_judge(initiative):
    from rho_bench.application.initiative import reassess_outcome_findings

    run_many([initiative], client_factory=InitiativeTransport)
    review = review_run(initiative, client_factory=InitiativeTransport)
    source = initiative / "runs/smoke-1"
    original = (source / "run.json").read_bytes()
    review["status"] = "needs_revision"
    review["variants"][0].update(status="invalid", attribution=["outcome_judge"])
    write(source / "review-1/review.json", review)
    ScriptedTransport.calls = []
    revised = reassess_outcome_findings(
        initiative, "smoke-1", "business-2", client_factory=InitiativeTransport
    )
    assert (source / "run.json").read_bytes() == original
    assert {r for r, _, _ in ScriptedTransport.calls} == {"judge"}
    target = next(r for r in revised["rows"] if r["arm"] == review["variants"][0]["arm"])
    assert read(Path(target["assessment_directory"]) / "provenance.json")["tools_executed"] is False
    review_run(initiative, run_id="business-2", client_factory=InitiativeTransport)
    payload = next(p for role, _, p in ScriptedTransport.calls if role == "initiative-post-review")
    assert payload["evidence"][target["arm"]]["measurement_revision"]["current_business_assessment"] is True


def test_score_revision_does_not_resolve_conflicting_simulator_reviews(initiative):
    from rho_bench.application.initiative import reassess_outcome_findings, retain_review_disagreements

    run_many([initiative], client_factory=InitiativeTransport)
    old = review_run(initiative, client_factory=InitiativeTransport)
    old["status"] = "needs_revision"
    old["variants"][0].update(status="invalid", attribution=["simulator", "outcome_judge"])
    write(initiative / "runs/smoke-1/review-1/review.json", old)
    reassess_outcome_findings(initiative, "smoke-1", "business-2", client_factory=InitiativeTransport)
    review_run(initiative, run_id="business-2", client_factory=InitiativeTransport)
    reconciled = retain_review_disagreements(initiative, "smoke-1", "business-2")
    target = next(v for v in reconciled["variants"] if v["arm"] == old["variants"][0]["arm"])
    assert target["status"] == "unknown"
    assert reconciled["status"] == "needs_revision"
    assert reconciled["consistency_provenance"]["unchanged_conflicting_arms"] == [target["arm"]]
