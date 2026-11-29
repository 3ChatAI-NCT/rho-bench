from pathlib import Path
import pytest
from rho_bench.common import write, read, digest
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
from rho_bench.application.family_acceptance import review_generated


def setup_family(tmp_path):
    seed = tmp_path / "seed.json"
    write(seed, {"rule": "consent needed"})
    family = tmp_path / "family"
    hashes = {}
    for arm in ALL_ARMS:
        case = {"arm": arm}
        write(family / arm / "case-package.json", case)
        hashes[arm] = digest(case)
        evidence = family / arm / "replay"
        for key in ("initial", "final", "results", "validation"):
            write(evidence / (key + ".json"), {})
        write(family / arm / "reference.json", {"evidence_directory": str(evidence)})
    write(family / "fixture/artifact.json", {})
    write(family / "measurement/artifact.json", {})
    write(
        family / "generation-complete.json",
        {"seed": str(seed), "seed_hash": digest(read(seed)), "files": {}, "packages": hashes},
    )
    return family


def decision(assessment):
    verdict = {"clear": "pass", "material_defect": "revise", "uncertain": "insufficient_evidence"}[assessment]
    return {
        "verdict": verdict,
        "assessment": assessment,
        "evidence": "Design evidence, actual dialogue not evaluated.",
        "citations": [{"file": "seed", "pointer": "/rule", "quote": "consent needed"}],
    }


def test_only_uncertainty_receives_one_adjudication_and_material_defect_is_not_rerolled(tmp_path):
    family = setup_family(tmp_path)
    calls = []

    def stage(directory, name, schema, files, payload, validator):
        arm = next(iter(payload["comparisons"]))
        calls.append((arm, payload["adjudication"]))
        if arm == "Known-Need":
            assessment = "uncertain" if not payload["adjudication"] else "clear"
        elif arm == "Explicit-Request":
            assessment = "material_defect"
        else:
            assessment = "clear"
        return {arm: decision(assessment)}

    assert not review_generated(family, stage)
    assert calls.count(("Known-Need", False)) == 1 and calls.count(("Known-Need", True)) == 1
    assert ("Explicit-Request", True) not in calls
    original = (family / "result.json").read_bytes()
    assert not review_generated(family, lambda *a: pytest.fail("No reroll of completed verdict"))
    assert (family / "result.json").read_bytes() == original


def test_uncertainty_remains_quarantined_after_two_reviews(tmp_path):
    family = setup_family(tmp_path)
    calls = []

    def stage(directory, name, schema, files, payload, validator):
        arm = next(iter(payload["comparisons"]))
        calls.append(arm)
        return {arm: decision("uncertain")}

    assert not review_generated(family, stage)
    assert len(calls) == len(PAIRS) * 2


def test_changed_packages_rejected_before_model_or_cached_acceptance(tmp_path):
    family = setup_family(tmp_path)
    write(family / "Natural-Base/case-package.json", {"tampered": True})
    with pytest.raises(ValueError, match="changed"):
        review_generated(family, lambda *a: pytest.fail("invalid evidence"))


def test_committed_model_submission_is_promoted_after_scheduler_crash_without_recall(tmp_path):
    from rho_bench.application.independent_seed_batch import MODEL, PROMPTS
    from rho_bench.application.family_recovery import file_hash

    family = setup_family(tmp_path)
    called = []

    def crash_after_submit(directory, name, schema, files, payload, validator):
        arm = next(iter(payload["comparisons"]))
        write(directory / (name + ".schema.json"), schema)
        stage = directory / name
        stage.mkdir(parents=True)
        spec = {
            "stage": name,
            "model": MODEL,
            "schema": str(directory / (name + ".schema.json")),
            "files": files,
            "input": payload,
            "validator": validator,
            "output": str(stage),
        }
        write(stage / "spec.json", spec)
        (stage / "system.md").write_bytes((PROMPTS / "independent-contrast.md").read_bytes())
        write(
            stage / "inputs.json",
            {
                "payload": payload,
                "documents": {
                    key: {"content": Path(path).read_text(), "sha256": file_hash(path)}
                    for key, path in files.items()
                },
            },
        )
        write(stage / "artifact.json", {arm: decision("clear")})
        write(
            stage / "status.json",
            {"status": "submitted", "artifact_file_hash": file_hash(stage / "artifact.json")},
        )
        raise RuntimeError("scheduler stopped after submission")

    with pytest.raises(RuntimeError):
        review_generated(family, crash_after_submit)

    def subsequent(directory, name, schema, files, payload, validator):
        arm = next(iter(payload["comparisons"]))
        called.append(arm)
        assert arm != "Known-Need"
        return {arm: decision("clear")}

    assert review_generated(family, subsequent)
    assert len(called) == 3


@pytest.mark.parametrize(
    "path", ["measurement/artifact.json", "fixture/artifact.json", "Known-Need/replay/final.json"]
)
def test_final_acceptance_cache_rejects_changed_supporting_evidence(tmp_path, path):
    family = setup_family(tmp_path)

    def passing(directory, name, schema, files, payload, validator):
        return {next(iter(payload["comparisons"])): decision("clear")}

    assert review_generated(family, passing)
    write(family / path, {"changed": True})
    with pytest.raises(ValueError, match="evidence"):
        review_generated(family, lambda *a: pytest.fail("Do not silently reuse acceptance or reroll"))
