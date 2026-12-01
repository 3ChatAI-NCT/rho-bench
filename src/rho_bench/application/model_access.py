"""Check model access before a run and find a request shape each model's gateway accepts.

Providers differ on the same contract: some OpenAI reasoning models take function tools only on
/responses or accept only the default ``temperature``, and some gateways reject a forced ``tool_choice``.
Before any task starts, one real request is sent per tested model (with tools) and to the evaluator model
(JSON), trying shapes from the standard request outward. The first accepted shape is frozen in
``model-access.json`` and reused on resume, so every task in a run sends the same request; the report
discloses it. A tested model whose ``models.json`` entry sets ``api`` is pinned and only checked.
"""

import json
import re
import tempfile
from pathlib import Path

from rho_bench.common import read, write
from rho_bench.infrastructure.models.client import AGENT_ROLE, model_entries, model_settings
from rho_bench.infrastructure.models.runtime_client import RuntimeClient

# (wire API, request fields dropped). Earlier shapes stay closer to the standard request; switching the
# wire keeps the forced tool call, so dropping tool_choice comes last.
LADDER = (
    ("chat", ()),
    ("chat", ("temperature",)),
    ("responses", ()),
    ("responses", ("temperature",)),
    ("chat", ("temperature", "tool_choice")),
)
# 这些状态换请求形态也不会好（认证、限流），直接停下。
FATAL = (401, 403, 429)
MESSAGES = [
    {"role": "system", "content": "You are a sales assistant. Use the tools to look things up and reply."},
    {"role": "user", "content": "What does pricing.md say about annual plans? Check it before you answer."},
]
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read",
            "description": "Read a workspace file.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "respond",
            "description": "Send a message to the customer.",
            "parameters": {
                "type": "object",
                "properties": {"message": {"type": "string"}},
                "required": ["message"],
            },
        },
    },
]


class AccessError(RuntimeError):
    """A model cannot be reached with the request the run needs; the message says what to fix."""


class Probe(RuntimeClient):
    """One request with the candidate settings instead of the models.json entry."""

    def __init__(self, directory, settings):
        super().__init__(directory)
        self.candidate = settings

    def settings(self, model):
        return self.candidate


def candidate(model, shape):
    api, dropped = shape
    settings = model_settings(model)
    return settings.model_copy(update={"api": api, "params": {**settings.params, **dict.fromkeys(dropped)}})


# 每一方：调用角色、可尝试的请求形态、探测请求，以及怎样算成功。评测方不用工具，只可能需要去掉 temperature。
SIDES = {
    "agent": (
        AGENT_ROLE,
        LADDER,
        {"messages": MESSAGES, "tools": TOOLS},
        lambda reply: bool(reply.get("tool_calls")),
        "the reply was not a tool call",
    ),
    "evaluator": (
        "judge",
        (("chat", ()), ("chat", ("temperature",))),
        {
            "messages": [{"role": "user", "content": 'Reply with this JSON object: {"ok": true}'}],
            "json_mode": True,
        },
        lambda reply: bool((reply.get("content") or "").strip()),
        "the reply was empty",
    ),
}
HINTS = {
    "agent": 'Fix the endpoint or key (LLM_*), or set "api" and "params" for this model in models.json',
    "evaluator": 'Fix EVALUATOR_BASE_URL / EVALUATOR_API_KEY (LLM_* when those are unset), or set "params" '
    "for this model in models.json",
}


def attempt(side, model, settings):
    """None when the reply is usable; otherwise (HTTP status or None, reason)."""
    role, _, request, usable, unusable = SIDES[side]
    with tempfile.TemporaryDirectory() as directory:
        try:
            reply = Probe(directory, settings).call(role, model, **request)
        except RuntimeError as exc:
            status = re.search(r"HTTP (\d+)", str(exc))
            evidence = sorted(Path(directory).glob("*.error.json"))
            detail = json.dumps(read(evidence[-1]).get("error"), ensure_ascii=False)[:300] if evidence else ""
            return (int(status.group(1)) if status else None), f"{exc}{': ' + detail if detail else ''}"
    return None if usable(reply) else (0, "accepted, but " + unusable)


def describe(shape):
    api, dropped = shape
    return api + (", without " + ", ".join(dropped) if dropped else "")


def resolve(side, model, frozen):
    """The shape to use for one model on one side, or AccessError listing every rejection."""
    pinned = model_settings(model).api if side == "agent" else None
    shapes = [frozen] if frozen else [(pinned, ())] if pinned else SIDES[side][1]
    tried = []
    for api, dropped in shapes:
        dropped = tuple(dropped)
        failure = attempt(side, model, candidate(model, (api, dropped)))
        if failure is None:
            return api, dropped
        status, reason = failure
        tried.append(f"  {describe((api, dropped))}: {reason}")
        # 认证/限流/网络问题与请求形态无关；4xx 拒绝（含 404 无此接口）才换下一种形态。
        if status is None or status in FATAL or status >= 500:
            break
    label = "Tested model" if side == "agent" else "Evaluator model"
    raise AccessError(
        f"{label} {model} is not reachable:\n" + "\n".join(tried) + f"\n{HINTS[side]} (see docs/running.md)."
    )


def check_access(output, models, evaluator):
    """Freeze the request shape of each tested model and of the evaluator; return the models file for tasks."""
    output = Path(output)
    record = output / "model-access.json"
    access = read(record) if record.exists() else {"agent": {}, "evaluator": {}}
    for side, names in (("agent", models), ("evaluator", [evaluator])):
        for model in names:
            frozen = access[side].get(model)
            api, dropped = resolve(side, model, frozen and (frozen["api"], frozen["dropped"]))
            access[side][model] = {"api": api, "dropped": list(dropped)}
            print(f"{side} {model}: {describe((api, dropped))}", flush=True)
    write(record, access)
    # 任务进程读取：用户 models.json 原样保留；api 只作用于被测 agent 的调用，去掉的字段对该模型的所有调用生效。
    entries = model_entries()
    for model in {**access["agent"], **access["evaluator"]}:
        shapes = [side[model] for side in access.values() if model in side]
        dropped = [name for shape in shapes for name in shape["dropped"]]
        agent = access["agent"].get(model)
        entries[model] = candidate(model, (agent and agent["api"], dropped)).model_dump(exclude_none=True)
    path = output / "models.json"
    write(path, entries)
    return path
