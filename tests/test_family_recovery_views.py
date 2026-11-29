"""Exercise view compilation and checkpoint reuse across real package modules."""

from copy import deepcopy
import pytest
from test_modular_pipeline import package, ScriptedTransport  # noqa: F401
from rho_bench.application import independent_seed_batch as batch
from rho_bench.application.family_recovery import ReuseContext, RecoveryBlocked
from rho_bench.production.compilation.views import compile_views
from rho_bench.contracts.case import seal_package
from rho_bench.common import read, write, digest
from rho_bench.scenes.v41_replay import reference_identity


def test_completed_view_is_reused_without_compiler_calls(package, tmp_path, monkeypatch):
    body = package.model_dump()
    body.update(compiled_views=None, compilation=None)
    raw = seal_package(body)
    source, target = tmp_path / "original", tmp_path / "recovered"
    folder = source / "Natural-Base"
    folder.mkdir(parents=True)
    monkeypatch.setattr(
        batch, "compile_views", lambda p, d, **kw: compile_views(p, d, client_factory=ScriptedTransport, **kw)
    )
    first = batch.compile_arm(raw, folder, "Natural-Base", raw.scene_kind, "F", {})
    original = (folder / "views/case-package.json").read_bytes()
    monkeypatch.setattr(
        batch, "compile_views", lambda *a, **kw: pytest.fail("Completed view must not recompile")
    )
    recovered = batch.compile_arm(
        raw,
        target / "Natural-Base",
        "Natural-Base",
        raw.scene_kind,
        "F",
        {},
        recovery=ReuseContext(source, target),
    )
    assert recovered.model_dump() == first.model_dump()
    assert (folder / "views/case-package.json").read_bytes() == original
    assert (target / "Natural-Base/case-package.json").exists()
    changed = raw.model_dump()
    changed["execution"]["opening_query"] = "different opening"
    with pytest.raises(RecoveryBlocked, match="inputs changed"):
        batch.compile_arm(
            seal_package(changed),
            tmp_path / "changed/Natural-Base",
            "Natural-Base",
            raw.scene_kind,
            "F",
            {},
            recovery=ReuseContext(source, tmp_path / "changed"),
        )


def test_valid_reference_is_reused_and_tampering_rejected(tmp_path):
    case = {
        "initial_environment": {},
        "business_time": "2026-11-17 12:00",
        "judge_rubric": [],
        "reference_calls": [{"tool": "query", "arguments": {}, "expected_status": "success"}],
    }
    assets = {"content_hash": "frozen"}
    source, target = tmp_path / "source", tmp_path / "target"
    identity = reference_identity(case, assets, "coding", batch.MODEL)
    cache = source / "A/author/reference-replays" / identity
    initial, final = {"count": 0}, {"count": 1}
    report = {
        "status": "pass",
        "initial_hash": digest(initial),
        "final_hash": digest(final),
        "tool_calls_executed": 1,
    }
    for name, value in [
        ("initial", initial),
        ("final", final),
        ("calls", case["reference_calls"]),
        ("results", [{"status": "success"}]),
        ("validation", report),
    ]:
        write(cache / (name + ".json"), value)
    context = ReuseContext(source, target)
    result = context.reference(case, assets, target / "A", "coding", batch.MODEL)
    assert result["identity"] == identity and result["evidence_directory"] == str(cache)
    assert not target.exists()
    write(cache / "final.json", {"count": 99})
    with pytest.raises(RecoveryBlocked, match="integrity mismatch"):
        context.reference(case, assets, target / "A", "coding", batch.MODEL)
