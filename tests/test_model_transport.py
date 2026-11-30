import pytest
from rho_bench.common import digest, write
from rho_bench.infrastructure.models.client import Client, retryable


def test_transient_400_requires_actual_saturation_signal():
    assert retryable(503, {})
    assert retryable(400, {"error": {"code": "rate_limit_exceeded"}})
    assert not retryable(400, {"error": {"message": "invalid tool schema"}})
    assert not retryable(401, {})


def test_exact_cache_replays_without_network_and_changed_request_is_not_reused(tmp_path, monkeypatch):
    body = {
        "model": "test-model",
        "messages": [{"role": "user", "content": "saved"}],
        "temperature": 0,
        "max_tokens": 4096,
    }
    key = digest(body)
    message = {"role": "assistant", "content": "saved response"}
    write(tmp_path / f"0001-agent-{key[:12]}.json", {"request_sha256": key, "message": message, "usage": {}})

    def unavailable(*args):
        raise RuntimeError("Network credentials must not be used for cached calls")

    monkeypatch.setattr("rho_bench.infrastructure.models.client.credentials", unavailable)
    assert Client(tmp_path).call("agent", "test-model", body["messages"]) == message
    with pytest.raises(RuntimeError, match="Network credentials"):
        Client(tmp_path).call("agent", "changed-model", body["messages"])
