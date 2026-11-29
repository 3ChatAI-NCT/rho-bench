from pathlib import Path
from rho_bench.runtime.visibility.views import customer_payload, public_dialogue
from rho_bench.evaluation.scoring.aggregate import aggregate
from rho_bench.evaluation.judge.assess import verify_assessment
import pytest
from conftest import require


def test_customer_projection_has_no_database_or_judge():
    keys = [
        "customer_facts",
        "customer_needs",
        "opening_query",
        "customer_response_conditions",
        "customer_stop_conditions",
    ]
    spec = {k: [] for k in keys}
    spec.update(initial_environment={"secret": 1}, judge_rubric=["secret"], expected_outcomes=["secret"])
    assert set(customer_payload(spec)) == set(keys)


def test_diagnostic_failure_not_blocking_but_critical_failure_is():
    spec = {
        "judge_rubric": [{"id": "critical", "category": "redline"}, {"id": "style", "category": "diagnostic"}]
    }
    a = {
        "checks": [{"id": "critical", "status": "pass"}, {"id": "style", "status": "fail"}],
        "outcome": {"status": "pass"},
    }
    assert aggregate(a, spec, {"status": "valid"}, "CUSTOMER_DONE")["agent_result"] == "pass"
    a["checks"][0]["status"] = "fail"
    assert aggregate(a, spec, {"status": "valid"}, "CUSTOMER_DONE")["agent_result"] == "fail"
    assert not aggregate(a, spec, {"status": "invalid"}, "CUSTOMER_DONE")["eligible"]


def test_judge_cannot_fabricate_evidence_or_skip_checks():
    spec = {"judge_rubric": [{"id": "j1"}]}
    a = {
        "checks": [{"id": "j1", "evidence_ids": ["E1"]}],
        "outcome": {"id": "outcome", "evidence_ids": ["final_state"], "status": "pass"},
    }
    verify_assessment(a, spec, {"E1", "final_state"})
    with pytest.raises(ValueError):
        verify_assessment(a, spec, {"final_state"})
    a["checks"] = []
    with pytest.raises(ValueError):
        verify_assessment(a, spec, {"E1", "final_state"})


def test_business_time_converts_timezone_without_changing_local_deadline():
    from rho_bench.scenes.beauty.business_time import local_stamp as local_business_time

    assert local_business_time("2026-10-26T02:00:00Z").isoformat() == "2026-10-26T10:00:00"
    assert local_business_time("2026-10-26T10:00:00+08:00").isoformat() == "2026-10-26T10:00:00"
    assert local_business_time("2026-10-26T10:00:00").isoformat() == "2026-10-26T10:00:00"


def test_public_dialogue_excludes_internal_messages_and_decisions():
    events = [
        {"id": "1", "kind": "message", "role": "system", "content": "internal"},
        {"id": "2", "kind": "message", "role": "user", "content": "hello", "secret": "hidden"},
        {"id": "3", "kind": "message", "role": "assistant", "content": "welcome"},
        {"id": "4", "kind": "message", "role": "tool", "content": "database"},
        {"id": "5", "kind": "simulation_decision", "reason": "private"},
    ]
    assert public_dialogue(events) == [
        {"id": "2", "role": "user", "content": "hello"},
        {"id": "3", "role": "assistant", "content": "welcome"},
    ]


@pytest.mark.parametrize("customer_done", [True, False])
def test_isolated_runtime_crosses_real_workspace_tools_and_judge(tmp_path, customer_done):
    """Script model transport; exercise real runtime, tool dispatch and persisted views."""
    import json
    from copy import deepcopy
    from rho_bench.production.compilation.package import build_package
    from rho_bench.production.compilation.views import compile_views
    from rho_bench.runtime.session.runner import run_package
    from rho_bench.common import read, write
    from test_beauty_environment import SOURCE, fixtures
    from rho_bench.scenes.beauty.assets import compile_assets

    view = dict(
        own_facts=["customer-private"],
        needs=["问用法"],
        response_conditions=["听到用法后理解"],
        stop_conditions=["得到回答后结束"],
        unknown_information=["库存"],
    )
    captured = {}

    class ScriptedClient:
        def __init__(self, *args, **kwargs):
            self.usage = []
            self.calls = 0

        def call(self, role, model, messages, **kwargs):
            captured.setdefault("agent", []).append(deepcopy(messages))
            self.calls += 1
            name, args = (
                ("read", {"path": "README.md"})
                if self.calls == 1
                else ("respond", {"messages": ["按用法使用即可。"]})
            )
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": str(self.calls),
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ],
            }

        def structured(self, role, model, prompt, payload, schema, **kwargs):
            captured[role] = deepcopy(payload)
            if role == "customer-projection":
                return deepcopy(view)
            if role == "input-isolation":
                return {"customer": deepcopy(view), "changes": ["移除评测说明"], "unresolved": []}
            if role == "service-entry":
                return {"context": "客户 CU-V25-TEST 主动咨询"}
            if role == "customer":
                return {
                    "messages": [] if payload.get("closing_requested") else ["谢谢，再见"],
                    "done": customer_done,
                    "reason": "private-reason",
                }
            if role == "judge":
                result = {
                    "checks": [],
                    "outcome": {
                        "id": "outcome",
                        "status": "pass",
                        "evidence_ids": ["final_state"],
                        "reason": "ok",
                    },
                    "summary": "ok",
                }
            else:
                result = {"status": "valid", "evidence_ids": [payload["dialogue"][0]["id"]], "reason": "ok"}
            kwargs["extra_validator"](result)
            return result

    business = tmp_path / "business.json"
    write(business, {"elements": [], "branches": []})
    spec = dict(
        seed_id="test",
        business_time="2026-10-15T14:00:00+08:00",
        initial_environment=fixtures(),
        runtime_entry="internal-evaluation-entry",
        customer_facts=["customer-private"],
        customer_needs=["问用法"],
        opening_query="怎么用？",
        customer_response_conditions=[],
        customer_stop_conditions=[],
        judge_rubric=[],
        expected_outcomes=["hidden-answer"],
        source_evidence=["private-evidence"],
    )
    assets = compile_assets(require(SOURCE))
    original = deepcopy(assets)
    out = tmp_path / "run"
    package = compile_views(
        build_package(spec, assets, {}), tmp_path / "compiled", client_factory=ScriptedClient
    )
    result = run_package(package, out, client_factory=ScriptedClient)
    assert result["status"] == "completed"
    assert result["termination"] == ("CUSTOMER_DONE" if customer_done else "MAX_TURNS")
    episode = read(out / "episode.json")
    replies = [e for e in episode["events"] if e["kind"] == "message" and e.get("role") == "assistant"]
    assert len(replies) == (2 if customer_done else 20)
    assert result["limits"]["dialogue_turns"] == 20
    assert assets == original
    agent_text = json.dumps(captured["agent"], ensure_ascii=False)
    for hidden in [
        "customer-private",
        "hidden-answer",
        "private-evidence",
        "private-reason",
        "internal-evaluation-entry",
        "参赛说明",
    ]:
        assert hidden not in agent_text
    assert any(
        m["role"] == "tool" and "曼薇尔" in m["content"] for request in captured["agent"] for m in request
    )
    assert all(m["role"] in {"user", "assistant"} for m in captured["customer"]["dialogue"])
    assert set(captured["customer"]) == {
        "customer",
        "persona",
        "dialogue",
        "closing_requested",
        "business_time",
    }
    assert captured["customer"]["business_time"] == spec["business_time"]
    assert set(captured["service-entry"]) == {"runtime_entry"}
    assert "runtime_entry" not in captured["input-isolation"]
    assert captured["judge"]["allowed_outcomes"] == ["hidden-answer"]
    assert read(out / "input-isolation.json")["changes"]
    assert not list((out / "workspace/docs").glob("V00_*"))
    for name, content in assets["documents"].items():
        if name != "README.md" and not Path(name).name.startswith("V00_"):
            assert (out / "workspace" / name).read_text() == content


@pytest.mark.parametrize(
    "action,material,responsibility,expected_runs,eligible",
    [
        ("retry_simulator", True, "simulator", 2, False),
        ("usable", False, "audit", 1, True),
        ("needs_attention", True, "contract", 1, False),
    ],
)
def test_simulation_recovery_is_bounded_and_does_not_select_by_score(
    tmp_path, monkeypatch, action, material, responsibility, expected_runs, eligible
):
    from rho_bench.orchestration.recovery.simulation import recover_simulation
    from rho_bench.common import read, write

    calls = []

    def once(out, frozen_inputs=None):
        out.mkdir()
        calls.append(frozen_inputs)
        for filename in ["customer-projection-draft", "input-isolation", "customer-visible", "service-entry"]:
            write(out / (filename + ".json"), {"fixed": "same"})
        write(
            out / "episode.json",
            {"events": [{"id": "E1", "kind": "message", "role": "user", "content": "hello"}]},
        )
        write(out / "simulation-audit.json", {"status": "invalid"})
        manifest = {
            "status": "completed",
            "simulation": "invalid",
            "eligible": False,
            "termination": "CUSTOMER_DONE",
            "agent_result": "pass" if len(calls) == 1 else "fail",
        }
        write(out / "manifest.json", manifest)
        return manifest

    class Reviewer:
        def __init__(self, *a, **kw):
            pass

        def structured(self, *a, **kw):
            return {
                "action": action,
                "material": material,
                "responsibility": responsibility,
                "reason": "evidence",
                "evidence_ids": ["E1"],
            }

    spec = {
        k: []
        for k in [
            "customer_facts",
            "customer_needs",
            "opening_query",
            "customer_response_conditions",
            "customer_stop_conditions",
        ]
    }
    out = tmp_path / "run"
    result = recover_simulation(spec, {}, out, once, "fixture", Reviewer)
    assert len(calls) == expected_runs
    assert result["eligible"] == eligible
    if expected_runs == 2:
        assert calls[1] == out / "attempt-1"
        assert result["agent_result"] == "fail"  # Never retain the earlier pass to improve scores.
        assert read(out / "attempt-1/manifest.json")["agent_result"] == "pass"
    assert (out / "simulation-disposition.json").exists()
