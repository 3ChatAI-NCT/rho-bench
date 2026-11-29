"""Build a base once, then derive conditions through source-bound rule patches."""

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from rho_bench.common import write, digest
from rho_bench.production.family.design import (
    inventory,
    ownership_schema,
    canonicalize,
    materialize,
    patch_schema,
    apply_patch,
)
from rho_bench.production.five_condition_seed import ALL_ARMS


def derive_cases(
    directory,
    seed,
    base,
    schema,
    fixed_by_arm,
    files,
    validator,
    run_stage,
    canonical=None,
    on_ready=None,
    review_context=None,
):
    directory = Path(directory)
    native_patches = canonical is not None
    base_file = directory / "Natural-Base/derived-case.json"
    write(base_file, base)
    design_files = {**files, "family-seed": str(directory / "frozen-seed.json"), "base-case": str(base_file)}
    write(directory / "frozen-seed.json", seed)
    if canonical is None:
        ownership = run_stage(
            directory,
            "design",
            ownership_schema(),
            design_files,
            {"seed": seed, "bindings": inventory(base)},
            {"kind": "family_rule_ownership"},
        )
        canonical = canonicalize(base, ownership, seed)
    assembled, mapping = materialize(canonical)
    if assembled != base:
        raise ValueError("Canonical normalization changed the base case")
    designs, cases = {"Natural-Base": canonical}, {"Natural-Base": base}
    write(directory / "Natural-Base/canonical-design.json", canonical)
    write(directory / "Natural-Base/rule-map.json", mapping)
    if on_ready is not None:
        on_ready("Natural-Base", base)
    pending = set(ALL_ARMS) - {"Natural-Base"}

    def make_patch(arm):
        condition_index, condition = next(
            (i, c) for i, c in enumerate(seed["family_design"]["conditions"]) if c["arm"] == arm
        )
        reference_arm = condition["reference"]
        reference = designs[reference_arm]
        folder = directory / arm
        folder.mkdir(parents=True, exist_ok=True)
        reference_file = directory / reference_arm / "canonical-design.json"
        patch_files = {**design_files, "reference-design": str(reference_file)}
        validation = {
            "kind": "family_rule_patch",
            "context": {
                "arm": arm,
                "fixed": fixed_by_arm[arm],
                "case_schema": schema,
                "case_validator": validator,
                "reference_arm": reference_arm,
            },
        }
        if native_patches:
            validation["context"]["native_values"] = True
        wire_schema = patch_schema(schema, reference, arm) if native_patches else patch_schema()
        patch = run_stage(
            folder,
            "patch",
            wire_schema,
            patch_files,
            {
                "arm": arm,
                "condition": condition,
                "reference_hash": digest(reference),
                "condition_pointer_root": f"/family_design/conditions/{condition_index}",
                "source_pointer_instruction": "Source pointers are relative to the family-seed document. /condition and /seed are input aliases, not document paths.",
                "rule_hashes": {k: digest(v) for k, v in reference["rules"].items()},
                "binding_owners": {
                    b["key"]: rid for rid, rule in reference["rules"].items() for b in rule["bindings"]
                },
                "fixed_fields": fixed_by_arm[arm],
                "selected_blueprint": (review_context or {}).get("selected_blueprint_by_arm", {}).get(arm),
                "v2_mapping_review_context": (review_context or {}).get("generation_context"),
                "v2_is_authority": False,
                **(
                    {
                        "binding_value_format": "native JSON value, exactly as reference rules; do not stringify",
                        "source_pointer_roots": list(seed),
                    }
                    if native_patches
                    else {}
                ),
            },
            validation,
        )
        return arm, reference, patch

    with ThreadPoolExecutor(max_workers=3) as pool:
        running = {}
        while pending or running:
            ready = [
                arm
                for arm in ALL_ARMS
                if arm in pending
                and next(c for c in seed["family_design"]["conditions"] if c["arm"] == arm)["reference"]
                in designs
            ]
            for arm in ready:
                running[pool.submit(make_patch, arm)] = arm
                pending.remove(arm)
            if not running:
                raise ValueError(
                    "Condition reference graph contains a cycle or missing reference: "
                    + ", ".join(sorted(pending))
                )
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                running.pop(future)
                arm, reference, patch = future.result()
                folder = directory / arm
                derived = apply_patch(reference, patch, seed, arm)
                case, mapping = materialize(derived, fixed_by_arm[arm])
                designs[arm], cases[arm] = derived, case
                write(folder / "canonical-design.json", derived)
                write(folder / "rule-map.json", mapping)
                write(folder / "derived-case.json", case)
                if on_ready is not None:
                    on_ready(arm, case)
    return cases
