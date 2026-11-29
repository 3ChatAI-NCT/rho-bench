import pytest

from rho_bench.application.frozen_judge_batch import bind, stage, summarize
from rho_bench.application.measurement_v2_formal_rerun import _build_comparison
from rho_bench.common import digest, read, write
from rho_bench.evaluation.measurement.protocol import PROMPT
from rho_bench.orchestration.request_budget import RequestBudget


def test_missing_observation_is_not_zero_invalid(tmp_path):
    e = {
        "family_id": "F1",
        "arm": "Natural-Base",
        "old_validity": "invalid",
        "old_review_disposition": "corrected",
    }
    write(
        tmp_path / "families/F1/runs/Natural-Base/reviewed-assessment.json",
        {"protocol_hash": digest(PROMPT), "review_disposition": "supported"},
    )
    v = _build_comparison([e], [], tmp_path)
    assert v["new"]["invalid_rate"] is None
    assert v["new"]["dispositions"] == {"supported": 1}
    assert v["new"]["observation_unmeasured"] == 1


def test_binding_prevents_mixed_versions(tmp_path):
    bind(tmp_path / "binding.json", {"protocol": "a"})
    with pytest.raises(ValueError, match="binding changed"):
        bind(tmp_path / "binding.json", {"protocol": "b"})
    assert read(tmp_path / "binding.json") == {"protocol": "a"}


def test_recovery_preserves_failure_and_reuses_result(tmp_path):
    calls = []

    def action(p):
        calls.append(p.name)
        if p.name == "attempt-1":
            raise RuntimeError("transport")
        return {"status": "fail", "reason": "Agent failed; valid score"}

    result = stage(tmp_path, "score", action)
    assert result["status"] == "fail"
    assert stage(tmp_path, "score", action) == result
    assert calls == ["attempt-1", "attempt-2"]
    assert (tmp_path / "score/attempt-1/failure.json").exists()
    assert read(tmp_path / "score/selected.json")["attempt"] == 2


def test_200_budget_and_incomplete_denominator(tmp_path):
    assert RequestBudget(200, tmp_path / "budget.json").data["limit"] == 200
    with pytest.raises(ValueError):
        RequestBudget(301, tmp_path / "bad.json")
    s = summarize([{"status": "error"}], 256)
    assert s["planned"] == 256 and s["completed"] == 0 and s["errors"] == 1
    assert s["usable"] == 0
