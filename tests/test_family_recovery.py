"""Recovery keeps immutable work and retries only diagnosed missing execution."""

from copy import deepcopy
import os
from pathlib import Path
import subprocess
import sys

import pytest

from rho_bench.application import independent_seed_batch as batch
from rho_bench.application.family_recovery import (
    RecoveryBlocked,
    ReuseContext,
    diagnose,
    file_hash,
    recover_family,
)
from rho_bench.common import digest, read, write

SCHEMA = {
    "type": "object",
    "properties": {"completed": {"type": "string"}},
    "required": ["completed"],
    "additionalProperties": False,
}


def submitted(folder, files, payload, value, name="author"):
    folder.mkdir(parents=True)
    spec = {
        "stage": name,
        "model": batch.MODEL,
        "schema": str(folder.parent / (name + ".schema.json")),
        "files": files,
        "input": payload,
    }
    write(spec["schema"], SCHEMA)
    write(folder / "spec.json", spec)
    write(
        folder / "inputs.json",
        {
            "payload": payload,
            "documents": {
                key: {"content": Path(path).read_text(), "sha256": file_hash(path)}
                for key, path in files.items()
            },
        },
    )
    (folder / "system.md").write_bytes((batch.PROMPTS / f"independent-{name}.md").read_bytes())
    write(folder / "artifact.json", value)
    write(
        folder / "status.json",
        {"status": "submitted", "artifact_file_hash": file_hash(folder / "artifact.json")},
    )


def test_reuses_four_authors_and_executes_only_failed_fifth_in_fresh_directory(tmp_path, monkeypatch):
    source, target = tmp_path / "source", tmp_path / "attempt-1"
    doc = tmp_path / "seed.json"
    write(doc, {"fact": "frozen"})
    files = {"seed": str(doc)}
    for arm in "ABCD":
        submitted(source / arm / "author", files, {"arm": arm}, {"completed": arm})
    write(source / "E/author/status.json", {"status": "failed", "failure_kind": "stage_timeout"})
    before = {str(p): p.read_bytes() for p in source.rglob("*") if p.is_file()}
    calls = []

    def execute(directory, name, schema, files, payload, validator):
        calls.append(payload["arm"])
        # A real child process writes the missing stage; old model transport is not reused.
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import json,pathlib,sys; p=pathlib.Path(sys.argv[1]); p.mkdir(parents=True); "
                '(p/"artifact.json").write_text(json.dumps({"completed":sys.argv[2]}))',
                str(directory / name),
                payload["arm"],
            ],
            check=True,
        )
        return read(directory / name / "artifact.json")

    monkeypatch.setattr(batch, "stage", execute)
    context = ReuseContext(source, target)
    assert diagnose(source)[0]["mechanism"] == "stage_timeout"
    for arm in "ABCDE":
        assert context.stage(target / arm, "author", SCHEMA, files, {"arm": arm}) == {"completed": arm}
    assert calls == ["E"]
    assert all(Path(path).read_bytes() == data for path, data in before.items())
    assert not list(target.rglob("events.jsonl"))
    # Reused artifacts retain a chain to the original, without copying the old conversation.
    second = ReuseContext(target, tmp_path / "attempt-2")
    assert second.stage(tmp_path / "attempt-2/A", "author", SCHEMA, files, {"arm": "A"}) == {"completed": "A"}
    assert calls == ["E"]


@pytest.mark.parametrize("change", ["payload", "document", "artifact", "prompt", "model", "schema"])
def test_reuse_rejects_changed_inputs_or_artifact(tmp_path, change):
    source = tmp_path / "source"
    doc = tmp_path / "seed.json"
    write(doc, {"fact": 1})
    files, payload = {"seed": str(doc)}, {"arm": "A"}
    submitted(source / "author", files, payload, {"completed": "A"})
    schema = deepcopy(SCHEMA)
    if change == "payload":
        payload = {"arm": "B"}
    if change == "document":
        write(doc, {"fact": 2})
    if change == "artifact":
        write(source / "author/artifact.json", {"completed": "tampered"})
    if change == "prompt":
        (source / "author/system.md").write_text("different prompt")
    if change == "model":
        spec = read(source / "author/spec.json")
        spec["model"] = "another-model"
        write(source / "author/spec.json", spec)
    if change == "schema":
        schema["properties"]["completed"]["minLength"] = 1
    with pytest.raises(RecoveryBlocked):
        ReuseContext(source, tmp_path / "target").stage(tmp_path / "target", "author", schema, files, payload)
    assert not (tmp_path / "target/author").exists()


def test_live_stage_semantic_failure_and_completed_verdict_are_not_retried(tmp_path):
    write(tmp_path / "author/status.json", {"status": "running", "pid": os.getpid()})
    with pytest.raises(RecoveryBlocked, match="still running"):
        diagnose(tmp_path)
    write(tmp_path / "author/status.json", {"status": "failed", "error": "semantic defect"})
    with pytest.raises(RecoveryBlocked, match="needs diagnosis"):
        diagnose(tmp_path)
    write(tmp_path / "result.json", {"accepted": False})
    with pytest.raises(RecoveryBlocked, match="immutable"):
        diagnose(tmp_path)


def test_recovery_stops_after_two_attempts_and_does_not_reset_budget(tmp_path, monkeypatch):
    origin = tmp_path / "batch/coding/F"
    write(origin / "author/status.json", {"status": "failed", "failure_kind": "stage_timeout"})
    seed, template = tmp_path / "seed.json", tmp_path / "template.json"
    write(seed, {"frozen": True})
    write(template, {"template": True})
    seen = []

    def fail(seed, template, directory, recovery):
        seen.append(directory)
        write(directory / "author/status.json", {"status": "failed", "failure_kind": "stage_timeout"})
        raise subprocess.CalledProcessError(1, ["stage"])

    monkeypatch.setattr(batch, "generate", fail)
    with pytest.raises(RecoveryBlocked, match="budget exhausted"):
        recover_family(seed, template, origin)
    assert len(seen) == 2 and len(set(seen)) == 2
    with pytest.raises(RecoveryBlocked, match="budget exhausted"):
        recover_family(seed, template, origin)
    assert len(seen) == 2
    assert read(origin / "author/status.json")["failure_kind"] == "stage_timeout"


def test_recovery_retains_completed_negative_verdict(tmp_path, monkeypatch):
    origin = tmp_path / "batch/coding/F"
    write(origin / "result.json", {"accepted": False})
    seed, template = tmp_path / "seed.json", tmp_path / "template.json"
    write(seed, {})
    write(template, {})
    monkeypatch.setattr(batch, "generate", lambda *a, **kw: pytest.fail("must not reroll verdict"))
    assert recover_family(seed, template, origin) is False
    assert not (origin / "recovery-index.json").exists()


def test_missing_later_stage_reaches_older_success_across_attempts(tmp_path):
    origin, previous, target = (tmp_path / name for name in ("origin", "previous", "target"))
    doc = tmp_path / "seed.json"
    write(doc, {})
    submitted(origin / "A/author", {"seed": str(doc)}, {}, {"completed": "A"})
    write(previous / "recovery-source.json", {"source": str(origin)})
    (previous / "A").mkdir()  # Previous repair stopped before creating this author stage.
    context = ReuseContext(previous, target)
    assert context.stage(target / "A", "author", SCHEMA, {"seed": str(doc)}, {}) == {"completed": "A"}


def test_unknown_python_failure_does_not_get_blind_retries(tmp_path, monkeypatch):
    origin = tmp_path / "batch/coding/F"
    write(origin / "author/status.json", {"status": "failed", "failure_kind": "stage_timeout"})
    seed, template = tmp_path / "seed.json", tmp_path / "template.json"
    write(seed, {})
    write(template, {})
    calls = []

    def fail(seed, template, directory, recovery):
        calls.append(directory)
        write(directory / "fixture/artifact.json", {})
        raise ValueError("unresolved customer semantics")

    monkeypatch.setattr(batch, "generate", fail)
    with pytest.raises(ValueError, match="unresolved"):
        recover_family(seed, template, origin)
    with pytest.raises(RecoveryBlocked, match="requires diagnosis"):
        recover_family(seed, template, origin)
    assert len(calls) == 1


def test_http_diagnosis_uses_last_request_not_stale_errors(tmp_path):
    import json

    stage = tmp_path / "author"
    write(stage / "status.json", {"status": "failed", "error": "upstream error"})
    events = [
        {"type": "http_request_start", "request_id": 1},
        {"type": "http_response_headers", "request_id": 1, "status": 503},
    ]
    (stage / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    assert diagnose(tmp_path)[0]["http_status"] == 503
    events += [
        {"type": "http_request_start", "request_id": 2},
        {"type": "http_response_headers", "request_id": 2, "status": 200},
    ]
    (stage / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    with pytest.raises(RecoveryBlocked, match="needs diagnosis"):
        diagnose(tmp_path)


def test_legacy_view_without_input_checkpoint_is_preserved(tmp_path):
    write(tmp_path / "source/A/views/case-package.json", {"old": "completed"})
    with pytest.raises(RecoveryBlocked, match="checkpoint migration required"):
        ReuseContext(tmp_path / "source", tmp_path / "target").view(tmp_path / "target/A", {})
    assert not (tmp_path / "target").exists()


def test_deferred_canonical_recovery_preserves_mode_and_stops_before_acceptance(tmp_path, monkeypatch):
    origin = tmp_path / "batch/coding/F"
    write(origin / "generation-mode.json", {"design_mode": "canonical", "defer_review": True})
    write(origin / "Known-Need/patch/status.json", {"status": "failed", "failure_kind": "stage_timeout"})
    seed, template = tmp_path / "seed.json", tmp_path / "template.json"
    write(seed, {})
    write(template, {})
    calls = []

    def generate(seed, template, directory, recovery, **options):
        calls.append(options)
        write(directory / "generation-complete.json", {"packages": {}, "seed_hash": digest({})})
        return True

    monkeypatch.setattr(batch, "generate", generate)
    assert recover_family(seed, template, origin, design_mode="canonical", defer_review=True)
    assert calls == [{"design_mode": "canonical", "defer_review": True}]
    assert recover_family(seed, template, origin, design_mode="canonical", defer_review=True)
    assert len(calls) == 1
    with pytest.raises(RecoveryBlocked, match="generation mode"):
        recover_family(seed, template, origin, design_mode="independent", defer_review=True)


def test_structured_transport_failure_is_recoverable_but_stale_events_are_not(tmp_path):
    import json
    from rho_bench.application.family_recovery import transient_http_failure

    path = tmp_path / "events.jsonl"
    events = [
        {"type": "http_request_start", "request_id": 1},
        {"type": "http_request_failed", "request_id": 1, "cause_code": "ECONNRESET"},
    ]
    path.write_text("\n".join(json.dumps(e) for e in events))
    assert transient_http_failure(tmp_path)["mechanism"] == "connection_failure"
    events.extend(
        [
            {"type": "http_request_start", "request_id": 2},
            {"type": "http_response_headers", "request_id": 2, "status": 200},
        ]
    )
    path.write_text("\n".join(json.dumps(e) for e in events))
    assert transient_http_failure(tmp_path) is None


def test_no_submission_is_not_silently_reclassified_as_transport(tmp_path):
    from rho_bench.application.family_recovery import diagnose, RecoveryBlocked

    write(
        tmp_path / "author/status.json",
        {"status": "failed", "error": "Agent ended without a submitted artifact"},
    )
    with pytest.raises(RecoveryBlocked, match="needs diagnosis"):
        diagnose(tmp_path)


def test_failed_stage_recovers_settled_context_without_replaying_completed_reads(tmp_path, monkeypatch):
    import json
    from rho_bench.application.family_recovery import ReuseContext

    source = tmp_path / "source"
    target = tmp_path / "target"
    doc = tmp_path / "seed.json"
    write(doc, {"fact": "frozen"})
    schema = deepcopy(SCHEMA)
    files = {"seed": str(doc)}
    payload = {"arm": "A"}
    submitted(source / "author", files, payload, {"completed": "yes"})
    stage_dir = source / "author"
    error = "Request aborted"
    write(stage_dir / "status.json", {"status": "failed", "failure_kind": "stage_timeout", "error": error})
    messages = [
        {"role": "user", "content": "original task"},
        {
            "role": "assistant",
            "stopReason": "toolUse",
            "content": [
                {"type": "toolCall", "id": "read-1", "name": "read_document", "arguments": {"name": "source"}}
            ],
        },
        {
            "role": "toolResult",
            "toolCallId": "read-1",
            "content": [{"type": "text", "text": "verified source"}],
        },
        {"role": "assistant", "stopReason": "aborted", "errorMessage": error, "content": []},
    ]
    (stage_dir / "events.jsonl").write_text(
        "\n".join(json.dumps({"type": "message_end", "message": m}) for m in messages)
    )
    calls = []

    def resumed(*args, **kwargs):
        calls.append(kwargs)
        return {"completed": "yes"}

    monkeypatch.setattr(batch, "stage", resumed)
    assert ReuseContext(source, target).stage(target, "author", schema, files, payload) == {
        "completed": "yes"
    }
    assert calls == [{"resume_failed_response": stage_dir}]
    assert read(target / "author.recovery-decision.json")["resume_completed_prefix"] is True


def test_python_view_transport_error_has_explicit_recovery_evidence(tmp_path):
    write(tmp_path / "generation-failure.json", {"error_type": "ModelTransportError"})
    error = tmp_path / "Natural-Base/views/calls/0001-customer.attempt2.error.json"
    write(error, {"request_sha256": "frozen", "status": 503})
    write(
        error.parent / "terminal-transport-failure.json",
        {
            "request_sha256": "frozen",
            "evidence": str(error),
            "mechanism": "http_service_failure",
            "retryable": True,
        },
    )
    assert diagnose(tmp_path)[0]["mechanism"] == "http_service_failure"
    write(error, {"request_sha256": "changed", "status": 503})
    with pytest.raises(RecoveryBlocked, match="hash mismatch"):
        diagnose(tmp_path)
