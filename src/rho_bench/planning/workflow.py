"""Run source-grounded card mapping and Seed authoring through the existing Pi harness.

Fresh stage directories, hash-bound cache, bounded repair, no semantic heuristics.
"""

import argparse
from copy import deepcopy
import fcntl
import hashlib
import json
from pathlib import Path
import sys
import yaml
from jsonschema import Draft202012Validator

from rho_bench.common import ROOT, read, write, digest
from rho_bench.planning.materials.sources import import_sources, model_documents, SOURCES
from rho_bench.scenes.registry import get_scene
from rho_bench.orchestration.scheduler import Scheduler
from rho_bench.infrastructure.agent_executor.pi import execute
from rho_bench.planning.blueprint.measurement import (
    units,
    validate_bindings,
    assemble_world,
    validate_annotations,
    distribution,
    RESULT_LABELS,
)

PROMPTS = Path(__file__).parent / "prompts"
TEXT = {"type": "string", "minLength": 1}
STRINGS = {"type": "array", "items": TEXT}


def enum(values):
    return {"enum": list(values)}


def arr(item):
    return {"type": "array", "items": item}


def obj(props):
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


TARGET = obj({"kind": enum(["transition", "constraint", "relation"]), "id": TEXT})
EXTENSION = obj(
    {
        "kind": enum(["state_transition", "obligation", "customer_response", "cross_flow"]),
        "state_before": TEXT,
        "trigger": TEXT,
        "state_after": TEXT,
        "obligations": TEXT,
        "scope": TEXT,
    }
)
BINDING = obj(
    {
        "unit_id": TEXT,
        "card_id": TEXT,
        "targets": arr(TARGET),
        "condition": TEXT,
        "responsibility": TEXT,
        "scope": TEXT,
        "exceptions": STRINGS,
        "explanation": TEXT,
        "source_clauses": STRINGS,
        "disposition": enum(["existing", "extended", "unresolved"]),
        "extension": {"anyOf": [EXTENSION, {"type": "null"}]},
    }
)
MAPPING_SCHEMA = obj({"bindings": arr(BINDING), "self_check": TEXT})
TYPE = obj(
    {
        "id": TEXT,
        "name": TEXT,
        "motivation_ids": STRINGS,
        "needs_or_concerns": TEXT,
        "effective_information": STRINGS,
        "insufficient_information": STRINGS,
        "fixed_boundaries": STRINGS,
        "style_variations": STRINGS,
        "applicability": TEXT,
        "source_basis": STRINGS,
        "provenance": enum(["source_based", "synthesized"]),
    }
)
TYPE_SCHEMA = obj({"types": arr(TYPE), "self_check": TEXT})
ANNOTATION = obj(
    {
        "seed_id": TEXT,
        "primary_type": enum(["原则运用", "规则执行", "红线边界", "空隙判断"]),
        "primary_units": STRINGS,
        "primary_intent": TEXT,
        "background_units": STRINGS,
        "ongoing_units": STRINGS,
        "user_type_id": TEXT,
        "customer_design": TEXT,
        "expected_result_label": {"enum": [*RESULT_LABELS, None]},
        "expected_result_description": TEXT,
        "measurement_condition": TEXT,
        "discriminating_error": TEXT,
        "mapping_explanation": TEXT,
        "design_decisions": STRINGS,
        "deferred_checks": STRINGS,
        "status": enum(["ready", "pending", "conflict"]),
        "status_reason": TEXT,
    }
)
SEED_SCHEMA = obj({"annotations": arr(ANNOTATION), "self_check": TEXT})


def annotation_schema(seeds, cards, bindings, types):
    """Expose the same reference boundary to the author that validation enforces."""
    schema = deepcopy(SEED_SCHEMA)
    card_units = sorted(set(units(cards)) | {c["element_id"] for c in cards})
    constraints = {t["id"] for b in bindings for t in b["targets"] if t["kind"] == "constraint"}
    schema["$defs"] = {
        "card_unit": enum(card_units),
        "ongoing_unit": enum(sorted(set(card_units) | constraints)),
    }
    properties = schema["properties"]["annotations"]["items"]["properties"]
    for field in ("primary_units", "background_units"):
        properties[field] = {
            "type": "array",
            "items": {"$ref": "#/$defs/card_unit"},
            "description": "业务卡片 element_id 或 branch_id（related_bindings 中的 card_id/unit_id）；不是图的边、区域、关系编号，不附解释文本。",
        }
    properties["ongoing_units"] = {
        "type": "array",
        "items": {"$ref": "#/$defs/ongoing_unit"},
        "description": "真实卡片/分支编号，或持续适用的世界 constraint ID；不要填写转移、区域、关系或自然语言描述。",
    }
    properties["seed_id"] = enum([s["id"] for s in seeds])
    properties["user_type_id"] = enum([t["id"] for t in types])
    return schema


def init(batch, config=None):
    """Ingest explicit source inputs and the authored world/blueprint; no historical defaults."""
    batch = Path(batch).resolve()
    shared = batch / "shared"
    saved = batch / "planning-config.json"
    if config is None:
        if not saved.exists():
            raise ValueError("An explicit planning configuration is required")
        config = read(saved)
    if saved.exists() and read(saved) != config:
        raise ValueError("Planning inputs changed; use a new batch")
    if (shared / "scope.json").exists():
        return read(shared / "source-manifest.json")
    shared.mkdir(parents=True, exist_ok=True)
    write(saved, config)
    adapter = get_scene(config["scene_kind"], config["scene_version"])
    source_config = config["source_import"]
    manifest = import_sources(source_config)
    write(shared / "source-manifest.json", manifest)
    write(shared / "import-config.json", source_config)
    docs = model_documents(manifest["id"])
    for d in docs:
        write(shared / "documents" / f"{d['id']}.json", d)
    write(shared / "document-index.json", [{k: v for k, v in d.items() if k != "blocks"} for d in docs])
    for name in ["cards", "motivations"]:
        value = yaml.safe_load(Path(config[name]).read_text())
        if name == "motivations" and isinstance(value, list):
            value = {"motivations": value}
        write(shared / (name + ".json"), value)
    world = read(config["world"])
    catalog = read(config["catalog"])
    from rho_bench.planning.world.model import validate_world
    from rho_bench.planning.blueprint.catalog import validate_catalog

    validate_world(world)
    validate_catalog(catalog, world)
    write(shared / "world-base.json", world)
    write(shared / "catalog-base.json", catalog)
    write(shared / "runtime-assets.json", adapter.compile_assets(SOURCES / manifest["id"]))
    write(shared / "human-decisions.json", config.get("human_decisions", {"rules": []}))
    write(
        shared / "scope.json",
        {
            "scene_kind": adapter.kind,
            "scene_version": adapter.version,
            "world_hash": digest(world),
            "catalog_hash": digest(catalog),
            "scope": config.get("scope", {}),
            "review_status": "authored_not_expert_approved",
        },
    )
    return manifest


def files_for(batch):
    shared = batch / "shared"
    files = {p.stem: str(p) for p in (shared / "documents").glob("*.json")}
    # Immutable input boundary: later outputs must not invalidate an earlier cache.
    names = [
        "source-manifest",
        "import-config",
        "document-index",
        "cards",
        "motivations",
        "world-base",
        "runtime-assets",
        "human-decisions",
        "scope",
    ]
    files.update({name: str(shared / (name + ".json")) for name in names})
    return files


def invoke(batch, name, prompt_name, payload, schema, files, check=lambda x: None):
    """Cache only completed work for identical inputs. At most two repair attempts."""
    directory = batch / "stages" / name
    directory.mkdir(parents=True, exist_ok=True)
    prompt = (PROMPTS / prompt_name).read_text()
    model = (read(batch / "planning-config.json") if (batch / "planning-config.json").exists() else {}).get(
        "model", "gpt-6-sol"
    )
    identity = digest(
        {
            "model": model,
            "input": payload,
            "schema": schema,
            "prompt": prompt,
            "files": {k: hashlib.sha256(Path(v).read_bytes()).hexdigest() for k, v in files.items()},
        }
    )
    accepted = directory / "accepted.json"
    with (directory / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if accepted.exists():
            record = read(accepted)
            if record["identity"] != identity:
                raise ValueError("Inputs changed; use a new stage name: " + name)
            value = read(directory / "artifact.json")
            check(value)
            return value
        write(directory / "input.json", payload)
        write(directory / "schema.json", schema)
        (directory / "prompt.md").write_text(prompt)
        previous = None
        feedback = None
        for attempt in range(1, 4):
            out = directory / f"attempt-{attempt}"
            if out.exists():
                # A live process is never inferred from a stale lock/status file.
                # The stage lock prevents another controller entering this name.
                status = read(out / "status.json") if (out / "status.json").exists() else {}
                if status.get("status") == "submitted":
                    value = read(out / "artifact.json")
                    try:
                        Draft202012Validator(schema).validate(value)
                        check(value)
                        write(directory / "artifact.json", value)
                        write(
                            accepted, {"identity": identity, "attempt": attempt, "status": "author_checked"}
                        )
                        return value
                    except Exception as e:
                        feedback = {"integrity_error": str(e)}
                        previous = out
                        continue
                raise RuntimeError(f"Existing incomplete attempt requires explicit diagnosis: {out}")
            spec = {
                "root": str(ROOT),
                "stage": "seed-measurement-" + name,
                "output": str(out),
                "prompt": str(directory / "prompt.md"),
                "schema": str(directory / "schema.json"),
                "files": files,
                "input": payload,
                "model": model,
                "timeout_seconds": 2400,
            }
            if previous and (previous / "conversation-hash.json").exists():
                # A fresh attempt after a transport failure may have incorporated
                # repair_feedback in its original input. Preserve that exact input
                # when continuing its submitted conversation; append new feedback
                # through continuation only.
                spec["input"] = read(directory / (previous.name + ".spec.json"))["input"]
                spec["continuation"] = {
                    "directory": str(previous),
                    "checkpoint_hash": read(previous / "conversation-hash.json")["sha256"],
                    "feedback": feedback,
                }
            elif feedback:
                spec["input"] = {**payload, "repair_feedback": feedback}
            sp = directory / f"attempt-{attempt}.spec.json"
            write(sp, spec)
            print(name, "attempt", attempt, "started", flush=True)
            try:
                with Scheduler().slot():
                    execute(sp, directory / f"attempt-{attempt}.log", spec["timeout_seconds"])
                status = read(out / "status.json")
                if status["status"] != "submitted":
                    raise RuntimeError(str(status))
                value = read(out / "artifact.json")
                Draft202012Validator(schema).validate(value)
                check(value)
            except Exception as e:
                feedback = {
                    "integrity_error": str(e) or type(e).__name__,
                    "instruction": "修复已观察到的错误，保留其余正确设计；不要放宽业务标准。若已有提交候选，可用 inspect_artifact 查看后，通过 revise_artifact 只修受影响路径，完整对象仍按原契约校验，不必重新输出全部正确内容。",
                }
                write(directory / f"failure-{attempt}.json", feedback)
                previous = out
                print(name, "attempt", attempt, "needs repair:", str(e)[:200], flush=True)
                continue
            write(directory / "artifact.json", value)
            write(accepted, {"identity": identity, "attempt": attempt, "status": "author_checked"})
            print(name, "accepted", flush=True)
            return value
        raise RuntimeError("Bounded repair exhausted: " + name)


def compact_world(world):
    return {
        key: [{k: v for k, v in row.items() if k not in ("evidence", "branch_ids")} for row in world[key]]
        for key in ("regions", "transitions", "constraints", "relations")
    }


def map_cards(batch):
    shared = batch / "shared"
    cards = read(shared / "cards.json")["elements"]
    world = read(shared / "world-base.json")
    files = files_for(batch)
    groups = [cards[i : i + 10] for i in range(0, len(cards), 10)]

    def one(pair):
        n, group = pair
        payload = {
            "cards": group,
            "required_units": list(units(group)),
            "world": compact_world(world),
            "human_decisions": read(shared / "human-decisions.json"),
        }
        check = lambda x: validate_bindings(x["bindings"], group, world)
        return invoke(batch, f"mapping-{n:02}", "card-world-mapper.md", payload, MAPPING_SCHEMA, files, check)

    # Each invoke owns a global slot; this pool only distributes independent work.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=30) as pool:
        results = list(pool.map(one, enumerate(groups, 1)))
    rows = [r for x in results for r in x["bindings"]]
    stats = validate_bindings(rows, cards, world)
    # The original card, locator and source clauses are copied, never regenerated by a model.
    inventory = units(cards)
    for r in rows:
        c = inventory[r["unit_id"]]["card"]
        r["evidence"] = {
            "source_hash": read(shared / "source-manifest.json")["content_hash"],
            "card_pointer": "/elements/" + str(cards.index(c)),
            "source_clauses": c.get("evidence", []),
        }
    write(
        shared / "card-world-bindings.json",
        {"bindings": rows, "integrity": stats, "review_status": "author_checked"},
    )
    write(
        shared / "world.json",
        assemble_world(world, rows, read(shared / "source-manifest.json")["content_hash"]),
    )
    write(batch / "mapping-summary.json", stats)
    print("mapping complete", stats, flush=True)


def customer_types(batch):
    shared = batch / "shared"

    def check(x):
        ids = [t["id"] for t in x["types"]]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate customer type")
        actual = {m for t in x["types"] for m in t["motivation_ids"]}
        expected = {m["motivation_id"] for m in read(shared / "motivations.json")["motivations"]}
        if actual != expected:
            raise ValueError("Motivation coverage mismatch: " + str(expected - actual))

    files = files_for(batch)
    files.update(
        {
            n: str(shared / (n + ".json"))
            for n in ["world", "card-world-bindings"]
            if (shared / (n + ".json")).exists()
        }
    )
    value = invoke(
        batch,
        "customer-types",
        "customer-types-author.md",
        {
            "motivations": read(shared / "motivations.json"),
            "world": compact_world(read(shared / "world-base.json")),
        },
        TYPE_SCHEMA,
        files,
        check,
    )
    write(shared / "customer-types.json", value)


def annotate(batch, stage_prefix="seeds"):
    shared = batch / "shared"
    catalog = read(shared / "catalog-base.json")
    seeds = catalog["candidates"]
    cards = read(shared / "cards.json")["elements"]
    bindings = read(shared / "card-world-bindings.json")["bindings"]
    types = read(shared / "customer-types.json")["types"]
    files = files_for(batch)
    files.update({n: str(shared / (n + ".json")) for n in ["world", "card-world-bindings", "customer-types"]})
    groups = [seeds[i : i + 10] for i in range(0, len(seeds), 10)]

    def one(pair):
        n, group = pair
        refs = {i for s in group for k in ("transition_ids", "constraint_ids", "relation_ids") for i in s[k]}
        related = [b for b in bindings if any(t["id"] in refs for t in b["targets"])]
        payload = {
            "seeds": [{k: v for k, v in s.items() if k != "evidence"} for s in group],
            "related_bindings": related,
            "user_types": types,
            "reference_contract": {
                "primary_units": "card_id / unit_id only; never targets.id",
                "background_units": "card_id / unit_id only",
                "ongoing_units": "card_id / unit_id or world constraint ID",
            },
            "card_index": [
                {
                    "card_id": c["element_id"],
                    "name": c.get("name"),
                    "type": c.get("type"),
                    "branch_ids": [b["branch_id"] for b in c.get("branches", [])],
                }
                for c in cards
            ],
            "instruction": "related_bindings是图引用交集检索结果，不表示这些都是本题主测。主测编号取card_id/unit_id，不得把targets.id的图编号复制到主测。全量卡片/绑定仍可查阅。",
        }
        return invoke(
            batch,
            f"{stage_prefix}-{n:02}",
            "seed-blueprint-author.md",
            payload,
            annotation_schema(group, cards, bindings, types),
            files,
            lambda x: validate_annotations(x["annotations"], group, cards, bindings, types),
        )

    # Each invoke owns a global slot; this pool only distributes independent work.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=30) as pool:
        results = list(pool.map(one, enumerate(groups, 1)))
    rows = [r for x in results for r in x["annotations"]]
    stats = validate_annotations(rows, seeds, cards, bindings, types)
    write(
        shared / "seed-annotations.json",
        {"annotations": rows, "integrity": stats, "review_status": "author_checked"},
    )
    by_id = {r["seed_id"]: r for r in rows}
    result = deepcopy(catalog)
    for s in result["candidates"]:
        s["measurement"] = by_id[s["id"]]
    result["id"] = batch.name
    result["measurement_world_hash"] = digest(read(shared / "world.json"))
    result["measurement_source_hash"] = read(shared / "source-manifest.json")["content_hash"]
    result["world_path"] = str(shared / "world.json")
    result["world_sha256"] = hashlib.sha256((shared / "world.json").read_bytes()).hexdigest()
    result["review_status"] = "measurement_author_checked_pending_independent_review"
    write(shared / "catalog.json", result)
    write(batch / "seed-summary.json", stats)
    print("seed annotation complete", stats, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--batch", type=Path, required=True)
    p.add_argument("--config", type=Path)
    p.add_argument("command", choices=["init", "map", "types", "annotate", "upstream"])
    a = p.parse_args()
    batch = a.batch.resolve()
    batch.mkdir(parents=True, exist_ok=True)
    init(batch, read(a.config) if a.config else None)
    if a.command in ("map", "upstream"):
        map_cards(batch)
    if a.command in ("types", "upstream"):
        customer_types(batch)
    if a.command in ("annotate", "upstream"):
        annotate(batch)


if __name__ == "__main__":
    main()
