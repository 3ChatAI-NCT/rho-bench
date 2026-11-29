"""Responses wire adapter; the harness still validates exactly one native call."""

from copy import deepcopy

from .runtime_client import RuntimeClient


class ResponsesRuntimeClient(RuntimeClient):
    def should_retry(self, status, payload):
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        message = error.get("message", "") if isinstance(error, dict) else ""
        # Confirmed by successful replay of the identical failed request.
        transient_adapter = (
            status == 400 and "LoRA adapter" in message and "never been loaded or registered" in message
        )
        return transient_adapter or super().should_retry(status, payload)

    def retry_delay(self, attempt):
        if getattr(self, "transport_attempts", 3) > 3:
            return super().retry_delay(attempt)
        return 15 * (attempt + 1)

    def request_endpoint(self, endpoint):
        if not endpoint.endswith("/chat/completions"):
            raise ValueError("Expected configured chat/completions base")
        return endpoint.removesuffix("/chat/completions") + "/responses"

    def prepare_request(self, body):
        if "response_format" in body:
            raise ValueError("Responses adapter is for evaluated Agent calls only")
        items = []
        for message in body["messages"]:
            role = message["role"]
            if role == "tool":
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": message["tool_call_id"],
                        "output": message["content"],
                    }
                )
            elif role == "assistant" and message.get("tool_calls"):
                for call in message["tool_calls"]:
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": call["id"],
                            "name": call["function"]["name"],
                            "arguments": call["function"]["arguments"],
                        }
                    )
            else:
                items.append({"role": role, "content": message.get("content") or ""})
        result = {
            "model": body["model"],
            "input": items,
            "max_output_tokens": body["max_tokens"],
            "temperature": body["temperature"],
            "store": False,
        }
        if body.get("tools"):
            result.update(
                tools=[{"type": "function", **deepcopy(t["function"])} for t in body["tools"]],
                tool_choice=body["tool_choice"],
                parallel_tool_calls=False,
            )
        return result

    def normalize_response(self, data):
        if data.get("status") not in {"completed", "incomplete"}:
            raise ValueError("Responses request did not complete: " + str(data.get("status")))
        calls, texts = [], []
        for item in data.get("output", []):
            if item.get("type") == "function_call":
                calls.append(
                    {
                        "id": item["call_id"],
                        "type": "function",
                        "function": {"name": item["name"], "arguments": item["arguments"]},
                    }
                )
            elif item.get("type") == "message":
                texts.extend(p["text"] for p in item.get("content", []) if p.get("type") == "output_text")
        usage = data.get("usage", {})
        return {
            "model": data.get("model"),
            "usage": {
                "prompt_tokens": usage.get("input_tokens", 0),
                "completion_tokens": usage.get("output_tokens", 0),
                "total_tokens": usage.get("total_tokens", 0),
            },
            "choices": [
                {
                    "finish_reason": "length" if data["status"] == "incomplete" else "stop",
                    "message": {"role": "assistant", "content": "\n".join(texts), "tool_calls": calls},
                }
            ],
        }
