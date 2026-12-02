import http.client
import json
import os
import random
import time
import urllib.error
import urllib.request
from pathlib import Path
from contextlib import nullcontext
from typing import Literal

from pydantic import Field

from rho_bench.common import ROOT, digest, read, write
from rho_bench.contracts.base import Model
from .request_gate import model_request_slot
from .cooldown import ProviderCooldown, retry_after
from .responses_wire import ResponsesWire

MODELS_FILE = ROOT / "models.json"


class ModelSettings(Model):
    """Per-model access: endpoint, key variable, wire API and request parameters (None drops a default parameter)."""

    api: Literal["chat", "responses"] | None = None
    base_url: str | None = None
    base_url_env: str | None = None
    api_key_env: str | None = None
    params: dict = Field(default_factory=dict)


def model_entries():
    """All entries of RHO_BENCH_MODELS or ./models.json; empty when there is no file."""
    path = Path(os.environ.get("RHO_BENCH_MODELS") or MODELS_FILE)
    if not path.exists():
        return {}
    entries = read(path)
    if not isinstance(entries, dict):
        raise ValueError(f"{path} must map model names to settings")
    return entries


def model_settings(model):
    """Settings for one model name from RHO_BENCH_MODELS or ./models.json; empty when not configured."""
    entries = model_entries()
    settings = ModelSettings.model_validate(entries.get(model, {}))
    if settings.base_url and settings.base_url_env:
        raise ValueError(f"{model}: give base_url or base_url_env, not both")
    return settings


def apply_params(body, params):
    for name, value in params.items():
        if value is None:
            body.pop(name, None)
        else:
            body[name] = value
    return body


AGENT_ROLE = "agent"


def credentials(model=None, role=None):
    """Endpoint and key for one call.

    Precedence: models.json entry for the model, then EVALUATOR_BASE_URL / EVALUATOR_API_KEY for every
    role except the tested agent, then the default gateway LLM_BASE_URL / LLM_API_KEY.
    """
    settings = model_settings(model) if model else ModelSettings()
    values = {}
    for path in [ROOT / ".env"]:
        if path.exists():
            for line in path.read_text().splitlines():
                s = line.strip().removeprefix("export ")
                if s and not s.startswith("#") and "=" in s:
                    k, v = s.split("=", 1)
                    values[k.strip()] = v.strip().strip('"').strip("'")
    values.update(os.environ)
    base = values.get("RHO_BENCH_BASE_URL") or values.get("LLM_BASE_URL", "")
    key = values.get("RHO_BENCH_API_KEY") or values.get("LLM_API_KEY", "")
    if role and role != AGENT_ROLE:
        evaluator = [values.get("EVALUATOR_BASE_URL"), values.get("EVALUATOR_API_KEY")]
        if any(evaluator) and not all(evaluator):
            # 只填一半会把评测 key 发到被测网关（或反过来），直接报错。
            raise RuntimeError("Set both EVALUATOR_BASE_URL and EVALUATOR_API_KEY, or neither")
        if all(evaluator):
            base, key = evaluator
    if settings.base_url_env:
        base = values.get(settings.base_url_env, "")
    if settings.api_key_env:
        key = values.get(settings.api_key_env, "")
    base = settings.base_url or base
    named = [name for name in (settings.base_url_env, settings.api_key_env) if name and not values.get(name)]
    if named:
        raise RuntimeError(f"{model}: {', '.join(named)} missing (named in models.json)")
    if not base or not key:
        raise RuntimeError("LLM_BASE_URL / LLM_API_KEY missing; set them in the environment or in .env")
    base = base.rstrip("/")
    return (base if base.endswith("/chat/completions") else base + "/chat/completions"), key


def retryable(status, payload):
    # 5xx 一律视为服务端临时故障（含 Cloudflare 520-524），与 OpenAI SDK 的重试口径一致。
    if status in {408, 429} or status >= 500:
        return True
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    if status != 400 or not isinstance(error, dict):
        return False
    return error.get("code") in {"rate_limit_exceeded", "overloaded"} or any(
        x in str(error.get("message", "")).lower()
        for x in ["rate limit", "too many requests", "上游负载已饱和", "负载严重"]
    )


class ModelQuotaError(RuntimeError):
    """Explicit provider quota exhaustion, distinct from transient overload."""


class ModelTransportError(RuntimeError):
    """A terminal, explicitly retryable wire failure; never a semantic verdict."""


class StructuredOutputError(ValueError):
    """A supplier response exists, but its structured envelope was invalid."""


RESPONSES = ResponsesWire()


class Client:
    parse_json = staticmethod(json.loads)

    def settings(self, model):
        return model_settings(model)

    def prepare_request(self, body):
        return body

    def request_endpoint(self, endpoint):
        return endpoint

    def normalize_response(self, data):
        return data

    def should_retry(self, status, payload):
        return retryable(status, payload)

    def retry_delay(self, attempt):
        if hasattr(self, "recovery_cooldown_seconds"):
            return self.recovery_cooldown_seconds
        if getattr(self, "transport_attempts", 3) > 3:
            return min(15 * 2**attempt, 90) + random.uniform(0, 5)
        return 2 ** (attempt + 1) + random.random()

    def __init__(self, directory, max_calls=100, timeout=120, temperature=0, seed=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.max_calls, self.timeout = max_calls, timeout
        self.counter = 0
        self.usage = []
        self.temperature, self.seed = temperature, seed

    def before_attempt(self, role, body, attempt):
        """Transport hook; production overrides it to persist a request reservation."""
        return

    def after_attempt(self, ticket, *, usage=None, error=None):
        pass

    def call(self, role, model, messages, *, tools=None, json_mode=False, json_schema=None, max_tokens=4096):
        self.counter += 1
        if self.counter > self.max_calls:
            raise RuntimeError("Request budget exhausted")
        body = {
            "model": model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": max_tokens,
        }
        if self.seed is not None:
            body["seed"] = self.seed
        if tools:
            body.update(
                tools=tools, tool_choice=getattr(self, "tool_choice", "required"), parallel_tool_calls=False
            )
        if json_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "structured_output", "strict": True, "schema": json_schema},
            }
        elif json_mode:
            body["response_format"] = {"type": "json_object"}
        settings = self.settings(model)
        # api: responses 只作用于被测 agent 的工具调用；同一模型兼任评测方时，评测调用仍走 chat/completions。
        wire = RESPONSES if settings.api == "responses" and role == AGENT_ROLE else self
        body = apply_params(wire.prepare_request(body), settings.params)
        key = digest(body)
        path = self.directory / f"{self.counter:04}-{role}-{key[:12]}.json"
        if path.exists():
            saved = read(path)
            if saved["request_sha256"] != key:
                raise ValueError("Cache hash mismatch")
            self.usage.append(saved["usage"])
            return saved["message"]
        attempts = getattr(self, "transport_attempts", 3)
        if not 1 <= attempts <= 6:
            raise ValueError("transport_attempts must be between 1 and 6")
        endpoint, secret = credentials(model, role)
        endpoint = wire.request_endpoint(endpoint)
        # Persisted transport failures consume the same bounded request budget on
        # controller restart; never overwrite evidence or reset the retry count.
        previous = [i for i in range(attempts) if path.with_suffix(f".attempt{i}.error.json").exists()]
        first_attempt = max(previous) + 1 if previous else 0
        if first_attempt >= attempts:
            raise RuntimeError(f"{role}: persisted transport recovery exhausted")
        if previous:
            retry_path = path.with_suffix(f".attempt{max(previous)}.retry.json")
            if retry_path.exists():
                prior = read(retry_path)
                time.sleep(
                    max(0, prior.get("cooldown_started_at", 0) + prior.get("delay_seconds", 60) - time.time())
                )
        shared = getattr(self, "cooldown_directory", None)
        cooldown = ProviderCooldown(shared, endpoint, model) if shared else None
        for attempt in range(first_attempt, attempts):
            server_delay = 0
            if cooldown:
                cooldown.wait()
            started = time.monotonic()
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(body).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {secret}",
                    "X-Rho-Bench-Timeout": str(self.timeout),
                },
            )
            ticket = self.before_attempt(role, body, attempt)
            wire_started = time.monotonic()
            try:
                local_slot = self.wire_slot(model) if hasattr(self, "wire_slot") else nullcontext()
                with (
                    local_slot,
                    model_request_slot(),
                    urllib.request.urlopen(req, timeout=self.timeout + 5) as r,
                ):
                    try:
                        raw_data = json.load(r)
                    except ValueError:
                        # 多半是 base URL 写错（例如多了 /responses），网关返回了网页或纯文本。
                        self.after_attempt(ticket, error="non_json_response")
                        raise RuntimeError(
                            f"{role}: {endpoint} returned {r.headers.get('Content-Type') or 'a body'} that is not "
                            "JSON; check the base URL, which should be the API root such as https://host/v1"
                        ) from None
                data = wire.normalize_response(raw_data)
                self.after_attempt(ticket, usage=data.get("usage", {}))
                choice = data["choices"][0]
                if choice.get("finish_reason") == "length":
                    write(path.with_suffix(".truncated.json"), {"request": body, "response": data})
                    raise ValueError("Model response truncated; use a larger token cap")
                result = {
                    "request_sha256": key,
                    "request": body,
                    "message": choice["message"],
                    "model_returned": data.get("model"),
                    "usage": data.get("usage", {}),
                    "finish_reason": choice.get("finish_reason"),
                    "elapsed": time.monotonic() - wire_started,
                    "queue_seconds": wire_started - started,
                }
                if raw_data is not data:
                    result["raw_response"] = raw_data
                write(path, result)
                self.usage.append(result["usage"])
                print(f"{role}: call {self.counter} complete", flush=True)
                return choice["message"]
            except urllib.error.HTTPError as exc:
                self.after_attempt(ticket, error=f"HTTP {exc.code}")
                try:
                    payload = json.loads(exc.read())
                except ValueError:
                    payload = {}
                write(
                    path.with_suffix(f".attempt{attempt}.error.json"),
                    {
                        "status": exc.code,
                        "error": payload,
                        "request_sha256": key,
                        "request": body,
                        "endpoint": endpoint,
                    },
                )
                provider_error = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(provider_error, dict) and "insufficient_quota" in (
                    provider_error.get("code"),
                    provider_error.get("type"),
                ):
                    self.should_retry(exc.code, payload)  # Preserve specialized quota-hold hooks.
                    raise ModelQuotaError(f"{role}: provider quota exhausted") from None
                if exc.code in (429, 503):
                    server_delay = retry_after((exc.headers or {}).get("Retry-After"), time.time())
                    if cooldown:
                        cooldown.record(max(server_delay, self.retry_delay(attempt)))
                if not self.should_retry(exc.code, payload) or attempt == attempts - 1:
                    if self.should_retry(exc.code, payload):
                        write(
                            self.directory / "terminal-transport-failure.json",
                            {
                                "request_sha256": key,
                                "evidence": str(path.with_suffix(f".attempt{attempt}.error.json")),
                                "mechanism": "http_service_failure",
                                "http_status": exc.code,
                                "retryable": True,
                            },
                        )
                        raise ModelTransportError(f"{role} HTTP {exc.code}; error evidence saved") from None
                    raise RuntimeError(f"{role} HTTP {exc.code}; error evidence saved") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as exc:
                self.after_attempt(ticket, error=type(exc).__name__)
                write(
                    path.with_suffix(f".attempt{attempt}.error.json"),
                    {
                        "error_type": type(exc).__name__,
                        "request_sha256": key,
                        "request": body,
                        "endpoint": endpoint,
                    },
                )
                if attempt == attempts - 1:
                    write(
                        self.directory / "terminal-transport-failure.json",
                        {
                            "request_sha256": key,
                            "evidence": str(path.with_suffix(f".attempt{attempt}.error.json")),
                            "mechanism": "connection_failure",
                            "error_type": type(exc).__name__,
                            "retryable": True,
                        },
                    )
                    raise ModelTransportError(f"{role}: transport retries exhausted") from None
            except (KeyboardInterrupt, SystemExit):
                self.after_attempt(ticket, error="interrupted")
                raise
            delay = max(server_delay, self.retry_delay(attempt))
            write(
                path.with_suffix(f".attempt{attempt}.retry.json"),
                {
                    "request_sha256": key,
                    "attempt": attempt + 1,
                    "max_attempts": attempts,
                    "delay_seconds": delay,
                    "diagnosis": "retryable transport/service failure; original request retained",
                    "policy": "bounded original-request probe; no dialogue restart",
                    "cooldown_started_at": time.time(),
                },
            )
            time.sleep(delay)
        raise AssertionError("unreachable")

    def structured(self, role, model, system, payload, schema, extra_validator=None, max_tokens=6000):
        system += "\n必须返回符合以下 schema 的 JSON：\n" + json.dumps(
            schema.model_json_schema(), ensure_ascii=False
        )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        repairs = getattr(self, "content_repairs", 1)
        original_messages = list(messages)
        validation_errors = []
        last_candidate = None
        format_options = {"json_mode": True}
        if role in getattr(self, "strict_json_roles", ()):
            format_options["json_schema"] = schema.model_json_schema()
        for attempt in range(repairs + 1):
            response = self.call(role, model, messages, **format_options, max_tokens=max_tokens)
            content = response.get("content")
            try:
                if not isinstance(content, str) or not content.strip():
                    raise ValueError(
                        "Structured response has no non-empty text content. Return the complete JSON object "
                        "required by the schema, not an empty message. The last nonempty candidate, "
                        "if supplied, still requires correction against all reported errors."
                    )
                last_candidate = content
                data = schema.model_validate(self.parse_json(content)).model_dump()
                if extra_validator:
                    extra_validator(data)
                return data
            except (ValueError, KeyError, TypeError) as exc:
                if str(exc) not in validation_errors:
                    validation_errors.append(str(exc))
                write(
                    self.directory / f"{self.counter:04}-{role}-validation-error.json",
                    {
                        "repair_index": attempt,
                        "error": str(exc),
                        "error_history": list(validation_errors),
                        "candidate": content,
                        "repair_context_candidate": last_candidate,
                    },
                )
                if attempt == repairs:
                    raise StructuredOutputError(f"{role}: invalid output contract: {exc}") from exc
                # Retain each distinct error so correcting one constraint cannot
                # silently reintroduce an earlier failure. Full candidates stay on disk.
                limit = getattr(self, "repair_evidence_limit", 1500)
                feedback = str(exc)[:limit]
                if len(validation_errors) > 1:
                    feedback += "\n此前发现的问题也必须同时修复，不得重新引入：\n" + "\n".join(
                        error[:limit] for error in validation_errors if error != str(exc)
                    )
                # Empty provider output is not a new candidate. Preserve the
                # last substantive output and its errors for the next repair.
                candidate_turn = (
                    [{"role": "assistant", "content": last_candidate}] if last_candidate is not None else []
                )
                messages = (
                    original_messages
                    + candidate_turn
                    + (
                        [
                            {
                                "role": "user",
                                "content": f"结构或证据校验失败：{feedback}。请据原始证据重新输出完整 JSON，不编造事实。",
                            },
                        ]
                    )
                )
        raise AssertionError("unreachable")
