from copy import deepcopy
import pytest
from rho_bench.common import read
from rho_bench.scenes.saas.replay import replay, compare_db, outcome
from conftest import require


@pytest.fixture
def assets():
    return read(require("artifacts/saas-v4-100-20261104/environment-validation-1/assets.json"))


def conversion():
    execution = {"initial_environment": {"customer_id": "CU-ref"}, "business_time": "2026-10-15T14:00:00"}
    calls = [
        {"tool": "update_customer_field", "arguments": {"field": "phone_c", "value": "19900001234"}},
        {
            "tool": "submit_lead",
            "arguments": {"mobile": "19900001234", "lead_level": "B", "visitor_type": "团队选型"},
        },
        {"tool": "update_customer_field", "arguments": {"field": "lead_status_c", "value": "已提交"}},
    ]
    expected = {
        "lead": {"added": [{"mobile": "19900001234", "lead_level": "B", "visitor_type": "团队选型"}]},
        "customer_profile": {
            "changed": [{"key": "CU-ref", "fields": {"phone_c": "19900001234", "lead_status_c": "已提交"}}]
        },
    }
    for call in calls:
        call["expected_status"] = "success"
    return execution, calls, expected


def test_actual_reference_replay_and_undeclared_change(tmp_path, assets):
    execution, calls, expected = conversion()
    report = replay(execution, assets, calls, expected, "达成转化", tmp_path / "valid")
    assert report["status"] == "pass"
    assert read(tmp_path / "valid/final.json")["lead"][0]["mobile"] == "19900001234"
    del expected["customer_profile"]["changed"][0]["fields"]["phone_c"]
    report = replay(execution, assets, calls, expected, "达成转化", tmp_path / "missing")
    assert report["status"] == "fail"
    assert any("phone_c" in r["path"] for r in report["comparison"]["errors"])


def test_semantic_values_remain_pending_and_conflicts_fail(tmp_path, assets):
    execution, calls, expected = conversion()
    calls[1]["arguments"]["pain_point"] = "客户跟进经常漏掉"
    expected["lead"]["added"][0]["pain_point"] = {"op": "语义要点", "points": ["跟进遗漏"]}
    report = replay(execution, assets, calls, expected, "达成转化", tmp_path / "semantic")
    assert report["status"] == "pending_semantic"
    state = read(tmp_path / "semantic/final.json")
    state["customer_profile"][0]["no_lead_reason_c"] = "本次不需要"
    assert outcome(state) is None


def test_free_fields_and_wrong_declared_values(tmp_path, assets):
    execution, calls, expected = conversion()
    calls.insert(0, {"tool": "update_customer_field", "arguments": {"field": "industry_c", "value": "制造"}})
    assert replay(execution, assets, calls, expected, "达成转化", tmp_path / "free")["status"] == "pass"
    expected["customer_profile"]["changed"][0]["fields"]["industry_c"] = "企业服务"
    assert replay(execution, assets, calls, expected, "达成转化", tmp_path / "wrong")["status"] == "fail"


def test_failed_call_preserves_events_and_cannot_reuse_attempt(tmp_path, assets):
    execution, calls, expected = conversion()
    calls[1]["arguments"]["mobile"] = "bad"
    with pytest.raises(ValueError, match="unexpected result"):
        replay(execution, assets, calls, expected, "达成转化", tmp_path / "failed")
    assert (tmp_path / "failed/events.jsonl").exists()
    with pytest.raises(FileExistsError):
        replay(execution, assets, calls, expected, "达成转化", tmp_path / "failed")


def test_reference_schema_and_cached_gate(tmp_path, assets):
    from rho_bench.scenes.saas.fixtures import contract
    from rho_bench.production.compilation.schema import owner_case_schema
    from rho_bench.scenes.saas.replay import validate_reference
    from jsonschema import Draft202012Validator, ValidationError

    schema = owner_case_schema(contract(assets))
    Draft202012Validator.check_schema(schema)
    assert {"reference_calls", "expect_db", "expect_outcome"} <= set(schema["required"])
    execution, calls, expected = conversion()
    case = {**execution, "reference_calls": calls, "expect_db": expected, "expect_outcome": "达成转化"}
    fields = {k: schema["properties"][k] for k in case}
    validator = Draft202012Validator({"type": "object", "properties": fields, "required": list(fields)})
    validator.validate(case)
    missing_field = deepcopy(case)
    del missing_field["expect_db"]["lead"]["added"][0]["visitor_type"]
    with pytest.raises(ValidationError):
        validator.validate(missing_field)
    report = validate_reference(case, assets, tmp_path / "cache")
    assert report["status"] == "pass"
    events = __import__("pathlib").Path(report["evidence_directory"]) / "events.jsonl"
    before = events.stat().st_mtime_ns
    assert validate_reference(case, assets, tmp_path / "cache") == report
    assert events.stat().st_mtime_ns == before
    broken = deepcopy(case)
    broken["reference_calls"][0]["arguments"]["field"] = "invented"
    with pytest.raises(ValidationError):
        validator.validate(broken)
    with pytest.raises(ValueError, match="Missing SaaS reference"):
        validate_reference(execution, assets, tmp_path / "cache")


def test_saas_local_timestamp_matches_actual_pi_sdk(tmp_path, assets):
    import json, subprocess
    from rho_bench.common import ROOT
    from rho_bench.production.compilation.schema import owner_case_schema
    from rho_bench.scenes.saas.fixtures import contract

    time_schema = owner_case_schema(contract(assets))["properties"]["business_time"]
    path = tmp_path / "time-schema.json"
    path.write_text(json.dumps(time_schema))
    script = """
import { readFileSync } from 'node:fs';
import { validateToolArguments } from './agents/pi/node_modules/@earendil-works/pi-ai/dist/utils/validation.js';
const schema=JSON.parse(readFileSync(process.argv[1],'utf8'));
const tool={name:'check',parameters:{type:'object',properties:{business_time:schema},required:['business_time']}};
validateToolArguments(tool,{name:'check',arguments:{business_time:'2026-10-15T14:00:00'}});
let rejected=false;
try { validateToolArguments(tool,{name:'check',arguments:{business_time:'2026-10-15T14:00:00+08:00'}}); }
catch { rejected=true; }
if(!rejected)throw Error('Timezone suffix must be rejected for SaaS');
"""
    subprocess.run(
        ["node", "--input-type=module", "-e", script, str(path)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "termination,simulation,eligible",
    [
        ("CUSTOMER_DONE", "valid", True),
        ("TRANSFERRED", "valid", True),
        ("TRANSFERRED", "invalid", False),
        ("MAX_TURNS", "valid", False),
        ("RUNTIME_ERROR", "valid", False),
    ],
)
def test_only_completed_valid_episodes_are_eligible(termination, simulation, eligible):
    from rho_bench.evaluation.scoring.aggregate import aggregate

    result = aggregate(
        {"checks": [], "outcome": {"status": "fail"}},
        {"judge_rubric": []},
        {"status": simulation},
        termination,
    )
    assert result["eligible"] is eligible
    assert result["agent_result"] == "fail"  # Eligibility never depends on agent success.


def test_db_schema_accepts_alternative_exact_material_arrays(assets):
    from jsonschema import validate
    from rho_bench.scenes.saas.reference_contract import properties
    from rho_bench.evaluation.state.saas_db import compare_value

    condition = {"op": "任一", "value": [["产品介绍手册"], ["版本对比表"], ["客户案例摘要"]]}
    expectation = {
        "customer_profile": {"changed": [{"key": "C1", "fields": {"recommended_material_c": condition}}]}
    }
    validate(expectation, properties(assets)["expect_db"])
    assert compare_value(["产品介绍手册"], condition, "materials", [])
    assert not compare_value([], condition, "materials", [])
    assert not compare_value(["目录外资料"], condition, "materials", [])
    assert not compare_value(["产品介绍手册", "客户案例摘要"], condition, "materials", [])
