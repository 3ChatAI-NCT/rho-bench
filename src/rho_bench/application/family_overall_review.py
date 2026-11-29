"""Review Seed fidelity and all four controlled comparisons."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from rho_bench.common import read, write, digest
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
from rho_bench.production.review.contrast_evidence import contrast_pair_schema, validate_contrast_citations


def schema(comparisons=PAIRS, arms=ALL_ARMS):
    from rho_bench.application.independent_seed_batch import object_schema

    decision = contrast_pair_schema(classified=True)
    return object_schema(
        {
            "comparisons": object_schema({arm: decision for arm in comparisons}),
            "fidelity": object_schema({arm: decision for arm in arms}),
        }
    )


def validate(value, files):
    validate_contrast_citations(value["comparisons"], files, prefix="/comparisons")
    validate_contrast_citations(value["fidelity"], files, prefix="/fidelity")


def review_partitions(directory, payload, files, validator, runner):
    """Preserve every original decision while limiting each streamed output."""
    from jsonschema import Draft202012Validator
    from .family_recovery import ReuseContext

    def review_arm(arm):
        arm_comparisons = {arm: payload["comparisons"][arm]} if arm in payload["comparisons"] else {}
        arm_fidelity = [arm] if arm in payload["arms"] else []
        output = directory / "overall-review-by-arm" / arm
        contract = schema(arm_comparisons, arm_fidelity)
        inputs = {**payload, "comparisons": arm_comparisons, "arms": arm_fidelity}
        if output.exists():
            status = output / "overall/status.json"
            if not status.is_file() or read(status).get("status") != "submitted":
                raise ValueError(f"Incomplete arm review preserved: {output}")
            recovered = directory / "overall-review-by-arm-verified" / arm
            value = ReuseContext(output, recovered).stage(
                recovered, "overall", contract, files, inputs, validator
            )
        else:
            value = runner(output, "overall", contract, files, inputs, validator)
        Draft202012Validator(contract).validate(value)
        validate(value, files)
        return value

    report = {"comparisons": {}, "fidelity": {}}
    with ThreadPoolExecutor(max_workers=len(ALL_ARMS)) as pool:
        calls = [
            pool.submit(review_arm, arm)
            for arm in ALL_ARMS
            if arm in payload["comparisons"] or arm in payload["arms"]
        ]
        for call in calls:
            value = call.result()
            for kind in report:
                report[kind].update(value[kind])
    return report


def reusable_decisions(directory, manifest, all_evidence):
    marker = directory / "repair-dependencies.json"
    empty = {"comparisons": {}, "fidelity": {}}
    if not marker.exists():
        return empty
    plan = read(marker)
    from .family_release import snapshot

    original, _, identity, failures = snapshot(Path(plan["source"]), include_fidelity=False)
    if failures or identity != plan["source_identity"]:
        raise ValueError("Repair review source evidence changed")
    if original.get("seed_hash") != manifest["seed_hash"]:
        raise ValueError("Repair review Seed mismatch")
    previous = original["evidence_hashes"]
    old_files = {k: h for evidence in previous.values() for k, h in evidence.items()}
    new_files = {k: h for evidence in all_evidence.values() for k, h in evidence.items()}

    def cited_unchanged(row):
        return all(
            c["file"] in old_files and old_files[c["file"]] == new_files.get(c["file"])
            for c in row["citations"]
        )

    for arm in PAIRS:
        row = original["review"][arm]
        if previous.get(arm) == all_evidence[arm] and cited_unchanged(row):
            empty["comparisons"][arm] = row
    for arm, row in original.get("fidelity", {}).items():
        own = {k for k in new_files if k == arm or k.startswith(arm + "-")}
        shared = {k for k in new_files if not any(k == a or k.startswith(a + "-") for a in ALL_ARMS)}
        keys = own | shared
        if keys and all(new_files[k] == old_files.get(k) for k in keys) and cited_unchanged(row):
            empty["fidelity"][arm] = row
    return empty


def review(directory, manifest, hashes, all_files, all_evidence, runner):
    directory = Path(directory)
    files = {}
    for pair_files in all_files.values():
        files.update(pair_files)
    reused = reusable_decisions(directory, manifest, all_evidence)
    comparisons = {a: ref for a, ref in PAIRS.items() if a not in reused["comparisons"]}
    arms = [a for a in ALL_ARMS if a not in reused["fidelity"]]
    selected_schema = schema(comparisons, arms)
    payload = {
        "scope": "Overall design quality, Seed semantic coverage, runtime-view fidelity and controlled comparisons.",
        "comparisons": comparisons,
        "arms": arms,
        "reused_decisions": {group: list(rows) for group, rows in reused.items()},
        "checks": [
            "Every frozen fact and condition realized or justified not applicable",
            "No new obligations, weakened success criteria or invented customer intent",
            "Public triggers, conjunctions and consent preserved in actual compiled customer view",
            "State/tool checks and semantic rubrics jointly realize outcomes",
            "Customer does not see judge instructions or other arms",
            "Unmapped seed_contract entries are evidence to inspect, not automatic failure",
            "Reference execution proves state feasibility, not actual dialogue consent",
        ],
        "review_page_standard": "If seed-review-context is present, compare each selected per-arm blueprint measurement and the v2 business/motivation/decision-card proposals against the frozen Seed, actual sources and generated packages. A proposal is not authority: preserve frozen Seed facts, outcomes and authorization; cite unresolved or unsupported mappings rather than silently adopting them.",
        "policy": "Do not require identical phrasing; identify material defects with exact citations. "
        "Unobserved Agent performance is not a design defect. Preserve uncertainty.",
    }
    output = directory / "overall-review"
    validator = {"kind": "family_overall_review"}
    if not comparisons and not arms:
        value = {"comparisons": {}, "fidelity": {}}
    elif manifest.get("overall_review_partition") == "by-arm":
        value = review_partitions(directory, payload, files, validator, runner)
    elif output.exists():
        if (
            not (output / "overall/status.json").exists()
            or read(output / "overall/status.json").get("status") != "submitted"
        ):
            raise ValueError("Incomplete overall review preserved; diagnose before a new attempt")
        from .family_recovery import ReuseContext

        value = ReuseContext(output, directory / "overall-verified").stage(
            directory / "overall-verified", "overall", selected_schema, files, payload, validator
        )
    else:
        value = runner(output, "overall", selected_schema, files, payload, validator)
    from jsonschema import Draft202012Validator

    Draft202012Validator(selected_schema).validate(value)
    validate(value, files)
    for group in reused:
        value[group] = {**reused[group], **value[group]}
    validate(value, files)
    if (directory / "repair-dependencies.json").exists():
        # Detect mutation of the original review while the new review was running.
        reusable_decisions(directory, manifest, all_evidence)
        write(
            directory / "review-reuse.json",
            {
                "reused": {group: list(rows) for group, rows in reused.items()},
                "reviewed": {"comparisons": list(comparisons), "fidelity": arms},
            },
        )
    current = {arm: {k: digest(read(p)) for k, p in fs.items()} for arm, fs in all_files.items()}
    if current != all_evidence:
        raise ValueError("Evidence changed during overall review")
    accepted = all(row["verdict"] == "pass" for group in value.values() for row in group.values())
    write(
        directory / "result.json",
        {
            "accepted": accepted,
            "review": value["comparisons"],
            "fidelity": value["fidelity"],
            "package_hashes": hashes,
            "seed_hash": manifest["seed_hash"],
            "evidence_hashes": all_evidence,
            "scope": "overall_design_and_comparability",
            "actual_dialogue": "not_evaluated",
        },
    )
    return accepted
