import pytest
from rho_bench.common import digest, write
from rho_bench.infrastructure.models.client import Client, retryable


def test_transient_400_requires_actual_saturation_signal():
    assert retryable(503, {})
    assert retryable(400, {"error": {"code": "rate_limit_exceeded"}})
    assert not retryable(400, {"error": {"message": "invalid tool schema"}})
    assert not retryable(401, {})
    assert retryable(520, {}) and retryable(522, {})
    assert not retryable(404, {})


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


def test_gateway_edge_errors_are_retried_with_the_same_request(tmp_path, monkeypatch):
    import io
    import json
    import urllib.error

    import rho_bench.infrastructure.models.client as transport

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(
                {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}]}
            ).encode()

    sent = []

    def gateway(request, **kwargs):
        sent.append(request.data)
        if len(sent) == 1:
            raise urllib.error.HTTPError(
                request.full_url, 520, "Unknown Error", {}, io.BytesIO(b"<html>520</html>")
            )
        return Reply()

    monkeypatch.setenv("LLM_BASE_URL", "https://gateway.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setattr(transport.urllib.request, "urlopen", gateway)
    monkeypatch.setattr(transport.time, "sleep", lambda seconds: None)
    assert (
        Client(tmp_path).call("agent", "test-model", [{"role": "user", "content": "hi"}])["content"] == "ok"
    )
    assert len(sent) == 2 and sent[0] == sent[1]
    assert [p.name.split(".", 1)[1] for p in tmp_path.glob("*.retry.json")] == ["attempt0.retry.json"]
