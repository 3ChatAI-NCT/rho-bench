import pytest
from rho_bench.common import read, write
import rho_bench.planning.workflow as workflow


def test_transport_then_validation_repair_preserves_submitted_input(tmp_path, monkeypatch):
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "author.md").write_text("Same author instructions")
    monkeypatch.setattr(workflow, "PROMPTS", prompts)
    specs = []

    def execute(path, log, timeout):
        spec = read(path)
        specs.append(spec)
        from pathlib import Path

        out = Path(spec["output"])
        out.mkdir()
        if len(specs) == 1:
            write(out / "status.json", {"status": "failed"})
            raise RuntimeError("transport failed before submission")
        if len(specs) == 2:
            assert "repair_feedback" in spec["input"]
            value = {"value": "invalid"}
        else:
            assert spec["input"] == specs[1]["input"]
            assert spec["continuation"]["directory"] == specs[1]["output"]
            assert "invalid candidate" in spec["continuation"]["feedback"]["integrity_error"]
            value = {"value": "accepted"}
        write(out / "status.json", {"status": "submitted"})
        write(out / "artifact.json", value)
        write(out / "conversation-hash.json", {"sha256": "saved-checkpoint"})

    monkeypatch.setattr(workflow, "execute", execute)

    def check(value):
        if value["value"] != "accepted":
            raise ValueError("invalid candidate")

    result = workflow.invoke(
        tmp_path, "recovery", "author.md", {"seed": "V4"}, workflow.obj({"value": workflow.TEXT}), {}, check
    )
    assert result == {"value": "accepted"}
    assert len(specs) == 3
    # A cache hit must not consume a fourth model attempt.
    assert (
        workflow.invoke(
            tmp_path,
            "recovery",
            "author.md",
            {"seed": "V4"},
            workflow.obj({"value": workflow.TEXT}),
            {},
            check,
        )
        == result
    )
    assert len(specs) == 3
