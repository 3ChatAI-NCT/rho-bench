"""Supplied V4.1 vectors plus runtime integration and isolation regressions."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from rho_bench.common import EventLog, digest
from rho_bench.scenes.coding.adapter import CodingEnvironment, align_frozen_seed_assets, tool_definitions
from rho_bench.scenes.coding.reference import build_engine
from rho_bench.scenes.registry import get_scene

DATA = json.loads((Path(__file__).parent / "fixtures/coding-v41.json").read_text())


def assets():
    value = {
        key: deepcopy(DATA[key])
        for key in ("schema", "master", "initialization", "calculation_contract", "tool_contract")
    }
    value.update(
        version="coding-v41-assets-1",
        documents={"README.md": "公开服务资料"},
        tools=tool_definitions(DATA["raw_tools"]),
    )
    return {**value, "content_hash": digest(value)}


def execution():
    case = DATA["case"]
    return {
        "business_time": case["runtime"]["time"],
        "initial_environment": {
            "bindings": deepcopy(case["bindings"]),
            "db_seed": deepcopy(case.get("db_seed", {})),
        },
    }


def test_reference_arguments_bind_to_prior_results():
    from rho_bench.scenes.v41_replay import _resolve_reference

    results = [
        {"status": "success", "data": {"booking_id": "BK-9001"}},
        {
            "status": "success",
            "data": {
                "bookings": [
                    {"booking_id": "BK-9001"},
                    {"booking_id": "BK-9002"},
                ]
            },
        },
    ]
    arguments = {
        "booking_id": {"$result": 0, "path": ["data", "booking_id"]},
        "nested": [[{"$result": 1, "path": ["data", "bookings", 1, "booking_id"]}]],
    }

    resolved = _resolve_reference(arguments, results)

    assert resolved == {"booking_id": "BK-9001", "nested": [["BK-9002"]]}
    assert arguments["booking_id"] == {"$result": 0, "path": ["data", "booking_id"]}
    with pytest.raises(ValueError, match="Invalid result binding index"):
        _resolve_reference({"$result": 2, "path": []}, results)


def test_coding_fixture_schema_uses_source_seed_shape():
    from jsonschema import Draft202012Validator

    contract = get_scene("coding", "v41").fixture_contract(assets())
    Draft202012Validator.check_schema(contract["schema"])
    Draft202012Validator(contract["schema"]).validate(execution()["initial_environment"])
    assert "session_seats" in contract["schema"]["properties"]["db_seed"]["properties"]


def test_source_alignment_restores_history_and_followup_without_changing_legacy(tmp_path):
    scene = get_scene("coding", "v41")
    original = assets()
    aligned = align_frozen_seed_assets(original, profile_fields=["learner1_age_c"], followup=True)
    historical = execution()
    historical["initial_environment"]["db_seed"] = {"customer_profile": {"learner1_age_c": 10}}
    with pytest.raises(ValueError, match="历史咨询字段"):
        scene.validate_execution(historical, original)
    with pytest.raises(ValueError, match="类型或枚举"):
        invalid = deepcopy(historical)
        invalid["initial_environment"]["db_seed"]["customer_profile"]["learner1_age_c"] = "10"
        scene.validate_execution(invalid, aligned)
    env = scene.create_environment(historical, aligned, tmp_path / "aligned", EventLog(), None, None)
    legacy = scene.create_environment(execution(), original, tmp_path / "original", EventLog(), None, None)
    assert env.initial["customer_profile"][0]["learner1_age_c"] == 10
    assert env.initial["booking"] == []
    assert env.initial["customer_profile"][0]["followup_time_c"] is None
    assert env.call("create_followup", {"time": "2026-11-01 19:00"}, "invalid", 1)["status"] == "out_of_range"
    assert env.state == env.initial
    call = {"time": "2026-11-06 19:00"}
    for adapter in (env, legacy):
        assert adapter.call("create_followup", call, "followup", 2)["status"] == "success"
        assert adapter.state["customer_profile"][0]["followup_time_c"] == call["time"]
    assert env.state["customer_profile"][0]["phase_c"] == "待跟进"
    assert legacy.state["customer_profile"][0]["phase_c"] == "了解中"


def test_reviewed_query_outage_is_idempotent_and_case_local(tmp_path):
    scene = get_scene("coding", "v41")
    original = assets()
    aligned = align_frozen_seed_assets(original, session_query_faults=True)
    case = execution()
    case["initial_environment"]["tool_faults"] = [
        {"tool": "query_trial_sessions", "times": 2, "result": "error"}
    ]
    env = scene.create_environment(case, aligned, tmp_path / "outage", EventLog(), None, None)
    ordinary = scene.create_environment(case, original, tmp_path / "ordinary", EventLog(), None, None)
    query = {"trial_type": "E-A", "date_from": "2026-11-07", "date_to": "2026-11-18"}
    normal = ordinary.call("query_trial_sessions", query, "ordinary", 1)
    assert normal["status"] == "success" and normal["data"]
    assert env.call("query_trial_sessions", {}, "invalid", 1)["status"] == "invalid_param"
    assert env.call("query_trial_sessions", query, "first", 1)["status"] == "error"
    assert env.call("query_trial_sessions", query, "first", 1)["status"] == "error"
    assert env.call("query_trial_sessions", query, "second", 2)["status"] == "error"
    assert env.call("query_trial_sessions", query, "third", 3) == normal
    assert env.state == env.initial
    case["initial_environment"]["tool_faults"][0]["times"] = 0
    with pytest.raises(ValueError, match="positive retry count"):
        scene.validate_execution(case, aligned)


def test_v41_reference_replay_preserves_results_and_reports_failure(tmp_path):
    from rho_bench.scenes.v41_replay import replay

    calls = json.loads(
        json.dumps(DATA["case"]["reference_calls"]).replace("$session", DATA["case"]["bindings"]["session"])
    )
    spec = {
        **execution(),
        "judge_rubric": [],
        "reference_calls": [
            {"tool": c["tool"], "arguments": c["args"], "expected_status": "success"} for c in calls
        ],
    }
    report = replay(spec, assets(), tmp_path / "success", "coding")
    assert report["status"] == "pass"
    assert report["tool_calls_executed"] == len(calls)
    assert report["semantic_verdict"] == "pending_independent_review"
    spec["reference_calls"][0]["expected_status"] = "not_found"
    failure = replay(spec, assets(), tmp_path / "failure", "coding")
    assert failure["status"] == "fail"
    assert (tmp_path / "failure/results.json").is_file()


def test_reference_can_use_the_same_public_document_tool_as_the_agent(tmp_path):
    from rho_bench.scenes.v41_replay import replay

    question = {
        **execution(),
        "judge_rubric": [],
        "reference_calls": [
            {"tool": "read", "arguments": {"path": "README.md"}, "expected_status": "success"}
        ],
    }
    target = tmp_path / "read"
    assert replay(question, assets(), target, "coding")["status"] == "pass"
    result = json.loads((target / "results.json").read_text())[0]
    assert result["data"]["lines"][0]["text"] == "公开服务资料"
    question["reference_calls"][0]["tool"] = "undeclared"
    assert replay(question, assets(), tmp_path / "rejected", "coding")["status"] == "fail"


def test_supplied_calculation_and_tool_vectors():
    engine = build_engine(DATA["schema"], DATA["master"])
    names = dict(
        zip(
            [f"C-{i:02}" for i in range(1, 11)],
            [
                "select_type",
                "grade_ask",
                "bookable",
                "pay_deadline",
                "can_change",
                "followup_ok",
                "accompany_rule",
                "overlap",
                "contact_eta",
                "credit_ok",
            ],
        )
    )
    count = 0
    for rule in DATA["calculation_contract"]["rules"]:
        for name, vectors in [
            (names[rule["id"]], rule["vectors"]),
            ("followup_default", rule.get("default_vectors", [])),
        ]:
            for vector in vectors:
                args = vector["in"] if isinstance(vector["in"], list) else [vector["in"]]
                assert getattr(engine, name)(*args) == vector["out"], (rule["id"], vector)
                count += 1
    assert count == 46
    case = {
        "case": {},
        "bindings": {"account_id": "WX-00000001"},
        "runtime": {"time": "2026-11-05 14:00"},
        "db_seed": {},
    }
    for vector in DATA["tool_contract"]["test_vectors"]:
        sim = engine.Sim(engine.build_db_init(case), case["runtime"]["time"], [])
        for index, call in enumerate(vector["calls"]):
            result = getattr(sim, call["tool"])(**call.get("args", {}))
            assert result["status"] == (
                vector["expect_status"] if index == len(vector["calls"]) - 1 else "success"
            ), vector["id"]
        for key, value in vector.get("expect_profile", {}).items():
            assert sim.p()[key] == value


def test_reference_replay_through_runtime_and_visibility(tmp_path):
    scene = get_scene("coding", "v41")
    value = assets()
    env = scene.create_environment(execution(), value, tmp_path, EventLog(), None, None)
    assert env.call("read", {"path": "README.md"}, "public", 1)["status"] == "success"
    assert env.call("read", {"path": "../private.json"}, "private", 1)["status"] == "invalid_param"
    calls = json.loads(
        json.dumps(DATA["case"]["reference_calls"], ensure_ascii=False).replace(
            "$session", DATA["case"]["bindings"]["session"]
        )
    )
    for index, call in enumerate(calls):
        assert env.call(call["tool"], call["args"], str(index), index)["status"] == "success"
    expected, _ = env.engine.replay(DATA["case"], env.initial)
    assert env.state == expected
    before = deepcopy(env.state)
    env.call(calls[7]["tool"], calls[7]["args"], "7", 10)
    assert env.state == before
    assert len(env.state["booking"]) == 1
    assert env.initial["booking"] == []


def test_asset_engines_are_isolated_and_system_fields_cannot_be_written(tmp_path):
    value = assets()
    first = CodingEnvironment(execution(), value, tmp_path / "first", EventLog())
    other = deepcopy(value)
    other["master"]["trial"]["price_per_booking"] = 77
    other["content_hash"] = digest({k: v for k, v in other.items() if k != "content_hash"})
    second = CodingEnvironment(execution(), other, tmp_path / "second", EventLog())
    assert first.assets["master"]["trial"]["price_per_booking"] == 49
    assert second.assets["master"]["trial"]["price_per_booking"] == 77
    before = deepcopy(first.state)
    response = first.call(
        "update_customer_field", {"field": "payment_status_c", "value": "已付款"}, "forbidden", 1
    )
    assert response["status"] == "invalid_param"
    assert first.state == before
    calls = json.loads(
        json.dumps(DATA["case"]["reference_calls"], ensure_ascii=False).replace(
            "$session", DATA["case"]["bindings"]["session"]
        )
    )
    prices = []
    for env in (first, second):
        for index, call in enumerate(calls):
            result = env.call(call["tool"], call["args"], f"booking-{index}", index)
            assert result["status"] == "success"
            if call["tool"] == "create_trial_booking":
                prices.append(result["data"]["amount"])
    assert prices == [49, 77]
