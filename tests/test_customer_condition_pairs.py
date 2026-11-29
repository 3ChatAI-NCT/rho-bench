import json
from copy import deepcopy

import pytest

from rho_bench.application.saas_variant_pilot import response_condition
from rho_bench.production.parallel_family_author import validate_customer_condition_pairs


def test_explicit_pair_survives_actual_execution_decoder_unchanged():
    pair = {"condition": "顾问已答复价格并询问数量", "response": "我需要一瓶，还没有决定购买。"}
    member = {"customer": {"response_conditions": [json.dumps(pair, ensure_ascii=False)]}}
    before = deepcopy(member)
    validate_customer_condition_pairs(member)
    assert response_condition(member["customer"]["response_conditions"][0]) == pair
    assert member == before


@pytest.mark.parametrize(
    "text",
    [
        "顾问询问数量时，回答一瓶。",
        '{"condition":"询问数量","response":"一瓶","score":"pass"}',
        '{"condition":"","response":"一瓶"}',
        '["询问数量","一瓶"]',
    ],
)
def test_malformed_pair_stops_before_generic_trigger_is_created(text):
    with pytest.raises(ValueError, match="/customer/response_conditions/0"):
        validate_customer_condition_pairs({"customer": {"response_conditions": [text]}})


def test_meaning_is_left_to_semantic_review():
    # An observable JSON contract cannot decide whether this trigger is adequate.
    # Do not turn this check into a semantic keyword heuristic or approval.
    validate_customer_condition_pairs(
        {
            "customer": {
                "response_conditions": [
                    json.dumps({"condition": "公开对话满足本条条件时", "response": "一瓶"})
                ]
            }
        }
    )
    validate_customer_condition_pairs({"customer": None})
