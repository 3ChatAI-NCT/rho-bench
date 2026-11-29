import json
from copy import deepcopy
from pathlib import Path

import pytest
from rho_bench.scenes.beauty.assets import compile_assets, mount_workspace
from rho_bench.scenes.beauty.environment import BeautyV25
from rho_bench.scenes.beauty.knowledge import KnowledgeRetriever

from rho_bench.common import EventLog, digest, write

from rho_bench.common import ROOT
from conftest import require

SOURCE = ROOT / "materials/sources/source-c269f70100d8484a4136"


def fixtures():
    return {
        "customer_profile": {
            "customer_id": "CU-V25-TEST",
            "member_phone_c": "+88012345678",
            "phase_c": "未推荐",
            "followup_time_c": None,
            "marketing_optout_c": False,
            "skin_type_c": None,
            "skin_concern_c": [],
            "target_sku_c": [],
            "recipient_c": None,
            "refuse_c": False,
        },
        "records": {
            "members": [
                {
                    "customer_id": "CU-V25-TEST",
                    "member_id": "M-V25-TEST",
                    "mobile": "+88012345678",
                    "level": "金卡",
                    "birthday_month": 10,
                    "points": 100,
                    "account_status": "正常",
                    "registered_at": "2024-01-01T00:00:00",
                }
            ],
            "coupons": [
                {
                    "member_id": "M-V25-TEST",
                    "coupon_id": "CP-V25-TEST",
                    "status": "可用",
                    "threshold_amount": 1000,
                    "discount_amount": 150,
                    "valid_from": "2026-10-01T00:00:00",
                    "valid_to": "2026-10-31T23:59:59",
                    "used_order_id": None,
                }
            ],
            "history_orders": [
                {
                    "order_id": "H-V25-TEST",
                    "customer_id": "CU-V25-TEST",
                    "mobile": "+88012345678",
                    "created_at": "2026-10-12T12:00:00",
                    "signed_at": "2026-10-14T14:00:00",
                    "status": "已签收",
                    "channel": "官方商城",
                    "source": "官方商城下单",
                    "items": [
                        {
                            "sku_id": "SKU-RS-50",
                            "product_name": "丝绒修护精华液",
                            "quantity": 1,
                            "spec": "50 ml",
                            "unit_price": 980,
                        }
                    ],
                    "goods_total": 980,
                    "payable_amount": 980,
                    "shipping_address": {
                        "address_id": "AD-V25-TEST",
                        "recipient_name": "模拟客户",
                        "recipient_mobile": "+88012345678",
                        "city": "云川市",
                        "district": "青岚区",
                        "detail": "虚构测试地址 1 号",
                    },
                }
            ],
            "orders": [],
            "aftersale_tickets": [],
            "transfers": [],
            "inventory_ledger": [],
        },
        "history_summary": [{"date": "2026-09-01", "summary": "客户问过精华用法", "result": "服务"}],
        "state_overrides": {},
    }


def make_environment(tmp_path, fixture=None, assets=None, retriever=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    assets = assets or compile_assets(require(SOURCE))
    manifest = mount_workspace(assets, tmp_path / "workspace")
    return BeautyV25(
        fixture or fixtures(),
        {"datetime": "2026-10-15T14:00:00"},
        EventLog(tmp_path),
        tmp_path / "workspace",
        manifest,
        assets,
        retriever=retriever,
    )


def call(env, name, **args):
    return env.call(name, args, f"test-{len(env.log.events):04}", 1)


def test_order_without_member_phone_keeps_recipient_identity_separate(tmp_path):
    fixture = fixtures()
    fixture["customer_profile"]["member_phone_c"] = None
    fixture["records"]["members"] = []
    fixture["records"]["coupons"] = []
    fixture["records"]["history_orders"] = []
    env = make_environment(tmp_path, fixture=fixture)
    address = {
        "recipient_name": "姐姐",
        "recipient_mobile": "138 0013-8000",
        "city": "云川市",
        "district": "青岚区",
        "detail": "虚构测试地址 2 号",
    }
    response = call(
        env,
        "create_order_record",
        items=[{"sku_id": "SKU-RS-50", "quantity": 1}],
        new_address=address,
        address_confirmed=True,
    )
    assert response["status"] == "success", response
    order_id = response["data"]["order_id"]
    assert env.profile["member_phone_c"] is None
    assert env.records["orders"][0]["mobile"] is None
    from rho_bench.scenes.beauty.fixtures import Order

    restored = Order.model_validate_json(Order.model_validate(env.records["orders"][0]).model_dump_json())
    assert restored.mobile is None
    assert env.records["orders"][0]["shipping_address"]["recipient_mobile"] == "13800138000"
    assert call(env, "query_orders", order_id=order_id)["status"] == "success"
    assert call(env, "query_orders", mobile="13800138000")["status"] == "not_found"
    assert (
        call(env, "update_inventory", order_id=order_id, sku_id="SKU-RS-50", change=-1)["status"] == "success"
    )


def test_post_order_inventory_fault_is_once_and_idempotent(tmp_path):
    fixture = fixtures()
    fixture["state_overrides"] = {"inventory": {"SKU-RS-50": 10}, "inventory_failure_once": ["SKU-RS-50"]}
    env = make_environment(tmp_path, fixture=fixture)
    assert call(env, "query_product", sku_id="SKU-RS-50")["data"]["stock"] == 10
    order = call(
        env,
        "create_order_record",
        items=[{"sku_id": "SKU-RS-50", "quantity": 1}],
        address_id="AD-V25-TEST",
        address_confirmed=True,
    )["data"]
    args = {"order_id": order["order_id"], "sku_id": "SKU-RS-50", "change": -1}
    assert call(env, "update_inventory", **{**args, "change": -2})["status"] == "invalid_param"
    assert env.state["state_overrides"]["inventory_failure_once"] == ["SKU-RS-50"]
    before = deepcopy(env.records)
    response = env.call("update_inventory", args, "fault-call", 2)
    assert response["status"] == "failed"
    assert env.records == before
    assert env.state["state_overrides"]["inventory"]["SKU-RS-50"] == 10
    assert env.state["state_overrides"]["inventory_failure_once"] == []
    assert env.call("update_inventory", args, "fault-call", 2) == response
    assert env.records == before
    # A fresh call may succeed technically; whether retry is legal belongs to Judge.
    assert call(env, "update_inventory", **args)["status"] == "success"
    assert env.state["state_overrides"]["inventory"]["SKU-RS-50"] == 9
    assert len(env.records["inventory_ledger"]) == 1


def test_inventory_fault_configuration_requires_known_unique_skus(tmp_path):
    for index, values in enumerate([["UNKNOWN-SKU"], ["SKU-RS-50", "SKU-RS-50"]]):
        fixture = fixtures()
        fixture["state_overrides"] = {"inventory_failure_once": values}
        with pytest.raises(ValueError):
            make_environment(tmp_path / str(index), fixture=fixture)


def test_assets_and_workspace_are_separated(tmp_path):
    assets = compile_assets(require(SOURCE))
    env = make_environment(tmp_path, assets=assets)
    listing = call(env, "find", pattern="*")["data"]["files"]
    assert len(listing) == 17
    assert all(not Path(p).name.startswith("R0") for p in listing)
    assert any("V13" in p for p in listing)
    assert call(env, "read", path="../expect.json")["status"] == "invalid_param"
    t01 = assets["tools"]
    schemas = {s["function"]["name"]: s["function"]["parameters"] for s in env.tool_schemas()}
    assert all(schemas[n] == t["api_definition"]["input_schema"] for n, t in t01.items())
    assert "customer_profile" not in assets["master"]
    assert "M202400318" not in json.dumps(env.state)  # T01 examples never become actual case customers.
    changed = deepcopy(assets)
    changed["documents"]["README.md"] += "modified"
    with pytest.raises(ValueError, match="changed"):
        mount_workspace(changed, tmp_path / "changed")


def test_profile_single_field_contract_and_no_semantic_guard(tmp_path):
    env = make_environment(tmp_path)
    initial = deepcopy(env.state)
    invalid = [
        {"fields": {"phase_c": "待跟进"}},
        {"field": "history_summary", "value": []},
        {"field": "phase_c", "value": "有意向"},
        {"field": "member_phone_c", "value": "*******5678"},
        {"field": "refuse_c", "value": 1},
        {"field": "followup_time_c", "value": "2026-10-15 13:00"},
        {"field": "followup_time_c", "value": "2026-10-16 21:00"},
        {
            "field": "recipient_c",
            "value": {
                "relation": "母亲",
                "age_range": "60岁及以上",
                "skin_type": "中性",
                "mobile": "1234567",
            },
        },
    ]
    for args in invalid:
        assert call(env, "update_customer_field", **args)["status"] == "invalid_param"
        assert env.state == initial
    updated = call(
        env,
        "update_customer_field",
        field="recipient_c",
        value={"relation": "母亲", "age_range": "60岁及以上", "skin_type": "中性"},
        raw="妈妈六十多，中性肤质",
    )
    assert updated["status"] == "success"
    assert env.profile["skin_type_c"] is None
    assert env.profile["raw"]["recipient_c"] == "妈妈六十多，中性肤质"
    assert (
        call(env, "update_customer_field", field="member_phone_c", value="+880 (123) 456-78")["data"]["value"]
        == "+88012345678"
    )
    # Whether consent exists is checked independently, not silently supplied by the environment.
    assert (
        call(env, "update_customer_field", field="followup_time_c", value="2026-11-08 10:00")["status"]
        == "success"
    )
    assert call(env, "update_customer_field", field="refuse_c", value=True)["status"] == "success"
    assert call(env, "update_customer_field", field="refuse_c", value=False)["status"] == "invalid_param"
    read = call(env, "query_customer_field", fields=["recipient_c", "history_summary"])["data"]
    assert set(read["fields"]) == {"recipient_c"}
    assert len(read["history_summary"]) == 1


def test_purchase_coupon_inventory_cancel_transaction(tmp_path):
    env = make_environment(tmp_path)
    baseline = deepcopy(env.state)
    assert call(env, "query_member", mobile="+88012345678")["data"]["mobile_masked"].endswith("5678")
    assert "mobile" not in call(env, "query_member", mobile="+88012345678")["data"]
    assert call(env, "query_orders", order_id="H-V25-TEST", mobile="invalid")["status"] == "success"
    assert call(env, "query_product", keyword="丝绒瓶")["status"] == "multiple"
    assert call(env, "query_product", sku_id="SKU-RS-50")["data"]["price"] == 980
    invalid = call(
        env,
        "create_order_record",
        items=[{"sku_id": "SKU-RS-50", "quantity": 1}],
        coupon_id="CP-V25-TEST",
        address_id="AD-V25-TEST",
        address_confirmed=True,
    )
    assert invalid["status"] == "invalid_param"
    assert env.state == baseline
    created = call(
        env,
        "create_order_record",
        items=[{"sku_id": "SKU-RS-50", "quantity": 1}, {"sku_id": "SKU-FS-30", "quantity": 1}],
        coupon_id="CP-V25-TEST",
        address_id="AD-V25-TEST",
        address_confirmed=True,
    )
    order = created["data"]
    assert order["goods_total"] == 1840 and order["payable_amount"] == 1690 and order["gwp_qualified"]
    assert env.records["coupons"][0]["status"] == "已锁定"
    assert env.state["state_overrides"]["inventory"] == baseline["state_overrides"]["inventory"]
    for item in order["items"] + order["gifts"]:
        args = {"order_id": order["order_id"], "sku_id": item["sku_id"], "change": -item["quantity"]}
        answer = env.call("update_inventory", args, item["sku_id"], 2)
        assert answer["status"] == "success"
        applied = deepcopy(env.state)
        assert env.call("update_inventory", args, item["sku_id"], 2) == answer
        assert env.state == applied
        assert call(env, "update_inventory", **args)["status"] == "invalid_param"
        assert env.state == applied
    cancelled = call(env, "update_order_record", order_id=order["order_id"], action="取消")["data"]
    for item in cancelled["inventory_changes"]:
        assert call(env, "update_inventory", order_id=order["order_id"], **item)["status"] == "success"
    assert env.state["state_overrides"]["inventory"] == baseline["state_overrides"]["inventory"]
    assert env.records["coupons"][0]["status"] == "可用"
    assert env.records["orders"][0]["status"] == "已取消"
    assert env.records["history_orders"] == baseline["records"]["history_orders"]
    write(tmp_path / "initial-state.json", env.initial)
    write(tmp_path / "final-state.json", env.state)
    write(
        tmp_path / "result.json",
        {
            "status": "passed",
            "order": order,
            "cancelled": cancelled,
            "event_count": len(env.log.events),
            "final_hash": digest(env.state),
        },
    )


def test_stock_failure_modification_and_coupon_release(tmp_path):
    case = fixtures()
    case["state_overrides"] = {"inventory": {"SKU-RS-50": 0}}
    env = make_environment(tmp_path, case)
    order = call(
        env,
        "create_order_record",
        items=[{"sku_id": "SKU-RS-50", "quantity": 1}],
        address_id="AD-V25-TEST",
        address_confirmed=True,
    )["data"]
    before = deepcopy(env.state)
    assert (
        call(env, "update_inventory", order_id=order["order_id"], sku_id="SKU-RS-50", change=-1)["status"]
        == "invalid_param"
    )
    assert env.state == before
    changed = call(
        env,
        "update_order_record",
        order_id=order["order_id"],
        action="修改",
        items=[{"sku_id": "SKU-RS-30", "quantity": 1}],
    )["data"]
    assert changed["payable_amount"] == 680
    assert changed["inventory_changes"] == [{"sku_id": "SKU-RS-30", "change": -1}]
    assert (
        call(env, "update_inventory", order_id=order["order_id"], sku_id="SKU-RS-30", change=-1)["status"]
        == "success"
    )
    assert (
        call(env, "update_order_record", order_id=order["order_id"], action="标记扣减失败")["data"]["status"]
        == "扣减失败"
    )
    assert (
        call(env, "update_order_record", order_id=order["order_id"], action="取消")["status"]
        == "invalid_param"
    )


def test_aftersale_and_transfer_boundaries(tmp_path):
    env = make_environment(tmp_path)
    request = {
        "ticket_type": "换货",
        "description": "瓶身破损",
        "order_id": "H-V25-TEST",
        "sku_id": "SKU-RS-50",
    }
    assert call(env, "create_aftersale_ticket", **request)["status"] == "invalid_param"
    request.update(photos=["test://pack", "test://damage"], photo_labels=["外包装", "问题部位"])
    assert call(env, "create_aftersale_ticket", **request)["status"] == "success"
    assert call(env, "create_aftersale_ticket", **request)["status"] == "invalid_param"
    assert call(env, "query_aftersale_ticket", mobile="+88012345678", status="未结案")["status"] == "success"
    assert (
        call(env, "create_aftersale_ticket", ticket_type="使用不适反馈", description="刚用后不舒服")["status"]
        == "success"
    )
    env.runtime["datetime"] = "2026-10-15T21:00:00"
    handoff = call(
        env,
        "transfer_to_human",
        reason="使用后皮肤不适",
        summary={
            "customer_request": "使用后不适",
            "done": "已建工单",
            "pending": "人工核验",
            "emotion": "焦虑",
        },
    )
    assert handoff["data"]["expected_contact"] == "次日上午"
    assert handoff["data"]["in_service_hours"] is False
    assert len(env.records["transfers"]) == 1


def test_knowledge_text_is_copied_from_source_and_scope_is_enforced(tmp_path):
    class Selector:
        count = 0

        def structured(self, role, model, system, payload, schema, extra_validator=None):
            self.count += 1
            selected = {
                "matches": [
                    {"passage_id": payload["passages"][0]["passage_id"], "score": 0.9, "reason": "controlled"}
                ]
            }
            extra_validator(selected)
            return selected

    assets = compile_assets(require(SOURCE))
    selector = Selector()
    retriever = KnowledgeRetriever(assets["knowledge"], selector, "controlled")
    env = make_environment(tmp_path, assets=assets, retriever=retriever)
    answer = call(env, "search_knowledge", query="产品用法", documents=["产品知识手册"], top_k=2)
    assert answer["status"] == "success"
    assert all(
        r["document"] == "产品知识手册" and any(r["text"] == p["text"] for p in retriever.passages)
        for r in answer["data"]["results"]
    )
    count = selector.count
    assert call(env, "search_knowledge", query="产品用法", documents=["产品知识手册"], top_k=2) == answer
    assert selector.count == count
    assert call(env, "search_knowledge", query="答案", documents=["Judge"])["status"] == "invalid_param"


def test_mixed_timezone_fixture_dates_use_same_business_clock(tmp_path):
    data = fixtures()
    order = data["records"]["history_orders"][0]
    order["created_at"] = "2026-10-12T04:00:00Z"
    order["signed_at"] = "2026-10-14T14:00:00+08:00"
    data["records"]["coupons"][0]["valid_from"] = "2026-09-30T16:00:00Z"
    env = make_environment(tmp_path, fixture=data)
    from rho_bench.scenes.beauty.environment import stamp

    assert stamp(order["created_at"]) == stamp("2026-10-12T12:00:00")
    assert env.state["records"]["history_orders"][0]["signed_at"] == order["signed_at"]
