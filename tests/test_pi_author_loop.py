import importlib.util
from pathlib import Path
import pytest
from jsonschema import Draft202012Validator

from rho_bench.production.author import loop as m


def author(decision="deliver", **kw):
    return dict(
        decision=decision,
        reason="evidence-bound decision",
        evidence=["seed"],
        self_check="checked",
        change_summary="none",
        adjudications=[],
        artifact={"date": "2026-10-21"},
        **kw,
    )


def test_review_issues_do_not_veto_author():
    a = author()
    a["adjudications"] = [
        {"finding_id": "F1", "decision": "reject", "reason": "contradicts source", "evidence": ["source"]}
    ]
    assert m.outcome(a, {"verdict": "issues"}, m.sha(a["artifact"])) == "author_delivered_with_disagreement"


def test_author_may_deliver_revision_without_claiming_review_pass():
    assert (
        m.outcome(author(), {"verdict": "no_blockers"}, m.sha({"date": "2026-10-14"}))
        == "author_delivered_revision_unreviewed"
    )


def test_missing_or_duplicate_adjudications_rejected():
    schema = m.owner_schema({"type": "object"})
    with pytest.raises(ValueError):
        m.validate_owner(author(), schema, [{"id": "F1"}])


def test_refusal_requires_evidence_and_is_not_delivery():
    a = author("reject")
    a["artifact"] = None
    assert m.outcome(a, {}, None) == "seed_rejected"
    a["evidence"] = []
    with pytest.raises(ValueError):
        m.validate_owner(a, m.owner_schema({"type": "object"}), [])


def test_nested_schema_refs_preserved():
    schema = m.owner_schema(
        {
            "type": "object",
            "properties": {"date": {"$ref": "#/$defs/Date"}},
            "required": ["date"],
            "$defs": {"Date": {"type": "string"}},
        }
    )
    Draft202012Validator(schema).validate(author())
    a = author()
    a["artifact"]["date"] = 12
    with pytest.raises(Exception):
        Draft202012Validator(schema).validate(a)


def test_refused_seed_never_calls_author(tmp_path):
    calls = []

    def fake(path):
        s = m.read(path)
        calls.append(s["stage"])
        p = Path(s["output"])
        p.mkdir()
        m.write(p / "status.json", {"status": "submitted"})
        m.write(
            p / "artifact.json",
            {
                "status": "infeasible",
                "reason": "contradiction",
                "evidence": ["seed/a", "seed/b"],
                "pending_conditions": [],
            },
        )

    result = m.run(
        {"task": "test", "seed": {}, "artifact_schema": {"type": "object"}}, tmp_path / "run", fake
    )
    assert result["status"] == "seed_rejected" and calls == ["seed"]
    with pytest.raises(FileExistsError):
        m.run({}, tmp_path / "run", fake)


@pytest.mark.parametrize(
    "decision,expected", [("deliver", "author_delivered_with_disagreement"), ("reject", "seed_rejected")]
)
def test_full_loop_keeps_context_and_author_decision(tmp_path, decision, expected):
    calls = []

    def fake(path):
        s = m.read(path)
        calls.append(s)
        p = Path(s["output"])
        p.mkdir()
        if s["stage"] == "seed":
            value = {
                "status": "potential",
                "reason": "possible",
                "evidence": ["seed"],
                "pending_conditions": [],
            }
        elif s["stage"] == "review":
            assert "messages" not in s["input"]
            value = {
                "verdict": "issues",
                "summary": "disagreement",
                "findings": [
                    {
                        "id": "F1",
                        "severity": "blocking",
                        "paths": ["artifact/date"],
                        "reason": "review claim",
                        "evidence": ["seed"],
                        "suggestion": "change",
                    }
                ],
            }
        else:
            value = author("review" if "continuation" not in s else decision)
            if "continuation" in s:
                assert s["input"] == calls[1]["input"]
                assert s["continuation"]["directory"] == calls[1]["output"]
                assert s["continuation"]["feedback"]["review"]["findings"][0]["id"] == "F1"
                value["adjudications"] = [
                    {
                        "finding_id": "F1",
                        "decision": "reject",
                        "reason": "source contradicts suggestion",
                        "evidence": ["seed"],
                    }
                ]
            m.write(p / "conversation-hash.json", {"sha256": "fixture"})
        m.write(p / "status.json", {"status": "submitted"})
        m.write(p / "artifact.json", value)

    result = m.run(
        {
            "task": "test",
            "seed": {},
            "artifact_schema": {"type": "object"},
            "author_request_delivery": "nonstream",
        },
        tmp_path / "run",
        fake,
    )
    assert result["status"] == expected
    assert len(calls) == 4
    assert [s.get("request_delivery") for s in calls] == [None, "nonstream", None, "nonstream"]
    assert (tmp_path / "run" / "delivery.json").exists() == (decision == "deliver")
    assert result["runtime_performed"] is False


def test_known_historical_adjudications_are_allowed():
    a = author()
    a["adjudications"] = [
        {"finding_id": key, "decision": "accept", "reason": "fixed", "evidence": ["seed"]}
        for key in ["old", "new"]
    ]
    schema = m.owner_schema({"type": "object"})
    m.validate_owner(a, schema, [{"id": "new"}], [{"id": "old"}])
    with pytest.raises(ValueError):
        m.validate_owner(a, schema, [{"id": "new"}])


def test_final_submission_must_complete_decisions_before_tool_terminates():
    from rho_bench.production.review.contract import validate_owner_contract

    a = author("review")
    with pytest.raises(ValueError, match="Missing decisions for findings: F1"):
        validate_owner_contract(a, [{"id": "F1"}], final_required=True)
    a["decision"] = "deliver"
    a["adjudications"] = [
        {
            "finding_id": "F1",
            "decision": "reject",
            "reason": "source contradicts review",
            "evidence": ["source"],
        }
    ]
    validate_owner_contract(a, [{"id": "F1"}], final_required=True)


def test_submission_recovery_reuses_author_context_and_completed_review(tmp_path):
    calls = []

    def fake(path):
        s = m.read(path)
        calls.append(s)
        d = Path(s["output"])
        d.mkdir()
        if s["stage"] == "seed":
            v = {"status": "potential", "reason": "possible", "evidence": ["seed"], "pending_conditions": []}
        elif s["stage"] == "review":
            v = {
                "verdict": "issues",
                "summary": "check",
                "findings": [
                    {
                        "id": "F1",
                        "severity": "suggestion",
                        "paths": ["date"],
                        "reason": "check",
                        "evidence": ["source"],
                        "suggestion": "verify",
                    }
                ],
            }
        else:
            v = author("review")
            if d.name == "owner-recovery":
                assert s["continuation"]["directory"] == str(tmp_path / "prior/owner-1")
                assert s["input"] == m.read(tmp_path / "prior/owner-0.spec.json")["input"]
                v["decision"] = "deliver"
                v["adjudications"] = [
                    {
                        "finding_id": "F1",
                        "decision": "reject",
                        "reason": "already correct",
                        "evidence": ["source"],
                    }
                ]
            m.write(d / "conversation-hash.json", {"sha256": "fixture"})
        m.write(d / "artifact.json", v)
        m.write(d / "status.json", {"status": "submitted"})

    job = {"task": "test", "seed": {}, "artifact_schema": {"type": "object"}}
    with pytest.raises(ValueError, match="Missing decisions"):
        m.run(job, tmp_path / "prior", fake)
    old = (tmp_path / "prior/result.json").read_bytes()
    calls.clear()
    result = m.run({**job, "resume_author_from": str(tmp_path / "prior")}, tmp_path / "recovered", fake)
    assert [s["stage"] for s in calls] == ["case-owner"]
    assert result["status"] == "author_delivered_with_disagreement"
    assert (tmp_path / "prior/result.json").read_bytes() == old
    assert (tmp_path / "recovered/delivery.json").exists()


@pytest.mark.parametrize("changed_input", [False, True])
def test_runtime_recovery_resumes_latest_author_without_owner_zero(tmp_path, changed_input):
    prior = tmp_path / "prior-recovery"
    checkpoint = prior / "owner-runtime-1"
    checkpoint.mkdir(parents=True)
    job = {
        "task": "frozen task",
        "seed": {"id": "case"},
        "artifact_schema": {"type": "object"},
        "runtime_validation": {},
    }
    # Runtime validation must be configured, but the injected runtime needs no API.
    job["runtime_validation"] = {"model": "gpt-6-sol"}
    original_input = {
        "task": "wrong" if changed_input else job["task"],
        "seed": job["seed"],
        "feasibility": {"status": "potential"},
    }
    m.write(prior / "job.json", job)
    m.write(prior / "result.json", {"status": "runtime_validation_needs_attention", "reviews": []})
    m.write(prior / "owner-runtime-1.spec.json", {"input": original_input})
    m.write(checkpoint / "artifact.json", author())
    m.write(checkpoint / "conversation-hash.json", {"sha256": "latest-context"})
    calls = []

    def execute(path):
        s = m.read(path)
        calls.append(s)
        target = Path(s["output"])
        target.mkdir()
        if s["stage"] == "runtime-review":
            value = {"verdict": "no_blockers", "summary": "valid", "findings": []}
        else:
            assert s["input"] == original_input
            assert s["continuation"]["directory"] == str(checkpoint)
            assert s["continuation"]["checkpoint_hash"] == "latest-context"
            value = author()
        m.write(target / "artifact.json", value)
        m.write(target / "status.json", {"status": "submitted"})

    def runtime(candidate, current_job, directory):
        directory.mkdir()
        return {"status": "completed", "eligible": True}

    if changed_input:
        with pytest.raises(ValueError, match="checkpoint input differs"):
            m.run({**job, "resume_runtime_from": str(prior)}, tmp_path / "next", execute, runtime)
        assert not calls
    else:
        result = m.run({**job, "resume_runtime_from": str(prior)}, tmp_path / "next", execute, runtime)
        assert result["status"] == "runtime_validated"
        assert [s["stage"] for s in calls] == ["runtime-review", "case-owner"]


def test_second_review_is_never_scheduled_even_if_requested(tmp_path):
    calls = []

    def fake(path):
        s = m.read(path)
        calls.append(s["stage"])
        d = Path(s["output"])
        d.mkdir()
        if s["stage"] == "seed":
            v = {"status": "potential", "reason": "possible", "evidence": ["seed"], "pending_conditions": []}
        elif s["stage"] == "review":
            v = {"verdict": "no_blockers", "summary": "ok", "findings": []}
        else:
            v = author("review")
            m.write(d / "conversation-hash.json", {"sha256": "fixture"})
            if "continuation" in s:
                assert s["continuation"]["feedback"]["final_decision_required"] is True
        m.write(d / "status.json", {"status": "submitted"})
        m.write(d / "artifact.json", v)

    result = m.run(
        {"task": "test", "seed": {}, "artifact_schema": {"type": "object"}, "max_reviews": 5},
        tmp_path / "run",
        fake,
    )
    assert calls == ["seed", "case-owner", "review", "case-owner"]
    assert result["status"] == "incomplete_review_limit"
    assert not (tmp_path / "run/delivery.json").exists()


@pytest.mark.parametrize(
    "mode,expected,runs,budget",
    [
        ("agent_fail", "runtime_validated", 1, 2),
        ("invalid_simulation", "runtime_validation_needs_attention", 1, 2),
        ("repair", "runtime_validated", 2, 2),
        ("always_change", "runtime_revision_unvalidated", 2, 2),
        ("always_change", "runtime_revision_unvalidated", 1, 1),
    ],
)
def test_runtime_gate_persists_versioned_evidence(tmp_path, mode, expected, runs, budget):
    calls = []
    probes = []

    def stage(path):
        s = m.read(path)
        calls.append(s)
        d = Path(s["output"])
        d.mkdir()
        if s["stage"] == "seed":
            v = {"status": "potential", "reason": "possible", "evidence": ["seed"], "pending_conditions": []}
        elif s["stage"] in ("review", "runtime-review"):
            v = {"verdict": "no_blockers", "summary": "no case defect", "findings": []}
            if s["stage"] == "runtime-review":
                assert s["input"]["runtime_evidence"]["manifest"]["agent_result"] == "fail"
        else:
            v = author()
            if "owner-runtime" in d.name:
                assert "runtime_evidence" in s["continuation"]["feedback"]
                assert s["continuation"]["feedback"]["remaining_runtime_revisions"] == budget - len(probes)
                if len(probes) == budget:
                    assert "没有剩余修订重跑额度" in s["continuation"]["feedback"]["instruction"]
                previous = m.read(Path(s["continuation"]["directory"]) / "artifact.json")
                v["artifact"] = previous["artifact"]
                if mode == "always_change" or (mode == "repair" and d.name.endswith("-1")):
                    v["artifact"] = {"date": v["artifact"]["date"] + "-repaired"}
            m.write(d / "conversation-hash.json", {"sha256": "fixture"})
        m.write(d / "artifact.json", v)
        m.write(d / "status.json", {"status": "submitted"})

    def runtime(candidate, job, directory):
        directory.mkdir()
        probes.append(candidate)
        m.write(directory / "episode.json", {"events": [{"id": "E1", "content": "wrong answer"}]})
        return {"status": "completed", "eligible": mode != "invalid_simulation", "agent_result": "fail"}

    out = tmp_path / "run"
    result = m.run(
        {
            "task": "test",
            "seed": {},
            "artifact_schema": {"type": "object"},
            "runtime_validation": {"model": "test", "max_attempts": budget},
        },
        out,
        stage,
        runtime,
    )
    assert result["status"] == expected
    assert len(probes) == runs
    assert (out / "validated-delivery.json").exists() == (expected == "runtime_validated")
    assert result["full_pipeline_complete"] == (expected == "runtime_validated")
    assert m.read(out / "result.json") == result
    assert result["runtime_attempts"][-1]["artifact_hash"] == m.sha(probes[-1])
