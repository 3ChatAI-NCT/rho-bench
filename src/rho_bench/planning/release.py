"""Publish an explicit author's decision bound to a coherent planning revision."""

from rho_bench.common import read, write, digest
from rho_bench.planning.world.model import validate_world
from rho_bench.planning.blueprint.catalog import validate_catalog
from rho_bench.planning.blueprint.measurement import validate_annotations, validate_bindings


def validate_release(batch):
    record = read(batch / "integration.json")
    # Older published batches carry a full shared-input hash map.
    hashes = record.get("published_hashes") or {
        "world": record.get("world_hash"),
        "catalog": record.get("catalog_hash"),
    }
    if not hashes.get("world") or not hashes.get("catalog"):
        raise ValueError("Planning release lacks world/catalog identity")
    for name, expected in hashes.items():
        if "/" in name or "\\" in name or name in {".", ".."}:
            raise ValueError("Invalid released input name")
        if digest(read(batch / "shared" / (name + ".json"))) != expected:
            raise ValueError("Planning input changed after release: " + name)
    return record


def publish(batch, decision, store):
    shared = batch / "shared"
    world = read(shared / "world.json")
    catalog = read(shared / "catalog.json")
    if (
        decision.get("decision") != "publish"
        or not decision.get("reason")
        or decision.get("world_hash") != digest(world)
        or decision.get("catalog_hash") != digest(catalog)
    ):
        raise ValueError("An evidence-bound author decision is required for this exact revision")
    if (batch / "integration.json").exists():
        raise ValueError("Publish a new batch revision; do not overwrite the previous release")
    validate_world(world)
    validate_catalog(catalog, world)
    cards = read(shared / "cards.json")["elements"]
    bindings = read(shared / "card-world-bindings.json")["bindings"]
    validate_bindings(bindings, cards, read(shared / "world-base.json"))
    validate_annotations(
        [s["measurement"] for s in catalog["candidates"]],
        catalog["candidates"],
        cards,
        bindings,
        read(shared / "customer-types.json")["types"],
    )
    source = store.put("sources", read(shared / "source-manifest.json"))
    scene = store.put("scenes", world, [source])
    blueprint = store.put("blueprints", catalog, [scene])
    record = {
        **decision,
        "artifacts": {"source": source, "scene": scene, "blueprint": blueprint},
        "semantic_approval": "author_decision",
        "structural_checks": "passed",
    }
    write(batch / "integration.json", record)
    return record
