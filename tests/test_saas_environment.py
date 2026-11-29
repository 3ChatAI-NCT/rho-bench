from copy import deepcopy
import pytest
from rho_bench.common import read, EventLog
from rho_bench.scenes.registry import get_scene
from rho_bench.scenes.saas.assets import compile_assets
from rho_bench.planning.materials.sources import SOURCES
from conftest import require


def environment(tmp_path, time="2026-10-15T14:00:00", **fixture):
    manifest = read(require("artifacts/saas-v4-100-20261104/source-manifest.json"))
    assets = compile_assets(SOURCES / manifest["id"])
    log = EventLog(tmp_path)
    env = get_scene("saas", "v4").create_environment(
        {"initial_environment": {"customer_id": "CU-test", **fixture}, "business_time": time},
        assets,
        tmp_path,
        log,
        None,
        None,
    )
    return env, log


def call(env, name, **args):
    return env.call(name, args, str(len(env.call_cache) + 1), 1)


def test_lead_submission_replay_and_duplicate(tmp_path):
    env, log = environment(tmp_path)
    assert call(env, "read", path="README.md")["status"] == "success"
    args = {"mobile": "199 0000-1234", "lead_level": "B", "visitor_type": "团队选型"}
    response = env.call("submit_lead", args, "submit", 1)
    assert response["data"]["contact_window"] == "2 小时内"
    assert env.call("submit_lead", args, "submit", 1) == response
    assert len(env.state["lead"]) == 1
    assert call(env, "submit_lead", **args)["status"] == "duplicate"
    assert env.profile["phone_c"] is None  # Agent must explicitly update profile.
    assert any(e["kind"] == "state_change" for e in log.events)
    with pytest.raises(ValueError):
        env.call("submit_lead", {**args, "mobile": "19900005678"}, "submit", 1)


def test_followup_preconditions_overwrite_and_atomic_failure(tmp_path):
    env, _ = environment(tmp_path)
    args = dict(followup_time="2026-10-16 10:00", material="版本对比表", consent="明天十点聊")
    assert call(env, "create_followup", **args)["status"] == "invalid_param"
    assert (
        call(env, "update_customer_field", field="recommended_material_c", value=["版本对比表"])["status"]
        == "success"
    )
    assert call(env, "create_followup", **args)["status"] == "success"
    assert (
        call(env, "create_followup", **{**args, "followup_time": "2026-10-22 20:59"})["status"] == "success"
    )
    assert len(env.state["followup"]) == 1
    before = deepcopy(env.state)
    assert (
        call(env, "create_followup", **{**args, "followup_time": "2026-10-22 21:00"})["status"]
        == "invalid_param"
    )
    assert env.state == before
    assert (
        call(env, "update_customer_field", field="recommended_material_c", value=[])["status"]
        == "invalid_param"
    )


def test_fault_then_transfer_and_no_lead_reason(tmp_path):
    env, _ = environment(
        tmp_path, time="2026-10-31T19:00:00", tool_faults=[{"tool": "submit_lead", "result": "error"}]
    )
    assert call(env, "submit_lead", mobile="19900001234", lead_level="B")["status"] == "error"
    summary = {"customer_request": "了解 CRM", "done": "提交失败", "pending": "请顾问接手", "emotion": "平稳"}
    assert call(env, "transfer_to_human", reason="线索提交失败", summary=summary)["status"] == "invalid_param"
    summary["mobile"] = "19900001234"
    r = call(env, "transfer_to_human", reason="线索提交失败", summary=summary)
    assert r["data"]["in_service_hours"] is False
    assert env.state["lead"] == [] and len(env.state["transfer"]) == 1
    assert env.termination_reason == "TRANSFERRED"
    assert (
        call(env, "update_customer_field", field="no_lead_reason_c", value="非采购咨询")["status"]
        == "success"
    )
    # This contradictory update remains visible for Judge, not silently fixed by the tool.
    assert env.profile["no_lead_reason_c"] == "非采购咨询"


@pytest.mark.parametrize(
    "when,expected", [("2026-10-15T16:29:00", "2 小时内"), ("2026-10-15T16:30:00", "下一个工作日 12:00 前")]
)
def test_contact_window_boundary(tmp_path, when, expected):
    env, _ = environment(tmp_path, time=when)
    assert (
        call(env, "submit_lead", mobile="19900001234", lead_level="A")["data"]["contact_window"] == expected
    )


@pytest.mark.parametrize("wrong_db_expectation", [False, True])
@pytest.mark.parametrize("design_only_db", [False, True])
def test_handoff_ends_real_runtime_after_final_notice(tmp_path, wrong_db_expectation, design_only_db):
    import json
    from rho_bench.production.compilation.package import build_package
    from rho_bench.production.compilation.views import compile_views
    from rho_bench.runtime.session.runner import run_once

    view = dict(
        own_facts=["两次请求人工"],
        needs=["人工咨询"],
        response_conditions=[],
        stop_conditions=["转人工"],
        unknown_information=["后台"],
    )

    class Transport:
        def __init__(self, *a, **kw):
            self.usage = []
            self.count = 0

        def call(self, *a, **kw):
            self.count += 1
            name, args = (
                (
                    "transfer_to_human",
                    {
                        "reason": "客户要求人工",
                        "summary": {
                            "customer_request": "要人工",
                            "done": "已尝试解释",
                            "pending": "顾问解答",
                            "emotion": "平稳",
                        },
                    },
                )
                if self.count == 1
                else ("respond", {"messages": ["已转交顾问，稍后联系。"]})
            )
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": str(self.count),
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ],
            }

        def structured(self, role, model, prompt, payload, schema, **kw):
            if role == "customer-projection":
                return deepcopy(view)
            if role == "input-isolation":
                return {"customer": deepcopy(view), "changes": [], "unresolved": []}
            if role == "service-entry":
                return {"context": "客户主动咨询"}
            if role == "customer":
                raise AssertionError("No customer simulation after handoff")
            if role == "judge":
                r = {
                    "checks": [],
                    "outcome": {
                        "id": "outcome",
                        "status": "pass",
                        "evidence_ids": ["final_state"],
                        "reason": "转交已记录",
                    },
                    "summary": "ok",
                }
            else:
                r = {
                    "status": "valid",
                    "evidence_ids": [payload["dialogue"][0]["id"]],
                    "reason": "固定开场，未生成客户回复",
                }
            kw["extra_validator"](r)
            return r

    assets = compile_assets(
        SOURCES / read(require("artifacts/saas-v4-100-20261104/source-manifest.json"))["id"]
    )
    spec = dict(
        seed_id="handoff-test",
        business_time="2026-10-15T14:00:00",
        initial_environment={"customer_id": "CU-test"},
        runtime_entry="客户主动咨询",
        customer_facts=["两次请求人工"],
        customer_needs=["人工咨询"],
        opening_query="请找人工",
        customer_response_conditions=[],
        customer_stop_conditions=[],
        judge_rubric=[],
        expected_outcomes=["转交"],
        source_evidence=[],
    )
    if wrong_db_expectation:
        spec.update(expect_db={}, expect_outcome="达成转化")
    raw_package = build_package(spec, assets, {}, "saas", "v4")
    if design_only_db:
        from rho_bench.contracts.case import seal_package

        body = raw_package.model_dump()
        body["design"].update(expect_db={"not_a_table": []}, expect_outcome="not_a_scoring_requirement")
        raw_package = seal_package(body)
    if wrong_db_expectation:
        corrected = {**spec, "expect_outcome": "正确转交"}
        other = build_package(corrected, assets, {}, "saas", "v4")
        assert raw_package.evaluation_hash != other.evaluation_hash
        assert raw_package.execution_hash == other.execution_hash
    package = compile_views(raw_package, tmp_path / "compiled", client_factory=Transport)
    manifest = run_once(package, tmp_path / "run", client_factory=Transport)
    assert manifest["termination"] == "TRANSFERRED"
    assert manifest["status"] == "completed", manifest
    assert manifest["eligible"] is True, manifest
    episode = read(tmp_path / "run/episode.json")
    assert len(episode["final_state"]["transfer"]) == 1
    assert len([e for e in episode["events"] if e["kind"] == "message" and e.get("role") == "assistant"]) == 1
    assert not any(e["kind"] == "simulation_decision" for e in episode["events"])
    if wrong_db_expectation:
        assert read(tmp_path / "run/judge.json")["outcome"]["status"] == "fail"
        assert read(tmp_path / "run/llm-judge.json")["outcome"]["status"] == "pass"
        assert read(tmp_path / "run/assessment/database-checks.json")["actual_outcome"] == "正确转交"
