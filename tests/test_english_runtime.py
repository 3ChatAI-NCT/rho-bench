from copy import deepcopy

from rho_bench.english.locale import Locale, LocalEnv


def test_replies_stay_verbatim_and_runtime_errors_use_frozen_catalog():
    loc = Locale({"{field} 字段类型不正确": "{field} has the wrong type"}, {"edits": {}, "cached": {}})
    assert loc.text("phase_c 字段类型不正确") == "phase_c has the wrong type"
    loc.remember_reply({"content": "模型自己的文本"})
    assert loc.local(["模型自己的文本"]) == ["模型自己的文本"]


def test_enum_round_trip_uses_schema_when_labels_collide():
    schema = {"properties": {"status": {"enum": ["仅作赠品"]}}}

    class Engine:
        def __init__(self):
            self.initial = {}
            self.document_tools = set()
            self.assets = {"tools": {"change": {"api_definition": {"input_schema": schema}}}}

        def tool_schemas(self):
            return []

        def call(self, name, args, call_id, turn):
            assert args == {"status": "仅作赠品"}
            return deepcopy(args)

    locale = Locale({"仅作赠品": "Gift only", "只作礼物": "Gift only"}, {"edits": {}, "cached": {}})
    env = LocalEnv(Engine(), locale, {"documents": {}})
    assert env.call("change", {"status": "Gift only"}, "call-1", 1) == {"status": "Gift only"}


def test_english_scene_gate_compares_the_released_outcome_enum():
    from rho_bench.evaluation.scoring.pass_line import scene_pass_line
    from rho_bench.evaluation.state.outcome import OutcomeRules

    rules = OutcomeRules(scene="beauty", scene_versions=["v"], markers={"达成转化": {"added": "order"}})
    result = scene_pass_line(
        {"checks": [], "outcome": {"status": "pass"}},
        {"expected_outcomes": [{"result": "Conversion achieved"}], "judge_rubric": []},
        {"initial_state": {"order": []}, "final_state": {"order": [{"id": "1"}]}},
        rules,
        language="en",
    )
    assert result["gates"]["outcome"] == {
        "status": "pass",
        "expected": ["Conversion achieved"],
        "actual": "Conversion achieved",
        "markers": ["Conversion achieved"],
    }


def test_release_check_rejects_files_outside_the_accepted_hashes(tmp_path):
    import pytest
    from rho_bench.english.release import RELEASE_FILES, verify_release

    for name in RELEASE_FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("edited")
    with pytest.raises(ValueError, match="supported English release"):
        verify_release(tmp_path)
