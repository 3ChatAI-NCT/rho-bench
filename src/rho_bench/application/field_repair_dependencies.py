"""Observable invalidation and reuse for field repairs; no semantic inference."""

from copy import deepcopy
from pathlib import Path
import shutil

from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage, EXECUTION_FIELDS, seal_package
from rho_bench.production.compilation.views import reuse_compiled_views
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
from rho_bench.production.family.restoration import restore_case


def dependency_plan(source, seed, designs, repaired, recompile_views=()):
    cases, mappings, arms = {}, {}, {}
    dirty_views = set(recompile_views)
    for arm in ALL_ARMS:
        original, _ = restore_case(source, arm, designs[arm])
        case, mapping = restore_case(source, arm, repaired[arm])
        cases[arm], mappings[arm] = case, mapping
        fields = sorted(k for k in set(original) | set(case) if original.get(k) != case.get(k))
        execution_fields = set(EXECUTION_FIELDS) | {"organization_instruction"}
        if execution_fields.intersection(fields):
            dirty_views.add(arm)
        arms[arm] = {
            "changed_fields": fields,
            "rules_changed": designs[arm] != repaired[arm],
            "views": "reuse",
            "reference": "validate_or_reuse_by_identity",
        }
    # Only view-input changes propagate through the declared reference graph.
    # Rubric-only changes never invalidate a customer's interpretation.
    while True:
        added = {
            c["arm"]
            for c in seed["family_design"]["conditions"]
            if c["arm"] != "Natural-Base" and c["reference"] in dirty_views
        } - dirty_views
        if not added:
            break
        dirty_views.update(added)
    for arm in dirty_views:
        arms[arm]["views"] = "recompile"
        arms[arm]["view_reason"] = (
            "execution_fields_changed"
            if set(EXECUTION_FIELDS).intersection(arms[arm]["changed_fields"])
            else "reference_view_changed"
        )
    changed = {a for a, row in arms.items() if row["rules_changed"]} | dirty_views
    for arm in ALL_ARMS:
        arms[arm]["package"] = "rebuild" if arm in changed else "reuse_exact"
    plan = {
        "version": "field-repair-dependencies-1",
        "arms": arms,
        "recheck_comparisons": [a for a, ref in PAIRS.items() if a in changed or ref in changed],
        "recheck_fidelity": [a for a in ALL_ARMS if a in changed],
        "semantic_dependencies": "Model must submit each affected field explicitly; this graph only follows actual input changes.",
        "release_status": "pending_independent_review",
    }
    return cases, mappings, plan


def copy_unchanged_arm(source, target, arm):
    """Copy committed artifacts exactly. Reference evidence remains at its immutable source."""
    src, dst = Path(source) / arm, Path(target) / arm
    for name in (
        "case-package.json",
        "derived-case.json",
        "canonical-design.json",
        "rule-map.json",
        "reference.json",
        "view-checkpoint.json",
        "views/case-package.json",
        "patch/artifact.json",
    ):
        path = src / name
        if path.exists():
            (dst / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dst / name)
    package = CasePackage.model_validate(read(dst / "case-package.json"))
    write(
        dst / "reused-from.json",
        {
            "source": str(src),
            "package_hash": package.content_hash,
            "reason": "No changed canonical field or view dependency",
        },
    )
    raw = dst / "views/case-package.json"
    return CasePackage.model_validate(read(raw)) if raw.exists() else package


def reuse_views_for_revision(package, source, target, arm, design, mapping):
    """Evaluation/rule-only edits keep the exact frozen customer and service views."""
    previous = CasePackage.model_validate(read(Path(source) / arm / "case-package.json"))
    compiled = reuse_compiled_views(package, previous)
    write(Path(target) / arm / "views/case-package.json", compiled.model_dump())
    body = compiled.model_dump()
    body["design"]["canonical_rules"] = {"design_hash": digest(design), "bindings": mapping}
    for key in ("initiative", "seed_contract", "seed_v2_review_context"):
        if key in previous.design:
            body["design"][key] = deepcopy(previous.design[key])
    write(Path(target) / arm / "case-package.json", seal_package(body).model_dump())
    write(
        Path(target) / arm / "views/reused-from.json",
        {
            "source": str(Path(source) / arm / "case-package.json"),
            "source_hash": previous.content_hash,
            "reason": "Execution, assets, persona and scene are unchanged; only evaluation/design revised",
        },
    )
    return compiled
