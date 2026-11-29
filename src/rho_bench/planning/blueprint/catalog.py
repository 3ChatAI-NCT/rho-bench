"""Reference integrity for authored candidate blueprints."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_catalog(catalog, world):
    transitions = {t["id"] for t in world["transitions"]}
    relations = {r["id"] for r in world.get("relations", [])}
    regions = {r["id"] for r in world["regions"]}
    ids = set()
    for c in catalog["candidates"]:
        if c["id"] in ids:
            raise ValueError("Duplicate candidate ID")
        ids.add(c["id"])
        if (
            not set(c["transition_ids"]) <= transitions
            or not set(c["relation_ids"]) <= relations
            or not set(c["region_ids"]) <= regions
        ):
            raise ValueError("Unknown world reference")
        if not c["transition_ids"] and not c["relation_ids"]:
            raise ValueError("Candidate must reference world")
        for field in [
            "customer_hypothesis",
            "measurement_goal",
            "expected_direction",
            "discriminating_error",
            "combination_notes",
            "evidence",
        ]:
            if not c.get(field):
                raise ValueError("Missing candidate field: " + field)
    if catalog.get("schema_version") == "candidate-blueprint-2":
        topics = {t["id"] for t in catalog["topics"]}
        rules = {r["id"]: r for r in catalog["composition_rules"]}
        world_constraints = {c["id"] for c in world["constraints"]}
        if len(topics) != len(catalog["topics"]) or len(rules) != len(catalog["composition_rules"]):
            raise ValueError("Duplicate topic or combination ID")
        for rule in rules.values():
            if (
                not set(rule["basis"]["relation_ids"]) <= relations
                or not set(rule["basis"]["constraint_ids"]) <= world_constraints
            ):
                raise ValueError("Unknown combination basis")
            if not rule.get("evidence"):
                raise ValueError("Missing combination evidence")
        for c in catalog["candidates"]:
            if c["topic_id"] not in topics or not set(c["composition_rule_ids"]) <= rules.keys():
                raise ValueError("Unknown topic or combination")
            if not set(c["constraint_ids"]) <= world_constraints:
                raise ValueError("Unknown constraint")
            if c.get("seed_admission", {}).get("level") != "seed_only" or not c.get("deferred_checks"):
                raise ValueError("Seed review must keep full-case checks deferred")
        ledger = catalog["expansion_ledger"]
        for key, expected, reference_field in [
            ("transitions", transitions, "transition_ids"),
            ("constraints", world_constraints, "constraint_ids"),
        ]:
            entries = ledger[key]
            if len(entries) != len(expected) or {row["id"] for row in entries} != expected:
                raise ValueError("Incomplete expansion ledger")
            for row in entries:
                actual = {c["id"] for c in catalog["candidates"] if row["id"] in c[reference_field]}
                if set(row["seed_ids"]) != actual:
                    raise ValueError("Ledger does not match candidate references")
        for row in ledger["compositions"]:
            if row["id"] not in rules:
                raise ValueError("Unknown combination ledger entry")
            for variant, candidate_ids in row["variants"].items():
                actual = {
                    c["id"]
                    for c in catalog["candidates"]
                    if row["id"] in c["composition_rule_ids"] and c["condition_variant"] == variant
                }
                if set(candidate_ids) != actual:
                    raise ValueError("Combination ledger does not match")
