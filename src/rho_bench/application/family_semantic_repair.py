"""One evidence-bound rule repair in a new revision; original verdict is immutable."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import fcntl
import os
import sys
import time
from jsonschema import Draft202012Validator
from rho_bench.common import ROOT, read, write, digest
from rho_bench.production.family.design import materialize, obj, text
from rho_bench.production.family.field_repair import (
    apply_patch,
    binding_orders,
    field_inventory,
    nested_field_hashes,
    patch_schema,
)
from rho_bench.production.five_condition_seed import ALL_ARMS
from rho_bench.production.review.contrast_evidence import contrast_pair_schema, validate_contrast_citations


def repair_schema():
    return obj(
        {
            "disposition": {"enum": ["repair", "abstain"]},
            "reason": text(),
            "patches": {
                "type": "array",
                "items": obj(
                    {"patch": patch_schema(), "citations": contrast_pair_schema()["properties"]["citations"]}
                ),
            },
        }
    )


def apply_repairs(value, seed, designs, files):
    Draft202012Validator(repair_schema()).validate(value)
    if (value["disposition"] == "repair") != bool(value["patches"]):
        raise ValueError("Repair requires nonempty patches; abstention must not modify content")
    result, seen = dict(designs), set()
    for row in value["patches"]:
        patch = row["patch"]
        arm = patch["arm"]
        if (
            arm not in designs
            or arm in seen
            or not (patch["edits"] or patch.get("binding_operations") or patch.get("recompile_view"))
        ):
            raise ValueError("Repair needs unique known arms and explicit changed fields")
        seen.add(arm)
        validate_contrast_citations({arm: {"citations": row["citations"]}}, files)
        result[arm] = apply_patch(designs[arm], patch, seed, arm)
    return result


def validate_repair_submission(spec, value):
    from rho_bench.production.submission import validate_primary_case

    context = spec["validator"]["context"]
    seed = read(spec["files"]["seed"])
    designs = {arm: read(spec["files"][arm + "-rules"]) for arm in ALL_ARMS}
    repaired = apply_repairs(value, seed, designs, spec["files"])
    for arm in {row["patch"]["arm"] for row in value["patches"]}:
        from rho_bench.contracts.case import CasePackage
        from rho_bench.production.family.restoration import FIXED

        original = CasePackage.model_validate(read(spec["files"][arm])).specification()
        case, _ = materialize(repaired[arm], {k: original[k] for k in FIXED if k in original})
        Draft202012Validator(context["case_schema"]).validate(case)
        validation_context = context["case_validator"]["context"]
        if context.get("reference_source") and validation_context.get("reference_replay"):
            from .family_recovery import ReuseContext
            from .independent_seed_batch import MODEL

            cached = ReuseContext(
                Path(context["reference_source"]), Path(context["revision_target"])
            ).reference(
                case,
                read(spec["files"]["runtime-assets"]),
                Path(context["revision_target"]) / arm,
                validation_context["scene_kind"],
                validation_context.get("reference_model", MODEL),
            )
            if cached is not None:
                validation_context = {**validation_context, "reference_replay": False}
        validate_primary_case(spec, case, validation_context)
    return value


def eligible(directory, released=None):
    original = read(Path(directory) / "result.json")
    if original["accepted"]:
        return False
    if any(row.get("assessment") == "material_defect" for row in original.get("fidelity", {}).values()):
        return True
    if released is not None:
        return any(
            row.get("decision", {}).get("classification") == "confirmed_critical"
            for row in released["comparisons"].values()
            if row.get("decision")
        )
    return any(
        row.get("assessment") == "material_defect"
        for group in ("review", "fidelity")
        for row in original.get(group, {}).values()
    )


def execute_revision(
    source,
    target,
    template,
    stage_runner=None,
    *,
    protected_arms=(),
    qa_findings=None,
    diagnosed_retry=None,
    repair_checkpoint=None,
    partition_review=False,
):
    from .family_release import snapshot
    from .independent_seed_batch import stage, prepare_arm, compile_arm, compile_condition_views
    from .family_budget import initialize
    from .family_recovery import ReuseContext

    original, files, identity, hard_failures = snapshot(source, include_fidelity=False)
    if hard_failures:
        raise ValueError("Integrity failures require diagnosis, not semantic repair")
    target.mkdir(parents=True, exist_ok=False)
    initialize(
        target, seconds=5400 if repair_checkpoint else 3600, stage_seconds=1800 if repair_checkpoint else 900
    )
    seed = read(files["seed"])
    manifest = read(source / "generation-complete.json")
    template_spec = read(template)
    scene = template_spec["input"]["scene"]
    designs = {arm: read(source / arm / "canonical-design.json") for arm in ALL_ARMS}
    validator = {
        "kind": "family_rule_repair",
        "context": {
            "case_schema": read(template_spec["schema"]),
            "case_validator": {
                "context": {
                    "scene_kind": scene,
                    "document_names": [k for k in files if "-DOC-" in k],
                    "runtime_assets_name": "runtime-assets",
                    "reference_replay": True,
                    "reference_model": "gpt-6.1-sol",
                }
            },
            "reference_source": str(source),
            "revision_target": str(target),
        },
    }
    if (source / "release/result-effective.json").exists():
        files["release_decision"] = str(source / "release/result-effective.json")
    for arm, path in (qa_findings or {}).items():
        files[f"{arm}-postrun-review"] = str(path)
    hashes_path = target / "nested-field-hashes.json"
    write(hashes_path, nested_field_hashes(designs))
    files["nested-field-hashes"] = str(hashes_path)
    postrun_hashes = {
        name: digest(read(path)) for name, path in files.items() if name.endswith("-postrun-review")
    }
    write(
        target / "repair-source.json",
        {
            "source": str(source),
            "evidence_identity": identity,
            "original_accepted": original["accepted"],
            "limit": 1,
        },
    )
    repair_stage = stage_runner or stage
    if repair_checkpoint:
        prior = Path(repair_checkpoint["directory"]).resolve()
        from .family_recovery import file_hash

        if any(
            file_hash(prior / name) != expected for name, expected in repair_checkpoint["evidence"].items()
        ):
            raise ValueError("Repair checkpoint evidence changed")
        prior_status = read(prior / "status.json")
        prior_spec = read(prior / "spec.json")
        if (
            stage_runner
            or prior_status.get("failure_kind") != "stage_timeout"
            or prior_status["status"] != "failed"
            or prior.name != "repair"
            or prior_spec["validator"]["context"]["revision_target"] != str(prior.parent)
        ):
            raise ValueError("Repair resumption requires an unchanged, timed-out authoring stage")
        # This path only resolves immutable source reference-cache locations.
        # The new spec and its real validation outputs still use the fresh target.
        validator["context"]["revision_target"] = str(prior.parent)
        if prior_spec["validator"] != validator:
            raise ValueError("Repair checkpoint changed its original validation contract")
        from functools import partial

        repair_stage = partial(stage, resume_failed_response=prior)
        write(target / "repair-checkpoint.json", repair_checkpoint)
    value = repair_stage(
        target,
        "repair",
        repair_schema(),
        files,
        {
            "original_reviews": original["review"],
            "original_fidelity": original.get("fidelity", {}),
            "scope": "Repair confirmed defects only; abstain if frozen Seed conflicts.",
            "field_inventory": field_inventory(designs),
            "original_binding_orders": {
                arm: {
                    field: {"keys": keys, "hash": digest(keys)}
                    for field, keys in binding_orders(design).items()
                }
                for arm, design in designs.items()
            },
            "protected_arms": list(protected_arms),
            "reference_hashes": {arm: digest(design) for arm, design in designs.items()},
            **(
                {
                    "diagnosed_previous_attempt": diagnosed_retry,
                    "recovery_instructions": "Confirm the previous diagnosis from the original evidence. "
                    "If independent confirmed findings are separable, a blocked finding must stay unresolved "
                    "and cannot waive the original standard. Repair any separable finding whose affected projections "
                    "can all be corrected without touching the blocked scope. Explain what is still unresolved.",
                }
                if diagnosed_retry
                else {}
            ),
            "constraints": "No edits to Seed, skeleton, fixture, common measurement, original verdicts or release thresholds. "
            "Reference each target arm own current rules. Repair all affected projections/dependent conditions "
            "explicitly using field edits with before_hash; unchanged fields are copied exactly. "
            "Read nested-field-hashes by target arm, binding key and relative JSON pointer for subfield edits. "
            "Do not replace whole rules. Binding operations are permitted with exact hashes and source evidence. "
            "For a defect confined to compiled customer view, request recompile_view. "
            "Do not change protected arms or their reference-view inputs. "
            "Another independent review is mandatory.",
        },
        validator,
    )
    repaired = apply_repairs(value, seed, designs, files)
    if any(digest(read(files[name])) != expected for name, expected in postrun_hashes.items()):
        raise ValueError("Postrun repair evidence changed")
    if snapshot(source, include_fidelity=False)[2] != identity:
        raise ValueError("Source evidence changed during repair")
    if value["disposition"] == "abstain":
        write(target / "repair-result.json", {"status": "abstained", "reason": value["reason"]})
        return False
    for name in ("fixture/artifact.json", "measurement/artifact.json"):
        write(target / name, read(source / name))
    write(target / "frozen-seed.json", seed)
    mode = manifest.get("design_mode", "rules-first")
    write(target / "generation-mode.json", {"design_mode": mode, "defer_review": True})
    from .field_repair_dependencies import dependency_plan, copy_unchanged_arm, reuse_views_for_revision

    view_repairs = {
        row["patch"]["arm"]: row for row in value["patches"] if row["patch"].get("recompile_view")
    }
    cases, mappings, plan = dependency_plan(source, seed, designs, repaired, recompile_views=view_repairs)
    if any(plan["arms"][arm]["package"] != "reuse_exact" for arm in protected_arms):
        raise ValueError("Design repair cannot change an already cleared case or its view inputs")
    plan["source"] = str(source)
    plan["source_identity"] = identity
    plan["field_edits"] = value["patches"]
    write(target / "repair-dependencies.json", plan)
    compiled_unchanged = {}
    for arm, design in repaired.items():
        if plan["arms"][arm]["package"] == "reuse_exact":
            compiled_unchanged[arm] = copy_unchanged_arm(source, target, arm)
            continue
        write(target / arm / "canonical-design.json", design)
        write(target / arm / "rule-map.json", mappings[arm])
        write(target / arm / "derived-case.json", cases[arm])
        if arm != "Natural-Base" and (source / arm / "patch/artifact.json").exists():
            write(target / arm / "patch/artifact.json", read(source / arm / "patch/artifact.json"))
        write(
            target / arm / "field-repair.json",
            {
                "edits": [row for row in value["patches"] if row["patch"]["arm"] == arm],
                "view_finding": value["reason"] if arm in view_repairs else None,
            },
        )
    assets = read(files["runtime-assets"])
    reuse = ReuseContext(source, target)
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {
            arm: pool.submit(prepare_arm, case, assets, target / arm, scene, reuse)
            for arm, case in cases.items()
            if arm not in compiled_unchanged
        }
        packages = {arm: future.result() for arm, future in futures.items()}
    contract = read(source / "measurement/artifact.json")
    fid = seed["source_seed_id"]

    def compile_one(arm, condition=None, reference=None):
        if arm in compiled_unchanged:
            return compiled_unchanged[arm]
        if plan["arms"][arm]["views"] == "reuse":
            return reuse_views_for_revision(packages[arm], source, target, arm, repaired[arm], mappings[arm])
        kwargs = (
            {}
            if condition is None
            else {
                "reference": reference,
                "reference_arm": condition["reference"],
                "changed_facts": condition["changed_facts"],
                "authoritative_case": True,
            }
        )
        return compile_arm(
            packages[arm],
            target / arm,
            arm,
            scene,
            fid,
            contract,
            family_design=seed["family_design"],
            **kwargs,
        )

    base = compile_one("Natural-Base")
    compile_condition_views(seed, base, compile_one)
    if mode == "field-contract":
        from rho_bench.production.family.field_contract import provenance
        from rho_bench.contracts.case import seal_package

        for arm in packages:
            body = read(target / arm / "case-package.json")
            body["design"]["seed_contract"] = provenance(target, arm, seed, manifest["files"])
            # Carry only the exact, hash-bound review-page context marker from
            # this arm's immutable source package. Revisions cannot edit it.
            source_package = read(source / arm / "case-package.json")
            review_marker = source_package.get("design", {}).get("seed_v2_review_context")
            if review_marker:
                body["design"]["seed_v2_review_context"] = review_marker
            write(target / arm / "case-package.json", seal_package(body).model_dump())
    if snapshot(source, include_fidelity=False)[2] != identity:
        raise ValueError("Source evidence changed before repair commit")
    write(
        target / "generation-complete.json",
        {
            "seed": manifest["seed"],
            "seed_hash": manifest["seed_hash"],
            "files": manifest["files"],
            "design_mode": mode,
            "packages": {arm: digest(read(target / arm / "case-package.json")) for arm in ALL_ARMS},
            **(
                {"overall_review_partition": "by-arm"}
                if partition_review or manifest.get("overall_review_partition") == "by-arm"
                else {}
            ),
        },
    )
    return True


def repair_once(source, template, seconds=3600, runtime_root=None):
    """Reserve before calling any model; crashed or rejected repair consumes its budget."""
    from .family_release import snapshot
    from .family_worker import supervise

    source = Path(source).resolve()
    with (source / "semantic-repair.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity = snapshot(source, include_fidelity=False)[2]
        budget_file = source / "semantic-repair-budget.json"
        target = source / "semantic-revisions/revision-01"
        if budget_file.exists():
            if read(budget_file)["identity"] != identity:
                raise ValueError("Repair source evidence changed")
            if (target / "generation-complete.json").exists():
                manifest = read(target / "generation-complete.json")
                hashes = {arm: digest(read(target / arm / "case-package.json")) for arm in ALL_ARMS}
                if manifest["packages"] != hashes or digest(read(manifest["seed"])) != manifest["seed_hash"]:
                    raise ValueError("Completed repair package or Seed changed")
                return target
            # Terminal or partial revision is preserved; never spend another model call.
            return None
        write(
            budget_file,
            {
                "identity": identity,
                "limit": 1,
                "used": 1,
                "revision": str(target),
                "started_epoch": time.time(),
            },
        )
        runtime_root = Path(runtime_root or ROOT)
        command = [
            sys.executable,
            "-m",
            "rho_bench.application.family_semantic_repair",
            str(source),
            str(target),
            str(template),
        ]
        supervise(
            command,
            source / "semantic-repair-worker",
            seconds,
            env={
                **os.environ,
                "PYTHONPATH": str(runtime_root / "src"),
                "RHO_BENCH_STAGE_POLICY": "field-contract"
                if read(source / "generation-complete.json").get("design_mode") == "field-contract"
                else "pi",
            },
            cwd=runtime_root,
        )
        return target if (target / "generation-complete.json").exists() else None


if __name__ == "__main__":
    options = read(sys.argv[4]) if len(sys.argv) > 4 else {}
    execute_revision(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), **options)
