from copy import deepcopy
import pytest
from rho_bench.production.family_repair import apply_repair
import json
from rho_bench.contracts.base import Model
from rho_bench.application.saas_variant_pilot import Variant


class PairFamily(Model):
    variants: list[Variant]
    formation_contract: dict


def pair_family():
    return {
        "variants": [
            {
                "arm": "No-Opportunity",
                "opening": "原问题",
                "changed_factor": "需要",
                "dependent_changes": [],
                "evaluation_edits": [],
                "customer": {
                    "own_facts": ["已知事实"],
                    "needs": ["回答原问题"],
                    "response_conditions": ["原有规则"],
                    "stop_conditions": ["问题答完后结束"],
                    "unknown_information": [],
                },
            }
        ],
        "formation_contract": {"specified_goal": "固定目标"},
    }


@pytest.mark.parametrize("encode_string", [False, True])
@pytest.mark.parametrize("native", [False, True])
def test_explicit_pair_object_and_encoded_string_preserve_same_customer_rule(encode_string, native):
    value = pair_family()
    original = deepcopy(value)
    pair = {"condition": "原问题已回答且顾问询问当前需要", "response": "如实说明余量，不授权建单。"}
    replacement = json.dumps(pair, ensure_ascii=False) if encode_string else pair
    edit = {"path": "/variants/0/customer/response_conditions/0"}
    edit.update(
        {"value": replacement} if native else {"value_json": json.dumps(replacement, ensure_ascii=False)}
    )
    result = apply_repair(value, {"edits": [edit]}, PairFamily)
    assert json.loads(result["variants"][0]["customer"]["response_conditions"][0]) == pair
    assert value == original
    expected = deepcopy(original)
    expected["variants"][0]["customer"]["response_conditions"][0] = json.dumps(pair, ensure_ascii=False)
    assert result == expected


def test_native_json_replaces_actual_evaluation_slot_without_string_roundtrip():
    from rho_bench.production.family_repair import NativeRepair

    value = pair_family()
    value["variants"][0]["evaluation_edits"] = [
        {"field": "expected_outcomes", "value_json": [], "reason": "原有完整结果契约"}
    ]
    outcomes = [
        {
            "condition": "客户说“暂不购买”",
            "result": "服务继续",
            "final_state_requirements": {"orders": [], "raw": None},
        }
    ]
    patch = NativeRepair.model_validate(
        {
            "diagnosis": "保留公开条件及无交易状态",
            "edits": [
                {
                    "path": "/variants/0/evaluation_edits/0/value_json",
                    "value": outcomes,
                    "reason": "完整结果契约",
                }
            ],
        }
    ).model_dump()
    result = apply_repair(value, patch, PairFamily)
    assert result["variants"][0]["evaluation_edits"][0]["value_json"] == outcomes
    assert value["variants"][0]["evaluation_edits"][0]["value_json"] == []


def test_native_text_is_literal_and_ambiguous_representation_is_rejected():
    value = pair_family()
    edit = {"path": "/variants/0/customer/own_facts/0", "value": '{"literal":"quoted text"}'}
    result = apply_repair(value, {"edits": [edit]}, PairFamily)
    assert result["variants"][0]["customer"]["own_facts"][0] == edit["value"]
    with pytest.raises(ValueError, match="Exactly one replacement representation"):
        apply_repair(value, {"edits": [{**edit, "value_json": "[]"}]}, PairFamily)


@pytest.mark.parametrize(
    "path,pair",
    [
        ("/variants/0/customer/own_facts/0", {"condition": "条件", "response": "回应"}),
        (
            "/variants/0/customer/response_conditions/0",
            {"condition": "条件", "response": "回应", "extra": "新增"},
        ),
        ("/variants/0/customer/response_conditions/0", {"condition": "条件", "response": []}),
    ],
)
def test_pair_encoding_does_not_coerce_other_fields_or_invalid_pairs(path, pair):
    value = pair_family()
    original = deepcopy(value)
    with pytest.raises(ValueError):
        apply_repair(value, {"edits": [{"path": path, "value_json": json.dumps(pair)}]}, PairFamily)
    assert value == original


def test_missing_variant_reports_exact_mapping_without_mutation():
    value = {
        "variants": [
            {"arm": a, "opening": a, "evaluation_edits": []}
            for a in ["Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal"]
        ]
    }
    original = deepcopy(value)
    with pytest.raises(ValueError, match="Natural-Base is not in variants") as error:
        apply_repair(value, {"edits": [{"path": "/variants/4/evaluation_edits", "value_json": "[]"}]})
    assert "'Explicit-Refusal': '/variants/3'" in str(error.value)
    assert value == original


def test_encoded_json_is_not_silently_traversed():
    value = {"variants": [{"arm": "Known-Need", "evaluation_edits": [{"value_json": '{"nested":[]}'}]}]}
    with pytest.raises(ValueError, match="replace that whole field"):
        apply_repair(
            value,
            {"edits": [{"path": "/variants/0/evaluation_edits/0/value_json/nested", "value_json": "[]"}]},
        )
