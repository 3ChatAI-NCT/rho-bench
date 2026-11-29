from copy import deepcopy
import json
import pytest
from rho_bench.common import digest, write, read
from rho_bench.production.family.design import canonicalize, materialize, ASPECTS
from rho_bench.application.family_semantic_repair import apply_repairs, eligible, repair_once


def setup_repair(tmp_path):
    case = {
        "seed_id": "F",
        "customer_facts": ["consent after explaining"],
        "judge_rubric": ["wrong threshold"],
    }
    seed = {"family_design": {"conditions": [{"arm": "Natural-Base", "rule": "require explicit consent"}]}}
    ownership = {
        "rules": [
            {
                "id": "consent",
                **{a: "from seed" for a in ASPECTS},
                "source_pointers": ["/family_design/conditions/0"],
                "binding_keys": ["customer_facts:0", "judge_rubric:0"],
            }
        ]
    }
    design = canonicalize(case, ownership, seed)
    patch = {
        "arm": "Natural-Base",
        "reference_hash": digest(design),
        "edits": [
            {
                "rule_id": "consent",
                "binding_key": "judge_rubric:0",
                "path": "",
                "before_hash": digest("wrong threshold"),
                "value_json": json.dumps("require explicit consent"),
                "reason": "repair confirmed mismatch",
                "condition_pointer": "/family_design/conditions/0",
            }
        ],
    }
    write(tmp_path / "review.json", {"evidence": "wrong threshold contradicts seed"})
    value = {
        "disposition": "repair",
        "reason": "align rubric to seed",
        "patches": [
            {
                "patch": patch,
                "citations": [{"file": "review", "pointer": "/evidence", "quote": "wrong threshold"}],
            }
        ],
    }
    return value, seed, {"Natural-Base": design}, {"review": str(tmp_path / "review.json")}


def test_targeted_repair_keeps_original_and_frozen_skeleton(tmp_path):
    args = setup_repair(tmp_path)
    before = deepcopy(args[2])
    result = apply_repairs(*args)
    assert args[2] == before
    original, _ = materialize(before["Natural-Base"])
    repaired, _ = materialize(result["Natural-Base"])
    assert repaired == {**original, "judge_rubric": ["require explicit consent"]}


def test_repair_rejects_false_evidence_and_stale_versions(tmp_path):
    args = setup_repair(tmp_path)
    args[0]["patches"][0]["citations"][0]["quote"] = "invented"
    with pytest.raises(ValueError, match="citation"):
        apply_repairs(*args)
    args = setup_repair(tmp_path)
    args[0]["patches"][0]["patch"]["reference_hash"] = "old"
    with pytest.raises(ValueError, match="Stale"):
        apply_repairs(*args)


def test_uncertainty_or_cleared_review_does_not_trigger_repair(tmp_path):
    write(
        tmp_path / "result.json", {"accepted": False, "review": {"Known-Need": {"assessment": "uncertain"}}}
    )
    assert not eligible(tmp_path)
    write(
        tmp_path / "result.json",
        {"accepted": False, "review": {"Known-Need": {"assessment": "material_defect"}}},
    )
    assert eligible(tmp_path)
    assert not eligible(
        tmp_path, {"comparisons": {"Known-Need": {"decision": {"classification": "unsupported_finding"}}}}
    )


def test_failed_semantic_repair_consumes_budget_and_is_not_replayed(tmp_path, monkeypatch):
    from rho_bench.application import family_release, family_worker

    monkeypatch.setattr(family_release, "snapshot", lambda path, **kwargs: ({}, {}, "identity", {}))
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("provider failed")

    monkeypatch.setattr(family_worker, "supervise", fail)
    write(tmp_path / "generation-complete.json", {"design_mode": "field-contract"})
    with pytest.raises(RuntimeError):
        repair_once(tmp_path, tmp_path / "template")
    assert repair_once(tmp_path, tmp_path / "template") is None
    assert len(calls) == 1


def test_field_repair_cannot_modify_rule_identity_or_other_bindings(tmp_path):
    args = setup_repair(tmp_path)
    edit = args[0]["patches"][0]["patch"]["edits"][0]
    edit.update(
        binding_key=None,
        path="/bindings",
        before_hash=digest(args[2]["Natural-Base"]["rules"]["consent"]["bindings"]),
    )
    with pytest.raises(ValueError, match="metadata"):
        apply_repairs(*args)


def test_field_repair_rejects_stale_and_overlapping_fields(tmp_path):
    args = setup_repair(tmp_path)
    args[0]["patches"][0]["patch"]["edits"][0]["before_hash"] = "stale"
    with pytest.raises(ValueError, match="hash mismatch"):
        apply_repairs(*args)
    args = setup_repair(tmp_path)
    edits = args[0]["patches"][0]["patch"]["edits"]
    edits.append(deepcopy(edits[0]))
    with pytest.raises(ValueError, match="overlapping"):
        apply_repairs(*args)


def test_fidelity_defect_enters_repair_even_with_cleared_pairs(tmp_path):
    write(
        tmp_path / "result.json",
        {"accepted": False, "review": {}, "fidelity": {"Known-Need": {"assessment": "material_defect"}}},
    )
    assert eligible(tmp_path, {"comparisons": {}})


def test_nested_field_edit_preserves_siblings_and_rejects_parent_child_overlap(tmp_path):
    from rho_bench.production.family.field_repair import nested_field_hashes

    args = setup_repair(tmp_path)
    design = args[2]["Natural-Base"]
    binding = design["rules"]["consent"]["bindings"][1]
    binding["value"] = {"condition": ["unchanged"], "result/~/checked": "wrong threshold"}
    patch = args[0]["patches"][0]["patch"]
    patch["reference_hash"] = digest(design)
    edit = patch["edits"][0]
    hashes = nested_field_hashes(args[2])["Natural-Base"]["judge_rubric:0"]
    edit["path"] = "/result~1~0~1checked"
    edit["before_hash"] = hashes[edit["path"]]
    assert hashes["/condition/0"] == digest("unchanged")
    revised = apply_repairs(*args)
    assert revised["Natural-Base"]["rules"]["consent"]["bindings"][1]["value"] == {
        "condition": ["unchanged"],
        "result/~/checked": "require explicit consent",
    }
    parent = deepcopy(edit)
    parent.update(path="", before_hash=digest(binding["value"]), value_json=json.dumps({"result": "changed"}))
    patch["edits"].append(parent)
    with pytest.raises(ValueError, match="overlapping"):
        apply_repairs(*args)


def test_structural_repair_uses_bound_order_and_preserves_other_fields(tmp_path):
    value, seed, designs, files = setup_repair(tmp_path)
    original = deepcopy(designs)
    patch = value["patches"][0]["patch"]
    patch["edits"] = []
    patch["binding_operations"] = [
        {
            "action": "add",
            "rule_id": "consent",
            "binding_key": "judge_rubric:repair",
            "field": "judge_rubric",
            "before_hash": digest(["judge_rubric:0"]),
            "after_key": "judge_rubric:0",
            "value_json": json.dumps("verify the authorization evidence"),
            "reason": "missing verification",
            "condition_pointer": "/family_design/conditions/0",
        },
        {
            "action": "remove",
            "rule_id": "consent",
            "binding_key": "judge_rubric:0",
            "field": "judge_rubric",
            "before_hash": digest("wrong threshold"),
            "after_key": None,
            "value_json": None,
            "reason": "incompatible old threshold",
            "condition_pointer": "/family_design/conditions/0",
        },
    ]
    actual, mapping = materialize(apply_repairs(value, seed, designs, files)["Natural-Base"])
    assert actual == {
        "seed_id": "F",
        "customer_facts": ["consent after explaining"],
        "judge_rubric": ["verify the authorization evidence"],
    }
    assert mapping["/judge_rubric/0"]["binding_key"] == "judge_rubric:repair"
    assert original == designs
    patch["binding_operations"][0]["before_hash"] = "stale"
    with pytest.raises(ValueError, match="field order hash"):
        apply_repairs(value, seed, designs, files)


def test_repair_preserves_review_context_marker_verbatim(tmp_path):
    from rho_bench.application.field_repair_dependencies import reuse_views_for_revision
    from rho_bench.contracts.case import seal_package
    from test_modular_pipeline import package as package_fixture

    package = package_fixture.__wrapped__(tmp_path)
    source = tmp_path / "source"
    target = tmp_path / "target"
    arm = "Natural-Base"
    body = package.model_dump()
    body["design"]["seed_v2_review_context"] = {
        "context_hash": "frozen",
        "selected_blueprint_hash": "arm-specific",
    }
    frozen = seal_package(body)
    write(source / arm / "case-package.json", frozen.model_dump())
    repaired = frozen.model_dump()
    repaired["evaluation"]["expected_outcomes"] = ["field-only change"]
    revised = seal_package(repaired)
    design = {"rules": {"r": {"bindings": []}}}
    mapping = {}
    output = reuse_views_for_revision(revised, source, target, arm, design, mapping)
    saved = read(target / arm / "case-package.json")
    assert saved["design"]["seed_v2_review_context"] == frozen.design["seed_v2_review_context"]
    assert output.compiled_views == frozen.compiled_views
