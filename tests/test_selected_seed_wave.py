from pathlib import Path
import pytest
from rho_bench.application import selected_seed_batch as batch
from rho_bench.common import read, write


def test_wave_keeps_frozen_jobs_in_explicit_order():
    jobs = [
        ("beauty", "A", Path("seed-a"), Path("template")),
        ("coding", "B", Path("seed-b"), Path("template")),
    ]
    assert batch.select_wave(jobs, ["B", "A"]) == [jobs[1], jobs[0]]
    assert batch.select_wave(jobs) is jobs
    for invalid in ([], ["A", "A"], ["unknown"]):
        with pytest.raises(ValueError):
            batch.select_wave(jobs, invalid)


def test_failed_family_does_not_block_remaining_wave_and_resume_preserves_outputs(tmp_path, monkeypatch):
    selection = tmp_path / "selection"
    write(selection / "seed-selection.json", {"frozen": "fixture"})
    jobs = [("coding", fid, Path(fid), Path("template")) for fid in ("bad", "good")]
    monkeypatch.setattr(batch, "selected_jobs", lambda *args: jobs)
    calls = []
    out = tmp_path / "batch"

    def generate(seed, template, directory):
        fid = seed.name
        calls.append(fid)
        assert read(out / "families.json")[fid]["status"] == "running"
        directory.mkdir(parents=True)
        if fid == "bad":
            write(directory / "failure-evidence.json", {"error": "fixture failure"})
            raise ValueError("fixture failure")
        write(directory / "result.json", {"accepted": True})
        return True

    monkeypatch.setattr(batch, "generate", generate)
    assert batch.run(selection, tmp_path, out, 5, ["bad", "good"]) is False
    rows = read(out / "families.json")
    assert rows["bad"]["status"] == "blocked"
    assert rows["good"]["status"] == "accepted"
    assert calls == ["bad", "good"]
    original = (out / "coding/good/result.json").read_bytes()
    assert batch.run(selection, tmp_path, out, 5, ["bad", "good"]) is False
    assert calls == ["bad", "good"]
    assert (out / "coding/good/result.json").read_bytes() == original
    assert (out / "coding/bad/failure-evidence.json").exists()
    with pytest.raises(ValueError, match="another selection"):
        batch.run(selection, tmp_path, out, 5, ["good"])
