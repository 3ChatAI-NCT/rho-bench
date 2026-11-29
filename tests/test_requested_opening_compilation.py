"""Opening manipulation reaches both projection and independent isolation."""

import pytest
from test_modular_pipeline import ScriptedTransport, package  # noqa: F401
from rho_bench.contracts.case import seal_package
from rho_bench.production.compilation.views import compile_views


def test_request_context_is_private_and_reaches_both_compilers(package, tmp_path):
    body = package.model_dump()
    body.update(compiled_views=None, compilation=None)
    raw = seal_package(body)
    base = raw.execution["opening_query"]
    request = base + " 请评估这个方案。"
    ScriptedTransport.calls = []
    result = compile_views(
        raw,
        tmp_path / "request",
        client_factory=ScriptedTransport,
        allowed_openings=[base, request],
        requested_opening=request,
    )
    calls = {r: p for r, _, p in ScriptedTransport.calls}
    assert calls["customer-projection"]["opening_context"]["requested_opening"] == request
    assert request in str(calls["input-isolation"])
    assert calls["service-entry"]["opening_context"]["requested_opening"] == request
    assert calls["service-entry"]["runtime_entry"] == raw.execution["runtime_entry"]
    assert result.execution == raw.execution
    assert result.evaluation == raw.evaluation
    assert "requested_opening" not in str(result.compiled_views)
    assert result.compilation["opening_context"]["requested_opening"] == request


def test_request_must_be_declared(package, tmp_path):
    with pytest.raises(ValueError, match="Requested opening"):
        compile_views(package, tmp_path / "invalid", requested_opening="undeclared")
    assert not (tmp_path / "invalid").exists()
