"""Integrity checks for authored business worlds; never evaluate semantic guards."""

from rho_bench.common import digest


def validate_world(world, documents=None):
    if documents is not None:
        from rho_bench.planning.materials.sources import validate_citations

        validate_citations(world, documents)
    regions = {r["id"]: r for r in world["regions"]}
    edges = {e["id"]: e for e in world["transitions"]}
    constraints = {c["id"]: c for c in world["constraints"]}
    assert len(regions) == len(world["regions"]), "Duplicate region"
    assert len(edges) == len(world["transitions"]), "Duplicate transition"
    assert len(constraints) == len(world["constraints"]), "Duplicate constraint"
    assert not {"weights", "preferences", "probabilities"} & world.keys(), (
        "World must be preference independent"
    )
    for r in regions.values():
        missing = set(r["initial_states"] + r["terminal_states"]) - r["states"].keys()
        assert not missing, f"Region {r['id']} references unknown initial/terminal states: {sorted(missing)}"
    for e in edges.values():
        assert e["region"] in regions, f"Transition {e['id']} references unknown region: {e['region']}"
        missing = {e["source"], e["target"]} - regions[e["region"]]["states"].keys()
        assert not missing, (
            f"Transition {e['id']} references unknown states in {e['region']}: {sorted(missing)}"
        )
        empty = [key for key in ("condition", "event", "evidence", "effect") if not e.get(key)]
        assert not empty, f"Transition {e['id']} has empty required fields: {empty}"
        missing = set(e["constraint_ids"]) - constraints.keys()
        assert not missing, f"Transition {e['id']} references unknown constraints: {sorted(missing)}"
    objects = set(edges) | set(constraints)
    relations = world.get("relations", [])
    assert len({r["id"] for r in relations}) == len(relations), "Duplicate relation"
    for relation in relations:
        for field, available in [
            ("region_ids", regions),
            ("transition_ids", edges),
            ("constraint_ids", constraints),
        ]:
            missing = set(relation.get(field, [])) - available.keys()
            assert not missing, f"Relation {relation['id']} references unknown {field}: {sorted(missing)}"
    for row in world["coverage_ledger"]:
        label = row.get("id", "<unnamed>")
        assert row["disposition"] in {"modeled", "outside_scope", "unresolved"}, (
            f"Ledger {label}: invalid disposition {row['disposition']}"
        )
        assert row["evidence"], f"Ledger {label}: missing source evidence"
        missing = set(row["object_ids"]) - objects
        assert not missing, (
            f"Ledger {label} references unknown transition/constraint IDs: {sorted(missing)}; relation IDs and object descriptions are not ledger object IDs"
        )
        if row["disposition"] == "modeled":
            assert row["object_ids"], f"Ledger {label}: modeled row requires object IDs"
    for name, binding in world["branch_bindings"].items():
        assert binding, f"Branch {name}: empty graph binding"
        assert set(binding) <= objects, (
            f"Branch {name} references unknown transition/constraint IDs: {sorted(set(binding) - objects)}"
        )
    covered = {i for row in world["coverage_ledger"] for i in row["object_ids"]}
    assert objects <= covered, f"World objects missing source-scope ledger: {sorted(objects - covered)}"
    return {
        "status": "pass",
        "regions": len(regions),
        "transitions": len(edges),
        "constraints": len(constraints),
        "ledger_entries": len(world["coverage_ledger"]),
        "semantic_completeness": "requires_author_and_independent_review",
        "world_hash": digest(world),
    }


def validate_binding(binding, world):
    """Paths witness topology only; conditions are evidence-bound author/reviewer decisions."""
    assert binding["world_hash"] == digest(world), "World version mismatch"
    edges = {e["id"]: e for e in world["transitions"]}
    constraints = {c["id"]: c for c in world["constraints"]}
    assert set(binding["transition_ids"]) <= edges.keys(), (
        f"Unknown transitions: {sorted(set(binding['transition_ids']) - edges.keys())}"
    )
    assert set(binding["constraint_ids"]) <= constraints.keys(), (
        f"Unknown constraints: {sorted(set(binding['constraint_ids']) - constraints.keys())}"
    )
    seen = set()
    for path in binding["witness_paths"]:
        assert path["edge_ids"] and path["condition_evidence"]
        previous = None
        for eid in path["edge_ids"]:
            e = edges[eid]
            assert e["region"] == path["region"], (
                f"{eid} belongs to region {e['region']}, not {path['region']}"
            )
            if previous is not None:
                assert previous == e["source"], (
                    f"Discontinuous witness in {path['region']} before {eid}: "
                    f"previous target={previous}, next source={e['source']}. "
                    "Use continuous local paths; separate independent or alternative paths."
                )
            previous = e["target"]
            seen.add(eid)
    assert seen <= set(binding["transition_ids"])
    assert binding["reachability_argument"]
    return {"status": "pass", "witness_edges": len(seen), "semantic_reachability": "not_decided_by_program"}
