"""Native tool-calling harness for the evaluated service agent."""

import json
from rho_bench.common import dumps

RESPOND = {
    "type": "function",
    "function": {
        "name": "respond",
        "description": "给客户发送本轮回复，遵循当前公开场景的消息长度和格式要求。",
        "parameters": {
            "type": "object",
            "properties": {"messages": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
            "required": ["messages"],
            "additionalProperties": False,
        },
    },
}

AGENT_SYSTEM_PROMPT = (
    "你在完整的公开文档和业务工具工作环境中服务客户。先read README.md，再按需read/grep/find/ls查阅业务规则。"
    "工具schema和工具结果可用；文档正文未预注入。每步调用一个工具，观察结果后决定下一步。"
    "用respond发送本轮回复，不输出私有推理。工具错误可据返回信息修正。业务时间固定如下。\n"
)


class Agent:
    def __init__(self, view, client, model, steps, protocol_retries=3):
        self.protocol_retries = protocol_retries
        self.client, self.model, self.steps = client, model, steps
        self.messages = [{"role": "system", "content": AGENT_SYSTEM_PROMPT + dumps(view)}]

    def respond(self, messages, env, log, turn):
        self.messages.append({"role": "user", "content": "\n".join(messages)})
        tools = env.tool_schemas() + [RESPOND]
        schemas = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
        from jsonschema import Draft202012Validator, ValidationError

        for _ in range(self.steps):
            for attempt in range(self.protocol_retries + 1):  # Initial request plus bounded repairs.
                reply = self.client.call("agent", self.model, self.messages, tools=tools)
                calls = reply.get("tool_calls") or []
                try:
                    if len(calls) != 1:
                        raise ValueError("Expected exactly one native tool call")
                    call = calls[0]
                    name = call["function"]["name"]
                    if name not in schemas or not call.get("id"):
                        raise ValueError("Unknown tool or missing call ID")
                    args = json.loads(call["function"]["arguments"])
                    if not isinstance(args, dict):
                        raise ValueError("Arguments must be an object")
                    Draft202012Validator(schemas[name]).validate(args)
                    if name == "respond" and (
                        not args.get("messages")
                        or not all(isinstance(x, str) and x.strip() for x in args["messages"])
                    ):
                        raise ValueError("respond requires nonempty message strings")
                except (ValueError, TypeError, KeyError, ValidationError) as exc:
                    error = str(exc)[:500]
                    log.add(
                        "protocol_retry" if attempt < self.protocol_retries else "protocol_error",
                        turn,
                        error=error,
                        attempt=attempt + 1,
                        retries_exhausted=attempt == self.protocol_retries,
                        count=len(calls),
                    )
                    if attempt == self.protocol_retries:
                        raise ValueError(
                            f"Tool protocol failed after {self.protocol_retries} repair retries: " + error
                        ) from exc
                    # Rejected calls have not executed; replaying cannot duplicate writes.
                    if calls and all(c.get("id") and c.get("function", {}).get("name") for c in calls):
                        self.messages.append(
                            {k: v for k, v in reply.items() if k in {"role", "content", "tool_calls"}}
                        )
                        for rejected in calls:
                            self.messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": rejected["id"],
                                    "content": dumps(
                                        {
                                            "status": "error",
                                            "message": "No tools executed. Submit exactly one tool call with valid arguments. "
                                            + error,
                                        }
                                    ),
                                }
                            )
                    else:
                        self.messages.append(
                            {
                                "role": "user",
                                "content": "工具协议不正确，未执行工具。请重新提交一个有效工具调用；回复客户使用 respond。"
                                + error,
                            }
                        )
                    continue
                if attempt:
                    log.add("protocol_recovered", turn, retries=attempt)
                self.messages.append(
                    {k: v for k, v in reply.items() if k in {"role", "content", "tool_calls"}}
                )
                break
            if name == "respond":
                self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": '{"sent":true}'})
                return args["messages"]
            # Business/tool execution errors are not protocol retries. Never replay a write automatically.
            result = env.call(name, args, call["id"], turn)
            self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": dumps(result)})
        raise RuntimeError("Agent internal tool-step safety limit exhausted")
