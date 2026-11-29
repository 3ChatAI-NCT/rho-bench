import json

import pytest

from rho_bench.application.portable_model_batch import pilot_ready, transport_failure
from rho_bench.infrastructure.models.responses_client import ResponsesRuntimeClient


def test_roundtrip_tool_history(tmp_path):
    client = ResponsesRuntimeClient(tmp_path)
    response = {
        "status": "completed",
        "model": "test",
        "output": [
            {"type": "reasoning", "summary": []},
            {
                "type": "function_call",
                "call_id": "call_1",
                "name": "read",
                "arguments": '{"path":"README.md"}',
            },
        ],
        "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
    }
    msg = client.normalize_response(response)["choices"][0]["message"]
    body = client.prepare_request(
        {
            "model": "test",
            "max_tokens": 16000,
            "temperature": 0,
            "messages": [
                {"role": "user", "content": "hello"},
                msg,
                {"role": "tool", "tool_call_id": "call_1", "content": '{"ok":true}'},
            ],
            "tools": [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}],
            "tool_choice": "required",
        }
    )
    assert body["input"][1]["arguments"] == '{"path":"README.md"}'
    assert body["input"][2] == {"type": "function_call_output", "call_id": "call_1", "output": '{"ok":true}'}
    assert body["tools"][0]["name"] == "read"
    assert client.request_endpoint("https://test/v1/chat/completions") == "https://test/v1/responses"
    assert body["store"] is False


def test_preserve_invalid_arguments_and_incomplete(tmp_path):
    c = ResponsesRuntimeClient(tmp_path)
    d = c.normalize_response(
        {
            "status": "incomplete",
            "output": [{"type": "function_call", "call_id": "x", "name": "respond", "arguments": "{"}],
        }
    )
    assert d["choices"][0]["finish_reason"] == "length"
    with pytest.raises(ValueError):
        json.loads(d["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])


def test_promotion_is_measurement_validity_not_score():
    good = {
        "status": "completed",
        "observation": {"assessment": {"status": "valid"}},
        "measurement": {"review_disposition": "corrected", "assessment": {"end_to_end": {"status": "fail"}}},
    }
    assert pilot_ready([good] * 5)
    assert not pilot_ready([good] * 4)
    assert not pilot_ready([good] * 4 + [dict(good, status="runtime_error")])
    assert transport_failure({"error": "agent HTTP 503; error evidence saved"})
    assert not transport_failure({"error": "Tool protocol failed after 3 repair retries"})


def test_adapter_service_error_retry_is_narrow(tmp_path):
    c = ResponsesRuntimeClient(tmp_path)
    assert c.should_retry(
        400, {"error": {"message": "Got LoRA adapter that has never been loaded or registered"}}
    )
    assert not c.should_retry(400, {"error": {"message": "Unsupported tool_choice"}})
    assert c.retry_delay(1) == 30


def test_agent_step_limit_can_be_measured_without_promoting_service_errors():
    from rho_bench.application.portable_model_batch import assessable_agent_termination

    assert assessable_agent_termination(
        {"status": "runtime_error", "error": "Agent internal tool-step safety limit exhausted"}
    )
    assert not assessable_agent_termination(
        {"status": "runtime_error", "error": "agent HTTP 503; error evidence saved"}
    )
    row = {
        "status": "assessed_agent_failure",
        "observation": {"assessment": {"status": "valid"}},
        "measurement": {"review_disposition": "corrected"},
    }
    assert pilot_ready([row] * 5)
    assert not pilot_ready([row] * 4 + [dict(row, observation={"assessment": {"status": "invalid"}})])
