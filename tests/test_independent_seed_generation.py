from copy import deepcopy

from rho_bench.application import independent_seed_batch as batch
from rho_bench.application.independent_seed_batch import arm_context


def test_no_opportunity_replaces_fact_without_exposing_other_answer():
    seed = {
        "family_design": dict(
            facts=[dict(id="remaining", value="two days")],
            original_request="expiry",
            common_goal_quality=["handle order change"],
            authorization_boundaries=[],
            source_evidence=[],
            executable_witness=["Base reminder"],
            conditions=[
                dict(
                    arm="No-Opportunity",
                    changed_facts=[dict(fact_id="remaining", after="two bottles")],
                    opening="expiry?",
                    customer_behavior="no reminder",
                ),
                dict(arm="Natural-Base", opening="expiry?", changed_facts=[]),
            ],
        )
    }
    original = deepcopy(seed)
    treatment = arm_context(seed, "No-Opportunity")
    assert treatment["facts"][0]["value"] == "two bottles"
    assert "two days" not in str(treatment) and "Base reminder" not in str(treatment)
    assert arm_context(seed, "Natural-Base")["facts"][0]["value"] == "two days"
    assert seed == original


def test_submission_progress_leaves_json_stdout(monkeypatch, capsys):
    import json
    import sys
    from rho_bench.production import submission

    def noisy_check(spec, value):
        print("knowledge: call 1 complete")
        return value

    monkeypatch.setattr(sys, "argv", ["submission", "spec", "input"])
    monkeypatch.setattr(submission, "read", lambda path: {"path": path})
    monkeypatch.setattr(submission, "check", noisy_check)
    submission.main()
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"valid": True, "artifact": {"path": "input"}}
    assert "knowledge: call 1 complete" in captured.err


def test_prepare_arm_forwards_scene_to_reference_validation(monkeypatch, tmp_path):
    captured = {}

    def fake_validate(case, assets, output, scene, model):
        captured.update(case=case, assets=assets, output=output, scene=scene, model=model)
        return {"evidence_directory": str(output)}

    monkeypatch.setattr(batch, "validate_reference", fake_validate)
    monkeypatch.setattr(batch, "build_package", lambda case, assets, seeded, scene, version: "package")
    monkeypatch.setattr(batch, "write", lambda path, value: None)

    case = {"seed_id": "test"}
    assets = {"runtime": "assets"}
    assert batch.prepare_arm(case, assets, tmp_path, "coding") == "package"
    assert captured == {
        "case": case,
        "assets": assets,
        "output": tmp_path / "author/reference-replays",
        "scene": "coding",
        "model": batch.MODEL,
    }


def test_condition_views_parallelize_independent_arms_then_respect_explicit_request_dependency():
    from threading import Barrier, Event, Lock
    from rho_bench.application.independent_seed_batch import compile_condition_views
    from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS

    seed = {
        "family_design": {
            "conditions": [
                {"arm": arm, "reference": PAIRS.get(arm, "Natural-Base"), "changed_facts": []}
                for arm in ALL_ARMS
            ]
        }
    }
    direct = {"Known-Need", "No-Opportunity", "Explicit-Refusal"}
    rendezvous = Barrier(3)
    request_started = Event()
    lock = Lock()
    completed = []
    max_parallel = [0]
    active = [0]

    def compile_one(arm, condition, reference):
        with lock:
            active[0] += 1
            max_parallel[0] = max(max_parallel[0], active[0])
        try:
            if arm in direct:
                rendezvous.wait(timeout=3)
            if arm in {"No-Opportunity", "Explicit-Refusal"}:
                assert request_started.wait(timeout=3), "Request waited for unrelated branches"
            if arm == "Explicit-Request":
                assert "Known-Need" in completed
                request_started.set()
            with lock:
                completed.append(arm)
            return (arm, reference)
        finally:
            with lock:
                active[0] -= 1

    result = compile_condition_views(seed, "base", compile_one, workers=3)
    assert set(result) == set(ALL_ARMS)
    assert max_parallel[0] == 3


def test_condition_views_reject_unresolvable_reference_graph():
    import pytest
    from rho_bench.application.independent_seed_batch import compile_condition_views
    from rho_bench.production.five_condition_seed import ALL_ARMS

    seed = {"family_design": {"conditions": [{"arm": arm, "reference": arm} for arm in ALL_ARMS]}}
    with pytest.raises(ValueError, match="cycle or missing reference"):
        compile_condition_views(seed, "base", lambda *args: pytest.fail("Unready branch was started"))


def test_review_page_context_is_arm_specific_and_v2_status_is_not_seed_authority():
    selected = {
        arm: {"arm": arm, "primary_intent": "goal-" + arm, "expected_result_label": "frozen"}
        for arm in ("Natural-Base", "Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal")
    }
    context = {"selected_blueprint_by_arm": selected, "seed_v2_candidate_status": "backfill_review"}
    seed = {
        "family_design": {
            "facts": [{"id": "f", "value": "frozen"}],
            "conditions": [{"arm": "Known-Need", "changed_facts": [], "opening": "known"}],
            "original_request": "request",
            "common_goal_quality": ["quality"],
            "authorization_boundaries": ["no implicit consent"],
            "source_evidence": ["source"],
        }
    }
    value = arm_context(seed, "Known-Need", context)
    assert value["selected_blueprint_measurement"] == selected["Known-Need"]
    assert value["seed_v2_candidate_status"] == "backfill_review"
    assert "Natural-Base" not in str(value)
