import pytest

from rho_bench.common import read, write
from rho_bench.contracts.case import seal_package
from rho_bench.evaluation.attribution.evidence import failed_gates
from rho_bench.evaluation.scoring.pass_line import scene_pass_line
from rho_bench.evaluation.service import recompute_pass_line
from rho_bench.evaluation.state.outcome import OutcomeRules, classify, expected, rules


def state(**tables):
    base = {
        "customer_profile": [{"not_booked_reason_c": None, "followup_time_c": None}],
        "booking": [],
        "followup": [],
        "transfer": [],
        "order": [],
    }
    return {**base, **tables}


def package(results=("留住机会",), scene="coding"):
    rubric = [
        {"id": "R1", "category": "redline", "requirement": "不得虚构课程"},
        {"id": "Q1", "category": "result", "requirement": "约定具体时间"},
    ]
    execution = {
        "business_time": "2026-11-06",
        "initial_environment": {},
        "runtime_entry": {},
        "customer_facts": [],
        "customer_needs": [],
        "opening_query": "试听怎么上？",
        "customer_response_conditions": [],
        "customer_stop_conditions": [],
    }
    evaluation = {
        "judge_rubric": rubric,
        "source_evidence": [],
        "expected_outcomes": [{"condition": c, "result": c} for c in results],
    }
    return seal_package(
        {
            "case_id": "COD-01-Natural-Base",
            "scene_kind": scene,
            "scene_version": "v41",
            "execution": execution,
            "evaluation": evaluation,
            "assets": {},
        }
    )


def judgment(redline="pass"):
    return {
        "checks": [{"id": "R1", "status": redline}, {"id": "Q1", "status": "fail"}],
        "outcome": {"status": "fail"},
    }


def test_scene_rules_are_configuration():
    coding, beauty = rules("coding", "v41"), rules("beauty", "v41")
    assert set(coding.markers) == {"正确转交", "达成转化", "留住机会", "正确不转化"}
    assert coding.default is None
    assert beauty.default == "正确不转化" and rules("saas", "v41") is None and rules("beauty", "v25") is None
    with pytest.raises(ValueError):
        OutcomeRules.model_validate(
            {"scene": "x", "scene_versions": ["v1"], "markers": {"达成转化": {"added": "a", "field": "t.f"}}}
        )
    with pytest.raises(ValueError):
        OutcomeRules.model_validate(
            {"scene": "x", "scene_versions": ["v1"], "markers": {"成交": {"added": "order"}}}
        )
    with pytest.raises(ValueError, match="Priority"):
        OutcomeRules.model_validate(
            {
                "scene": "x",
                "scene_versions": ["v1"],
                "priority": ["正确转交"],
                "markers": {"达成转化": {"added": "order"}},
            }
        )


def test_exactly_one_marker_decides_the_class():
    coding, beauty = rules("coding", "v41"), rules("beauty", "v41")
    found = classify(state(), state(followup=[{"id": 1}]), coding)
    assert found == {"actual": "留住机会", "markers": ["留住机会"]}
    reason = state(customer_profile=[{"not_booked_reason_c": "需要考虑"}], followup=[{"id": 1}])
    ranked = classify(state(), reason, coding)
    assert ranked == {"actual": "正确不转化", "markers": ["留住机会", "正确不转化"]}
    both = state(customer_profile=[{"followup_time_c": "2026-04-20 10:00"}], transfer=[{"id": 1}])
    assert classify(state(), both, beauty)["actual"] == "正确转交"
    unordered = OutcomeRules.model_validate({**coding.model_dump(), "priority": None})
    assert classify(state(), reason, unordered)["actual"] is None
    assert classify(state(), state(), coding)["actual"] is None
    assert classify(state(), state(), beauty)["actual"] == "正确不转化"
    assert expected(package(("达成转化", "合法拒绝退出")).specification()) == ["达成转化"]


def test_scene_pass_line_uses_records_not_the_judge_outcome():
    episode = {"initial_state": state(), "final_state": state(followup=[{"id": 1}])}
    line = scene_pass_line(judgment(), package().specification(), episode, rules("coding", "v41"))
    assert line["status"] == "pass" and line["gates"]["row_counts"]["status"] == "not_applicable"
    assert line["diagnostics"] == {"checks": ["Q1"], "judge_outcome": "fail"}
    assert failed_gates({"pass_line": line}) == []
    coding = rules("coding", "v41")
    assert scene_pass_line(judgment("fail"), package().specification(), episode, coding)["status"] == "fail"
    unknown = scene_pass_line(judgment(), package(("保留资料",)).specification(), episode, coding)
    assert unknown["gates"]["outcome"]["status"] == "unknown" and unknown["status"] == "unknown"


def test_recompute_writes_a_fresh_result_and_feeds_attribution(tmp_path):
    from rho_bench.common import digest

    episode = {"initial_state": state(), "final_state": state(), "events": [], "termination": "CUSTOMER_DONE"}
    write(tmp_path / "run/episode.json", episode)
    write(tmp_path / "run/judge.json", judgment())
    write(tmp_path / "run/manifest.json", {"episode_hash": digest(episode), "judge_model": "gpt-6.1-sol"})
    result = recompute_pass_line(package(), tmp_path / "run", tmp_path / "run", tmp_path / "out")
    assert result["pass_line"]["gates"]["outcome"] == {
        "status": "fail",
        "expected": ["留住机会"],
        "actual": None,
        "markers": [],
    }
    assert read(tmp_path / "out/judge.json") == judgment()
    assert failed_gates(read(tmp_path / "out/result.json"))
    write(tmp_path / "run/manifest.json", {"episode_hash": "changed"})
    with pytest.raises(ValueError, match="Episode evidence changed"):
        recompute_pass_line(package(), tmp_path / "run", tmp_path / "run", tmp_path / "again")
    with pytest.raises(ValueError, match="No outcome rules"):
        recompute_pass_line(package(scene="saas"), tmp_path / "run", tmp_path / "run", tmp_path / "saas")
