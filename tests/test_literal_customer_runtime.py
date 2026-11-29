from copy import deepcopy
import pytest
from test_modular_pipeline import package  # noqa: F401
from rho_bench.common import digest
from rho_bench.contracts.case import seal_package
from rho_bench.runtime.visibility.utterances import make_utterance_contract, runtime_utterances
from rho_bench.runtime.simulator.customer import CustomerSimulator


def test_contract_binds_view_and_changes_execution_identity(package):
    body = package.model_dump()
    view = body["compiled_views"]["customer"]
    view["response_conditions"].append("被问肤质时回答“油皮”。")
    from rho_bench.contracts.case import bind_views

    bind_views(body)
    plain = seal_package(body)
    body = plain.model_dump()
    body["compilation"]["customer_utterance_contract"] = make_utterance_contract(view, [{"quote": "油皮"}])
    literal = seal_package(body)
    assert literal.execution == plain.execution and literal.compiled_views == plain.compiled_views
    assert literal.execution_hash != plain.execution_hash
    assert runtime_utterances(view, literal.compilation) == ["油皮"]
    assert runtime_utterances(view, plain.compilation) is None
    changed = deepcopy(view)
    changed["needs"].append("another need")
    with pytest.raises(ValueError, match="differs from frozen"):
        runtime_utterances(changed, literal.compilation)


def test_literal_context_reaches_generation_and_independent_review_without_forcing_disclosure():
    view = {"response_conditions": ["被问肤质才说“油皮”。"]}

    class Client:
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            assert payload["literal_customer_utterances"] == ["油皮"]
            if role == "customer":
                return {"messages": ["谢谢。"], "done": True, "reason": "no skin question"}
            return {
                "status": "valid",
                "reason": "not triggered, no quote required",
                "evidence_ids": ["candidate_reply"],
            }

    sim = CustomerSimulator(view, {}, Client(), "fixture", literal_customer_utterances=["油皮"])
    assert sim.respond([{"id": "E1", "role": "assistant", "content": "再见。"}])["messages"] == ["谢谢。"]
    with pytest.raises(ValueError, match="lost source"):
        CustomerSimulator(view, {}, Client(), "fixture", literal_customer_utterances=["干皮"])
