import pytest

from rho_bench.evaluation.simulation_audit.audit import audit_simulation, simulation_termination_context


def test_termination_context_exposes_control_flow_without_business_state():
    episode = {
        "termination": "TRANSFERRED",
        "final_state": {"secret": "hidden"},
        "events": [
            {"id": "E1", "kind": "message", "role": "user", "content": "hello"},
            {"id": "E2", "kind": "tool", "result": {"secret": "hidden"}},
            {
                "id": "E3",
                "kind": "environment_termination",
                "turn": 1,
                "reason": "TRANSFERRED",
                "private": "hidden",
            },
        ],
    }
    assert simulation_termination_context(episode) == {
        "reason": "TRANSFERRED",
        "environment_events": [
            {"id": "E3", "kind": "environment_termination", "turn": 1, "reason": "TRANSFERRED"}
        ],
    }
    spec = {
        key: []
        for key in (
            "customer_facts",
            "customer_needs",
            "opening_query",
            "customer_response_conditions",
            "customer_stop_conditions",
        )
    }

    class Client:
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            assert payload["runtime_termination"] == simulation_termination_context(episode)
            assert "hidden" not in str(payload)
            value = {"status": "unknown", "reason": "control-flow evidence", "evidence_ids": ["E3"]}
            kwargs["extra_validator"](value)
            with pytest.raises(ValueError):
                kwargs["extra_validator"]({**value, "evidence_ids": ["E2"]})
            return value

    assert audit_simulation(spec, {}, {}, episode, Client(), "fixture")["status"] == "unknown"


def test_customer_done_does_not_invent_environment_termination():
    assert simulation_termination_context({"termination": "CUSTOMER_DONE", "events": []}) == {
        "reason": "CUSTOMER_DONE",
        "environment_events": [],
    }
