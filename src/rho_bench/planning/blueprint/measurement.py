"""Evidence contracts for card/world mappings and annotated Seeds.

These checks validate IDs and handoff integrity, never infer business meaning.
"""

from copy import deepcopy
from pathlib import Path
from rho_bench.common import digest, read

RESULT_LABELS = ("达成转化", "留住机会", "正确不转化", "正确转交")


def case_directories(batch, case_id, default):
    """Resolve explicit recovery lineage inside this batch; never overwrite a failed attempt."""
    batch = Path(batch).resolve()
    index = batch / "case-index.json"
    entry = read(index).get("cases", {}).get(case_id, {}) if index.exists() else {}
    paths = [*entry.get("previous", []), entry.get("directory", str(default))]
    resolved = [(batch / path).resolve() for path in paths]
    if any(not path.is_relative_to(batch) for path in resolved):
        raise ValueError("Case recovery points outside this batch")
    if len(resolved) != len(set(resolved)):
        raise ValueError("Duplicate case recovery workspace")
    return resolved


def validate_review_scope(review, expected):
    """Require every assigned item; extra declared source references add no coverage."""
    assigned = set(expected)
    declared = set(review["reviewed_ids"])
    missing = assigned - declared
    if missing:
        raise ValueError("Review omitted assigned IDs: " + str(sorted(missing)))
    for finding in review["findings"]:
        # Slash explicitly separates several IDs, never infer objects from prose.
        targets = {part.strip() for part in finding["object_id"].split("/")}
        if not targets or not targets <= assigned:
            raise ValueError("Finding outside assigned scope: " + finding["object_id"])
    if review["verdict"] == "no_blockers" and any(f["severity"] == "blocking" for f in review["findings"]):
        raise ValueError("Review verdict contradicts blocking findings")
    return {
        "covered_assigned_ids": sorted(assigned),
        "additional_declared_ids": sorted(declared - assigned),
        "coverage_denominator": len(assigned),
    }


def units(cards):
    return {
        b["branch_id"] if b else c["element_id"]: {"card": c, "branch": b}
        for c in cards
        for b in (c.get("branches") or [None])
    }


def graph_objects(world):
    return {
        (kind, x["id"])
        for kind, field in [
            ("transition", "transitions"),
            ("constraint", "constraints"),
            ("relation", "relations"),
        ]
        for x in world.get(field, [])
    }


def validate_bindings(rows, cards, world):
    expected = units(cards)
    ids = [r["unit_id"] for r in rows]
    if len(ids) != len(set(ids)) or set(ids) != set(expected):
        raise ValueError(
            f"Mapping inventory mismatch: missing={sorted(set(expected) - set(ids))}, extra={sorted(set(ids) - set(expected))}"
        )
    known = graph_objects(world)
    for r in rows:
        if r["card_id"] != expected[r["unit_id"]]["card"]["element_id"]:
            raise ValueError("Wrong card owner: " + r["unit_id"])
        if any((t["kind"], t["id"]) not in known for t in r["targets"]):
            raise ValueError("Unknown graph target: " + r["unit_id"])
        if r["disposition"] != "unresolved" and not r["targets"]:
            raise ValueError("Resolved binding must have graph anchors: " + r["unit_id"])
        if (r["disposition"] == "extended") != (r["extension"] is not None):
            raise ValueError("Extension/disposition mismatch: " + r["unit_id"])
        if r["disposition"] != "unresolved" and not all(
            r[k].strip() for k in ("condition", "responsibility", "scope", "explanation")
        ):
            raise ValueError("Missing binding explanation: " + r["unit_id"])
    return {
        "inventory": len(expected),
        "mapped": sum(r["disposition"] == "existing" for r in rows),
        "extended": sum(r["disposition"] == "extended" for r in rows),
        "unresolved": [r["unit_id"] for r in rows if r["disposition"] == "unresolved"],
        "integrity": "passed",
        "semantic_review": "separate",
    }


def assemble_world(base, rows, source_hash):
    world = deepcopy(base)
    world["measurement_source_hash"] = source_hash
    world["measurement_bindings"] = rows
    world["semantic_extensions"] = [
        {
            "id": "MX-" + r["unit_id"],
            "card_id": r["card_id"],
            "unit_id": r["unit_id"],
            "anchors": r["targets"],
            **r["extension"],
        }
        for r in rows
        if r["extension"]
    ]
    world["measurement_revision"] = "card-world-1"
    # Old graph provenance remains inspectable; annotations do not rewrite its sources.
    world["base_world_hash"] = digest(base)
    return world


def validate_annotations(rows, seeds, cards, bindings, types):
    known_units = units(cards)
    card_ids = {c["element_id"] for c in cards}
    constraint_ids = {t["id"] for b in bindings for t in b["targets"] if t["kind"] == "constraint"}
    mapped = {b["unit_id"]: b for b in bindings}
    type_ids = {t["id"] for t in types}
    ids = [r["seed_id"] for r in rows]
    expected = {s["id"] for s in seeds}
    if len(ids) != len(set(ids)) or set(ids) != expected:
        raise ValueError(
            f"Seed annotation inventory mismatch: missing={sorted(expected - set(ids))}, extra={sorted(set(ids) - expected)}"
        )
    errors = []
    for r in rows:
        if r["user_type_id"] not in type_ids:
            raise ValueError("Unknown customer type: " + r["seed_id"])
        if r["expected_result_label"] is not None and r["expected_result_label"] not in RESULT_LABELS:
            raise ValueError("Unknown result label")
        refs = r["primary_units"] + r["background_units"] + r["ongoing_units"]
        for field in ("primary_units", "background_units", "ongoing_units"):
            allowed = set(known_units) | card_ids | (constraint_ids if field == "ongoing_units" else set())
            unknown = set(r[field]) - allowed
            if unknown:
                errors.append({"seed_id": r["seed_id"], "field": field, "unknown_ids": sorted(unknown)})
        if len(r["primary_units"]) != len(set(r["primary_units"])):
            raise ValueError("Duplicate primary unit")
        if r["status"] == "ready":
            if (
                not r["primary_units"]
                or not r["expected_result_label"]
                or not r["expected_result_description"].strip()
            ):
                raise ValueError("Ready Seed missing primary measurement or result")
            if any(
                b["disposition"] == "unresolved" and (b["unit_id"] in refs or b["card_id"] in refs)
                for b in bindings
            ):
                raise ValueError("Ready Seed depends on unresolved mapping: " + r["seed_id"])
    if errors:
        raise ValueError("Unknown measurement references: " + str(errors))
    return {
        "integrity": "passed",
        "total": len(rows),
        "ready": sum(r["status"] == "ready" for r in rows),
        "pending": [r["seed_id"] for r in rows if r["status"] != "ready"],
        "reference_contract": "cards_or_branches; world_constraints_only_in_ongoing; card_reference_is_not_all_branch_coverage",
    }


def distribution(selected, annotations, seeds):
    by_id = {r["seed_id"]: r for r in annotations}
    seed_by_id = {s["id"]: s for s in seeds}
    if len(selected) != len(set(selected)) or not set(selected) <= by_id.keys():
        raise ValueError("Duplicate or unknown selected Seed")
    counts = {k: {} for k in ("structure", "primary_type", "user_type", "expected_result")}
    for sid in selected:
        row = by_id[sid]
        if row["status"] != "ready":
            raise ValueError("Cannot select pending Seed: " + sid)
        values = {
            "structure": seed_by_id[sid]["kind"],
            "primary_type": row["primary_type"],
            "user_type": row["user_type_id"],
            "expected_result": row["expected_result_label"],
        }
        for key, value in values.items():
            counts[key][value] = counts[key].get(value, 0) + 1
    return {
        "denominator": len(selected),
        "counts": counts,
        "meaning": "design_targets_not_observed_agent_results",
    }


# Historical callers may keep these imports during migration.
from rho_bench.production.validation import validate_primary_checks, validate_generated_case
