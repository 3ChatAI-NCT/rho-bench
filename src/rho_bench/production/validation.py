"""Case integrity checks; semantic acceptance remains with the author and reviewer."""

from rho_bench.common import digest


def validate_primary_checks(rubric, targets, business):
    """A principle/gap can be primary without inventing a numbered rule branch."""
    from rho_bench.contracts.state_checks import validate_methods

    validate_methods(rubric)
    elements = {e["id"] for e in business["elements"]}
    branches = {b["id"]: set(b["element_ids"]) for b in business["branches"]}
    ids = [r["id"] for r in rubric]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate Judge IDs")
    for index, row in enumerate(rubric):
        prefix = f"/judge_rubric/{index} ({row['id']})"
        if not row["element_ids"]:
            raise ValueError(
                f"{prefix}/element_ids must contain at least one existing business card ID; the list is empty"
            )
        missing_elements = sorted(set(row["element_ids"]) - elements)
        missing_branches = sorted(set(row["branch_ids"]) - branches.keys())
        if missing_elements or missing_branches:
            raise ValueError(
                f"{prefix}: absent element_ids={missing_elements}; absent branch_ids={missing_branches}"
            )
        if any(not branches[b].intersection(row["element_ids"]) for b in row["branch_ids"]):
            raise ValueError("Judge branch is not owned by any referenced card")
    for target in targets:
        branch = target.get("branch_id")
        if target["element_id"] not in elements or (
            branch and target["element_id"] not in branches.get(branch, set())
        ):
            raise ValueError("Invalid primary measurement target")
        if not any(
            target["element_id"] in r["element_ids"] and (not branch or branch in r["branch_ids"])
            for r in rubric
        ):
            raise ValueError("Missing primary measurement binding: " + str(target))


def validate_generated_case(
    case,
    seed,
    business,
    source_id,
    documents=None,
    *,
    scene_kind="beauty",
    scene_version="v25",
    reference_directory=None,
):
    from rho_bench.scenes.registry import get_scene
    from rho_bench.planning.materials.sources import SOURCES, model_documents, validate_citations

    if case["seed_id"] != seed["id"]:
        raise ValueError("Generated case changed Seed ID")
    validate_primary_checks(case["judge_rubric"], seed["primary_checks"], business)
    validate_citations(case["source_evidence"], documents or model_documents(source_id))
    scene = get_scene(scene_kind, scene_version)
    assets = scene.compile_assets(SOURCES / source_id)
    initial = scene.validate_execution(case, assets)
    from rho_bench.evaluation.state.checks import validate_paths

    validate_paths(case["judge_rubric"], initial)
    reference = {}
    if scene_kind == "saas":
        from rho_bench.scenes.saas.replay import validate_reference

        reference = {"reference_replay": validate_reference(case, assets, reference_directory)}
    return {
        "status": "passed",
        "initial_state_hash": digest(initial),
        **reference,
        "scope": "schema_references_initialization_state_paths_only",
        "semantic_acceptance": "separate",
    }
