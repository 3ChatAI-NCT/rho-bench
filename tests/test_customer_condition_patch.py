import pytest

from rho_bench.production.compilation.views import apply_customer_condition_edits


REFERENCE = {
    "own_facts": ["fact"],
    "needs": ["need"],
    "response_conditions": ["response"],
    "stop_conditions": ["stop"],
    "unknown_information": [],
}


def test_condition_patch_replaces_existing_entry():
    patch = {"edits": [{"path": "/needs/0", "value": "changed", "rationale": "controlled"}], "unresolved": []}
    assert apply_customer_condition_edits(REFERENCE, patch)["needs"] == ["changed"]


def test_condition_patch_at_current_length_appends_without_repurposing_existing_entry():
    patch = {"edits": [{"path": "/needs/1", "value": "new", "rationale": "controlled"}], "unresolved": []}
    updated = apply_customer_condition_edits(REFERENCE, patch)
    assert updated["needs"] == ["need", "new"]


def test_condition_patch_beyond_current_length_requests_model_repair_instead_of_crashing():
    patch = {"edits": [{"path": "/needs/2", "value": "new", "rationale": "controlled"}], "unresolved": []}
    with pytest.raises(ValueError, match="Replace an existing index or append"):
        apply_customer_condition_edits(REFERENCE, patch)


def test_condition_can_remove_obsolete_unknown_without_retargeting_other_edits():
    from copy import deepcopy

    before = deepcopy(REFERENCE)
    before["unknown_information"] = ["now disclosed", "still unknown", "also unknown"]
    patch = {
        "edits": [
            {
                "op": "remove",
                "path": "/unknown_information/0",
                "expected_value": "now disclosed",
                "rationale": "Seed discloses this fact",
            },
            {
                "op": "set",
                "path": "/unknown_information/2",
                "value": "updated unknown",
                "rationale": "controlled",
            },
        ],
        "unresolved": [],
    }
    result = apply_customer_condition_edits(before, patch)
    assert result["unknown_information"] == ["still unknown", "updated unknown"]
    assert before["unknown_information"] == ["now disclosed", "still unknown", "also unknown"]


def test_removal_requires_exact_original_and_rejects_duplicate_target():
    patch = {
        "edits": [{"op": "remove", "path": "/needs/0", "expected_value": "wrong", "rationale": "controlled"}],
        "unresolved": [],
    }
    with pytest.raises(ValueError, match="mismatch"):
        apply_customer_condition_edits(REFERENCE, patch)
    patch["edits"][0]["expected_value"] = "need"
    patch["edits"].append({"path": "/needs/0", "value": "new", "rationale": "controlled"})
    with pytest.raises(ValueError, match="Duplicate"):
        apply_customer_condition_edits(REFERENCE, patch)


def test_condition_projection_review_removes_stale_reference_intent(tmp_path):
    from rho_bench.production.compilation.views import verify_condition_projection
    from copy import deepcopy

    draft = deepcopy(REFERENCE)
    draft["own_facts"] = ["refuses followup", "willing to discuss followup"]
    spec = {
        "customer_facts": ["refuses followup"],
        "customer_needs": ["answer question"],
        "opening_query": "question",
        "customer_response_conditions": [],
        "customer_stop_conditions": [],
    }

    class Reviewer:
        def structured(self, role, model, prompt, payload, schema, extra_validator, **kwargs):
            assert role == "customer-condition-review"
            assert payload["target_customer"]["customer_facts"] == ["refuses followup"]
            change = {
                "edits": [
                    {
                        "op": "remove",
                        "path": "/own_facts/1",
                        "expected_value": "willing to discuss followup",
                        "rationale": "Contradicts frozen refusal",
                    }
                ],
                "unresolved": [],
            }
            extra_validator(change)
            return change

    result = verify_condition_projection(spec, draft, {}, Reviewer(), "test")
    assert result["customer"]["own_facts"] == ["refuses followup"]
    assert draft["own_facts"] == ["refuses followup", "willing to discuss followup"]
    assert result["customer"]["response_conditions"] == draft["response_conditions"]


def test_edit_inventory_uses_reference_coordinates_not_author_target_card():
    from rho_bench.production.compilation.views import editable_slots

    slots = editable_slots(REFERENCE)
    assert slots["response_conditions"]["existing"] == [
        {"path": "/response_conditions/0", "expected_value": "response"}
    ]
    assert slots["response_conditions"]["append_path"] == "/response_conditions/1"
    assert slots["unknown_information"]["append_path"] == "/unknown_information/0"
    assert REFERENCE["response_conditions"] == ["response"]
