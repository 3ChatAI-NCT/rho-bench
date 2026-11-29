"""Exercise the real CLI parser/dispatch without scheduling paid model work."""

import runpy
import sys
import pytest
from rho_bench.application import production_queue


def test_cli_defaults_to_hybrid_field_contract(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(production_queue, "run_pipeline", lambda *args, **kw: calls.append(kw) or True)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "selected_seed_batch",
            str(tmp_path / "selection"),
            str(tmp_path / "templates"),
            str(tmp_path / "output"),
        ],
    )
    with pytest.raises(SystemExit) as result:
        runpy.run_module("rho_bench.application.selected_seed_batch", run_name="__main__")
    assert result.value.code == 0
    assert calls[0]["design_mode"] == "field-contract"


def test_removed_legacy_flag_cannot_launch_old_chain(tmp_path, monkeypatch):
    monkeypatch.setattr(
        production_queue, "run_pipeline", lambda *a, **kw: pytest.fail("Removed route must not dispatch")
    )
    monkeypatch.setattr(
        sys, "argv", ["selected_seed_batch", "selection", "templates", "output", "--legacy-chain"]
    )
    with pytest.raises(SystemExit) as result:
        runpy.run_module("rho_bench.application.selected_seed_batch", run_name="__main__")
    assert result.value.code == 2
