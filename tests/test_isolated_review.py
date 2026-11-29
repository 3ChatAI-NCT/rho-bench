"""Scoped reviewer sees only its arm; aggregation preserves evidence and failures."""

from pathlib import Path
from typing import ClassVar

import pytest
from test_initiative_pipeline import InitiativeTransport, initiative  # noqa: F401
from test_modular_pipeline import package  # noqa: F401

from rho_bench.application.initiative import review_suite_isolated, run_many
from rho_bench.common import digest, read, write


class ScopedTransport(InitiativeTransport):
    scopes: ClassVar[list] = []
    fail_arm = None

    def structured(self, role, model, prompt, payload, schema, **kwargs):
        if role == "initiative-post-review":
            arms = payload["selected_arms"]
            type(self).scopes.append(arms)
            assert len(arms) == 1
            assert list(payload["evidence"]) == arms
            assert [row["arm"] for row in payload["run"]["rows"]] == arms
            assert list(payload["episode_evidence_ids_by_arm"]) == arms
            if arms[0] == type(self).fail_arm:
                raise RuntimeError("Scoped provider failure fixture")
        return super().structured(role, model, prompt, payload, schema, **kwargs)


@pytest.fixture
def completed(initiative):  # noqa: F811
    ScopedTransport.scopes = []
    ScopedTransport.fail_arm = None
    run_many([initiative], client_factory=InitiativeTransport)
    return initiative


def test_all_arms_are_isolated_and_hashes_preserved(completed):
    root = completed / "runs/smoke-1"
    run = read(root / "run.json")
    original = (root / "run.json").read_bytes()
    result = review_suite_isolated(completed, client_factory=ScopedTransport)
    assert result["status"] == "accepted"
    assert len(ScopedTransport.scopes) == 4
    assert {s[0] for s in ScopedTransport.scopes} == set(result["reviewed_arms"])
    assert result["run_hash"] == digest(run)
    assert (root / "run.json").read_bytes() == original
    for arm in result["reviewed_arms"]:
        path = root / ("scoped-review-1-" + arm) / "review.json"
        assert read(path)["reviewed_arms"] == [arm]
        assert result["aggregation"]["arm_reviews"][arm]["hash"] == digest(read(path))
    assert review_suite_isolated(completed, client_factory=ScopedTransport) == result
    assert len(ScopedTransport.scopes) == 4


def test_one_failed_call_is_unknown_without_repeating_other_arms(completed):
    ScopedTransport.fail_arm = "Known-Need"
    result = review_suite_isolated(completed, client_factory=ScopedTransport)
    assert result["status"] == "needs_revision"
    by_arm = {r["arm"]: r for r in result["variants"]}
    assert by_arm["Known-Need"]["status"] == "unknown"
    assert all(r["status"] == "valid" for arm, r in by_arm.items() if arm != "Known-Need")
    assert result["aggregation"]["arm_reviews"]["Known-Need"]["error"]["error_type"] == "RuntimeError"
    ScopedTransport.fail_arm = None
    assert review_suite_isolated(completed, client_factory=ScopedTransport) == result
    assert len(ScopedTransport.scopes) == 4
    assert (completed / "runs/smoke-1/isolated-review-1/failures/Known-Need.json").exists()


def test_resume_durable_arm_and_leave_interrupted_call_unknown(completed):
    root = completed / "runs/smoke-1"
    result = review_suite_isolated(completed, client_factory=ScopedTransport)
    (root / "review-1/review.json").unlink()
    (root / "review-1").rmdir()
    # Completed response exists before aggregate checkpoint: reuse it.
    (root / "isolated-review-1/arms/Natural-Base.json").unlink()
    # Another call started but has no durable response: don't issue it again.
    (root / "isolated-review-1/arms/Known-Need.json").unlink()
    (root / "scoped-review-1-Known-Need/review.json").unlink()
    resumed = review_suite_isolated(completed, client_factory=ScopedTransport)
    by_arm = {r["arm"]: r for r in resumed["variants"]}
    assert by_arm["Natural-Base"]["status"] == "valid"
    assert by_arm["Known-Need"]["status"] == "unknown"
    assert len(ScopedTransport.scopes) == 4
    assert result["run_hash"] == resumed["run_hash"]


def test_changed_evidence_or_scope_cache_is_rejected(completed):
    result = review_suite_isolated(completed, client_factory=ScopedTransport)
    path = Path(result["aggregation"]["arm_reviews"]["Known-Need"]["path"])
    altered = read(path)
    altered["variants"][0]["arm"] = "Natural-Base"
    write(path, altered)
    with pytest.raises(ValueError, match="another condition"):
        review_suite_isolated(completed, client_factory=ScopedTransport)
    assert len(ScopedTransport.scopes) == 4


def test_changed_episode_does_not_reuse_cached_review(completed):
    review_suite_isolated(completed, client_factory=ScopedTransport)
    run = read(completed / "runs/smoke-1/run.json")
    path = Path(run["rows"][0]["runtime_directory"]) / "episode.json"
    episode = read(path)
    episode["events"][0]["content"] = "Altered evidence"
    write(path, episode)
    with pytest.raises(ValueError, match="episode hash mismatch"):
        review_suite_isolated(completed, client_factory=ScopedTransport)
    assert len(ScopedTransport.scopes) == 4


def test_recovered_simulation_audit_is_scoped_and_hash_bound(completed):
    root = completed / "runs/smoke-1"
    run = read(root / "run.json")
    row = next(row for row in run["rows"] if row["arm"] == "Known-Need")
    runtime = Path(row["runtime_directory"])
    assessment = root / "recovered-assessment"
    for name in ("judge", "state-checks"):
        write(assessment / (name + ".json"), read(runtime / (name + ".json")))
    recovered_audit = {
        "status": "valid",
        "evidence_ids": ["E0002"],
        "reason": "Recovered audit on the same frozen dialogue",
    }
    write(assessment / "simulation-audit.json", recovered_audit)
    write(assessment / "provenance.json", {"source_episode_hash": row["episode_hash"], "new_dialogue": False})
    (runtime / "simulation-audit.json").unlink()
    row["assessment_directory"] = str(assessment)
    write(root / "run.json", run)
    captured = []

    class RecoveryTransport(ScopedTransport):
        def structured(self, role, model, prompt, payload, schema, **kwargs):
            if role == "initiative-post-review" and payload["selected_arms"] == ["Known-Need"]:
                captured.append(payload["evidence"]["Known-Need"]["simulation-audit"])
            return super().structured(role, model, prompt, payload, schema, **kwargs)

    result = review_suite_isolated(completed, client_factory=RecoveryTransport)
    assert result["status"] == "accepted" and captured == [recovered_audit]
    context = read(root / "isolated-review-1/context.json")
    assert context["evidence_hashes"]["Known-Need"]["simulation-audit"] is None
    assert context["evidence_hashes"]["Known-Need"]["assessment"]["simulation-audit"] == digest(
        recovered_audit
    )
    changed = {**recovered_audit, "status": "invalid"}
    write(assessment / "simulation-audit.json", changed)
    with pytest.raises(ValueError, match="input/protocol changed"):
        review_suite_isolated(completed, client_factory=RecoveryTransport)
    assert captured == [recovered_audit]
