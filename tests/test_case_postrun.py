import pytest
from test_modular_pipeline import package, ScriptedTransport
from rho_bench.common import digest, read, write
from rho_bench.application.case_postrun import run, validate


def test_actual_runtime_and_post_review_are_distinct_and_not_repeated(package, tmp_path, monkeypatch):
    import rho_bench.runtime.session.runner as runner
    import rho_bench.application.independent_seed_batch as stages

    original = runner.run_once
    monkeypatch.setattr(runner, "run_once", lambda p, o, c: original(p, o, c, ScriptedTransport))
    calls = []

    def post(directory, name, schema, files, payload, validator):
        assert name == "postrun"
        calls.append(name)
        episode = read(files["episode"])
        assert any(e["kind"] == "tool" for e in episode["events"])
        value = {
            "case_quality": "usable",
            "failure_owner": "tested_agent",
            "agent_result": "not_achieved",
            "evidence": "The transcript permits a valid task despite the tested Agent error.",
            "required_repairs": [],
            "citations": [{"file": "manifest", "pointer": "/status", "quote": "completed"}],
        }
        validate(value, files)
        return value

    monkeypatch.setattr(stages, "stage", post)
    write(tmp_path / "package.json", package.model_dump())
    write(tmp_path / "seed.json", {"frozen": "seed"})
    result = run(tmp_path / "package.json", tmp_path / "seed.json", tmp_path / "qa")
    assert result["run_status"] == "completed"
    assert result["review"]["case_quality"] == "usable"
    monkeypatch.setattr(runner, "run_once", lambda *a: pytest.fail("must not repeat actual dialogue"))
    assert run(tmp_path / "package.json", tmp_path / "seed.json", tmp_path / "qa") == result
    reassessed = run(
        tmp_path / "package.json",
        tmp_path / "seed.json",
        tmp_path / "reassessed",
        bounded_recovery=True,
        prior_qa=tmp_path / "qa/result.json",
    )
    assert reassessed["evidence_hashes"]["episode"] == result["evidence_hashes"]["episode"]
    assert reassessed["evidence_hashes"]["simulation-audit"] == result["evidence_hashes"]["simulation-audit"]
    assert calls == ["postrun", "postrun"]
    write(tmp_path / "qa/rollout/episode.json", {"tampered": True})
    with pytest.raises(ValueError, match="evidence changed"):
        run(tmp_path / "package.json", tmp_path / "seed.json", tmp_path / "qa")


def test_case_quality_does_not_collapse_into_simulator_or_agent_failure(tmp_path):
    write(tmp_path / "evidence.json", {"text": "observed"})
    files = {"source": str(tmp_path / "evidence.json")}
    value = {
        "case_quality": "usable",
        "failure_owner": "simulator",
        "trajectory_validity": "invalid",
        "repair_scope": "runtime",
        "agent_result": "unobserved",
        "evidence": "Customer violated the correct card.",
        "required_repairs": ["Repair simulator fidelity"],
        "citations": [{"file": "source", "pointer": "/text", "quote": "observed"}],
    }
    validate(value, files)
    with pytest.raises(ValueError, match="case_design repair"):
        validate({**value, "case_quality": "defective"}, files)
    with pytest.raises(ValueError, match="cannot require case-design"):
        validate({**value, "repair_scope": "case_design"}, files)


def test_recovery_reuses_original_invalid_episode_then_runs_one_valid_retry(package, tmp_path, monkeypatch):
    from rho_bench.application import independent_seed_batch
    from rho_bench.infrastructure.models import runtime_client
    from rho_bench.runtime.session import runner

    class InvalidAuditTransport(ScriptedTransport):
        def structured(self, role, model, prompt, payload, schema, **options):
            if role == "simulation-audit":
                return {
                    "status": "invalid",
                    "reason": "Material customer deviation",
                    "evidence_ids": [payload["dialogue"][0]["id"]],
                }
            return super().structured(role, model, prompt, payload, schema, **options)

    class DispositionTransport(ScriptedTransport):
        def structured(self, role, model, prompt, payload, schema, **options):
            assert role == "simulation-disposition"
            decision = {
                "action": "retry_simulator",
                "reason": "This deviation materially affected the measurement.",
                "material": True,
                "responsibility": "simulator",
                "evidence_ids": [payload["dialogue"][0]["id"]],
            }
            options["extra_validator"](decision)
            return decision

    actual_run = runner.run_once
    calls = []

    def replay(p, output, config, transport=None):
        calls.append(output.name)
        return actual_run(
            p, output, config, InvalidAuditTransport if output.name == "rollout" else ScriptedTransport
        )

    def post(directory, name, schema, files, payload, validator):
        return {
            "case_quality": "usable",
            "failure_owner": "none",
            "agent_result": "not_achieved",
            "evidence": "Observed dialogue and package artifacts are complete.",
            "required_repairs": [],
            "citations": [{"file": "manifest", "pointer": "/status", "quote": "completed"}],
        }

    monkeypatch.setattr(runner, "run_once", replay)
    monkeypatch.setattr(runtime_client, "RuntimeClient", DispositionTransport)
    monkeypatch.setattr(independent_seed_batch, "stage", post)
    write(tmp_path / "package.json", package.model_dump())
    write(tmp_path / "seed.json", {"frozen": "seed"})
    original = tmp_path / "original"
    run(tmp_path / "package.json", tmp_path / "seed.json", original)
    before = digest(read(original / "rollout/episode.json"))
    history = original / "rollout/attempt-1/metadata.json"
    write(history, {"original": True})
    outcome = run(
        tmp_path / "package.json",
        tmp_path / "seed.json",
        tmp_path / "recovered",
        bounded_recovery=True,
        prior_qa=original / "result.json",
    )
    assert calls == ["rollout", "attempt-2"]
    assert read(outcome["evidence_files"]["simulation-audit"])["status"] == "valid"
    recovery = read(outcome["evidence_files"]["recovery"])
    assert recovery["selected_attempt"] == "attempt-2"
    assert len(recovery["attempts"]) == 2
    assert not (tmp_path / "recovered/rollout/attempt-1/attempt-1").exists()
    assert read(history) == {"original": True}
    assert digest(read(original / "rollout/episode.json")) == before
    assert read(original / "rollout/simulation-audit.json")["status"] == "invalid"


@pytest.mark.parametrize(
    ("raw_status", "effective_status"), [("invalid", "valid"), ("invalid", "invalid"), ("unknown", "unknown")]
)
def test_new_closure_protocol_runs_after_raw_audit_was_not_valid(
    package, tmp_path, monkeypatch, raw_status, effective_status
):
    from rho_bench.application.case_postrun import repaired_rollout
    from rho_bench.runtime.session import runner

    source = tmp_path / "old-rollout"
    body = package.model_dump()
    write(source / "case-package.json", body)
    write(
        source / "manifest.json",
        {
            "case_package_hash": package.content_hash,
            "status": "completed",
            "simulation": effective_status,
            "config": {},
        },
    )
    write(source / "simulation-audit.json", {"status": raw_status})
    current = tmp_path / "new-rollout"
    identity = {"seed": "the-original-seed", "package": digest(body)}
    prior = {
        "case_id": package.case_id,
        "identity": identity,
        "evidence_files": {
            name: str(source / filename)
            for name, filename in [
                ("package", "case-package.json"),
                ("manifest", "manifest.json"),
                ("simulation-audit", "simulation-audit.json"),
            ]
        },
    }
    calls = []

    def run_package(candidate, directory, config):
        assert candidate == package and directory == current
        assert config.review_customer_disclosure_and_closure
        calls.append(directory)
        return {"status": "observed-new-execution"}

    monkeypatch.setattr(runner, "run_package", run_package)
    result = repaired_rollout(
        package, current, {"review_customer_disclosure_and_closure": True}, prior, identity
    )
    assert result == {"status": "observed-new-execution"} and calls == [current]
    assert read(source / "simulation-audit.json")["status"] == raw_status
