"""Per-model endpoint, key variable and request parameters from models.json."""

import json

import pytest

import rho_bench.infrastructure.models.client as transport
from rho_bench.common import write
from rho_bench.infrastructure.models.client import Client, credentials


class Reply:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return json.dumps(
            {"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
        ).encode()


def test_models_json_sets_endpoint_key_and_params(tmp_path, monkeypatch):
    write(
        tmp_path / "models.json",
        {
            "reasoner": {
                "base_url_env": "OTHER_BASE",
                "api_key_env": "OTHER_KEY",
                "params": {"temperature": None, "reasoning_effort": "high"},
            }
        },
    )
    monkeypatch.setenv("RHO_BENCH_MODELS", str(tmp_path / "models.json"))
    monkeypatch.setenv("LLM_BASE_URL", "https://default.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "default-key")
    monkeypatch.setenv("OTHER_BASE", "https://other.test/v1")
    monkeypatch.setenv("OTHER_KEY", "other-key")
    sent = []
    monkeypatch.setattr(
        transport.urllib.request, "urlopen", lambda request, **kw: sent.append(request) or Reply()
    )
    Client(tmp_path / "calls").call("agent", "reasoner", [{"role": "user", "content": "hi"}])
    Client(tmp_path / "calls").call("judge", "plain", [{"role": "user", "content": "hi"}])
    reasoner, plain = sent
    body = json.loads(reasoner.data)
    assert reasoner.full_url == "https://other.test/v1/chat/completions"
    assert reasoner.get_header("Authorization") == "Bearer other-key"
    assert "temperature" not in body and body["reasoning_effort"] == "high"
    # 未配置的模型继续走全局网关和默认参数。
    assert plain.full_url == "https://default.test/v1/chat/completions"
    assert json.loads(plain.data)["temperature"] == 0


def test_named_variable_must_be_set_and_entries_are_strict(tmp_path, monkeypatch):
    path = tmp_path / "models.json"
    monkeypatch.setenv("RHO_BENCH_MODELS", str(path))
    monkeypatch.setenv("LLM_BASE_URL", "https://default.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "default-key")
    monkeypatch.delenv("MISSING_KEY", raising=False)
    write(path, {"m": {"api_key_env": "MISSING_KEY"}})
    with pytest.raises(RuntimeError, match="MISSING_KEY missing"):
        credentials("m")
    write(path, {"m": {"api_key": "inline-secret-not-allowed"}})
    with pytest.raises(ValueError):
        credentials("m")


def test_evaluator_gateway_serves_every_role_but_the_tested_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://agent.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "agent-key")
    monkeypatch.setenv("EVALUATOR_BASE_URL", "https://evaluator.test/v1")
    monkeypatch.setenv("EVALUATOR_API_KEY", "evaluator-key")
    assert credentials("m", "agent") == ("https://agent.test/v1/chat/completions", "agent-key")
    for role in ("customer", "judge", "initiative-capability-judge"):
        assert credentials("m", role) == ("https://evaluator.test/v1/chat/completions", "evaluator-key")
    # 显式的 models.json 条目优先于角色网关。
    write(
        tmp_path / "models.json", {"m": {"base_url": "https://pinned.test/v1", "api_key_env": "PINNED_KEY"}}
    )
    monkeypatch.setenv("RHO_BENCH_MODELS", str(tmp_path / "models.json"))
    monkeypatch.setenv("PINNED_KEY", "pinned-key")
    assert credentials("m", "judge") == ("https://pinned.test/v1/chat/completions", "pinned-key")


def test_evaluator_gateway_falls_back_and_rejects_half_configuration(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://agent.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "agent-key")
    monkeypatch.delenv("EVALUATOR_BASE_URL", raising=False)
    monkeypatch.delenv("EVALUATOR_API_KEY", raising=False)
    assert credentials("m", "judge") == ("https://agent.test/v1/chat/completions", "agent-key")
    monkeypatch.setenv("EVALUATOR_API_KEY", "evaluator-key")
    with pytest.raises(RuntimeError, match="both EVALUATOR_BASE_URL and EVALUATOR_API_KEY"):
        credentials("m", "customer")
    assert credentials("m", "agent")[1] == "agent-key"


def test_non_json_reply_points_at_the_base_url(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://gateway.test/v1/responses")
    monkeypatch.setenv("LLM_API_KEY", "k")

    class Plain(Reply):
        headers = {"Content-Type": "text/plain; charset=utf-8"}

        def read(self, *a):
            return b"ok"

    monkeypatch.setattr(transport.urllib.request, "urlopen", lambda request, **kw: Plain())
    with pytest.raises(RuntimeError, match="not JSON; check the base URL"):
        Client(tmp_path / "calls").call("agent", "m", [{"role": "user", "content": "hi"}])


def test_english_client_waits_out_gateway_saturation(tmp_path, monkeypatch):
    import io
    import urllib.error
    from rho_bench.english.locale import Locale

    monkeypatch.setenv("LLM_BASE_URL", "https://gateway.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "k")
    replies, waits = [429, 429, 429, "ok"], []

    def urlopen(request, **kw):
        status = replies.pop(0)
        if status == "ok":
            return Reply()
        body = io.BytesIO(
            json.dumps({"error": {"code": "api_limit", "message": "upstream saturated"}}).encode()
        )
        raise urllib.error.HTTPError(request.full_url, status, "Too Many Requests", {}, body)

    monkeypatch.setattr(transport.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(transport.time, "sleep", waits.append)
    client = Locale({}, {"edits": {}, "cached": {}}).client(tmp_path / "calls")
    reply = client.call("agent", "m", [{"role": "user", "content": "hi"}])
    assert reply["content"] == "ok" and len(waits) == 3
    # 三次失败后仍在等待，而不是几秒内放弃；间隔逐次拉长。
    assert 15 <= waits[0] < waits[1] < waits[2] and sum(waits) >= 100
