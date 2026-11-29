# ruff: noqa: F811
"""Field repair through canonical restore, dependency scheduling and real package/runtime modules."""

from copy import deepcopy
import json

from test_modular_pipeline import package as portable_package, ScriptedTransport  # noqa: F401
from rho_bench.common import digest, read, write
from rho_bench.production.family.design import ASPECTS, canonicalize, inventory, materialize
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
from rho_bench.application.family_semantic_repair import apply_repairs
from rho_bench.application.field_repair_dependencies import (
    dependency_plan,
    copy_unchanged_arm,
    reuse_views_for_revision,
)
from rho_bench.contracts.case import seal_package
from rho_bench.contracts.episode import RunConfig
from rho_bench.runtime.session.runner import run_package
from rho_bench.production.acceptance.reassessment import reassess_frozen_run
from conftest import require


def family(source, package):
    seed = {
        "source_seed_id": "F",
        "family_design": {
            "conditions": [{"arm": arm, "reference": PAIRS.get(arm), "changed_facts": []} for arm in ALL_ARMS]
        },
    }
    designs = {}
    for arm in ALL_ARMS:
        case = package.specification()
        case["seed_id"] = arm
        ownership = {
            "rules": [
                {
                    "id": "consent",
                    **{a: "seed rule" for a in ASPECTS},
                    "source_pointers": ["/family_design/conditions"],
                    "binding_keys": [b["key"] for b in inventory(case)],
                }
            ]
        }
        design = canonicalize(case, ownership, seed)
        restored, mapping = materialize(design)
        body = package.model_dump()
        body["case_id"] = arm
        body["design"]["canonical_rules"] = {"design_hash": digest(design), "bindings": mapping}
        stored = seal_package(body)
        for name, value in [
            ("derived-case.json", restored),
            ("canonical-design.json", design),
            ("rule-map.json", mapping),
            ("case-package.json", stored.model_dump()),
            ("views/case-package.json", stored.model_dump()),
        ]:
            write(source / arm / name, value)
        designs[arm] = design
    return seed, designs


def edit(source, seed, designs, arm, key, value, path=""):
    binding = next(b for b in designs[arm]["rules"]["consent"]["bindings"] if b["key"] == key)
    old = binding["value"] if not path else binding["value"][path[1:]]
    write(source / "finding.json", {"finding": "confirmed field defect"})
    patch = {
        "disposition": "repair",
        "reason": "confirmed field defect",
        "patches": [
            {
                "patch": {
                    "arm": arm,
                    "reference_hash": digest(designs[arm]),
                    "edits": [
                        {
                            "rule_id": "consent",
                            "binding_key": key,
                            "path": path,
                            "before_hash": digest(old),
                            "value_json": json.dumps(value),
                            "reason": "confirmed field defect",
                            "condition_pointer": f"/family_design/conditions/{ALL_ARMS.index(arm)}",
                        }
                    ],
                },
                "citations": [{"file": "review", "pointer": "/finding", "quote": "confirmed field defect"}],
            }
        ],
    }
    return apply_repairs(patch, seed, designs, {"review": str(source / "finding.json")})


def test_evaluation_field_reuses_four_packages_all_views_and_real_dialogue(portable_package, tmp_path):
    package = portable_package
    source, target = tmp_path / "source", tmp_path / "revision"
    seed, designs = family(source, package)
    arm = "Explicit-Refusal"
    originals = {a: (source / a / "case-package.json").read_bytes() for a in ALL_ARMS}
    repaired = edit(source, seed, designs, arm, "expected_outcomes:0", "Require publicly observed refusal")
    cases, maps, plan = dependency_plan(source, seed, designs, repaired)
    assert plan["recheck_fidelity"] == [arm]
    assert plan["recheck_comparisons"] == [arm]
    assert all(row["views"] == "reuse" for row in plan["arms"].values())
    for other in ALL_ARMS:
        if other != arm:
            copy_unchanged_arm(source, target, other)
            assert (target / other / "case-package.json").read_bytes() == originals[other]
    previous = read(source / arm / "case-package.json")
    # Rebuild from the repaired fields using the real scene/package compiler.
    from rho_bench.production.compilation.package import build_package
    from test_beauty_environment import SOURCE
    from rho_bench.scenes.beauty.adapter import BeautyScene

    raw = build_package(
        cases[arm],
        BeautyScene().compile_assets(require(SOURCE)),
        package.persona,
        package.scene_kind,
        package.scene_version,
    )
    compiled = reuse_views_for_revision(raw, source, target, arm, repaired[arm], maps[arm])
    assert compiled.compiled_views == previous["compiled_views"]
    assert compiled.execution_hash == previous["execution_hash"]
    assert compiled.evaluation_hash != previous["evaluation_hash"]
    config = RunConfig()
    run = run_package(previous, tmp_path / "run", config, ScriptedTransport)
    assert run["status"] == "completed"
    ScriptedTransport.calls = []
    result = reassess_frozen_run(compiled, tmp_path / "run", tmp_path / "rescored", config, ScriptedTransport)
    assert result["status"] == "completed"
    assert [role for role, _, _ in ScriptedTransport.calls] == ["judge"]
    assert (tmp_path / "rescored/episode.json").read_bytes() == (tmp_path / "run/episode.json").read_bytes()
    assert all((source / a / "case-package.json").read_bytes() == originals[a] for a in ALL_ARMS)


def test_customer_field_invalidates_only_declared_reference_descendants(portable_package, tmp_path):
    package = portable_package
    seed, designs = family(tmp_path, package)
    repaired = edit(tmp_path, seed, designs, "Known-Need", "customer_needs:0", "请说明使用方法")
    _, _, plan = dependency_plan(tmp_path, seed, designs, repaired)
    assert {a for a, row in plan["arms"].items() if row["views"] == "recompile"} == {
        "Known-Need",
        "Explicit-Request",
    }
    assert plan["arms"]["Natural-Base"]["package"] == "reuse_exact"
    assert plan["arms"]["Explicit-Refusal"]["package"] == "reuse_exact"


def test_rule_metadata_edit_does_not_mutate_other_fields(portable_package, tmp_path):
    package = portable_package
    seed, designs = family(tmp_path, package)
    from rho_bench.production.family.field_repair import apply_patch

    arm = "Natural-Base"
    patch = {
        "arm": arm,
        "reference_hash": digest(designs[arm]),
        "edits": [
            {
                "rule_id": "consent",
                "binding_key": None,
                "path": "/authorization",
                "before_hash": digest("seed rule"),
                "value_json": json.dumps("Explicit public consent required"),
                "reason": "clarify scope",
                "condition_pointer": "/family_design/conditions/0",
            }
        ],
    }
    revised = apply_patch(designs[arm], patch, seed, arm)
    expected = deepcopy(designs[arm])
    expected["rules"]["consent"]["authorization"] = "Explicit public consent required"
    assert revised == expected
    assert materialize(revised) == materialize(designs[arm])


def test_shared_rule_fix_is_explicit_per_arm_and_preserves_unedited_bindings(portable_package, tmp_path):
    seed, designs = family(tmp_path, portable_package)
    repaired = designs
    for arm in ALL_ARMS:
        repaired = edit(tmp_path, seed, repaired, arm, "expected_outcomes:0", "Shared corrected outcome")
    _, _, plan = dependency_plan(tmp_path, seed, designs, repaired)
    assert len(plan["recheck_fidelity"]) == 5
    assert len(plan["recheck_comparisons"]) == 4
    assert all(row["views"] == "reuse" for row in plan["arms"].values())
    for arm in ALL_ARMS:
        for old, new in zip(
            designs[arm]["rules"]["consent"]["bindings"], repaired[arm]["rules"]["consent"]["bindings"]
        ):
            if old["key"] != "expected_outcomes:0":
                assert old == new
