"""Pre-run access check: find a request shape each model accepts and freeze it for the run."""

import io
import json
import urllib.error

import pytest

import rho_bench.infrastructure.models.client as transport
from rho_bench.application.model_access import AccessError, check_access
from rho_bench.common import read, write
from rho_bench.infrastructure.models.client import Client


class Reply:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self):
        return json.dumps(self.data).encode()


def rejected(request, status, message):
    body = io.BytesIO(json.dumps({"error": {"message": message}}).encode())
    return urllib.error.HTTPError(request.full_url, status, message, {}, body)


def chat_call():
    return {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "read", "arguments": '{"path": "pricing.md"}'},
                        }
                    ],
                },
            }
        ]
    }


RESPONSES_CALL = {
    "status": "completed",
    "output": [
        {"type": "function_call", "call_id": "c1", "name": "read", "arguments": '{"path": "pricing.md"}'}
    ],
}
SENT = []
JUDGE_REPLY = {
    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok": true}'}}]
}


def gateway(request, **kwargs):
    """Behaviour seen on real gateways: a reasoning model that accepts only the default temperature and takes
    tools only on /responses, a thinking model that rejects a forced tool_choice and has no /responses, and a
    key the gateway refuses."""
    body, url = json.loads(request.data), request.full_url
    SENT.append((body["model"], url.rsplit("/", 1)[-1], body))
    model = body["model"]
    if model == "evaluator":
        return Reply(JUDGE_REPLY)
    if model == "reasoner":
        if "temperature" in body:
            raise rejected(
                request, 400, "Unsupported value: 'temperature' does not support 0 with this model"
            )
        if url.endswith("/chat/completions"):
            if body.get("tools"):
                raise rejected(
                    request, 400, "Function tools with reasoning are not supported on chat/completions"
                )
            return Reply(JUDGE_REPLY)
        return Reply(RESPONSES_CALL)
    if model == "thinker":
        if url.endswith("/responses"):
            raise rejected(request, 404, "Not Found")
        if body.get("tool_choice") == "required":
            raise rejected(request, 400, "tool_choice required is not supported in thinking mode")
        return Reply(chat_call())
    if model == "locked":
        raise rejected(request, 401, "Invalid API key")
    return Reply(chat_call())


@pytest.fixture
def fake_gateway(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://gateway.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    write(tmp_path / "user-models.json", {"evaluator": {"params": {"seed": 7}}})
    monkeypatch.setenv("RHO_BENCH_MODELS", str(tmp_path / "user-models.json"))
    SENT.clear()
    monkeypatch.setattr(transport.urllib.request, "urlopen", gateway)
    return SENT


def test_each_tested_model_gets_the_first_shape_its_gateway_accepts(tmp_path, fake_gateway, monkeypatch):
    out = tmp_path / "run"
    path = check_access(out, ["standard", "reasoner", "thinker"], "evaluator")
    assert read(out / "model-access.json") == {
        "agent": {
            "standard": {"api": "chat", "dropped": []},
            "reasoner": {"api": "responses", "dropped": ["temperature"]},
            "thinker": {"api": "chat", "dropped": ["temperature", "tool_choice"]},
        },
        "evaluator": {"evaluator": {"api": "chat", "dropped": []}},
    }
    # 任务进程用的配置：保留用户原有条目，被测模型叠加冻结的形态（null = 去掉该字段）。
    entries = read(path)
    assert entries["evaluator"] == {"params": {"seed": 7}}
    assert entries["reasoner"] == {"api": "responses", "params": {"temperature": None}}
    monkeypatch.setenv("RHO_BENCH_MODELS", str(path))
    fake_gateway.clear()
    Client(tmp_path / "calls").call(
        "agent",
        "reasoner",
        [{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "read", "parameters": {}}}],
    )
    ((_, endpoint, body),) = fake_gateway
    assert endpoint == "responses" and "temperature" not in body and body["tool_choice"] == "required"


def test_frozen_shape_is_reused_on_resume_without_trying_others(tmp_path, fake_gateway):
    out = tmp_path / "run"
    check_access(out, ["reasoner"], "evaluator")
    fake_gateway.clear()
    check_access(out, ["reasoner"], "evaluator")
    assert [(m, e) for m, e, _ in fake_gateway] == [("reasoner", "responses"), ("evaluator", "completions")]


def test_pinned_api_is_only_checked(tmp_path, fake_gateway):
    write(tmp_path / "user-models.json", {"reasoner": {"api": "chat"}})
    with pytest.raises(AccessError, match="chat: .*HTTP 400"):
        check_access(tmp_path / "run", ["reasoner"], "evaluator")
    assert len(fake_gateway) == 1


def test_auth_failure_stops_at_once_and_names_the_fix(tmp_path, fake_gateway):
    with pytest.raises(
        AccessError, match="(?s)locked is not reachable.*HTTP 401.*Invalid API key.*models.json"
    ):
        check_access(tmp_path / "run", ["locked"], "evaluator")
    assert len(fake_gateway) == 1 and not (tmp_path / "run/model-access.json").exists()


def test_evaluator_drops_temperature_and_a_model_on_both_sides_keeps_evaluator_calls_on_chat(
    tmp_path, fake_gateway, monkeypatch
):
    out = tmp_path / "run"
    path = check_access(out, ["reasoner"], "reasoner")
    assert read(out / "model-access.json")["evaluator"] == {
        "reasoner": {"api": "chat", "dropped": ["temperature"]}
    }
    monkeypatch.setenv("RHO_BENCH_MODELS", str(path))
    fake_gateway.clear()
    Client(tmp_path / "calls").call(
        "judge", "reasoner", [{"role": "user", "content": "json"}], json_mode=True
    )
    ((_, endpoint, body),) = fake_gateway
    assert endpoint == "completions" and "temperature" not in body
