import pytest
from test_family_acceptance import setup_family, decision
from rho_bench.common import read, write
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
from rho_bench.application.family_acceptance import review_generated


def test_overall_review_covers_every_arm_and_comparison_and_fidelity_can_veto(tmp_path):
    family = setup_family(tmp_path)
    manifest = read(family / "generation-complete.json")
    manifest["design_mode"] = "field-contract"
    write(family / "generation-complete.json", manifest)
    calls = []

    def runner(directory, name, schema, files, payload, validator):
        calls.append(name)
        result = {
            "comparisons": {a: decision("clear") for a in PAIRS},
            "fidelity": {a: decision("clear") for a in ALL_ARMS},
        }
        result["fidelity"]["Natural-Base"] = decision("material_defect")
        return result

    assert not review_generated(family, runner)
    assert calls == ["overall"]
    result = read(family / "result.json")
    assert result["review"]["Known-Need"]["verdict"] == "pass"
    assert result["fidelity"]["Natural-Base"]["verdict"] == "revise"
    assert not review_generated(family, lambda *a: pytest.fail("immutable verdict must be cached"))


def test_partitioned_review_uses_full_evidence_and_requires_every_verdict(tmp_path):
    family = setup_family(tmp_path)
    manifest = read(family / "generation-complete.json")
    manifest.update(design_mode="field-contract", overall_review_partition="by-arm")
    write(family / "generation-complete.json", manifest)
    calls = []

    def runner(directory, name, schema, files, payload, validator):
        (arm,) = payload["arms"]
        assert directory.name == arm and name == "overall"
        assert set(ALL_ARMS) <= files.keys()
        assert {"seed", "shared_fixture", "shared_measurement"} <= files.keys()
        calls.append(arm)
        assert payload["comparisons"] == ({arm: PAIRS[arm]} if arm in PAIRS else {})
        fidelity = "material_defect" if arm == "Natural-Base" else "clear"
        return {
            "comparisons": {a: decision("clear") for a in payload["comparisons"]},
            "fidelity": {arm: decision(fidelity)},
        }

    assert not review_generated(family, runner)
    assert sorted(calls) == sorted(ALL_ARMS)
    result = read(family / "result.json")
    assert set(result["review"]) == set(PAIRS)
    assert set(result["fidelity"]) == set(ALL_ARMS)
    assert result["fidelity"]["Natural-Base"]["verdict"] == "revise"


def test_partial_review_reuses_only_identical_evidence(tmp_path, monkeypatch):
    from rho_bench.application import family_release
    from copy import deepcopy
    from rho_bench.application.family_overall_review import review
    from rho_bench.common import digest

    family = setup_family(tmp_path)
    manifest = read(family / "generation-complete.json")
    from rho_bench.application.family_acceptance import files_for

    files = {a: files_for(family, manifest, a, ref) for a, ref in PAIRS.items()}
    before = {a: {k: digest(read(p)) for k, p in fs.items()} for a, fs in files.items()}
    original = {
        "accepted": False,
        "seed_hash": manifest["seed_hash"],
        "evidence_hashes": deepcopy(before),
        "review": {a: decision("clear") for a in PAIRS},
        "fidelity": {a: decision("clear") for a in ALL_ARMS},
    }
    original["review"]["Explicit-Refusal"] = decision("material_defect")
    original["fidelity"]["Explicit-Refusal"] = decision("material_defect")
    monkeypatch.setattr(family_release, "snapshot", lambda *a, **kw: (original, {}, "identity", {}))
    write(
        family / "repair-dependencies.json",
        {"source": str(tmp_path / "source"), "source_identity": "identity"},
    )
    write(family / "Explicit-Refusal/case-package.json", {"fixed": True})
    after = {a: {k: digest(read(p)) for k, p in fs.items()} for a, fs in files.items()}
    calls = []

    def runner(directory, name, schema, documents, payload, validator):
        calls.append(payload)
        assert list(payload["comparisons"]) == ["Explicit-Refusal"]
        assert payload["arms"] == ["Explicit-Refusal"]
        return {
            "comparisons": {"Explicit-Refusal": decision("clear")},
            "fidelity": {"Explicit-Refusal": decision("clear")},
        }

    assert review(family, manifest, {}, files, after, runner)
    assert len(calls) == 1
    result = read(family / "result.json")
    assert len(result["fidelity"]) == 5 and len(result["review"]) == 4
    assert len(read(family / "review-reuse.json")["reused"]["fidelity"]) == 4


def test_fidelity_cross_arm_citation_invalidates_reuse(tmp_path, monkeypatch):
    from rho_bench.application import family_release
    from rho_bench.application.family_overall_review import reusable_decisions

    family = tmp_path / "revision"
    row = decision("clear")
    row["citations"] = [{"file": "Known-Need", "pointer": "/value", "quote": "observed"}]
    old = {"seed": "s", "Natural-Base": "b", "Known-Need": "k", "Explicit-Refusal": "r"}
    new = {**old, "Known-Need": "changed"}
    original = {
        "seed_hash": "seed",
        "evidence_hashes": {a: old for a in PAIRS},
        "review": {a: row for a in PAIRS},
        "fidelity": {"Explicit-Refusal": row},
    }
    monkeypatch.setattr(family_release, "snapshot", lambda *a, **kw: (original, {}, "identity", {}))
    write(family / "repair-dependencies.json", {"source": "source", "source_identity": "identity"})
    reused = reusable_decisions(family, {"seed_hash": "seed"}, {a: new for a in PAIRS})
    assert not reused["fidelity"]


def test_review_payload_names_selected_page_standard_as_target_not_v2_override(tmp_path):
    from rho_bench.application.family_overall_review import review
    from rho_bench.common import digest

    family = setup_family(tmp_path)
    manifest = read(family / "generation-complete.json")
    from rho_bench.application.family_acceptance import files_for

    files = {a: files_for(family, manifest, a, ref) for a, ref in PAIRS.items()}
    context = tmp_path / "review-context.json"
    write(context, {"authority": "v1 frozen Seed", "standard": "selected page row"})
    for pair in files.values():
        pair["seed-review-context"] = str(context)
    evidence = {a: {k: digest(read(v)) for k, v in fs.items()} for a, fs in files.items()}
    captured = []

    def runner(directory, name, schema, allowed, payload, validator):
        captured.append(payload)
        return {
            "comparisons": {a: decision("clear") for a in PAIRS},
            "fidelity": {a: decision("clear") for a in ALL_ARMS},
        }

    assert review(family, manifest, {a: "hash" for a in ALL_ARMS}, files, evidence, runner)
    assert "seed-review-context" in captured[0]["review_page_standard"]
    assert "proposal is not authority" in captured[0]["review_page_standard"]
