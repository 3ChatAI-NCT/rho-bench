import json
from pathlib import Path
import pytest
from rho_bench.common import read, write
from rho_bench.production.family.direct_stage import generate_direct, evidence_packet


def spec(tmp_path):
    write(
        tmp_path / "schema.json",
        {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
    )
    (tmp_path / "prompt.md").write_text("Preserve frozen facts")
    write(
        tmp_path / "cited.json",
        {"id": "SCENE-DOC-1", "blocks": [{"location": "line:1", "text": "exact source"}]},
    )
    write(
        tmp_path / "other.json",
        {"id": "SCENE-DOC-2", "blocks": [{"location": "line:1", "text": "other source"}]},
    )
    return {
        "stage": "measurement",
        "model": "test",
        "output": str(tmp_path / "measurement"),
        "schema": str(tmp_path / "schema.json"),
        "prompt": str(tmp_path / "prompt.md"),
        "request_timeout_seconds": 10,
        "files": {"SCENE-DOC-1": str(tmp_path / "cited.json"), "SCENE-DOC-2": str(tmp_path / "other.json")},
        "input": {"source_evidence": [{"document_id": "SCENE-DOC-1"}]},
    }


def scripted(responses):
    class Client:
        def __init__(self, *args, **kwargs):
            self.responses = iter(responses)

        def call(self, *args, **kwargs):
            return {"role": "assistant", "content": json.dumps(next(self.responses))}

    return Client


def test_explicit_sources_and_missing_material_are_not_silently_equated(tmp_path):
    packet = evidence_packet(spec(tmp_path))
    assert set(packet["documents"]) == {"SCENE-DOC-1"}
    assert "SCENE-DOC-2" in packet["other_available_documents"]
    assert packet["documents"]["SCENE-DOC-1"]["blocks"][0]["text"] == "exact source"


def test_direct_output_is_validated_and_can_be_reused(tmp_path):
    s = spec(tmp_path)
    value = generate_direct(
        s, scripted([{"decision": "deliver", "artifact": {"value": "yes"}, "missing_evidence": []}])
    )
    assert value == {"value": "yes"}
    assert read(tmp_path / "measurement/status.json")["status"] == "submitted"
    assert read(tmp_path / "measurement/inputs.json")["payload"] == s["input"]


def test_invalid_output_gets_one_repair_then_agentic_fallback(tmp_path):
    s = spec(tmp_path)
    bad = {"decision": "deliver", "artifact": {"value": 9}, "missing_evidence": []}
    assert generate_direct(s, scripted([bad, bad])) is None
    assert len(list((tmp_path / "measurement-direct").glob("validation-*.json"))) == 2
    assert not (tmp_path / "measurement/artifact.json").exists()
    assert read(tmp_path / "measurement-direct/route.json")["executor"] == "pi"


def test_missing_evidence_routes_without_inventing_artifact(tmp_path):
    assert (
        generate_direct(
            spec(tmp_path),
            scripted(
                [
                    {
                        "decision": "needs_evidence",
                        "artifact": None,
                        "missing_evidence": ["SCENE-DOC-2 authorization applicability"],
                    }
                ]
            ),
        )
        is None
    )
    assert not (tmp_path / "measurement/artifact.json").exists()


def test_replay_validation_does_not_claim_pi_fallback_directory(tmp_path, monkeypatch):
    from rho_bench.production import submission

    s = spec(tmp_path)

    def fail_after_replay(spec, value):
        write(Path(spec["output"]) / "reference-replays/evidence.json", {"failed": "preserve"})
        raise ValueError("Reference path invalid")

    monkeypatch.setattr(submission, "check", fail_after_replay)
    candidate = {"decision": "deliver", "artifact": {"value": "yes"}, "missing_evidence": []}
    assert generate_direct(s, scripted([candidate, candidate])) is None
    assert not Path(s["output"]).exists()
    assert (tmp_path / "measurement-direct/validation/reference-replays/evidence.json").exists()


def test_explicit_delivery_does_not_reroll_valid_artifact_for_absent_route_metadata(tmp_path):
    value = generate_direct(spec(tmp_path), scripted([{"decision": "deliver", "artifact": {"value": "yes"}}]))
    assert value == {"value": "yes"}
    assert read(tmp_path / "measurement-direct/envelope-normalization-1.json")["artifact_changed"] is False


def test_blueprint_routes_directly_to_pi_under_field_contract(tmp_path, monkeypatch):
    from rho_bench.application import independent_seed_batch as batch
    from rho_bench.production.family import direct_stage

    monkeypatch.setenv("RHO_BENCH_STAGE_POLICY", "field-contract")
    monkeypatch.setattr(
        direct_stage, "generate_direct", lambda *a: pytest.fail("Blueprint must not spend a direct attempt")
    )
    calls = []

    def pi(command, **kwargs):
        calls.append(command)
        stage_spec = read(command[-1])
        write(Path(stage_spec["output"]) / "artifact.json", {"built": True})

    monkeypatch.setattr(batch.subprocess, "run", pi)
    assert batch.stage(tmp_path, "blueprint", {"type": "object"}, {}, {}) == {"built": True}
    assert len(calls) == 1
    assert not (tmp_path / "blueprint-direct").exists()


def test_generation_standard_retrieval_includes_only_named_original_documents(tmp_path):
    from rho_bench.production.family.direct_stage import evidence_packet

    seed = {"family_design": {"facts": []}}
    standard = {
        "seed_v2_candidate": {
            "business_element_mappings": [{"source_refs": ["CODING-DOC-001#E-1", "CODING-DOC-002#line:4"]}],
            "motivation_applications": [],
        }
    }
    files = {
        "family-seed": str(tmp_path / "seed.json"),
        "seed-review-context": str(tmp_path / "context.json"),
        "CODING-DOC-001": str(tmp_path / "doc1.json"),
        "CODING-DOC-002": str(tmp_path / "doc2.json"),
        "CODING-DOC-003": str(tmp_path / "unreferenced.json"),
    }
    for name, value in [
        ("seed", seed),
        ("context", standard),
        ("doc1", {"id": "CODING-DOC-001", "text": "one"}),
        ("doc2", {"id": "CODING-DOC-002", "text": "two"}),
        ("unreferenced", {"id": "CODING-DOC-003", "text": "three"}),
    ]:
        write(tmp_path / (name + ".json"), value)
    packet = evidence_packet({"stage": "blueprint", "files": files, "input": {}})
    assert set(packet["documents"]) == {
        "family-seed",
        "seed-review-context",
        "CODING-DOC-001",
        "CODING-DOC-002",
    }
    assert packet["documents"]["CODING-DOC-001"]["id"] == "CODING-DOC-001"
    assert "CODING-DOC-003" in packet["other_available_documents"]
