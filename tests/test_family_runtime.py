from pathlib import Path
import pytest
from rho_bench.common import write, read
from rho_bench.application import family_runtime


def test_generation_code_and_prompts_are_frozen_across_edits(tmp_path, monkeypatch):
    source = tmp_path / "source"
    (source / "src/pkg").mkdir(parents=True)
    (source / "agents/pi").mkdir(parents=True)
    (source / "src/pkg/module.py").write_text("old_code")
    (source / "agents/pi/stage.mjs").write_text("old_stage")
    (source / "pyproject.toml").write_text("[project]")
    monkeypatch.setattr(family_runtime, "ROOT", source)
    snapshot = family_runtime.freeze_runtime(tmp_path / "batch")
    (source / "src/pkg/module.py").write_text("new_code")
    assert family_runtime.freeze_runtime(tmp_path / "batch") == snapshot
    assert (snapshot / "src/pkg/module.py").read_text() == "old_code"
    (snapshot / "agents/pi/stage.mjs").write_text("tampered")
    with pytest.raises(ValueError, match="Frozen runtime changed"):
        family_runtime.freeze_runtime(tmp_path / "batch")


def test_frozen_review_worker_executes_real_acceptance_and_preserves_cached_result(tmp_path):
    from test_family_acceptance import setup_family, decision
    from rho_bench.application.family_acceptance import review_generated
    from rho_bench.application.family_review_worker import invoke
    from rho_bench.common import ROOT

    family = setup_family(tmp_path)
    assert review_generated(
        family, lambda d, n, s, f, p, v: {next(iter(p["comparisons"])): decision("clear")}
    )
    before = (family / "result.json").read_bytes()
    assert invoke(family, ROOT, "review", timeout=10) is True
    assert (family / "result.json").read_bytes() == before
