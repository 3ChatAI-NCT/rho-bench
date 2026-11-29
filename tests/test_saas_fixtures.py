from copy import deepcopy
from pathlib import Path
import pytest
from rho_bench.common import read
from rho_bench.scenes.saas.fixtures import build_initial
from conftest import require


@pytest.fixture
def assets():
    from rho_bench.scenes.saas.assets import compile_assets
    from rho_bench.planning.materials.sources import SOURCES

    source = read(require("artifacts/saas-v4-100-20261104/source-manifest.json"))
    return compile_assets(SOURCES / source["id"])


def test_initial_state_is_deterministic_and_does_not_leak_persona(assets):
    fixture = {"customer_id": "CU-test"}
    initial = build_initial(fixture, assets, "2026-10-15T14:00:00")
    assert initial == build_initial(fixture, assets, "2026-10-15T14:00:00")
    assert initial["customer_profile"][0]["phone_c"] is None
    assert initial["customer_profile"][0]["visitor_type_c"] == "未知"
    assert initial["followup"] == initial["transfer"] == []
    with pytest.raises(Exception):
        build_initial({**fixture, "phone_c": "19900001234"}, assets, "2026-10-15T14:00:00")


def test_existing_lead_and_time_validation(assets):
    fixture = {
        "customer_id": "CU-test",
        "lead": [
            {
                "lead_id": "LD20260910001",
                "mobile": "19900001234",
                "created_at": "2026-09-10T10:00:00",
                "lead_level": "B",
                "lead_status": "进行中",
            }
        ],
    }
    assert len(build_initial(fixture, assets, "2026-10-15T14:00:00")["lead"]) == 1
    bad = deepcopy(fixture)
    bad["lead"][0]["lead_id"] = "LD20260911001"
    with pytest.raises(ValueError):
        build_initial(bad, assets, "2026-10-15T14:00:00")
    with pytest.raises(ValueError):
        build_initial(fixture, assets, "2026-12-15T14:00:00")


def test_missing_v4_field_has_explicit_amendment(assets):
    assert len(assets["contract_amendments"]) == 2
    assert (
        "no_lead_reason_c"
        in assets["tools"]["update_customer_field"]["api_definition"]["input_schema"]["properties"]["field"][
            "enum"
        ]
    )
    assert not any("预置数据约束" in name for name in assets["documents"])
