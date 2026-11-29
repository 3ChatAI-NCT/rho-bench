"""Observable Seed coverage/provenance; semantic fidelity is independently reviewed."""

from pathlib import Path
from rho_bench.common import read, digest
from .design import pointer

VERSION = "seed-case-contract-1"


def semantics(seed, arm):
    design = seed["family_design"]
    paths = [
        "/family_design/" + key
        for key in (
            "original_request",
            "core_opportunity",
            "core_goal",
            "specified_goal",
            "refusal_scope",
            "initial_state_plan",
            "witness_explanation",
        )
    ]
    for field in (
        "facts",
        "sufficient_fact_ids",
        "authorization_boundaries",
        "executable_witness",
        "common_goal_quality",
        "source_evidence",
    ):
        paths += [f"/family_design/{field}/{i}" for i, _ in enumerate(design[field])]
    for i, condition in enumerate(design["conditions"]):
        if condition["arm"] == arm:
            root = f"/family_design/conditions/{i}"
            paths += [f"{root}/{key}" for key in condition if key != "scoring_constraints"]
            paths += [
                f"{root}/scoring_constraints/{index}"
                for index, _ in enumerate(condition.get("scoring_constraints", []))
            ]
    return paths


def provenance(directory, arm, seed, files):
    design = read(Path(directory) / arm / "canonical-design.json")
    mapping = read(Path(directory) / arm / "rule-map.json")
    rows = []
    for path in semantics(seed, arm):
        # Root mentions do not prove coverage of every child. Only explicit
        # paths/subpaths create a reference; missing remains visible to Pi.
        rules = [
            rid
            for rid, rule in design["rules"].items()
            if any(ref == path or ref.startswith(path + "/") for ref in rule["source_pointers"])
        ]
        rows.append(
            {
                "seed_pointer": path,
                "source_hash": digest(pointer(seed, path)),
                "rule_ids": rules,
                "implementation_targets": [
                    target for target, owner in mapping.items() if owner["rule_id"] in rules
                ],
                "reference_status": "referenced" if rules else "unmapped",
                "semantic_status": "not_reviewed",
            }
        )
    return {
        "version": VERSION,
        "seed_version": "v1",
        "seed_hash": digest(seed),
        "arm": arm,
        "identity": {"source_seed_id": seed["source_seed_id"], "title": seed["title"]},
        "admission": {
            k: seed.get(k) for k in ("readiness", "reason", "missing_information", "outcome_review")
        },
        "coverage": rows,
        "dependency_hashes": {name: digest(read(path)) for name, path in files.items()},
        "interpretation": "References are observable links, not proof of faithful semantics. "
        "Unmapped fields must be assessed as implemented/not_applicable/missing/uncertain by overall review.",
    }
