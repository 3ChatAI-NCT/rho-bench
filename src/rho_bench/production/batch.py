"""Explicit planning handoff to independent per-case author workflows."""

from copy import deepcopy
from pathlib import Path
from rho_bench.common import ROOT, read, write, digest
from rho_bench.planning.workflow import files_for, units
from rho_bench.planning.materials.sources import SOURCES
from rho_bench.production.validation import validate_generated_case
from rho_bench.planning.blueprint.measurement import case_directories
from rho_bench.production.compilation.schema import owner_case_schema
from rho_bench.scenes.registry import get_scene


def runtime_authoring_context(assets):
    """Exact bounded source-derived contracts, with no applicability decisions."""
    return {
        "document_alias": "runtime_assets",
        "snapshot_content_hash": assets["content_hash"],
        "source_hash": assets["source_hash"],
        "instruction": "这些字段逐字复制自冻结runtime_assets，不是适用性判断。结合客户事实判断每条collection_rule与工具前置条件；不要只检查主测字段而遗漏其他适用的写入义务。原件及来源仍可通过read_document查询，引用使用原始document_id和位置。",
        **{
            key: deepcopy(assets[key])
            for key in ("tools", "fields", "initialization", "provenance", "contract_amendments")
            if key in assets
        },
    }


def prepare(batch, config=None):
    batch = Path(batch).resolve()
    if (batch / "jobs.json").exists():
        raise ValueError("Jobs already frozen; prepare a new batch revision")
    config = config or read(batch / "planning-config.json")
    delivery = config.get("author_request_delivery")
    if delivery not in (None, "stream", "nonstream"):
        raise ValueError("author_request_delivery must be stream or nonstream")
    task = (Path(__file__).parent / "author/task.md").read_text()
    if config.get("production_contract"):
        contract_path = Path(config["production_contract"])
        if not contract_path.is_absolute():
            contract_path = batch / contract_path
        contract = contract_path.read_text(encoding="utf-8")
        if not contract.strip():
            raise ValueError("Production contract must not be empty")
        task += "\n\n## Batch production contract\n\n" + contract
    adapter = get_scene(config["scene_kind"], config["scene_version"])
    family_policy = None
    if config.get("family_generation") is not None:
        from rho_bench.production.family_policy import FamilyPolicy

        if adapter.kind != "saas":
            raise ValueError("Family generation currently requires SaaS")
        family_policy = FamilyPolicy.model_validate(config["family_generation"]).model_dump()
    if not (batch / "integration.json").exists():
        raise RuntimeError("Wait for the coherent author-adjudicated revision")
    from rho_bench.planning.release import validate_release

    validate_release(batch)
    shared = batch / "shared"
    source = read(shared / "source-manifest.json")
    catalog = {s["id"]: s for s in read(shared / "catalog.json")["candidates"]}
    cards = read(shared / "cards.json")["elements"]
    all_units = units(cards)
    all_units.update({c["element_id"]: {"card": c, "branch": None} for c in cards})
    business = {
        "elements": [{"id": c["element_id"], **c} for c in cards],
        "branches": [
            {"id": b["branch_id"], "element_ids": [c["element_id"]], **b}
            for c in cards
            for b in c.get("branches", [])
        ],
    }
    write(shared / "business.json", business)
    assets = read(shared / "runtime-assets.json")
    write(shared / "runtime-contract.json", adapter.fixture_contract(assets))
    # Carry explicit human policies into the public Runtime, never hide them in Judge only.
    registry = batch / "business-decisions"
    registry.mkdir(exist_ok=True)
    refs = []
    for filename in config.get("business_decisions", []):
        original = Path(filename)
        policy = read(original)
        if policy["decision_record"].get("source_kind") != "explicit_user_instruction":
            continue
        policy = deepcopy(policy)
        policy.update(source_id=source["id"], source_hash=source["content_hash"])
        policy["migration"] = {
            "original_policy_path": str(original),
            "original_policy_hash": read(original)["content_hash"],
            "reason": "Same explicit user decision carried to this material revision; original record preserved",
        }
        policy["content_hash"] = digest({k: v for k, v in policy.items() if k != "content_hash"})
        write(registry / (policy["decision_hash"] + ".json"), policy)
        refs.append({"record_hash": policy["decision_hash"]})
    write(
        shared / "policy-package.json",
        {
            "source_id": source["id"],
            "source_hash": source["content_hash"],
            "world_snapshot": {"human_decisions": refs},
        },
    )
    schema = owner_case_schema(adapter.fixture_contract(assets))
    files = files_for(batch)
    files.update(
        {
            n: str(shared / (n + ".json"))
            for n in ["business", "world", "customer-types", "card-world-bindings", "runtime-contract"]
        }
    )
    # The previous owner conventions use an underscore in this alias.
    files["runtime_assets"] = files.pop("runtime-assets")
    files["runtime"] = files.pop("runtime-contract")
    write(shared / "runtime-persona.json", config.get("persona", {}))
    from rho_bench.production.materials import SeedMaterials

    materials = (
        SeedMaterials(cards, (shared / "documents").glob("*.json"))
        if config.get("preload_seed_materials")
        else None
    )
    jobs = []
    for i, slot in enumerate(read(batch / "selection.json")["baseline"]["slots"], 1):
        c = deepcopy(catalog[slot["seed_id"]])
        m = c["measurement"]
        c["catalog_seed_id"] = c["id"]
        c["id"] = slot.get("case_id") or f"{config.get('case_prefix', 'Q')}{i:03}"
        c["primary_checks"] = [
            {
                "element_id": all_units[u]["card"]["element_id"],
                "branch_id": u if all_units[u]["branch"] else None,
            }
            for u in m["primary_units"]
        ]
        c["selection_reason"] = slot["reason"]
        if materials is not None:
            c["authoring_materials"] = materials.for_seed(c)
        jobs.append(
            {
                "task": task,
                "seed": c,
                "artifact_schema": schema,
                "files": files,
                "scene_kind": adapter.kind,
                "scene_version": adapter.version,
                "model": config.get("model", "gpt-6-sol"),
                "review_model": config.get("review_model", "gpt-6-sol"),
                "timeout_seconds": 2400,
                "measurement_source_id": source["id"],
                "business_policies": {
                    "package": str(shared / "policy-package.json"),
                    "registry": str(registry),
                },
                "runtime_validation": {
                    "source_snapshot": str(SOURCES / source["id"]),
                    "persona": str(shared / "runtime-persona.json"),
                    "models": config.get("runtime_models", {}),
                    "model": config.get("runtime_model", "gpt-6-sol"),
                },
            }
        )
        if family_policy is not None:
            jobs[-1]["family_generation"] = family_policy
        if config.get("preload_runtime_authoring_context"):
            jobs[-1]["runtime_authoring_context"] = runtime_authoring_context(assets)
        if delivery is not None:
            jobs[-1]["author_request_delivery"] = delivery
    write(batch / "jobs.json", jobs)
    write(batch / "case-schema.json", schema)
    write(
        batch / "run.json",
        {
            "id": batch.name,
            "title": config.get("title", batch.name),
            "scene_id": source["scene_id"],
            "source_id": source["id"],
            "execution_mode": "pi_agents",
            "report_format": "seed-measurement-1",
            "report_state": "prepared",
            "case_count": len(jobs),
            "full_pipeline_complete": False,
            "human_approval": "not_performed",
            "formal_score_ready": False,
        },
    )
    write(
        batch / "case-validation.json",
        {
            "cases": [],
            "target_count": len(jobs),
            "generated": 0,
            "mechanically_valid": 0,
            "runtime_validated": 0,
        },
    )
    write(
        batch / "agent-contracts.json",
        {
            "upstream_executor": "Pi stages with Codex integration and diagnosis",
            "roles": [
                {
                    "role": "卡片映射作者",
                    "prompt": "card-world-mapper.md",
                    "input": "原卡片/分支、原文、旧世界",
                    "output": "逐项绑定、条件/职责/范围及必要补充",
                    "gate": "全量处置及有效图引用；语义判断另留证据",
                },
                {
                    "role": "客户类型作者",
                    "prompt": "customer-types-author.md",
                    "input": "打动理由与业务情境",
                    "output": "决策依据/固定边界/表达自由度",
                    "gate": "本场景全部来源顾虑均有处置，覆盖无说服需求类型",
                },
                {
                    "role": "Seed蓝图作者",
                    "prompt": "seed-blueprint-author.md",
                    "input": "轻量候选、世界、卡片映射、类型",
                    "output": "主测、用户类型、结果标签和说明",
                    "gate": "Seed层已知矛盾；详细可执行性留给题包",
                },
                {
                    "role": "偏好编排",
                    "prompt": "seed-selection.md",
                    "input": "同一冻结候选池",
                    "output": "指定数量的题位、选择理由及缺口",
                    "gate": "已确定标签、唯一题位、计数；不改业务事实",
                },
                {
                    "role": "题目作者",
                    "prompt": "case-owner.md",
                    "input": "选中Seed的完整信息、原文与Runtime",
                    "output": "可执行题包及作者裁决",
                    "gate": "程序验证引用/初态/主测承接；独立审核意见追加原上下文",
                },
                {
                    "role": "独立题目审核",
                    "prompt": "case-reviewer.md",
                    "input": "当前题包和来源，不继承作者推理",
                    "output": "有字段/证据的阻塞或建议",
                    "gate": "不为非关键文案循环审核",
                },
                {
                    "role": "运行后复核",
                    "prompt": "runtime-reviewer.md",
                    "input": "题包、真实对话/工具/终态/Judge/模拟审计",
                    "output": "题目、协议、模拟或模型问题归因",
                    "gate": "模型答错保留；改题最多一次重跑，证据绑定版本",
                },
            ],
            "human_approval": "not_performed",
            "independent_seed_agent_decision": "采用现有Pi框架独立任务，不另造通用Agent框架；Codex负责阶段整合与真实缺口修复",
        },
    )
    print("Prepared", len(jobs), "case jobs", flush=True)


def inspect(batch, run):
    rows = []
    for i, job in enumerate(read(batch / "jobs.json"), 1):
        case = case_directories(batch, job["seed"]["id"], run / f"case-{i:03}")[-1]
        if not (case / "result.json").exists():
            rows.append({"id": job["seed"]["id"], "status": "not_finished"})
            continue
        result = read(case / "result.json")
        row = {
            "id": job["seed"]["id"],
            "catalog_seed": job["seed"]["catalog_seed_id"],
            "measurement": job["seed"]["measurement"],
            "status": result["status"],
            "base_status": result.get("base_status", result["status"]),
            "family_status": result.get("family_status"),
            "result_path": str(case / "result.json"),
            "runtime_attempts": result.get("runtime_attempts", []),
        }
        if (case / "delivery.json").exists():
            try:
                row["mechanical_validation"] = validate_generated_case(
                    read(case / "delivery.json"),
                    job["seed"],
                    read(job["files"]["business"]),
                    job["measurement_source_id"],
                    scene_kind=job.get("scene_kind", "beauty"),
                    scene_version=job.get("scene_version", "v25"),
                )
            except Exception as e:
                row["mechanical_validation"] = {"status": "failed", "error": str(e)}
        rows.append(row)
    write(
        batch / "case-validation.json",
        {
            "cases": rows,
            "scope": "current_case_generation_and_observed_trial",
            "target_count": len(rows),
            "generated": sum("mechanical_validation" in r for r in rows),
            "mechanically_valid": sum(
                r.get("mechanical_validation", {}).get("status") == "passed" for r in rows
            ),
            "runtime_validated": sum(r.get("base_status", r["status"]) == "runtime_validated" for r in rows),
            "family_validated": sum(r.get("family_status") == "validated" for r in rows),
        },
    )
