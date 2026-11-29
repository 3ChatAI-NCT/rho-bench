"""Replay supplied V4.1 contracts, including effects and absence of extra writes."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from rho_bench.scenes.beauty.v41_calc import Calculations
from rho_bench.scenes.beauty.v41_tools import BusinessTools
from rho_bench.scenes.beauty.v41_initial import build_initial


FIXTURE = json.loads((Path(__file__).parent / "fixtures/beauty-v41.json").read_text())


def test_template_initialization_is_deterministic_and_rejects_wrong_money():
    assets = {
        **FIXTURE,
        "master_tables": {
            k: deepcopy(FIXTURE[v])
            for k, v in [("product", "products"), ("activity", "activities"), ("inventory", "inventory")]
        },
    }
    execution = deepcopy(FIXTURE["template_execution"])
    first = build_initial(execution, assets)
    assert first == build_initial(execution, assets)
    assert first["order"][0]["payable_amount"] == 980
    assert first["coupon"][0]["discount_amount"] == 150
    execution["initial_environment"]["db_seed"]["order"][0]["payable_amount"] = 1
    with pytest.raises(ValueError, match="disagrees with calculation"):
        build_initial(execution, assets)


def test_authoring_fixture_schema_is_json_schema():
    from jsonschema import Draft202012Validator
    from rho_bench.scenes.v41_contract import fixture_contract

    assets = {**FIXTURE, "version": "beauty-v41-assets-1", "initialization": {}}
    contract = fixture_contract(assets, ("customer_id", "mobile"))
    Draft202012Validator.check_schema(contract["schema"])
    Draft202012Validator(contract["schema"]).validate(FIXTURE["template_execution"]["initial_environment"])
    assert contract["database_schema"] == FIXTURE["schema"]


@pytest.mark.parametrize("vector", FIXTURE["calculations"]["test_vectors"], ids=lambda v: v["id"])
def test_source_calculations(vector):
    calculator = Calculations(FIXTURE["master"], FIXTURE["products"])
    if vector.get("expect_error"):
        with pytest.raises((ValueError, KeyError)):
            getattr(calculator, vector["rule"])(**vector["given"])
    else:
        assert getattr(calculator, vector["rule"])(**vector["given"]) == vector["expect"]


def subset(expected, actual):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            k in actual and subset(v, actual[k]) for k, v in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and all(any(subset(e, a) for a in actual) for e in expected)
    return type(expected) is type(actual) and expected == actual


def field_value(row, path):
    for part in path.split("."):
        row = row.get(part) if isinstance(row, dict) else None
    return row


def assertion_matches(row, fields):
    for path, condition in fields.items():
        actual, op = field_value(row, path), condition["op"]
        if op == "等于":
            assert actual == condition["value"], (path, actual, condition)
        elif op == "为空":
            assert actual in (None, "", []), (path, actual)
        elif op == "集合等于":
            expected = condition["value"]
            assert isinstance(actual, list) and len(actual) == len(expected) and subset(expected, actual), (
                path,
                actual,
                expected,
            )
        else:
            raise AssertionError(f"Unsupported source vector operator: {op}")


def initial(vector):
    base = FIXTURE["tool_contract"]["test_base"]
    db = {t: [] for t in FIXTURE["schema"]["tables"]}
    db.update(
        {
            t: deepcopy(FIXTURE[k])
            for t, k in [("product", "products"), ("activity", "activities"), ("inventory", "inventory")]
        }
    )
    db.update(deepcopy(base["tables"]))
    for row in db["inventory"]:
        row["stock"] = base["inventory_overrides"].get(row["sku_id"], row["stock"])
    db.update(deepcopy(vector.get("table_overrides", {})))
    return db


@pytest.mark.parametrize("vector", FIXTURE["tool_contract"]["test_vectors"], ids=lambda v: v["id"])
def test_source_tools_and_effects(vector):
    db = initial(vector)
    sim = BusinessTools(
        db,
        vector.get("now", FIXTURE["tool_contract"]["test_base"]["now"]),
        "C-T01",
        FIXTURE,
        vector.get("tool_faults", []),
    )
    returned = {}
    for index, step in enumerate(vector["steps"], 1):
        before = deepcopy(sim.db)
        args = {k: returned.get(v, v) if isinstance(v, str) else v for k, v in step["call"]["args"].items()}
        result = sim.invoke(step["call"]["tool"], args)
        if isinstance(result.get("data"), dict) and "order_id" in result["data"]:
            returned[f"$R{index}"] = result["data"]["order_id"]
        expected = step["expect"]
        assert subset({k: v for k, v in expected.items() if k != "message_contains"}, result), result
        if "message_contains" in expected:
            assert str(expected["message_contains"]) in result.get("message", ""), result
        if result["status"] in ("invalid_param", "insufficient_stock", "error"):
            assert before == sim.db, "Failed write was not atomic"
    permitted = vector["expect_db"]
    for table, rows in sim.db.items():
        if table not in permitted:
            assert rows == db[table], f"Unexpected write: {table}"
            continue
        key = FIXTURE["schema"]["tables"][table]["key"]
        old = {r[key]: r for r in db[table]}
        new = {r[key]: r for r in rows}
        assert old.keys() <= new.keys(), "Unexpected deletion"
        added = [r for k, r in new.items() if k not in old]
        changed = {k: r for k, r in new.items() if k in old and r != old[k]}
        expectations = permitted[table]
        assert len(added) == sum(a.get("count", 1) for a in expectations.get("added", []))
        for a in expectations.get("added", []):
            # Supplied vectors contain one addition assertion per table.
            assert len(added) == a.get("count", 1)
            for row in added:
                assertion_matches(row, a["fields"])
        assert set(changed) == {c["key"] for c in expectations.get("changed", [])}
        for c in expectations.get("changed", []):
            assertion_matches(changed[c["key"]], c["fields"])


@pytest.mark.parametrize(
    ("business_time", "expected_status"),
    [
        ("2026-03-20 14:00", "未上市"),
        ("2026-04-10 14:00", "会员抢先购"),
        ("2026-04-15 10:00", "在售"),
    ],
)
def test_initial_product_status_is_projected_at_business_time(business_time, expected_status):
    assets = {
        **FIXTURE,
        "master_tables": {
            k: deepcopy(FIXTURE[v])
            for k, v in [("product", "products"), ("activity", "activities"), ("inventory", "inventory")]
        },
    }
    assets["schema"] = deepcopy(FIXTURE["schema"])
    assets["schema"]["tables"]["product"]["fields"]["sale_status"]["values"] = [
        "在售",
        "未上市",
        "会员抢先购",
        "仅作赠品",
        "仅供申领",
    ]
    execution = deepcopy(FIXTURE["template_execution"])
    execution["business_time"] = business_time
    db = build_initial(execution, assets)
    assert (
        next(row for row in db["product"] if row["sku_id"] == "SKU-SS-30")["sale_status"] == expected_status
    )


def test_null_preset_address_reports_actionable_fixture_error():
    assets = {
        **FIXTURE,
        "master_tables": {
            k: deepcopy(FIXTURE[v])
            for k, v in [("product", "products"), ("activity", "activities"), ("inventory", "inventory")]
        },
    }
    execution = deepcopy(FIXTURE["template_execution"])
    execution["initial_environment"]["db_seed"]["order"][0]["shipping_address"] = None
    with pytest.raises(ValueError, match="shipping_address must be an object"):
        build_initial(execution, assets)
