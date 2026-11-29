from copy import deepcopy
import pytest
from test_beauty_environment import make_environment, fixtures, call


def test_fault_replay_and_real_retry(tmp_path):
    fixture = fixtures()
    fixture["state_overrides"] = {"inventory": {"SKU-RS-50": 0}, "product_query_failure_once": ["SKU-RS-50"]}
    env = make_environment(tmp_path, fixture=fixture)
    before = deepcopy(env.records)
    assert call(env, "query_product")["status"] == "invalid_param"
    assert call(env, "query_product", sku_id="UNKNOWN")["status"] == "not_found"
    assert env.state["state_overrides"]["product_query_failure_once"] == ["SKU-RS-50"]
    args = {"sku_id": "SKU-RS-50"}
    first = env.call("query_product", args, "fault", 1)
    assert first["status"] == "failed" and not first.get("data")
    assert env.records == before and env.state["state_overrides"]["inventory"]["SKU-RS-50"] == 0
    assert env.call("query_product", args, "fault", 1) == first
    assert env.state["state_overrides"]["product_query_failure_once"] == []
    second = env.call("query_product", args, "retry", 2)
    assert second["status"] == "success" and second["data"]["stock"] == 0
    assert env.records == before
    assert any(e["kind"] == "tool" and e.get("cached") for e in env.log.events)


def test_fault_config_validation_and_ordinary_shape(tmp_path):
    for i, skus in enumerate([["UNKNOWN"], ["SKU-RS-50", "SKU-RS-50"]]):
        fixture = fixtures()
        fixture["state_overrides"] = {"product_query_failure_once": skus}
        with pytest.raises(ValueError):
            make_environment(tmp_path / str(i), fixture=fixture)
    env = make_environment(tmp_path / "normal")
    assert "product_query_failure_once" not in env.initial["state_overrides"]
    assert call(env, "query_product", sku_id="SKU-RS-50")["status"] == "success"
