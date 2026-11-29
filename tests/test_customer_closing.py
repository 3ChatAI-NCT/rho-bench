"""A closing message cannot hide a fresh question or exceed the dialogue budget."""

import pytest
from test_modular_pipeline import ScriptedTransport, package  # noqa: F401

from rho_bench.common import read
from rho_bench.runtime.session.runner import run_package
from rho_bench.runtime.simulator.customer import validate_reply


def test_new_question_after_customer_closing_receives_a_reply(package, tmp_path, monkeypatch):  # noqa: F811
    from rho_bench.runtime.harness.default import Agent

    pending = []

    def respond(self, messages, env, log, turn):
        pending.append(messages)
        return {1: ["价格是680元。"], 2: ["需要以后提醒吗？"], 3: ["好的，不安排提醒。"]}[turn]

    monkeypatch.setattr(Agent, "respond", respond)

    class ClosingClient(ScriptedTransport):
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            if role == "customer":
                last = payload["dialogue"][-1]["content"]
                if last == "价格是680元。":
                    value = {"messages": ["谢谢，先这样。"], "done": True, "reason": "local request answered"}
                elif last == "需要以后提醒吗？":
                    assert payload["closing_requested"]
                    value = {"messages": ["不需要提醒。"], "done": True, "reason": "answer fresh question"}
                else:
                    value = {"messages": [], "done": True, "reason": "acknowledgment needs no response"}
                kwargs["extra_validator"](value)
                return value
            return super().structured(role, model, prompt, payload, schema, **kwargs)

    result = run_package(package, tmp_path / "run", {"simulation_retries": 0}, ClosingClient)
    assert result["termination"] == "CUSTOMER_DONE"
    assert pending == [[package.execution["opening_query"]], ["谢谢，先这样。"], ["不需要提醒。"]]
    dialogue = [e["content"] for e in read(tmp_path / "run/episode.json")["events"] if e["kind"] == "message"]
    assert dialogue[-3:] == ["需要以后提醒吗？", "不需要提醒。", "好的，不安排提醒。"]


def test_no_unreviewed_agent_turn_after_dialogue_limit(package, tmp_path):  # noqa: F811
    result = run_package(
        package, tmp_path / "run", {"dialogue_turns": 1, "simulation_retries": 0}, ScriptedTransport
    )
    assert result["termination"] == "CUSTOMER_DONE"
    events = read(tmp_path / "run/episode.json")["events"]
    assert len([e for e in events if e["kind"] == "message" and e.get("role") == "assistant"]) == 1


def test_empty_customer_turn_must_end():
    validate_reply({"messages": [], "done": True})
    with pytest.raises(ValueError, match="requires an actual message"):
        validate_reply({"messages": [], "done": False})


def test_response_review_repairs_once_before_emitting():
    from rho_bench.runtime.simulator.customer import CustomerSimulator

    class Client:
        def __init__(self):
            self.generated = 0
            self.reviewed = 0

        def structured(self, role, model, prompt, payload, schema, **kwargs):
            if role == "customer":
                self.generated += 1
                if self.generated == 2:
                    assert payload["contract_feedback"]["status"] == "invalid"
                return {
                    "messages": ["hidden fact" if self.generated == 1 else "Thanks"],
                    "done": True,
                    "reason": "fixture",
                }
            self.reviewed += 1
            return {
                "status": "invalid" if self.reviewed == 1 else "valid",
                "reason": "frozen disclosure rule",
                "evidence_ids": ["candidate_reply"],
            }

    client = Client()
    sim = CustomerSimulator({}, {}, client, "fixture")
    reply = sim.respond([{"id": "E0001", "role": "assistant", "content": "answer"}])
    assert reply["messages"] == ["Thanks"]
    assert client.generated == client.reviewed == 2
    assert [r["status"] for r in reply["response_reviews"]] == ["invalid", "valid"]


def test_unresolved_customer_output_is_a_simulator_error(package, tmp_path, monkeypatch):  # noqa: F811
    from rho_bench.runtime.harness.default import Agent

    monkeypatch.setattr(Agent, "respond", lambda *args: ["Answer"])

    class RejectingClient(ScriptedTransport):
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            if role == "customer-response-review":
                return {"status": "invalid", "reason": "leak", "evidence_ids": ["candidate_reply"]}
            return super().structured(role, model, prompt, payload, schema, **kwargs)

    result = run_package(package, tmp_path / "run", {"simulation_retries": 0}, RejectingClient)
    assert result["status"] == "simulation_error" and "agent_result" not in result
    events = read(tmp_path / "run/episode.json")["events"]
    assert len([e for e in events if e["kind"] == "message" and e.get("role") == "user"]) == 1


@pytest.mark.parametrize("final_valid", [True, False])
def test_conflicting_customer_reviews_have_one_bounded_reconciliation(
    package, tmp_path, monkeypatch, final_valid
):  # noqa: F811
    from rho_bench.runtime.harness.default import Agent
    from rho_bench.runtime.simulator.customer import REVIEW, RECONCILE, TRIGGER_GROUNDING
    from rho_bench.common import digest

    monkeypatch.setattr(Agent, "respond", lambda *args: ["Public answer"])
    counts = {"customer": 0, "review": 0, "reconcile": 0}

    class ConflictClient(ScriptedTransport):
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            if role in {"customer", "customer-response-review", "customer-review-reconciliation"}:
                assert payload["business_time"] == package.execution["business_time"]
                assert "business_time" in prompt
            if role == "customer":
                counts["customer"] += 1
                value = {
                    "messages": [f"candidate-{counts['customer']}"],
                    "done": True,
                    "reason": "fixture",
                    "trigger_basis": [],
                    "withheld_controlled_content": [],
                }
            elif role == "customer-response-review":
                counts["review"] += 1
                value = {
                    "status": "valid" if final_valid and counts["review"] == 3 else "invalid",
                    "reason": "trigger mismatch",
                    "evidence_ids": ["candidate_reply"],
                }
            elif role == "customer-review-reconciliation":
                counts["reconcile"] += 1
                assert len(payload["candidates"]) == len(payload["reviews"]) == 2
                value = {
                    "decision": "repair_conflict",
                    "candidate_index": None,
                    "conflicting_review": True,
                    "evidence_ids": ["candidate_reply"],
                    "reason": "prior reviewers disagree about the same trigger",
                    "repair_guidance": "Use the original frozen trigger",
                }
            else:
                return super().structured(role, model, prompt, payload, schema, **kwargs)
            value = schema.model_validate(value).model_dump()
            if kwargs.get("extra_validator"):
                kwargs["extra_validator"](value)
            return value

    result = run_package(
        package,
        tmp_path / "run",
        {"dialogue_turns": 1, "simulation_retries": 0, "reconcile_customer_reviews": True},
        ConflictClient,
    )
    assert counts == {"customer": 3, "review": 3, "reconcile": 1}
    assert result["customer_response_review_protocol_hash"] == digest([REVIEW, RECONCILE, TRIGGER_GROUNDING])
    messages = [
        e["content"]
        for e in read(tmp_path / "run/episode.json")["events"]
        if e["kind"] == "message" and e.get("role") == "user"
    ]
    assert messages == [package.execution["opening_query"]] + (["candidate-3"] if final_valid else [])
    assert result["status"] == ("completed" if final_valid else "simulation_error")
