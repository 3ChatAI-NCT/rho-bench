"""Read-only coverage of a fixed set of expected case evaluations."""

from collections import Counter, defaultdict
from pathlib import Path

from rho_bench.common import digest, read


def summarize(plan_path, all_variants=True):
    """Validate and count a plan. An optional ``trial`` field repeats a model on the same case;
    ``all_variants=False`` accepts a plan that selects the same subset of variants in every family."""
    plan_path = Path(plan_path)
    families = defaultdict(lambda: defaultdict(dict))
    outputs = set()
    case_ids = {}
    case_slots = {}
    versions = defaultdict(set)
    scene_models = defaultdict(set)
    scene_variants = defaultdict(set)
    business = defaultdict(Counter)
    totals = Counter()
    usage = Counter()
    holds = Counter()
    for item in read(plan_path):
        scene, family, variant, model = (item[key] for key in ("scene", "family", "variant", "model"))
        key = (scene, family, variant)
        cid = item["case_id"]
        if case_ids.setdefault(key, cid) != cid or case_slots.setdefault((scene, cid), key) != key:
            raise ValueError("Variant and case identifiers disagree across the cohort")
        slot = families[(scene, family)][variant]
        directory = (plan_path.parent / item["output"]).resolve()
        observer = (model, item.get("trial", 0))
        if observer in slot or directory in outputs:
            raise ValueError("Duplicate observation or output in cohort plan")
        outputs.add(directory)
        scene_models[scene].add(observer)
        scene_variants[scene].add(variant)
        totals["planned"] += 1
        slot[observer] = False
        receipt = directory / "receipt.json"
        if not receipt.exists():
            if (directory / "repair-request.json").exists():
                holds["package"] += 1
            else:
                totals["pending"] += 1
            continue
        data = read(receipt)
        if (data["case_id"], data["model"]) != (item["case_id"], model):
            raise ValueError("Receipt does not match planned case and model")
        for metric in ("core_business_final", "full_task_success_final"):
            business[metric][data.get(metric, "missing")] += 1
        if data.get("full_task_success_final") == "pass" and data.get("core_business_final") != "pass":
            raise ValueError("Full task pass requires final core pass")
        usage.update(data.get("local_usage", {}))
        if data["status"] != "scored":
            holds[data["action"]] += 1
            continue
        if data["verdict"] not in {"pass", "fail"}:
            raise ValueError("Invalid verdict in scored receipt")
        versions[key].add(data["package_hash"])
        slot[observer] = True
        totals[data["verdict"]] += 1
        totals["scored"] += 1
        if data["dialogue_attempts"] == 0:
            totals["imported_scored"] += 1
        elif data["dialogue_attempts"] == 1 and data["grading_attempts"] <= 1:
            totals["scored_first_dialogue_and_grade"] += 1
        else:
            totals["scored_after_recovery"] += 1
    by_scene = {}
    for (scene, family), variants in families.items():
        if (
            (all_variants and len(scene_variants[scene]) != 5)
            or set(variants) != scene_variants[scene]
            or any(set(slots) != scene_models[scene] for slots in variants.values())
        ):
            raise ValueError(f"Incomplete planned variant/model grid for {scene}/{family}")
        counts = by_scene.setdefault(scene, {"planned_families": 0, "comparable_families": 0})
        counts["planned_families"] += 1
        paired = all(all(slots.values()) for slots in variants.values())
        mixed_versions = any(len(versions[(scene, family, variant)]) > 1 for variant in variants)
        if mixed_versions:
            counts["mixed_version_families"] = counts.get("mixed_version_families", 0) + 1
        counts["comparable_families"] += int(paired and not mixed_versions)
    return {
        "observations": dict(totals),
        "business_final": {k: dict(v) for k, v in business.items()},
        "needs_attention": dict(holds),
        "local_usage": dict(usage),
        "scenes": by_scene,
    }


def run_cohort(plan_path, store, per_agent=200, shared_service=400, client_factory=None, all_variants=True):
    """Run one fixed cohort with one pool per tested model, sharing service capacity."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    from threading import BoundedSemaphore

    from rho_bench.contracts.episode import RunConfig
    from rho_bench.infrastructure.models.runtime_client import RuntimeClient
    from rho_bench.orchestration.recovery.evaluation import evaluate

    if min(per_agent, shared_service) < 1:
        raise ValueError("Concurrency limits must be positive")
    plan_path = Path(plan_path).resolve()
    summarize(plan_path, all_variants)  # Validate the entire comparison grid before starting work.
    base = plan_path.parent
    plan = read(plan_path)
    prepared = []
    for item in plan:
        config = RunConfig.model_validate(read(base / item["config"]))
        package = read(base / item["case"])
        if config.models.agent != item["model"] or package.get("case_id") != item["case_id"]:
            raise ValueError("Plan case or tested model differs from the configured input")
        prepared.append((item, config, digest(package)))
    agents = {cfg.models.agent for _, cfg, _ in prepared}
    models = {
        name for _, cfg, _ in prepared for name in cfg.models.model_dump().values() if isinstance(name, str)
    }
    models.add("gpt-6.1-sol")
    gates = {name: BoundedSemaphore(per_agent if name in agents else shared_service) for name in models}

    def clients(path, **kwargs):
        client = (client_factory or RuntimeClient)(path, **kwargs)
        client.wire_slot = gates.__getitem__
        return client

    def execute(item, cfg, expected_hash):
        case = read(base / item["case"])
        if digest(case) != expected_hash:
            raise ValueError("Frozen case changed since the plan was read")
        return evaluate(
            case,
            base / item["output"],
            cfg,
            source=base / item["source"] if item.get("source") else None,
            selected_receipt=base / item["selected_receipt"] if item.get("selected_receipt") else None,
            client_factory=clients,
            cooldown_directory=Path(store) / "provider-cooldowns",
        )

    errors = []
    with ExitStack() as stack:
        pools = {model: stack.enter_context(ThreadPoolExecutor(max_workers=per_agent)) for model in agents}
        futures = [
            (item, pools[cfg.models.agent].submit(execute, item, cfg, expected_hash))
            for item, cfg, expected_hash in prepared
        ]
        for item, future in futures:
            try:
                future.result()
            except Exception as exc:  # noqa: BLE001 -- keep unrelated slots running and expose the failed slot
                errors.append({"case_id": item["case_id"], "model": item["model"], "error": str(exc)})
    return {**summarize(plan_path, all_variants), "errors": errors}
