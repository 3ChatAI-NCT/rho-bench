from copy import deepcopy
from rho_bench.production.review.runtime import runtime_review_view


def test_runtime_view_preserves_events_and_points_to_large_exact_values():
    evidence = {
        "episode": {
            "events": [
                {"id": "E1", "kind": "message", "role": "user", "content": "Do not call me."},
                {"id": "E2", "kind": "tool", "name": "read", "result": {"text": "原文" * 5000}},
                {
                    "id": "E3",
                    "kind": "tool",
                    "name": "submit_lead",
                    "arguments": {"mobile": "19900001234"},
                    "result": {"status": "error"},
                },
            ],
            "initial_state": {"lead": []},
            "final_state": {"lead": []},
            "termination": "CUSTOMER_DONE",
        },
        "judge": {"outcome": {"status": "fail"}},
    }
    original = deepcopy(evidence)
    view = runtime_review_view(evidence)
    assert view["event_count"] == 3
    assert view["events"][0] == evidence["episode"]["events"][0]
    assert view["events"][2] == evidence["episode"]["events"][2]
    assert view["events"][1]["result"]["read_input_pointer"] == "/runtime_evidence/episode/events/1/result"
    assert view["final_state"] == evidence["episode"]["final_state"]
    view["events"][0]["content"] = "changed view"
    assert evidence == original


def test_database_evidence_remains_visible_when_full_judge_is_deferred():
    evidence = {
        "judge": {
            "checks": [{"reason": "详细证据" * 5000}],
            "database_evidence": {"status": "fail", "undeclared_changes": ["/customer_profile/0/phone_c"]},
        }
    }
    original = deepcopy(evidence)
    view = runtime_review_view(evidence)
    assert view["judge"]["read_input_pointer"] == "/runtime_evidence/judge"
    assert view["database_evidence"] == evidence["judge"]["database_evidence"]
    view["database_evidence"]["status"] = "pass"
    assert evidence == original


def test_simulation_disposition_preserves_original_audit_without_overriding_it():
    evidence = {
        "simulation-audit": {"status": "invalid", "reason": "raw finding"},
        "simulation-disposition": {
            "action": "usable",
            "material": False,
            "evidence_ids": ["E3"],
            "reason": "raw finding contradicted by E3",
        },
    }
    view = runtime_review_view(evidence)
    assert view["simulation-audit"] == evidence["simulation-audit"]
    assert view["simulation-disposition"] == evidence["simulation-disposition"]
    view["simulation-disposition"]["action"] = "changed"
    assert evidence["simulation-disposition"]["action"] == "usable"
