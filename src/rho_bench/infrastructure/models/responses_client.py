"""Responses wire adapter; the harness still validates exactly one native call."""

from .responses_wire import ResponsesWire
from .runtime_client import RuntimeClient


class ResponsesRuntimeClient(ResponsesWire, RuntimeClient):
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
