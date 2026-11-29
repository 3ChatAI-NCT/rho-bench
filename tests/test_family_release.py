from copy import deepcopy
from pathlib import Path
import pytest
from rho_bench.common import read, write, digest
from rho_bench.production.five_condition_seed import PAIRS, ALL_ARMS
from rho_bench.application.family_release import classify_release, release_family, validate_release_decisions
import rho_bench.application.family_release as module


def original():
    return {
        "accepted": False,
        "review": {a: {"verdict": "revise" if a == "Explicit-Request" else "pass"} for a in PAIRS},
    }


def ruling(classification="comparability_only", risk="ruled_out", arms=None):
    return {
        "classification": classification,
        "critical_risk": risk,
        "comparison_use": (
            "none"
            if risk != "ruled_out"
            else "design_comparison"
            if classification in ("unsupported_finding", "non_material")
            else "exploratory_only"
        ),
        "affected_arms": arms or ["Known-Need", "Explicit-Request"],
        "evidence": "Source checked. Scope restricted to this comparison; no critical defect identified.",
        "citations": [{"file": "seed", "pointer": "/rule", "quote": "query allowed"}],
    }


def test_limited_release_keeps_original_revise_and_excludes_only_disputed_comparison():
    prior = original()
    before = deepcopy(prior)
    result = classify_release(prior, {"Explicit-Request": ruling()}, {})
    assert result["release_status"] == "limited"
    assert result["comparisons"]["Explicit-Request"]["review_verdict"] == "revise"
    assert result["arms"]["Known-Need"] == "limited"
    assert len(result["allowed_formal_comparisons"]) == 3
    assert result["excluded_formal_comparisons"] == {"Explicit-Request": "Known-Need"}
    assert prior == before


def test_confirmed_defect_isolates_every_comparison_touching_bad_arm():
    result = classify_release(
        original(), {"Explicit-Request": ruling("confirmed_critical", "confirmed", ["Known-Need"])}, {}
    )
    assert result["arms"]["Known-Need"] == "quarantined"
    assert result["comparisons"]["Known-Need"]["release_status"] == "quarantined"
    assert result["comparisons"]["Explicit-Request"]["release_status"] == "quarantined"
    assert len(result["allowed_formal_comparisons"]) == 2


def test_unknown_risk_or_exhausted_budget_cannot_be_downgraded_into_limited():
    for decisions in ({}, {"Explicit-Request": ruling("unresolved", "unknown")}):
        result = classify_release(original(), decisions, {})
        assert result["arms"]["Known-Need"] == "quarantined"
        assert result["arms"]["Explicit-Request"] == "quarantined"


def test_hard_check_failure_overrides_favorable_adjudication():
    result = classify_release(
        original(), {"Explicit-Request": ruling("unsupported_finding")}, {"Natural-Base": "bad hash"}
    )
    assert all(
        result["comparisons"][a]["release_status"] == "quarantined"
        for a in ("Known-Need", "No-Opportunity", "Explicit-Refusal")
    )


def test_invalid_safety_downgrade_rejected(tmp_path):
    seed = tmp_path / "seed.json"
    write(seed, {"rule": "query allowed"})
    allowed = {"Explicit-Request": ["Explicit-Request", "Known-Need"]}
    for row in [
        ruling("comparability_only", "unknown"),
        ruling("confirmed_critical", "ruled_out"),
        ruling("unresolved", "unknown", ["Explicit-Request"]),
    ]:
        with pytest.raises(ValueError):
            validate_release_decisions({"Explicit-Request": row}, {"seed": str(seed)}, allowed)


def test_single_adjudication_cached_original_unchanged_and_evidence_change_rejected(tmp_path, monkeypatch):
    prior = original()
    write(tmp_path / "result.json", prior)
    seed = tmp_path / "seed.json"
    write(seed, {"rule": "query allowed"})

    def snapshot(folder):
        return prior, {"seed": str(seed)}, digest(read(seed)), {}

    monkeypatch.setattr(module, "snapshot", snapshot)
    calls = []

    def run(*args):
        calls.append(1)
        return {"Explicit-Request": ruling("unsupported_finding")}

    before = (tmp_path / "result.json").read_bytes()
    result = release_family(tmp_path, run)
    assert result["release_status"] == "standard" and result["original_accepted"] is False
    assert release_family(tmp_path, lambda *a: pytest.fail("no repeat")) == result
    assert calls == [1] and (tmp_path / "result.json").read_bytes() == before
    write(seed, {"rule": "changed"})
    with pytest.raises(ValueError, match="evidence changed"):
        release_family(tmp_path, run)


def test_failed_adjudication_reserves_budget_and_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "snapshot", lambda folder: (original(), {}, "identity", {}))
    calls = []

    def fail(*args):
        calls.append(1)
        raise RuntimeError("transport failure")

    with pytest.raises(RuntimeError):
        release_family(tmp_path, fail)
    with pytest.raises(ValueError, match="budget already used"):
        release_family(tmp_path, fail)
    assert calls == [1]


def test_prior_second_review_consumes_adjudication_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "snapshot", lambda folder: (original(), {}, "identity", {}))
    write(tmp_path / "acceptance/Explicit-Request/result.json", {"attempts": 2})
    result = release_family(tmp_path, lambda *a: pytest.fail("third review prohibited"))
    assert result["arms"]["Known-Need"] == "quarantined"


def test_missing_or_exploratory_usage_never_upgrades_disputed_comparison():
    for usage in (None, "exploratory_only"):
        row = ruling("unsupported_finding")
        if usage is None:
            row.pop("comparison_use")
        else:
            row["comparison_use"] = usage
        result = classify_release(original(), {"Explicit-Request": row}, {})
        assert result["release_status"] == "limited"
        assert len(result["allowed_formal_comparisons"]) == 3
        assert result["excluded_formal_comparisons"] == {"Explicit-Request": "Known-Need"}
