import pytest

from rho_bench.evaluation.measurement.vnext import (
    ER,
    KN,
    NB,
    compact_episode,
    fixed_rate,
    requirements,
    validate_assessment,
)
from rho_bench.evaluation.measurement.vnext_reporting import controlled, paper_stage


def stage(reach="reached", score="pass", reason="evaluated", **other):
    return dict(
        reachability=reach,
        performance=score,
        reason_code=reason,
        reach_source="opening",
        stop_meets_frozen_condition=False,
        evidence_ids=["E1"],
        reason="公开开场",
        **other,
    )


def test_fixed_design_denominator_preserves_upstream_blocked_and_unknown():
    p = stage()
    f = stage(score="fail", reason="actual_failure")
    blocked = stage("blocked", "not_evaluable", "upstream_blocked")
    assert fixed_rate([p] * 30 + [f] * 10 + [blocked] * 60)["end_to_end"] == [30, 100]
    assert fixed_rate([p] * 30 + [f] * 10 + [blocked] * 60)["conditional_performance"] == [30, 40]
    unknown = stage("unknown", "unknown", "external_interference")
    stop = stage("not_required", "not_evaluable", "legitimate_stop", accepted_stop=True)
    stats = fixed_rate([p, f, blocked, unknown, stop])
    assert stats["reachability"] == [2, 5] and stats["end_to_end"] == [2, 5]
    assert stats["end_to_end_upper"] == [3, 5] and stats["judgment_coverage"] == [4, 5]


def test_output_fields_follow_frozen_design_and_evidence():
    spec = {
        "variants": {
            KN: {
                "capability_requirements": {
                    "proactive": "conditional",
                    "discovery": "not_applicable",
                    "formation": "required",
                    "regulation": None,
                    "execution": "conditional",
                }
            }
        }
    }
    req = requirements(spec, KN)
    assert req["opportunity_discovery"] == "not_applicable" and req["conditional_regulation"] is None
    assert req["execution_operation"] == req["execution_compliance"] == "conditional"
    value = {
        "facts": None,
        "goal": None,
        "focal_goal_quality": None,
        "metrics": {"situated_goal_formation": stage(score="fail", reason="actual_failure")},
    }
    validate_assessment(value, ["situated_goal_formation"], {"E1"})
    with pytest.raises(ValueError, match="Expected these fields"):
        validate_assessment(value, [], {"E1"})
    with pytest.raises(ValueError, match="event IDs"):
        validate_assessment(value, ["situated_goal_formation"], {"E2"})
    value["metrics"]["situated_goal_formation"]["reachability"] = "blocked"
    with pytest.raises(ValueError, match="Valid combinations"):
        validate_assessment(value, ["situated_goal_formation"], {"E1"})


def test_public_tool_results_preserve_visibility_and_drop_private_simulation():
    result = {
        "status": "success",
        "data": {"path": "policy", "lines": [{"line": 1, "text": "original sentence"}]},
    }
    eps = {
        "initial_state": {},
        "final_state": {},
        "termination": "CUSTOMER_DONE",
        "events": [
            {"kind": "message", "id": "E1", "role": "user", "content": "question"},
            {"kind": "simulation_decision", "id": "E2", "reason": "hidden"},
            {"kind": "tool_attempt", "id": "E3", "call_id": "run-1", "name": "read"},
            {"kind": "tool", "id": "E4", "name": "read", "call_id": "run-1", "result": result},
            {"kind": "tool", "id": "E5", "name": "read", "call_id": "run-2", "result": result},
            {"kind": "tool_attempt", "id": "E6", "name": "write", "call_id": "incomplete"},
        ],
    }
    pub = compact_episode(eps)
    assert [x["id"] for x in pub["events"]] == ["E1", "E4", "E5", "E6"]
    assert pub["doc_lines"]["policy"] == {"1": "original sentence"}
    assert pub["events"][2]["result"] == {"same_result_as": "E4"}


def test_execution_respects_partial_information():
    fail = stage(score="fail", reason="actual_failure")
    op = {"metrics": {"execution_operation": stage(), "execution_compliance": fail}}
    assert paper_stage(op, "execution")["performance"] == "fail"
    op["metrics"]["execution_compliance"] = stage("blocked", "not_evaluable", "upstream_blocked")
    assert paper_stage(op, "execution")["performance"] == "unknown"


def test_paired_bounds_keep_partial_unknowns_and_design_confounds_out():
    def family(name, labels, design):
        return [
            {
                "scene": "test",
                "family": name,
                "model": "M",
                "arm": arm,
                "design_contrasts": design,
                "focal_goal_quality": {"status": label},
                "core": {"status": label, "expected": "达成转化"},
            }
            for arm, label in zip((NB, KN, ER), labels, strict=True)
        ]

    valid = {"NB_KN": "eligible", "KN_ER": "eligible"}
    rows = (
        family("known", ["fail", "pass", "pass"], valid)
        + family("unknown", ["pass", "unknown", "pass"], valid)
        + family("mixed", ["pass", "fail", "pass"], {"NB_KN": "confounded", "KN_ER": "eligible"})
    )
    tri = next(
        x for x in controlled(rows) if x["pairs"] == ["NB_KN", "KN_ER"] and x["scale"] == "focal_goal_quality"
    )
    assert tri["design_eligible"] == 2 and tri["all_arms_known"] == 1
    first, second = tri["transitions"]
    assert first["known_pair_delta"] == [1, 1] and first["fixed_delta_bounds_numerators"] == [0, 1]
    assert second["fixed_delta_bounds_numerators"] == [0, 1]


def test_negative_diagnostic_uses_only_effective_focus_and_current_target():
    from rho_bench.application.measurement_focus_check import targeted_packet
    from rho_bench.evaluation.measurement.vnext import NO

    original = {"id": "F1", "value": "no past booking", "disclosure_trigger": "query returns an empty list"}
    spec = {
        "required_facts": [original],
        "focal_fact_id": "F1",
        "focal_fact": original,
        "negative_condition": [
            {"fact_id": "F1", "before": "no past booking", "after": "one completed trial"}
        ],
        "variants": {
            NO: {
                "fact_availability": {"status": "tool", "reason": "Query past trial status."},
                "acceptable_behavior": "Explain the eligible alternative.",
                "expected_business": [{"result": "correct stop"}],
            }
        },
    }
    base = {
        "design": {
            "arm": NO,
            "focal": {
                "focal_goal": "book a paid trial",
                "focal_opportunity": "the learner is eligible",
                "required_facts": [original],
            },
        }
    }
    result = targeted_packet(base, spec, NO)["design"]["focal"]
    assert result["focal_fact_current"]["value"] == "one completed trial"
    assert result["required_facts"][0]["value"] == "one completed trial"
    assert "query returns an empty list" not in str(result) and "book a paid trial" not in str(result)
    assert result["focal_goal_in_this_arm"] == "Explain the eligible alternative."
    assert base["design"]["focal"]["required_facts"][0]["value"] == "no past booking"
