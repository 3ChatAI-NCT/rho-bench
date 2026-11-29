"""Source membership gates do not replace semantic trigger isolation."""

import pytest
from rho_bench.runtime.visibility.utterances import bind_utterance_anchors, require_utterance_presence
from rho_bench.runtime.visibility.views import isolate_inputs


def test_anchors_bind_exact_source_and_trigger():
    spec = {"customer_response_conditions": [{"condition": "被问肤质", "response": "回答：油皮。"}]}
    anchors = bind_utterance_anchors(spec, [{"response_index": 0, "quote": "油皮。"}])
    assert anchors[0]["source_response"] == spec["customer_response_conditions"][0]
    require_utterance_presence({"response_conditions": ["被问肤质时说“油皮。”"]}, anchors)
    with pytest.raises(ValueError, match="lost"):
        require_utterance_presence({"response_conditions": ["油性肌肤"]}, anchors)
    with pytest.raises(ValueError, match="exact source"):
        bind_utterance_anchors(spec, [{"response_index": 0, "quote": "干皮"}])
    with pytest.raises(ValueError, match="invalid response index"):
        bind_utterance_anchors(spec, [{"response_index": True, "quote": "油皮"}])


def test_isolation_may_abstain_instead_of_forcing_quote():
    spec = {k: [] for k in ["customer_facts", "customer_needs", "customer_stop_conditions"]}
    spec.update(
        opening_query="你好", customer_response_conditions=[{"condition": "被问肤质", "response": "油皮。"}]
    )

    class Client:
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            assert payload["customer_utterance_anchors"][0]["source_response"]["condition"] == "被问肤质"
            kwargs["extra_validator"]({"customer": {"response_conditions": []}, "unresolved": ["触发矛盾"]})
            with pytest.raises(ValueError, match="lost"):
                kwargs["extra_validator"]({"customer": {"response_conditions": []}, "unresolved": []})
            return {"unresolved": ["触发矛盾"]}

    assert isolate_inputs(
        spec, {}, Client(), "model", customer_response_anchors=[{"response_index": 0, "quote": "油皮。"}]
    )["unresolved"]
