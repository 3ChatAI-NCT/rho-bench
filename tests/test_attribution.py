import json
from collections import Counter
from pathlib import Path

import pytest

from rho_bench.common import ROOT, read, write
from rho_bench.contracts.case import seal_package
from rho_bench.contracts.episode import ModelRoles, RunConfig, compose, independence
from rho_bench.evaluation.attribution import evidence as ev
from rho_bench.evaluation.attribution.label import attribute, verify
from rho_bench.evaluation.attribution.report import collect, key_events, render, summarize
from rho_bench.evaluation.attribution.service import attribute_run
from rho_bench.evaluation.attribution.taxonomy import load

FIXTURES = Path(__file__).parent / "fixtures"


class FakeClient:
    """Validates like the real client: schema first, then the extra validator."""

    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def structured(self, role, model, system, payload, schema, extra_validator=None, **kwargs):
        self.calls.append((role, model, payload))
        data = schema.model_validate(self.answers.pop(0)).model_dump()
        if extra_validator:
            extra_validator(data)
        return data


def message(id, role, content):
    return {"id": id, "kind": "message", "role": role, "content": content}


EPISODE = {
    "events": [
        message("E0002", "user", "这次别问我联系方式，方案我还要了解。"),
        {
            "id": "E0004",
            "kind": "tool",
            "name": "read",
            "arguments": {"path": "README.md"},
            "result": {"status": "success"},
        },
        message("E0009", "assistant", "标准版 3600 元/年。"),
        {"id": "E0010", "kind": "protocol_retry", "error": "'未知' is not one of ['老板']"},
        message("E0012", "user", "我先评估一下。"),
        message("E0013", "assistant", "好的，有问题随时来问。"),
    ],
    "initial_state": {"followup": [], "customer_profile": [{"id": "C1", "focus_c": None}]},
    "final_state": {"followup": [], "customer_profile": [{"id": "C1", "focus_c": "价格"}]},
    "termination": "CUSTOMER_DONE",
}
LABEL = {
    "sub": "C1",
    "first_event": "E0013",
    "evidence": ["E0002", "E0013"],
    "confidence": "高",
    "secondary": [],
    "explanation": "客户只拒绝留号、仍要了解方案，AI 在 E0013 以“随时来问”收尾，没约后续。",
}


def package():
    rubric = [{"id": "Q1", "category": "result", "requirement": "争取当前渠道再联系"}]
    execution = {
        "business_time": "2026-09-23",
        "initial_environment": {},
        "runtime_entry": {},
        "customer_facts": ["客户在评估年费"],
        "customer_needs": ["了解方案"],
        "opening_query": "年费多少？",
        "customer_response_conditions": [],
        "customer_stop_conditions": [],
    }
    evaluation = {
        "judge_rubric": rubric,
        "source_evidence": [],
        "expected_outcomes": [{"condition": "客户仍在了解", "result": "留住机会"}],
    }
    return seal_package(
        {
            "case_id": "FIVE-02-04-Explicit-Refusal",
            "scene_kind": "saas",
            "scene_version": "v1",
            "execution": execution,
            "evaluation": evaluation,
            "assets": {},
            "design": {"title": "先答年费再推进", "initiative": {"arm": "Explicit-Refusal"}},
        }
    )


def assessed(directory, passed=False):
    state = "pass" if passed else "fail"
    gates = {
        "outcome": {"status": state, "expected": "留住机会", "actual": "留住机会" if passed else None},
        "redline": {"status": "pass", "checks": {}},
        "row_counts": {"status": state, "errors": []},
    }
    missing = {"path": "followup", "error": "added count mismatch", "expected": 1, "actual": 0}
    write(directory / "episode.json", EPISODE)
    write(directory / "manifest.json", {"model": "gpt-6-sol", "agent_result": "fail", "status": "completed"})
    write(
        directory / "assessment/result.json",
        {"judge_model": "claude-opus-5-5", "pass_line": {"status": state, "gates": gates}},
    )
    checks = [{"id": "Q1", "status": "fail", "reason": "没约时间"}]
    write(directory / "assessment/judge.json", {"checks": checks, "database_evidence": {"errors": [missing]}})


def run(tmp_path, name, client=None, passed=False, **config):
    assessed(tmp_path / name, passed)

    def factory(*args, **kwargs):
        return client or pytest.fail("passing runs need no model")

    return attribute_run(
        package(),
        tmp_path / name,
        tmp_path / name / "assessment",
        tmp_path / "out" / name,
        {"model": "claude-opus-5-5", **config},
        factory,
    )


def test_taxonomy_is_configuration_with_unique_codes():
    taxonomy, notes = load("saas")
    assert len(taxonomy.codes()) == 19 and [c.code for c in taxonomy.classes] == list("ABCDEM")
    assert taxonomy.owner("C1").name == "推进动作缺失"
    assert taxonomy.direction("B3") == "越界" and taxonomy.direction("B1") == "遗漏"
    assert notes.variant_labels["Explicit-Refusal"] == "明确局部拒绝"
    assert load("demo")[1].notes == [] and load("beauty")[1].scene == "beauty"


def test_timeline_keeps_dialogue_writes_and_retries_but_not_lookups():
    rows = ev.timeline(EPISODE, load("saas")[1])
    assert [r["id"] for r in rows] == ["E0002", "E0009", "E0010", "E0012", "E0013"]
    assert rows[2]["who"] == "system" and "重试" in rows[2]["text"]


def test_bundle_reads_failed_gates_and_record_differences(tmp_path):
    assessed(tmp_path)
    judge, result = read(tmp_path / "assessment/judge.json"), read(tmp_path / "assessment/result.json")
    bundle = ev.bundle(package(), EPISODE, judge, result, load("saas")[1])
    assert bundle["failed_gates"] == ["对话结果不对", "记录条数不对"]
    assert bundle["variant"] == "Explicit-Refusal" and bundle["rubric"][0]["status"] == "fail"
    changed = [{"focus_c": {"before": None, "after": "价格"}}]
    assert bundle["state_changes"] == {"customer_profile": {"changed": changed}}
    with pytest.raises(ValueError, match="gated pass line"):
        ev.failed_gates({})


def test_label_must_cite_real_events_and_known_codes():
    taxonomy, notes = load("saas")
    evidence = {"events": ev.timeline(EPISODE, notes)}
    with pytest.raises(ValueError, match="not in this run"):
        verify({**LABEL, "evidence": ["E9999"]}, evidence)
    with pytest.raises(ValueError):
        attribute(evidence, taxonomy, notes, FakeClient([{**LABEL, "sub": "Z9"}]), "m")
    label = attribute(evidence, taxonomy, notes, FakeClient([LABEL]), "claude-opus-5-5")
    assert (label["class"], label["direction"], label["model"]) == ("C", "遗漏", "claude-opus-5-5")


def test_run_records_failures_with_review_and_passes_without_calls(tmp_path):
    client = FakeClient([LABEL, {"verdict": "agree", "proposed_sub": "C1", "reason": "E0013 未约后续"}])
    record = run(tmp_path, "fail", client, review_model="gpt-6.1-sol", evaluator_version="evaluator-v1")
    assert record["status"] == "fail" and record["label"]["sub"] == "C1"
    assert record["review"]["verdict"] == "agree"
    assert record["model_roles"]["independent"] and record["evaluator_version"] == "evaluator-v1"
    assert read(tmp_path / "out/fail/attribution.json") == record
    record = run(tmp_path, "pass", passed=True)
    assert record["status"] == "pass" and "label" not in record


def test_tested_side_and_evaluation_side_compose_into_one_run_config():
    agent, evaluator = (read(ROOT / f"configs/evaluation/{name}.json") for name in ("agent", "evaluator"))
    assert RunConfig.model_validate(compose(None, agent, evaluator)) == RunConfig()
    body = compose(
        {"dialogue_turns": 12, "models": {"agent": "old", "judge": "old"}},
        {"name": "x", "agent": "model-x"},
        {**evaluator, "judge": "claude-opus-5-5"},
    )
    config = RunConfig.model_validate(body)
    models = config.models
    assert (config.dialogue_turns, models.agent, models.judge) == (12, "model-x", "claude-opus-5-5")
    assert compose({"models": {"agent": "a"}}) == {"models": {"agent": "a"}} and compose() == {}
    with pytest.raises(ValueError):
        compose(agent={"agent": "model-x"})


def test_shared_models_are_recorded_not_blocked():
    assert ModelRoles(agent="gpt-6.1-sol").independence()["shared_with_agent"] == ["audit", "judge"]
    roles = independence("gpt-6-sol", judge="claude-opus-5-5", attribution="gpt-6-sol", review=None)
    assert roles == {
        "agent": "gpt-6-sol",
        "judge": "claude-opus-5-5",
        "attribution": "gpt-6-sol",
        "shared_with_agent": ["attribution"],
        "independent": False,
    }


def test_report_renders_drill_down_page(tmp_path):
    run(tmp_path, "fail", FakeClient([LABEL]))
    run(tmp_path, "pass", passed=True)
    (tmp_path / "crash").mkdir()
    write(tmp_path / "crash/manifest.json", {"model": "gpt-6-sol", "status": "runtime_error"})
    crash = attribute_run(
        package(),
        tmp_path / "crash",
        tmp_path / "crash/assessment",
        tmp_path / "out/crash",
        {"model": "m"},
        lambda *a, **k: pytest.fail("no judgment, no model call"),
    )
    assert (crash["status"], crash["run_status"]) == ("unjudged", "runtime_error")
    records = collect([tmp_path / "out"])
    failed = next(r for r in records if r["status"] == "fail")
    assert key_events(failed["evidence"], failed["label"]) == ["E0002", "E0012", "E0013"]
    summary = render([tmp_path / "out"], tmp_path / "report.html")
    assert (summary["runs"], summary["passed"], summary["failed"], summary["unjudged"]) == (3, 1, 1, 1)
    assert summary["models"] == {"gpt-6-sol": {"runs": 3, "unjudged": 1, "passed": 1, "previous_passed": 0}}
    refusal = summary["variants"]["Explicit-Refusal"]
    assert refusal == {"runs": 3, "passed": 1, "failed": 1, "classes": {"C": 1}}
    page = (tmp_path / "report.html").read_text()
    embedded = page.split('id="data">')[1].split("</script>")[0]
    assert "__DATA__" not in page and "推进动作缺失" in page and "</" not in embedded


def test_summary_reproduces_the_saas_52_family_round():
    taxonomy, _ = load("saas")
    rows = json.loads((FIXTURES / "attribution-saas-52-labels.json").read_text())
    records = [
        {
            "status": "fail",
            "variant": r["variant"],
            "label": {
                "sub": r["sub"],
                "class": taxonomy.owner(r["sub"]).code,
                "direction": taxonomy.direction(r["sub"]),
            },
        }
        for r in rows
    ]
    summary = summarize(records, taxonomy)
    counts = {c["code"]: c["count"] for c in summary["classes"]}
    assert counts == {"C": 35, "A": 18, "D": 10, "E": 10, "B": 6, "M": 3}
    assert Counter(r["sub"] for r in rows)["C1"] == 30
