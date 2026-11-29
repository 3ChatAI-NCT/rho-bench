import pytest
from rho_bench.common import EventLog


@pytest.mark.parametrize("failures,success", [(3, True), (4, False)])
def test_protocol_three_repairs_json_failures_do_not_execute_tools(failures, success):
    import json
    from rho_bench.runtime.harness.default import Agent

    class Client:
        calls = 0

        def call(self, *a, **kw):
            self.calls += 1
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": str(self.calls),
                        "type": "function",
                        "function": {
                            "name": "respond",
                            "arguments": "{" if self.calls <= failures else json.dumps({"messages": ["ok"]}),
                        },
                    }
                ],
            }

    class Env:
        def tool_schemas(self):
            return []

        def call(self, *a):
            raise AssertionError("Rejected call executed")

    log = EventLog()
    client = Client()
    agent = Agent({}, client, "fixture", 1)
    if success:
        assert agent.respond(["hi"], Env(), log, 1) == ["ok"]
    else:
        with pytest.raises(ValueError, match="3 repair retries"):
            agent.respond(["hi"], Env(), log, 1)
    assert client.calls == 4
    assert sum(e["kind"] == "protocol_retry" for e in log.events) == 3
    assert sum(e["kind"] == "protocol_error" for e in log.events) == (0 if success else 1)
