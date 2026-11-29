"""Read-only, version-aware evidence for the card-to-Seed demonstration."""

from pathlib import Path
import hashlib
from collections import Counter
from copy import deepcopy
from rho_bench.common import ROOT, read, digest
from rho_bench.planning.blueprint.measurement import case_directories


from rho_bench.evaluation.adjudication import apply_judge_adjudication, apply_runtime_exclusion
from rho_bench.evaluation.scoring.aggregate import check_statistics


def selected_runtime_id(case, specification, result, runtimes, acceptance):
    """Honor a reviewed sample selection only for the exact current delivery."""
    if not specification or not acceptance or acceptance.get("status") != "accepted":
        return None
    if acceptance.get("artifact_hash") != digest(specification):
        return None
    decision = acceptance.get("pipeline_adjudication", {})
    if result.get("base_status", result.get("status")) != "runtime_validated" and (
        decision.get("result_hash") != digest(result) or not decision.get("evidence")
    ):
        return None
    explicit = acceptance.get("selected_runtime_id")
    if explicit and (Path(explicit).is_absolute() or ".." in Path(explicit).parts):
        return None
    selected = acceptance.get("selected_runtime")
    if not selected and not explicit:
        candidates = [
            r
            for r in runtimes
            if str(Path(r["id"]).parent) == str(case)
            and r.get("current_version")
            and r["manifest"].get("status") == "completed"
            and r["manifest"].get("eligible")
        ]
        return candidates[-1]["id"] if candidates else None
    target = explicit or str(case / selected)
    for runtime in runtimes:
        if (
            runtime["id"] == target
            and runtime.get("current_version")
            and runtime["manifest"].get("status") == "completed"
            and runtime["manifest"].get("eligible")
        ):
            return target
    return None


def detail(directory, manifest):
    directory = Path(directory).resolve()
    shared = directory / "shared"
    files = {}

    def register(path, label=None):
        path = Path(path).resolve()
        if not path.is_file() or not path.is_relative_to(directory) or path.suffix not in {".json", ".md"}:
            return None
        key = str(path.relative_to(ROOT))
        files[key] = {"key": key, "name": label or path.name}
        return files[key]

    def load(path, label=None):
        if register(path, label):
            return read(path)
        return None

    register(directory / "run.json", "本批清单")
    for name in [
        "README.md",
        "request.md",
        "integration.json",
        "revision-ledger.json",
        "mapping-summary.json",
        "seed-summary.json",
        "case-validation.json",
        "case-index.json",
        "preference-proof.json",
        "agent-contracts.json",
        "runtime-diagnostics.json",
        "validation-observations.json",
        "isolation-replay.json",
        "goal-audit.json",
        "exceptions.json",
    ]:
        register(directory / name)
    stages = []
    for stage in sorted((directory / "stages").glob("*")):
        if not stage.is_dir() or not (stage / "accepted.json").exists():
            continue
        accepted = read(stage / "accepted.json")
        attempt = stage / f"attempt-{accepted['attempt']}"
        status = read(attempt / "status.json")
        entries = [
            register(stage / "prompt.md", "实际任务 · " + stage.name),
            register(stage / "input.json", "输入 · " + stage.name),
            register(stage / "schema.json", "交付结构 · " + stage.name),
            register(attempt / "spec.json", "模型与可读环境 · " + stage.name),
            register(stage / "artifact.json", "产物 · " + stage.name),
            register(stage / "accepted.json", "结构检查 · " + stage.name),
        ]
        for path in sorted(stage.glob("failure-*.json")):
            entries.append(register(path, "失败证据 · " + stage.name + " / " + path.stem))
        for name in ["reference-reconciliation.json", "scope-reconciliation.json"]:
            entries.append(register(stage / name, "检查契约修正 · " + stage.name))
        adjudication = directory / "adjudications" / stage.name
        authored = load(adjudication / "accepted.json", "原作者裁决 · " + stage.name)
        if authored:
            entries.append(register(adjudication / "artifact.json", "修订产物 · " + stage.name))
        stages.append(
            {
                "id": stage.name,
                "attempts": accepted["attempt"],
                "started": status.get("started"),
                "finished": status.get("finished"),
                "author_adjudication": authored.get("author_adjudication") if authored else None,
                "files": [f for f in entries if f],
            }
        )
    source = load(shared / "source-manifest.json", "来源快照")
    documents = []
    for path in sorted((shared / "documents").glob("*.json")):
        doc = read(path)
        documents.append(
            {
                "id": doc["id"],
                "title": doc.get("title") or doc.get("name") or path.stem,
                "visibility": doc.get("visibility"),
                "file": register(path, "材料 · " + (doc.get("title") or doc.get("name") or doc["id"])),
            }
        )
    world = load(shared / "world.json", "场景模型及卡片映射")
    business_cards = load(shared / "cards.json", "业务要素卡片")
    motivations = load(shared / "motivations.json", "打动理由库")
    types = load(shared / "customer-types.json", "用户类型")
    catalog = load(shared / "catalog.json", "候选Seed蓝图")
    selection = load(directory / "selection.json", "本批计划与偏好对照")
    distribution = load(directory / "planned-distribution.json", "事前分布")
    adjudications = load(directory / "judge-adjudications.json", "Judge 分项裁决及原判依据") or {}
    semantic_acceptance = load(directory / "semantic-acceptance.json", "逐题验收与运行选择依据") or {}
    runtime_exclusions = load(directory / "runtime-exclusions.json", "运行排除裁决与原始证据") or {}
    cases = []
    for n, job in enumerate(read(directory / "jobs.json"), 1):
        workspaces = case_directories(directory, job["seed"]["id"], directory / "run-1" / f"case-{n:03}")
        case = workspaces[-1]
        result = load(case / "result.json", job["seed"]["id"] + " · 交付记录") or {"status": "not_finished"}
        spec = load(case / "delivery.json", job["seed"]["id"] + " · 完整题目")
        acceptance = semantic_acceptance.get("cases", {}).get(job["seed"]["id"])
        case_files = [
            register(case / "job.json", job["seed"]["id"] + " · Seed、任务与可读环境"),
            register(case / "owner.schema.json", job["seed"]["id"] + " · 题包交付结构"),
        ]
        for prompt in sorted((case / "prompts").glob("*.md")):
            case_files.append(register(prompt, job["seed"]["id"] + " · " + prompt.stem))
        for prior in workspaces[:-1]:
            case_files.append(register(prior / "result.json", job["seed"]["id"] + " · 前序失败记录"))
        case_files.append(register(case / "recovery.json", job["seed"]["id"] + " · 恢复依据"))
        generation_stages = []
        phases = [
            phase for workspace in workspaces if workspace.exists() for phase in sorted(workspace.iterdir())
        ]
        for phase in phases:
            if not phase.is_dir() or not (phase / "spec.json").is_file():
                continue
            task = read(phase / "spec.json")
            if task.get("stage") not in {"seed", "case-owner", "review", "runtime-review"}:
                continue
            # Source snapshots and private conversations stay in the execution directory;
            # expose instructions, the declared environment and submitted evidence here.
            stage_files = []
            for name in ["system.md", "spec.json", "artifact.json", "status.json"]:
                prefix = "历史 · " if phase.parent != case else ""
                entry = register(phase / name, job["seed"]["id"] + " · " + prefix + phase.name + " / " + name)
                if entry:
                    case_files.append(entry)
                    stage_files.append(entry)
            generation_stages.append(
                {
                    "id": str(phase.relative_to(directory)),
                    "name": phase.name,
                    "kind": task["stage"],
                    "artifact": load(phase / "artifact.json"),
                    "status": load(phase / "status.json") or {},
                    "files": stage_files,
                }
            )
        generation_stages.sort(key=lambda s: (s["status"].get("started") or "", s["id"]))
        runtimes = []
        executions = [
            execution for workspace in workspaces for execution in sorted(workspace.glob("runtime-*"))
        ]
        for execution in executions:
            if not execution.is_dir():
                continue
            record = load(execution / "manifest.json", job["seed"]["id"] + " · " + execution.name)
            if not record:
                continue
            runtime = {
                "id": str(execution.relative_to(directory)),
                "manifest": record,
                "current_version": bool(spec) and record["case_hash"] == digest(spec),
            }
            inputs = read(execution / "inputs.json") if (execution / "inputs.json").is_file() else {}
            frozen = inputs.get("specification")
            # Historical checks must use the definition frozen for this execution.
            runtime["specification"] = (
                frozen if isinstance(frozen, dict) and digest(frozen) == record["case_hash"] else None
            )
            # A reviewed progress-note-only change does not create a new conversation.
            decision = (acceptance or {}).get("pipeline_adjudication", {})
            if (
                spec
                and acceptance
                and acceptance.get("status") == "accepted"
                and acceptance.get("artifact_hash") == digest(spec)
                and acceptance.get("runtime_equivalence_manifest") == runtime["id"] + "/manifest.json"
                and decision.get("result_hash") == digest(result)
                and decision.get("evidence")
                and (execution / "inputs.json").is_file()
            ):
                frozen = read(execution / "inputs.json").get("specification")
                if (
                    isinstance(frozen, dict)
                    and digest(frozen) == record["case_hash"]
                    and {k for k in set(frozen) | set(spec) if frozen.get(k) != spec.get(k)}
                    == {"deferred_validation"}
                ):
                    runtime["current_version"] = True
                    runtime["version_equivalence"] = {
                        "scope": "Only deferred_validation notes changed; execution and Judge unchanged",
                        "executed_hash": record["case_hash"],
                        "delivery_hash": digest(spec),
                    }
            for name in [
                "episode",
                "judge",
                "state-checks",
                "llm-judge",
                "simulation-audit",
                "initial-state",
                "final-state",
                "agent-visible",
                "customer-visible",
                "input-isolation",
                "service-entry",
                "simulation-disposition",
                "recovery",
                "rejudge-provenance",
                "adjudication",
                "manifest.original",
                "simulation-audit.original",
            ]:
                runtime[name] = load(
                    execution / (name + ".json"), job["seed"]["id"] + " · " + execution.name + " / " + name
                )
            apply_judge_adjudication(runtime, adjudications.get("cases", {}).get(job["seed"]["id"]))
            apply_runtime_exclusion(
                runtime, runtime_exclusions.get("cases", {}).get(job["seed"]["id"]), result
            )
            rubric = (runtime["specification"] or (spec if runtime["current_version"] else {}) or {}).get(
                "judge_rubric", []
            )
            checks = {c["id"]: c for c in (runtime.get("judge") or {}).get("checks", [])}
            for check in rubric:
                checks.setdefault(check["id"], {"id": check["id"], "status": "unknown"})
            runtime["statistics"] = check_statistics(list(checks.values()))
            runtime["recovery_files"] = []
            for attempt in sorted(execution.glob("attempt-*")):
                if not attempt.is_dir():
                    continue
                for name in ["manifest", "episode", "judge", "simulation-audit", "simulation-disposition"]:
                    entry = register(
                        attempt / (name + ".json"), job["seed"]["id"] + " · " + attempt.name + " / " + name
                    )
                    if entry:
                        runtime["recovery_files"].append(entry)
            runtimes.append(runtime)
        selected = selected_runtime_id(case.relative_to(directory), spec, result, runtimes, acceptance)
        cases.append(
            {
                "id": job["seed"]["id"],
                "seed": job["seed"],
                "specification": spec,
                "result": result,
                "files": case_files,
                "runtimes": runtimes,
                "generation_stages": generation_stages,
                "selected_runtime_id": selected,
                "acceptance": acceptance if selected else None,
                "delivery_file": register(case / "delivery.json", job["seed"]["id"] + " · 完整题目"),
            }
        )
    from rho_bench.application.reporting.evaluation_revisions import apply_evaluation_revisions

    apply_evaluation_revisions(cases, directory, load, register)
    from rho_bench.application.reporting.case_updates import apply_case_updates

    apply_case_updates(cases, directory, load, register)
    from rho_bench.application.reporting.reviewed_recoveries import apply_reviewed_recoveries

    apply_reviewed_recoveries(cases, directory, load, register)
    from rho_bench.application.reporting.confirmed_evaluations import apply_confirmed_evaluations

    apply_confirmed_evaluations(cases, directory, load, register)
    from rho_bench.application.reporting.case_exports import attach_case_exports

    attach_case_exports(cases, directory)
    from rho_bench.application.reporting.quality_closeout import apply_quality_closeout

    quality_closeout = apply_quality_closeout(cases, directory, load)
    return {
        "format": "seed-measurement-1",
        "manifest": manifest,
        "files": list(files.values()),
        "source": source,
        "documents": documents,
        "scope": read(shared / "scope.json"),
        "world": world,
        "business_cards": business_cards,
        "motivations": motivations,
        "customer_types": types,
        "candidate_blueprint": catalog,
        "selection": selection,
        "distribution": distribution,
        "stages": stages,
        "cases": cases,
        "integration": read(directory / "integration.json"),
        "validation": read(directory / "case-validation.json"),
        "goal_audit": load(directory / "goal-audit.json"),
        "exceptions": load(directory / "exceptions.json"),
        "isolation_replay": read(directory / "isolation-replay.json")
        if (directory / "isolation-replay.json").exists()
        else None,
        "runtime_diagnostics": read(directory / "runtime-diagnostics.json")
        if (directory / "runtime-diagnostics.json").exists()
        else None,
        "validation_observations": read(directory / "validation-observations.json")
        if (directory / "validation-observations.json").exists()
        else None,
        "quality_closeout": quality_closeout,
        "counts": dict(Counter(c["result"]["status"] for c in cases)),
    }
