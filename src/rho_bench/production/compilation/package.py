"""Compile author deliveries into self-contained, versioned case packages."""

from copy import deepcopy
from rho_bench.common import read
from rho_bench.contracts.case import EXECUTION_FIELDS, EVALUATION_FIELDS, seal_package
from rho_bench.scenes.registry import get_scene


def build_package(spec, assets, persona, scene_kind="beauty", scene_version="v25"):
    adapter = get_scene(scene_kind, scene_version)
    adapter.validate_assets(assets)
    from rho_bench.evaluation.state.checks import validate_paths

    if any(r.get("evaluation", {}).get("mode") in {"state", "hybrid"} for r in spec["judge_rubric"]):
        dynamic_fields = (
            adapter.final_dynamic_fields(assets) if hasattr(adapter, "final_dynamic_fields") else {}
        )
        validate_paths(spec["judge_rubric"], adapter.validate_execution(spec, assets), dynamic_fields)
    fields = EXECUTION_FIELDS + (("organization_instruction",) if "organization_instruction" in spec else ())
    evaluation_fields = EVALUATION_FIELDS
    if scene_kind == "saas" and "expect_db" in spec:
        evaluation_fields += ("expect_db", "expect_outcome")
    return seal_package(
        {
            "case_id": spec["seed_id"],
            "scene_kind": scene_kind,
            "scene_version": scene_version,
            "schema_version": "case-package-2" if "organization_instruction" in spec else "case-package-1",
            "execution": {k: deepcopy(spec[k]) for k in fields},
            "evaluation": {k: deepcopy(spec[k]) for k in evaluation_fields},
            "assets": adapter.prepare_assets(assets),
            "persona": deepcopy(persona),
            "design": {k: deepcopy(v) for k, v in spec.items() if k not in fields + evaluation_fields},
        }
    )


def build_job_package(spec, job, assets, persona):
    # Bind source-backed business policies at compilation, before participant views are frozen.
    from rho_bench.production.validation import validate_primary_checks

    business = read(job["files"]["business"])
    validate_primary_checks(spec["judge_rubric"], job["seed"]["primary_checks"], business)
    if job.get("business_policies"):
        adapter = get_scene(job.get("scene_kind", "beauty"), job.get("scene_version", "v25"))
        assets = adapter.apply_authoring_policies(assets, job["business_policies"])
    return build_package(
        spec, assets, persona, job.get("scene_kind", "beauty"), job.get("scene_version", "v25")
    )
