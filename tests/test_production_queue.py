from pathlib import Path
from threading import Event
import pytest
from rho_bench.common import read, write
from rho_bench.application import selected_seed_batch as selected
from rho_bench.application.production_queue import run_pipeline


def test_slow_acceptance_does_not_block_next_generation_and_restart_reuses_packages(tmp_path, monkeypatch):
    selection = tmp_path / "selection"
    write(selection / "seed-selection.json", {"frozen": True})
    jobs = [("coding", fid, Path(fid), Path("template")) for fid in ("A", "B", "C")]
    monkeypatch.setattr(selected, "selected_jobs", lambda *a: jobs)
    generation_calls = []
    review_calls = []
    b_generated = Event()
    first_review_started = Event()
    out = tmp_path / "out"

    def generate(seed, template, directory, **options):
        assert options == {"design_mode": "rules-first", "defer_review": True}
        generation_calls.append(seed.name)
        if seed.name == "B":
            assert first_review_started.wait(5), "review never started"
            b_generated.set()
        if seed.name == "C":
            raise ValueError("isolated bad family")
        write(directory / "generation-complete.json", {"test": "done"})
        return True

    def review(directory):
        review_calls.append(directory.name)
        if directory.name == "A":
            first_review_started.set()
            assert b_generated.wait(5), "next generation blocked by slow review"
        return directory.name == "B"

    assert not run_pipeline(selection, tmp_path, out, 5, generator=generate, reviewer=review)
    rows = read(out / "families.json")
    assert rows["A"]["status"] == "quarantined"
    assert rows["B"]["status"] == "accepted"
    assert rows["C"]["status"] == "blocked"
    assert generation_calls == ["A", "B", "C"] and review_calls == ["A", "B"]

    # Generator is not called for completed candidates on restart.
    def no_generation(*a, **kw):
        pytest.fail("must reuse generation checkpoint")

    assert not run_pipeline(selection, tmp_path, out, 5, generator=no_generation, reviewer=review)
    assert generation_calls == ["A", "B", "C"]


def test_balanced_queue_preserves_negative_review_but_counts_restricted_candidates(tmp_path, monkeypatch):
    selection = tmp_path / "selection"
    write(selection / "seed-selection.json", {"frozen": True})
    monkeypatch.setattr(selected, "selected_jobs", lambda *a: [("coding", "A", Path("A"), Path("template"))])

    def generate(seed, template, directory, **options):
        write(directory / "generation-complete.json", {"test": "done"})

    def release(directory):
        return {
            "release_status": "limited",
            "arms": {
                "Natural-Base": "standard",
                "Known-Need": "limited",
                "Explicit-Request": "limited",
                "No-Opportunity": "standard",
                "Explicit-Refusal": "standard",
            },
            "allowed_formal_comparisons": {"No-Opportunity": "Natural-Base"},
            "excluded_formal_comparisons": {"Explicit-Request": "Known-Need"},
        }

    output = tmp_path / "out"
    assert run_pipeline(
        selection,
        tmp_path,
        output,
        5,
        generator=generate,
        reviewer=lambda d: False,
        release_policy="balanced",
        releaser=release,
    )
    row = read(output / "families.json")["A"]
    assert row["original_accepted"] is False and row["acceptance"] == "needs_revision"
    assert row["status"] == "released_limited"
    counts = read(output / "release-counts.json")
    assert counts["generated_candidates"] == 5 and counts["standard"] == 3 and counts["limited"] == 2
    assert counts["training_approved"] == 0
