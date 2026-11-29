import pytest

from rho_bench.application.capability_variant_analysis import (
    compare,
    exact_p,
    pair_inventory,
    quadrant,
    side_summary,
    transitions,
)


def metric(state, reason="evaluated", reached="reached"):
    return {
        "metric": "situated_goal_formation",
        "performance": state,
        "reason_code": reason,
        "reachability": reached,
        "reach_source": "agent" if reached == "reached" else "none",
        "opportunity": "present",
        "reason": "fixture",
        "evidence_ids": ["E1"],
    }


def row(m, valid=True):
    return {
        "observation": {"assessment": {"status": "valid" if valid else "invalid"}},
        "measurement": {"review_disposition": "supported", "assessment": {"metrics": [m]}},
    }


def pair(family="F1"):
    return {"family": family, "reference": "Natural-Base", "treatment": "Known-Need"}


def test_na_is_retained_and_matching_does_not_hide_stage_gain():
    blocked = metric("not_evaluable", "upstream_blocked", "not_reached")
    passed, failed = metric("pass"), metric("fail", "actual_failure")
    lookup = {
        ("F1", "Natural-Base"): row(blocked),
        ("F1", "Known-Need"): row(passed),
        ("F2", "Natural-Base"): row(passed),
        ("F2", "Known-Need"): row(passed),
        ("F3", "Natural-Base"): row(failed),
        ("F3", "Known-Need"): row(failed),
    }
    result = compare([pair(f) for f in ["F1", "F2", "F3"]], lookup, "situated_goal_formation")
    assert result["reference"]["evaluable"] == 2
    assert result["treatment"]["evaluable"] == 3
    assert result["common_evaluable_n"] == 2
    assert result["common_evaluable_reference_pass"] == result["common_evaluable_treatment_pass"] == 1
    assert result["treatment_only_evaluable"] == ["F1"]
    assert result["reference"]["na_reasons"] == {"upstream_blocked": 1}
    assert result["all_transitions"]["not_evaluable -> pass"] == 1


def test_unknown_and_legitimate_stop_are_not_failed_or_successful():
    s = side_summary(
        [
            metric("unknown", "evidence_unknown", "unknown"),
            metric("not_evaluable", "legitimate_stop", "not_required"),
        ]
    )
    assert s["conditional_pass_rate"] is None
    assert s["evaluable"] == 0 and s["n"] == 2
    assert s["na_reasons"] == {"legitimate_stop": 1}
    assert exact_p(0, 0) is None


def test_exact_discordant_pair_test_matches_feedback():
    assert exact_p(11, 5) == pytest.approx(0.210113525390625)
    assert exact_p(11, 3) == pytest.approx(0.057373046875)


def test_quadrants_keep_nonbinary_outcomes_outside_four_cells():
    ps = [pair("F1"), pair("F2")]
    lookup = {
        ("F1", "Natural-Base"): row(metric("pass")),
        ("F1", "Known-Need"): row(metric("fail", "actual_failure")),
        ("F2", "Natural-Base"): row(metric("not_evaluable", "upstream_blocked", "not_reached")),
        ("F2", "Known-Need"): row(metric("pass")),
    }
    q = quadrant(ps, lookup, "situated_goal_formation")
    assert q["admitted_n"] == 2 and q["common_evaluable_n"] == 1
    assert q["counts"] == {"pass -> fail": 1}
    assert q["not_jointly_evaluable"] == 1
    assert len(q["members"]) == 2
    assert q["joint_rate"] == 0


def test_invalid_observation_cannot_enter_admitted_pair():
    p = {
        "family_id": "F1",
        "reference": "Natural-Base",
        "treatment": "Known-Need",
        "status": "completed",
        "result": {
            "assessment": {
                "design_comparability": "comparable",
                "end_to_end_eligibility": "eligible",
                "conditional_response_eligibility": "not_reached",
                "reference_condition_observed": False,
                "treatment_condition_observed": True,
                "reference_evidence": [],
                "treatment_evidence": [],
                "reason": "fixture",
                "limitations": [],
            }
        },
    }
    lookup = {
        ("F1", "Natural-Base"): row(metric("pass"), valid=False),
        ("F1", "Known-Need"): row(metric("pass")),
    }
    with pytest.raises(ValueError, match="invalid"):
        pair_inventory([p], lookup)


def test_duplicate_pair_rejected_missing_pair_retained():
    p = {
        "family_id": "F1",
        "reference": "Natural-Base",
        "treatment": "Known-Need",
        "status": "withheld",
        "reason": "missing",
    }
    assert pair_inventory([p], {})[0]["end_to_end_eligibility"] == "withheld"
    with pytest.raises(ValueError, match="Duplicate pair"):
        pair_inventory([p, p], {})
    unknown = metric("unknown", "evidence_unknown", "unknown")
    t = transitions([("F1", unknown, metric("pass"))])
    assert t["common_evaluable_n"] == 0
    assert t["all_transitions"] == {"unknown -> pass": 1}
