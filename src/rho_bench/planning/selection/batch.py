"""Select from a frozen authored catalog; preferences never rewrite business facts."""

from rho_bench.common import read, write, digest
from rho_bench.contracts.seed import BatchPlan, CaseSlot
from rho_bench.planning.workflow import invoke, obj, arr, TEXT, STRINGS, files_for
from rho_bench.planning.blueprint.measurement import distribution

SCHEMA = obj(
    {
        "name": TEXT,
        "preference": TEXT,
        "slots": arr(obj({"seed_id": TEXT, "reason": TEXT})),
        "shortages": STRINGS,
    }
)


def select(batch, target_count, preferences):
    if target_count < 1:
        raise ValueError("target_count must be positive")
    if not (batch / "integration.json").exists():
        raise ValueError("Publish the coherent authored blueprint first")
    from rho_bench.planning.release import validate_release

    validate_release(batch)
    shared = batch / "shared"
    catalog = read(shared / "catalog.json")
    seeds = catalog["candidates"]
    annotations = [s["measurement"] for s in seeds]

    def check(plan):
        if len(plan["slots"]) > target_count:
            raise ValueError("Too many slots")
        if len(plan["slots"]) < target_count and not plan["shortages"]:
            raise ValueError("Explain the supply shortage")
        distribution([s["seed_id"] for s in plan["slots"]], annotations, seeds)

    files = files_for(batch)
    files["catalog"] = str(shared / "catalog.json")
    plan = invoke(
        batch,
        "selection",
        "batch-selection.md",
        {"catalog": seeds, "target_count": target_count, "preferences": preferences},
        SCHEMA,
        files,
        check,
    )
    return freeze_selection(batch, target_count, preferences, plan, catalog)


def select_all_ready(batch, target_count, preferences):
    """Take all published ready candidates when no ranking or semantic choice is needed."""
    if target_count < 1:
        raise ValueError("target_count must be positive")
    from rho_bench.planning.release import validate_release

    validate_release(batch)
    catalog = read(batch / "shared/catalog.json")
    ready = [s for s in catalog["candidates"] if s["measurement"]["status"] == "ready"]
    if len(ready) > target_count:
        raise ValueError("Supply exceeds target; use semantic selection instead of truncating")
    if (batch / "selection.json").exists() or (batch / "batch-plan.json").exists():
        raise ValueError("Selection already frozen; do not overwrite")
    plan = {
        "name": "All published ready candidates",
        "preference": preferences,
        "slots": [
            {"seed_id": s["id"], "reason": "纳入全部已发布ready候选；未进行排序或新增业务判断。"}
            for s in ready
        ],
        "shortages": []
        if len(ready) == target_count
        else [f"Only {len(ready)} published ready candidates for target {target_count}; all included."],
        "selection_policy": "all_published_ready_no_ranking",
    }
    return freeze_selection(batch, target_count, preferences, plan, catalog)


def freeze_selection(batch, target_count, preferences, plan, catalog):
    shared = batch / "shared"
    seeds = catalog["candidates"]
    config = read(batch / "planning-config.json") if (batch / "planning-config.json").exists() else {}
    prefix = config.get("case_prefix", "Q")
    annotations = [s["measurement"] for s in seeds]
    counts = distribution([s["seed_id"] for s in plan["slots"]], annotations, seeds)
    by_id = {s["id"]: s for s in seeds}
    handoff = BatchPlan(
        id=batch.name,
        scene_hash=digest(read(shared / "world.json")),
        blueprint_hash=digest(catalog),
        preferences=preferences,
        target_count=target_count,
        slots=[
            CaseSlot(
                id=f"{prefix}{i:03}", seed_ids=[s["seed_id"]], design=by_id[s["seed_id"]], reason=s["reason"]
            )
            for i, s in enumerate(plan["slots"], 1)
        ],
        shortages=plan["shortages"],
    )
    for slot, case in zip(plan["slots"], handoff.slots):
        slot["case_id"] = case.id
    write(batch / "batch-plan.json", handoff.model_dump())
    write(batch / "selection.json", {"baseline": plan})
    write(batch / "planned-distribution.json", {"baseline": counts})
    return handoff
