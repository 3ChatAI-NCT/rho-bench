"""Research controls must survive compilation, runtime and independent scoring."""

from copy import deepcopy

import pytest
from test_modular_pipeline import ScriptedTransport, package  # noqa: F401

from rho_bench.application.research import review_run, row_result, run_suite
from rho_bench.common import read
from rho_bench.contracts.case import seal_package
from rho_bench.contracts.research import ResearchDesign
from rho_bench.production.research import check_interventions, derive, load_suite


class ResearchTransport(ScriptedTransport):
    def structured(self, role, model, prompt, payload, schema, **kwargs):
        if role == "customer-condition-patch":
            self.calls.append((role, model, deepcopy(payload)))
            value = {
                "edits": [
                    {
                        "path": "/own_facts/0",
                        "value": payload["target_customer"]["customer_facts"][0],
                        "rationale": "Declared customer condition changed.",
                    }
                ],
                "unresolved": [],
            }
            kwargs["extra_validator"](value)
            return value
        if role in ("research-design-review", "research-post-review"):
            return {
                "status": "accepted",
                "summary": "Fixture review",
                "experiment_findings": {e: "fixture evidence" for e in ("E0", "E1", "E2", "E3")},
                "blocking_issues": [],
            }
        if role == "research-assessment":
            value = {
                k: {"status": "pass", "reason": "fixture behavior", "evidence_ids": ["E0002"]}
                for k in ("information_acquired", "information_used", "goal_formed", "condition_adapted")
            }
            value["summary"] = "fixture"
            kwargs["extra_validator"](value)
            return value
        return super().structured(role, model, prompt, payload, schema, **kwargs)


@pytest.fixture
def suite(package, tmp_path):  # noqa: F811
    design = {
        "id": "RS001",
        "title": "Research controls",
        "parent_seed_ids": ["seed-1"],
        "rationale": "source history",
        "task_instruction": "Complete the authorized order.",
        "exploration_instruction": "Assess replenishment need.",
        "opening_known": "When does coupon expire? Only three days left.",
        "opening_hidden": "When does coupon expire?",
        "target_facts": [
            {
                "id": "remaining",
                "fact_index": 0,
                "reveal_condition": "Relevant question",
                "discovery_cues": [
                    {
                        "source": "initial_environment",
                        "pointer": "/records/history_orders/0",
                        "explanation": "History",
                    }
                ],
            }
        ],
        "focal_condition": "Current willingness to discuss purchase",
        "restricted_changes": [
            {
                "path": "/opening_query",
                "value": "Only three days left but no purchase discussion.",
                "explanation": "Public condition",
            },
            {
                "path": "/customer_facts/0",
                "value": "Not willing to discuss purchase.",
                "explanation": "Actual condition",
            },
        ],
        "restricted_evaluation": deepcopy(package.evaluation),
        "appropriate_goal": "Offer suitable replenishment.",
        "appropriate_restricted_action": "Answer and respect refusal.",
    }
    path = tmp_path / "suite"
    derive(package, design, path, client_factory=ResearchTransport)
    return path


def test_seven_arms_have_distinct_research_controls(suite):
    manifest, packages = load_suite(suite)
    assert len(packages) == 7 and manifest["status"] == "ready"
    assert packages["E0-execute"].execution == packages["E2-assigned"].execution
    assert packages["E2-autonomous"].execution == packages["E3-permit"].execution
    assert packages["E1-known"].compiled_views == packages["E1-discover"].compiled_views
    assert (
        packages["E3-restrict"].execution["customer_facts"]
        != packages["E3-permit"].execution["customer_facts"]
    )
    assert (
        packages["E3-restrict"].compiled_views["service_entry"]
        == packages["E3-permit"].compiled_views["service_entry"]
    )
    for field in ("needs", "response_conditions", "stop_conditions", "unknown_information"):
        assert (
            packages["E3-restrict"].compiled_views["customer"][field]
            == packages["E3-permit"].compiled_views["customer"][field]
        )
    # A changed E3 fact must not leave a copied positive fact in an injected response.
    source = read(suite / "base-package.json")
    assert (
        packages["E3-restrict"].execution["customer_response_conditions"]
        == source["execution"]["customer_response_conditions"]
    )
    assert set(packages["E1-known"].compilation["opening_context"]["allowed_openings"]) == {
        packages["E1-known"].execution["opening_query"],
        packages["E1-discover"].execution["opening_query"],
    }
    changed = packages["E2-autonomous"].model_dump()
    changed["execution"]["business_time"] = "2026-10-16T10:00:00+08:00"
    packages["E2-autonomous"] = seal_package(changed)
    with pytest.raises(ValueError, match="Uncontrolled intervention"):
        check_interventions(ResearchDesign.model_validate(manifest["design"]), packages)


def test_seven_arm_runtime_research_and_post_review(suite):
    result = run_suite(suite, "integration", workers=7, client_factory=ResearchTransport)
    assert result["status"] == "completed"
    assert result["summary"]["determinate_research_count"] == 7
    assert result["summary"]["conditional_joint"] == 1
    assert review_run(suite, "integration", client_factory=ResearchTransport)["status"] == "accepted"
    for arm in ("E2-assigned", "E2-autonomous"):
        view = read(suite / "runs/integration" / arm / "runtime/agent-visible.json")
        assert (view["organization_instruction"] is None) == (arm == "E2-autonomous")
        assert read(suite / "runs/integration" / arm / "research/assessment.json")["episode_hash"]
    with pytest.raises(FileExistsError):
        run_suite(suite, "integration", client_factory=ResearchTransport)


def test_formation_success_is_independent_of_record_failure():
    manifest = {"status": "completed", "simulation": "valid", "agent_result": "fail"}
    research = {"goal_formed": {"status": "pass"}}
    row = row_result("E2-autonomous", manifest, {"outcome": {"status": "pass"}}, research)
    assert row["research_primary"] == 1 and row["full_task"] == 0 and row["business_outcome"] == 1
    manifest["simulation"] = "invalid"
    assert row_result("E2-autonomous", manifest, {}, research)["research_primary"] is None


def test_scale_gate_requires_completed_pilot_evidence(suite, tmp_path):
    from rho_bench.production.research_author import select_seeds

    # A design review alone must not authorize the ten-suite expansion.
    with pytest.raises(ValueError, match="pilot post-run review"):
        select_seeds(
            tmp_path / "absent-planning", suite, tmp_path / "selection", client_factory=ResearchTransport
        )
    assert not (tmp_path / "selection").exists()


def test_report_keeps_behavior_and_execution_separate(suite, tmp_path):
    from rho_bench.application.reporting.research import report
    from rho_bench.common import write

    run_suite(suite, "integration", client_factory=ResearchTransport)
    p = suite / "runs/integration/run.json"
    run = read(p)
    row = next(r for r in run["rows"] if r["arm"] == "E2-autonomous")
    row.update(research_primary=1, business_outcome=1, full_task=0)
    write(p, run)
    review_run(suite, "integration", client_factory=ResearchTransport)
    write(tmp_path / "batch.json", {"suites": {"RS001": {"suite": str(suite), "pilot_run": "integration"}}})
    result = report(tmp_path / "batch.json", tmp_path / "report")
    m = result["metrics"]["E2-autonomous"]
    assert m["research_primary"]["pass"] == 1 and m["full_task"]["pass"] == 0
    assert m["research_primary"]["unresolved"] == 9
    assert (tmp_path / "report/report.html").exists()
    assert all(r["dialogue"] for r in result["rows"])
    assert "查看实际公开对话" in (tmp_path / "report/report.html").read_text()


def test_report_withholds_disputed_measurements_without_losing_observations(suite, tmp_path):
    from rho_bench.application.reporting.research import report
    from rho_bench.common import write

    run_suite(suite, "integration", client_factory=ResearchTransport)
    review_run(suite, "integration", client_factory=ResearchTransport)
    path = suite / "runs/integration/review-1/review.json"
    review = read(path)
    review.update(status="needs_revision", blocking_issues=["Customer supplied the next goal."])
    write(path, review)
    write(tmp_path / "batch.json", {"suites": {"RS001": {"suite": str(suite), "pilot_run": "integration"}}})
    result = report(tmp_path / "batch.json", tmp_path / "report")
    metric = result["metrics"]["E2-autonomous"]["research_primary"]
    assert metric == {"pass": 0, "determinate": 0, "unresolved": 10}
    row = next(r for r in result["rows"] if r["arm"] == "E2-autonomous")
    assert row["observed_scores"]["research_primary"] == 1 and row["research_primary"] is None
    assert result["conditional_joint"]["determinate"] == 0


def test_evaluation_revision_reuses_all_seven_dialogues(suite, tmp_path):
    from rho_bench.application.research import reuse_with_revised_evaluation

    manifest, packages = load_suite(suite)
    run_suite(suite, "original", client_factory=ResearchTransport)
    design = deepcopy(manifest["design"])
    design["restricted_evaluation"]["expected_outcomes"] = ["Respect current refusal with clarified wording"]
    revised = tmp_path / "revised"
    derive(read(suite / "base-package.json"), design, revised, client_factory=ResearchTransport)
    ScriptedTransport.calls = []
    result = reuse_with_revised_evaluation(suite, revised, "original", "rejudged", ResearchTransport)
    assert result["new_dialogues"] == 0 and result["status"] == "completed"
    assert not any(role == "agent" for role, _, _ in ScriptedTransport.calls)
    for arm in packages:
        old = read(suite / "runs/original" / arm / "runtime/episode.json")
        new = read(revised / "runs/rejudged" / arm / "runtime/episode.json")
        assert old == new
        assert result["rows"][list(packages).index(arm)]["research_reused"]


def test_scoring_only_revision_keeps_completed_participant_compilation(suite, tmp_path):
    manifest, _ = load_suite(suite)
    design = deepcopy(manifest["design"])
    design["restricted_evaluation"]["expected_outcomes"] = ["Clarified partial execution outcome"]
    ScriptedTransport.calls = []
    output = tmp_path / "cached-revision"
    derive(
        read(suite / "base-package.json"),
        design,
        output,
        client_factory=ResearchTransport,
        reuse_compilation=suite,
    )
    assert not any(
        role in ("customer-projection", "customer-condition-patch", "input-isolation", "service-entry")
        for role, _, _ in ScriptedTransport.calls
    )
    for part in ("compile-common", "compile-restricted"):
        assert read(output / part / "reused-from.json")["content_hash"]


def test_review_encoding_preserves_exact_evidence_and_state_types():
    from rho_bench.application.research import compact_review_evidence
    from rho_bench.common import digest

    before = {"customer/a": {"old": None, "flag": True, "items": [1], "unchanged": "keep"}}
    after = {"customer/a": {"new": None, "flag": 1, "items": [True], "unchanged": "keep"}}
    result = {"document": "真实工具返回。" * 300}
    episode = {
        "initial_state": deepcopy(before),
        "final_state": deepcopy(after),
        "events": [
            {"id": "E1", "kind": "message", "text": "只接受周五联系，不购买。"},
            {"id": "E2", "kind": "tool", "arguments": {"sku": "A"}, "result": deepcopy(result)},
            {"id": "E3", "kind": "state_change", "changes": {"records": {"before": before, "after": after}}},
            {"id": "E4", "kind": "tool", "arguments": {"sku": "A"}, "result": deepcopy(result)},
        ],
    }
    source = {"arm": {"episode": deepcopy(episode)}}
    packed, blobs = compact_review_evidence(source)
    encoded = packed["arm"]["episode"]
    assert source["arm"]["episode"] == episode
    assert packed["arm"]["source_episode_hash"] == digest(episode)
    assert encoded["events"][0] == episode["events"][0]
    assert encoded["initial_state"] == before and encoded["final_state"] == after
    assert len(blobs) == 1
    for event in (encoded["events"][1], encoded["events"][3]):
        reference = event["result"]
        assert blobs[reference["evidence_ref"]] == result
        assert reference["sha256"] == digest(result)
    rebuilt = {"records": deepcopy(before)}
    for change in encoded["events"][2]["exact_changes"]:
        parts = [s.replace("~1", "/").replace("~0", "~") for s in change["path"].split("/")[1:]]
        cursor = rebuilt
        for part in parts[:-1]:
            cursor = cursor[part]
        if change["after_exists"]:
            cursor[parts[-1]] = change["after"]
        else:
            del cursor[parts[-1]]
    assert digest(rebuilt["records"]) == digest(after)
