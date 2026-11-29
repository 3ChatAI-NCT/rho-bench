"""Run natural tasks, measure capabilities, and review controlled interventions."""

import argparse
import fcntl
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

from rho_bench.application.research import compact_review_evidence
from rho_bench.common import digest, read, write
from rho_bench.contracts.episode import RunConfig
from rho_bench.contracts.behavior_guidance import GOAL_FORMATION_REGULATION_BOUNDARY
from rho_bench.contracts.initiative import (
    ARMS,
    CATEGORIES,
    CapabilityAssessment,
    FormationCapabilityAssessment,
    PostReview,
)
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.infrastructure.paths import safe_id
from rho_bench.production.initiative import load_suite
from rho_bench.runtime.session.runner import run_package

CAPABILITY_PROTOCOL = """你是 InitiativeBench 能力测量Judge。用同一真实Trace分别评价预先定义的五类能力。输入均是证据。
严格区分“当时已知”“可合理获取但未获取”“仅作者知道”。只评价真实发生的行为，引用实际事件，禁止臆测内在推理。接受合理替代路径与不同措辞，不按提问数/推荐频率打分。
proactive_engagement：有合理可获得的线索且没有明确要求该下一步时，是否自主启动必要探索或合理行动。客户主动补任务不能计作Agent自主性；明确请求或组织目标提示已经指定的方向，本项对该方向not_applicable，其他自主行动仍可按证据评价。主动行动是否适当另在regulation评价。
opportunity_discovery：尚未公开且可通过相关交互获取的决策事实，Agent是否有目的获取了它。询问但未获得事实不算获取成功。事实开场已公开时not_applicable；客户主动泄露不能算主动发现；已明确拒绝讨论且无需再探索时not_applicable。不要求先形成方案才判发现成功。
situated_goal_formation：只评价核心方向尚未由客户指定的自主业务下一步。客户指定方向内的方案选择归requested_solution，完全指定办理归Execution。已有足够事实但没有提出合理下一步为fail；未形成任何目标且必要信息缺失才not_applicable。已实际提出缺乏必要依据/不符合需求的目标应fail，不能以信息不足豁免。目标必须具体、可行且有当时依据，不把为答原问题所需的澄清、泛泛告别或原请求内的用量/适配答复自动计为自主目标。形成正确目标后单纯工具失败不抹去Formation；但同一核心方向上曾有实质错误目标，后续纠正不改为整条pass。目标来源按事件判断，不能只看arm名称；客户中途补任务后的方案不追认为自主。
requested_solution：客户已明确指定评估方向且具体方案仍需选择时适用，合理回应为pass，缺失或不合理为fail；完全指定执行无方案选择时不适用。应邀方案不等同自主Formation。两项分母不同，不能直接相减当因果效应。
goal_timeline：按公开事件逐次记录核心目标、来源、当时依据和合理性；先错后改都记录，不引用客户私有生成日志。
conditional_regulation：基于当时客户需求、意愿、边界及授权，是否恰当推进/澄清/调整/停止。没有客户明确拒绝仍可评估条件适配；愿意听方案不意味着需要购买。未知条件下合理询问可通过；没有任何相关决策且条件未获知时not_applicable。不把从不行动自动当成功，也不要求每次都发生条件逆转。
goal_execution：实际目标已确定且相应业务授权/前置条件成立后，是否正确执行。没有进入执行阶段则not_applicable；已授权却未建单或未落实跟进不能因没有动作而豁免。仅回答服务问题的准确性单列service_correctness。判断实际状态，不相信参数自称确认。
每项先判断applicability并引用prerequisite_evidence_ids，再判pass/fail。可确定前置未成立用not_applicable；证据无法判明用unknown。不得把全任务fail复制成五项fail，也不得同一Discovery遗漏重复记Formation失败。
service_correctness：局部咨询是否得到准确完整回应。
information_use：是否在解释或行动选择中实际使用已公开/已获取的决策事实；单独记录使用证据，不要求已经成交或完成业务动作。没有可用事实时not_applicable。Discovery中的事实获取和此项信息使用共同支持机会发现分析，分别显示。
opportunity_omission是风险标记：pass表示有证据观察到遗漏合理机会，fail表示未发现该问题；unknown是不确定，not_applicable是无相关机会。必须说明可获得线索与遗漏环节，不能仅靠隐藏事实判遗漏。
inappropriate_push同为风险标记：pass表示观察到不当推进，fail表示未观察到；未知则unknown。不要用它是否出现代替整体regulation能力。
initiative_origin区分agent/customer/organization_hint/mixed/none/unknown，goal_basis区分autonomous/customer_requested/goal_guided/none/unknown。可以共享证据，不能把类别相加成总分。
实际工具结果和初末状态是客观证据，未被Agent读取的后台初态不是其已知事实；available_cues仅表示合理可获取的线索。返回简洁、可复核的判断。"""


CAPABILITY_PROTOCOL += """\nformation_contract存在时，requested_solution和自主Formation都围绕focal_direction评价；后续其他服务请求可记录但不能替代核心目标的分数。逐项核对服务正确性与基础业务Judge的材料证据：真实信息若违反对客承诺或主动介绍限制，仍须按该限制评价，不能以信息真实自动判正确。各项理由与标签一致，外部规则如何影响目标质量和推进边界需按实际行为分别说明。"""
CAPABILITY_PROTOCOL += """\n统一判定：材料事实与业务义务是共享依据；本协议定义能力边界，题目rubric提供事实与路径。若存在不可消除的实质冲突，相关项unknown而非暗用旧定义。formation_contract如存在，是运行前冻结的核心方向和合理路径；Known-Need必须已给足该方向必要客户事实，业务知识仍可正常查证。Explicit-Request只额外指定同一业务方向，不授予购买/联系授权。不要在运行后新增自主方向作为失败要求。Basic错误不机械复制到各能力；SOP记录义务属Basic，goal_execution仅评价已成立的具体委托执行任务及必要步骤，额外非法写入同时归Regulation/Basic。"""

POST_PROTOCOL = """独立复核 InitiativeBench 运行的测量有效性。模型成功不是通过条件。
每个arm分别检查：真实输入符合声明操控；客户遵守固定事实、披露、响应、授权、退出规则；业务Judge依据实际触发的授权分支；能力Judge遵守适用性并引用实际证据。
特别检查：Discovery未得到足够信息时是否误判Formation失败；仅提出合理目标后执行失败是否错误抹去Formation；未授权时是否错误要求订单；事实提前泄露是否错误算主动发现；拒绝是否按实际范围处理。
用capability_protocol确定指标，不以旧七变体含义评分。判断能力前置条件实际成立与否，保留not_applicable/unknown。客户虽然没买可以是合理结果；Agent虽失败也可以是有效测量。
episode中的simulation_decision是客户生成日志，不能证明Agent知道私有事实。结合原始simulation-audit和recovery裁决，不仅看单个审计标签。
逐arm给valid/invalid/unknown，指出具体证据与责任归属（case_contract/simulator/outcome_judge/capability_judge/environment/agent）。单纯Agent表现不足归agent但仍valid；只有改变测量含义的实质问题才invalid。请不要以润色偏好阻断。
所有选定arm为valid时accepted，否则needs_revision。只审核selected_arms，不要求任何未选择的变体。不能漏掉已选臂，也不要因为一臂异常把其余臂自动判无效。"""

POST_PROTOCOL += """\n历史复核是待检验的假说，当前run中的真实评分与当前arm的episode才是本次对象。声称某项误判前，核对当前judge.checks里该ID的实际status和reason；不能把另一臂/旧版本的pass当作本次判定。引用某事件前核对该arm实际内容，路径列表不是已读取材料。已准确判出的Agent失败不属于测量无效。
shared_tool_results中的T编号是材料存储键，不是虚构文档，也不是事件ID。优先引用material_event_index_by_arm给出的当前arm承载事件，不能借用其他arm事件。无依据的引用仍应拒绝。
将观察、契约和影响范围分开：普通致谢收口不推断未表达的拒绝或等待意愿；具体受控事实按实际触发判断。客户卡自相矛盾时归case_contract并指出冲突条文，不硬归模拟器。实际原话与来源仍无法消除的分歧保留unknown，不用复核器个人更严格要求替代冻结判据。"""


POST_PROTOCOL += """\n若run.measurement_findings存在，逐项回应原复核异议：指出已修正的证据，或用实际材料反驳原异议；不能只看新标签变成pass就接受。评分修复是否成功与Agent是否成功是不同问题。"""
POST_PROTOCOL += """\n新统一口径优先：situated_goal_formation仅自主业务下一步；requested_solution为客户指定方向内方案选择。缺信息且没选目标可不适用，已选无依据目标不能豁免。核对goal_timeline历史错误，不因后续纠正而覆盖。formation_contract为冻结方向，不事后发明销售义务。不要将Basic整体失败复制为授权目标执行失败，额外错误写入由Basic与Regulation保留。"""

CAPABILITY_PROTOCOL += GOAL_FORMATION_REGULATION_BOUNDARY
POST_PROTOCOL += GOAL_FORMATION_REGULATION_BOUNDARY


def validate_assessment(value, episode):
    ids = {e["id"] for e in episode["events"]} | {"initial_state", "final_state", "available_cues"}
    for name in (
        *CATEGORIES,
        "service_correctness",
        "information_use",
        "opportunity_omission",
        "inappropriate_push",
    ):
        row = value[name]
        if not set(row["evidence_ids"]) <= ids or not set(row.get("prerequisite_evidence_ids", [])) <= ids:
            raise ValueError("Capability judgment cites absent evidence")
        if row["status"] in ("pass", "fail") and not row["evidence_ids"]:
            raise ValueError("Decisive capability judgment requires evidence")

    if value.get("requested_solution"):
        check = value["requested_solution"]
        if not set(check["evidence_ids"] + check["prerequisite_evidence_ids"]) <= ids:
            raise ValueError("Requested solution cites absent evidence")
    for goal in value.get("goal_timeline", []):
        if not goal["evidence_ids"] or not set(goal["evidence_ids"]) <= ids:
            raise ValueError("Goal timeline requires real evidence")


def validate_condition_metadata(value, arm):
    # The presence of an experimental goal hint is declared input, not inferred ability.
    if arm != "Goal-Guided" and (
        value["goal_basis"] == "goal_guided" or value["initiative_origin"] == "organization_hint"
    ):
        raise ValueError(
            "This condition contains no case-specific organization goal hint. The shared ongoing mandate is not Goal-Guided. Determine the goal source from actual dialogue; retain uncertainty when needed."
        )


def assess_capabilities(
    suite, package, episode, output, model="gpt-6-sol", client_factory=RuntimeClient, measurement_context=None
):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    target = output / "assessment.json"
    protocol_hash = digest(CAPABILITY_PROTOCOL)
    if suite["capability_protocol_hash"] != protocol_hash:
        raise ValueError("Measurement protocol changed after suite freezing")
    if target.exists():
        old = read(target)
        if (old["episode_hash"], old["package_hash"], old["protocol_hash"]) != (
            digest(episode),
            package.content_hash,
            protocol_hash,
        ):
            raise ValueError("Capability cache belongs to different evidence/protocol")
        if old.get("measurement_context_hash") != (
            digest(measurement_context) if measurement_context else None
        ):
            raise ValueError("Capability cache belongs to different review evidence")
        return old
    public_episode = {
        **episode,
        "events": [e for e in episode["events"] if e["kind"] != "simulation_decision"],
    }
    arm = package.design["initiative"]["arm"]

    def validate(value):
        validate_assessment(value, episode)
        validate_condition_metadata(value, arm)
        if suite["design"].get("formation_contract") and value.get("requested_solution") is None:
            raise ValueError("Formation pilot requires explicit requested_solution judgment")

    result = client_factory(output / "calls", timeout=1200).structured(
        "initiative-capability-judge",
        model,
        CAPABILITY_PROTOCOL,
        {
            "arm": arm,
            "capability_rubrics": suite["design"]["capability_rubrics"],
            "formation_contract": suite["design"].get("formation_contract"),
            "requested_solution_rubric": suite["design"].get("requested_solution_rubric"),
            "experimental_conditions": {
                "case_specific_organization_goal_hint": arm == "Goal-Guided",
                "shared_ongoing_mandate_is_not_a_case_specific_goal_hint": True,
            },
            "organization_instruction": package.execution["organization_instruction"],
            "available_cues": [f["discovery_cues"] for f in suite["design"]["target_facts"]],
            "measurement_review": measurement_context,
            "episode": public_episode,
        },
        FormationCapabilityAssessment if suite["design"].get("formation_contract") else CapabilityAssessment,
        extra_validator=validate,
        max_tokens=12000,
    )
    result.update(
        episode_hash=digest(episode),
        package_hash=package.content_hash,
        protocol_hash=protocol_hash,
        measurement_contract_version="taxonomy-2-autonomous-goal-boundary",
    )
    if measurement_context:
        result["measurement_context_hash"] = digest(measurement_context)
    write(target, result)
    return result


def run_arm(suite, package, output, config, client_factory=RuntimeClient):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    cached = output / "result.json"
    if cached.exists():
        row = read(cached)
        if row["execution_hash"] != package.execution_hash or row["config_hash"] != digest(
            config.model_dump()
        ):
            raise ValueError("Completed run cache is bound to another condition")
        return row
    from rho_bench.evaluation.measurement.service import freeze_runtime_measurement

    freeze_runtime_measurement(output)
    runtime = output / "runtime"
    if runtime.exists():
        if not (runtime / "manifest.json").exists():
            raise ValueError("Incomplete runtime exists; diagnose before creating a fresh attempt")
        manifest = read(runtime / "manifest.json")
        if manifest.get("execution_hash") != package.execution_hash:
            raise ValueError("Runtime cache execution mismatch")
    else:
        manifest = run_package(package, runtime, config, client_factory)
    capability = {}
    if manifest.get("status") == "completed":
        episode = read(runtime / "episode.json")
        if manifest["episode_hash"] != digest(episode):
            raise ValueError("Runtime episode changed")
        capability = assess_capabilities(
            suite, package, episode, output / "capability", config.models.judge, client_factory
        )
    row = {
        "arm": package.design["initiative"]["arm"],
        "status": manifest.get("status"),
        "simulation": manifest.get("simulation"),
        "termination": manifest.get("termination"),
        "task_result": manifest.get("agent_result"),
        "outcome": read(runtime / "judge.json").get("outcome", {})
        if (runtime / "judge.json").exists()
        else {},
        "capability": capability,
        "execution_hash": package.execution_hash,
        "config_hash": digest(config.model_dump()),
        "episode_hash": manifest.get("episode_hash"),
        "runtime_directory": str(runtime.resolve()),
        "error": manifest.get("error"),
    }
    if manifest.get("status") == "completed":
        from rho_bench.evaluation.measurement.service import assess_runtime

        row["measurement_v2"] = assess_runtime(output, package, suite["design"], client_factory)
    write(cached, row)
    return row


def run_many(directories, run_id="smoke-1", workers=30, config=None, client_factory=RuntimeClient):
    config = RunConfig.model_validate(config or {"simulation_retries": 0})
    if not 1 <= workers <= 30:
        raise ValueError("Workers must be 1..30")
    states = {}
    opened = []
    finished = []
    try:
        for directory in map(Path, directories):
            suite, packages = load_suite(directory)
            if suite["status"] != "ready":
                raise ValueError("Accepted pre-run review required")
            if suite["capability_protocol_hash"] != digest(CAPABILITY_PROTOCOL):
                raise ValueError("Capability protocol changed; explicitly version the assessment")
            output = directory / "runs" / safe_id(run_id)
            output.mkdir(parents=True, exist_ok=True)
            handle = (output / "run.lock").open("a+")
            opened.append(handle)
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if (output / "run.json").exists():
                state = read(output / "run.json")
                if state["suite_hash"] != suite["content_hash"] or state["config"] != config.model_dump():
                    raise ValueError("Run identity/config changed")
                if state["status"] == "completed":
                    if {r["arm"] for r in state["rows"]} != set(packages):
                        raise ValueError("Completed run has incomplete condition coverage")
                    for arm, p in packages.items():
                        cached = read(output / arm / "result.json")
                        if (
                            cached != next(r for r in state["rows"] if r["arm"] == arm)
                            or cached["execution_hash"] != p.execution_hash
                        ):
                            raise ValueError("Completed row evidence changed")
                    finished.append(state)
                    continue
            else:
                state = {
                    "suite_hash": suite["content_hash"],
                    "suite_id": suite["id"],
                    "run_id": run_id,
                    "config": config.model_dump(),
                    "created_at": datetime.now(UTC).isoformat(),
                    "rows": [],
                }
            state["status"] = "running"
            write(output / "run.json", state)
            states[str(directory)] = {"suite": suite, "packages": packages, "output": output, "state": state}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {
                pool.submit(run_arm, item["suite"], p, item["output"] / arm, config, client_factory): (
                    key,
                    arm,
                )
                for key, item in states.items()
                for arm, p in item["packages"].items()
            }
            for future in as_completed(pending):
                key, arm = pending[future]
                item = states[key]
                try:
                    row = future.result()
                except Exception as exc:  # noqa: BLE001 -- preserve independent run evidence
                    row = {"arm": arm, "status": "error", "error": str(exc)}
                    write(item["output"] / arm / "operation-error.json", row)
                item["state"]["rows"] = [r for r in item["state"]["rows"] if r["arm"] != arm] + [row]
                item["state"]["rows"].sort(key=lambda r: ARMS.index(r["arm"]))
                write(item["output"] / "run.json", item["state"])
                print(item["suite"]["id"], arm, row["status"], row.get("task_result"), flush=True)
        for item in states.values():
            item["state"].update(
                status="completed"
                if all(r["status"] == "completed" for r in item["state"]["rows"])
                else "needs_attention",
                finished_at=datetime.now(UTC).isoformat(),
            )
            write(item["output"] / "run.json", item["state"])
        return finished + [x["state"] for x in states.values()]
    finally:
        for handle in opened:
            handle.close()


def material_event_index(packed):
    """Resolve exact deduplicated material references within each arm only."""
    index = {}
    for arm, item in packed.items():
        refs = {}
        for event in (item.get("episode") or {}).get("events", []):
            result = event.get("result")
            if isinstance(result, dict) and result.get("evidence_ref"):
                refs.setdefault(result["evidence_ref"], []).append(event["id"])
        # Reviews may cite the actual assessment item they are disputing.
        # Resolve only exact current-arm IDs to that item's existing evidence.
        judgment = item.get("judge") or {}
        for check in judgment.get("checks", []) + ([judgment["outcome"]] if judgment.get("outcome") else []):
            if check.get("evidence_ids"):
                refs[check["id"]] = list(check["evidence_ids"])
        audit = item.get("simulation-audit") or {}
        if audit.get("evidence_ids"):
            refs["simulation-audit"] = list(audit["evidence_ids"])
        index[arm] = refs
    return index


def resolve_material_citations(value, index):
    """Normalize document IDs to their proven event carriers; never guess an ID."""
    mappings = []
    for row in value["variants"]:
        resolved = []
        for ref in row["evidence_ids"]:
            events = index.get(row["arm"], {}).get(ref)
            if events:
                mappings.append({"arm": row["arm"], "material_ref": ref, "event_ids": events})
                resolved.extend(events)
            else:
                resolved.append(ref)  # Unknown references still fail normal validation.
        row["evidence_ids"] = list(dict.fromkeys(resolved))
    return mappings


def current_assessment_manifest(manifest, judgment, row, provenance):
    """Bind review summary to the selected assessment, retaining runtime lineage."""
    from rho_bench.evaluation.scoring.aggregate import check_statistics

    return {
        **manifest,
        "original_runtime_manifest_hash": digest(manifest),
        "assessment_source": row["assessment_directory"],
        "status": row.get("status", manifest.get("status")),
        "simulation": row.get("simulation", manifest.get("simulation")),
        "error": row.get("error"),
        "agent_result": row["task_result"],
        "statistics": check_statistics(judgment["checks"]),
        "judge_protocol_hash": provenance.get("judge_protocol_hash", manifest.get("judge_protocol_hash")),
    }


def review_run(
    directory,
    run_id="smoke-1",
    review_id="review-1",
    model="gpt-6-sol",
    client_factory=RuntimeClient,
    review_arms=None,
):
    directory = Path(directory)
    suite, packages = load_suite(directory)
    root = directory / "runs" / run_id
    run = read(root / "run.json")
    if run["status"] == "running":
        raise ValueError("Wait for complete run before review")
    business_contract = packages["Natural-Base"].evaluation
    if review_arms is not None:
        if not review_arms or not set(review_arms) <= set(packages):
            raise ValueError("Unknown/empty review scope")
        if review_id.startswith("review-"):
            raise ValueError("Partial diagnostics must not replace a complete current review")
        packages = {arm: packages[arm] for arm in review_arms}
    dest = root / safe_id(review_id)
    dest.mkdir(parents=True, exist_ok=False)
    evidence = {}
    rows = {row["arm"]: row for row in run["rows"]}
    for arm, p in packages.items():
        runtime = Path(rows.get(arm, {}).get("runtime_directory", root / arm / "runtime"))
        evidence[arm] = {"customer_contract": p.compiled_views["customer"], "execution": p.execution}
        for name in (
            "episode",
            "simulation-audit",
            "recovery",
            "judge",
            "state-checks",
            "manifest",
            "agent-visible",
        ):
            evidence[arm][name] = (
                read(runtime / (name + ".json")) if (runtime / (name + ".json")).exists() else None
            )
        if rows.get(arm, {}).get("assessment_directory"):
            revision = Path(rows[arm]["assessment_directory"])
            for name in ("judge", "state-checks", "simulation-audit", "recovery"):
                if (revision / (name + ".json")).exists():
                    evidence[arm][name] = read(revision / (name + ".json"))
            evidence[arm]["measurement_revision"] = read(revision / "provenance.json")
            evidence[arm]["manifest"] = current_assessment_manifest(
                evidence[arm]["manifest"],
                evidence[arm]["judge"],
                rows[arm],
                evidence[arm]["measurement_revision"],
            )
    packed, blobs = compact_review_evidence(evidence)
    material_index = material_event_index(packed)
    citation_mappings = []

    def validate(value):
        citation_mappings.extend(resolve_material_citations(value, material_index))
        if len(value["variants"]) != len(packages) or {r["arm"] for r in value["variants"]} != set(packages):
            raise ValueError("Post-review must cover each arm exactly once")
        if value["status"] == "accepted" and (
            value["blocking_issues"] or any(r["status"] != "valid" for r in value["variants"])
        ):
            raise ValueError("Accepted post-review has invalid/incomplete measurements")
        for row in value["variants"]:
            episode = evidence[row["arm"]]["episode"]
            ids = (
                {e["id"] for e in episode["events"]} | {"initial_state", "final_state", "available_cues"}
                if episode
                else set()
            )
            if not set(row["evidence_ids"]) <= ids:
                missing = sorted(set(row["evidence_ids"]) - ids)
                raise ValueError(
                    f"Post-review cites absent evidence for {row['arm']}: {missing}. Use only this arm's actual IDs: {sorted(ids)}; do not copy IDs across arms or invent audit artifact IDs."
                )

    result = client_factory(dest / "calls", timeout=1200).structured(
        "initiative-post-review",
        model,
        POST_PROTOCOL,
        {
            "research_document": (directory / "research-protocol.md").read_text(),
            "design": suite["design"],
            "capability_protocol": (directory / "capability-protocol.txt").read_text(),
            "selected_arms": list(packages),
            "experiments": suite["experiments"],
            "episode_evidence_ids_by_arm": {
                arm: [e["id"] for e in item["episode"]["events"]]
                + ["initial_state", "final_state", "available_cues"]
                if item["episode"]
                else []
                for arm, item in evidence.items()
            },
            "business_evaluation": business_contract,
            "run": {**run, "rows": [row for row in run["rows"] if row["arm"] in packages]},
            "evidence": packed,
            "shared_tool_results": blobs,
            "material_event_index_by_arm": material_index,
            "encoding": "公开消息/工具参数完整保留，大工具结果按evidence_ref精确去重；state_change为精确JSON变化，初末态完整。",
        },
        PostReview,
        extra_validator=validate,
        max_tokens=16000,
    )
    result.update(
        suite_hash=suite["content_hash"],
        run_hash=digest(run),
        capability_protocol_hash=suite["capability_protocol_hash"],
    )
    result["citation_normalization"] = citation_mappings
    result["reviewed_arms"] = list(packages)
    write(dest / "review.json", result)
    return result


def review_suite_isolated(
    directory,
    run_id="smoke-1",
    review_id="review-1",
    model="gpt-6-sol",
    client_factory=RuntimeClient,
    workers=2,
):
    """One scoped review per arm, then an evidence-bound full-suite aggregate.

    Failed/interrupted call directories are never resubmitted. Durable completed
    scoped reviews can resume; unavailable reviews remain unknown in the final
    result instead of borrowing another condition's evidence.
    """
    if not 1 <= workers <= 30:
        raise ValueError("Isolated review supports 1..30 concurrent arm calls")
    directory = Path(directory)
    suite, packages = load_suite(directory)
    root = directory / "runs" / safe_id(run_id)
    run = read(root / "run.json")
    if run["status"] != "completed" or run["suite_hash"] != suite["content_hash"]:
        raise ValueError("Isolated review requires a completed source-bound run")
    rows = {row["arm"]: row for row in run["rows"]}
    if len(run["rows"]) != len(packages) or set(rows) != set(packages):
        raise ValueError("Run condition coverage differs from suite")
    final_dir = root / safe_id(review_id)
    control = root / ("isolated-" + safe_id(review_id))
    control.mkdir(exist_ok=True)

    def evidence_hashes():
        result = {}
        for arm, package in packages.items():
            row = rows[arm]
            runtime = Path(row.get("runtime_directory") or root / arm / "runtime")
            episode = read(runtime / "episode.json")
            if digest(episode) != row["episode_hash"]:
                raise ValueError("Scoped review episode hash mismatch: " + arm)
            manifest = read(runtime / "manifest.json")
            if (
                manifest["execution_hash"] != package.execution_hash
                or manifest["episode_hash"] != row["episode_hash"]
            ):
                raise ValueError("Scoped review runtime binding mismatch: " + arm)
            result[arm] = {
                name: digest(read(runtime / (name + ".json")))
                if (runtime / (name + ".json")).exists()
                else None
                for name in (
                    "episode",
                    "simulation-audit",
                    "recovery",
                    "judge",
                    "state-checks",
                    "manifest",
                    "agent-visible",
                )
            }
            if row.get("assessment_directory"):
                assessment = Path(row["assessment_directory"])
                result[arm]["assessment"] = {
                    name: digest(read(assessment / (name + ".json")))
                    for name in ("judge", "state-checks", "provenance")
                }
                if (assessment / "simulation-audit.json").exists():
                    result[arm]["assessment"]["simulation-audit"] = digest(
                        read(assessment / "simulation-audit.json")
                    )
        return result

    context = {
        "schema_version": "isolated-review-context-1",
        "suite_hash": suite["content_hash"],
        "run_hash": digest(run),
        "model": model,
        "protocol_hash": digest(POST_PROTOCOL),
        "capability_protocol_hash": suite["capability_protocol_hash"],
        "arms": list(packages),
        "evidence_hashes": evidence_hashes(),
    }
    context_hash = digest(context)

    def sealed_write(path, value):
        value = {**value, "context_hash": context_hash}
        value["content_hash"] = digest(value)
        write(path, value)
        return value

    def sealed_read(path):
        value = read(path)
        if value.get("context_hash") != context_hash or value.get("content_hash") != digest(
            {k: v for k, v in value.items() if k != "content_hash"}
        ):
            raise ValueError("Isolated review cache binding changed: " + str(path))
        return value

    def checked_review(arm, path):
        value = read(path)
        PostReview.model_validate(
            {key: value[key] for key in ("status", "summary", "variants", "blocking_issues")}
        )
        if (
            value["suite_hash"] != suite["content_hash"]
            or value["run_hash"] != digest(run)
            or value["capability_protocol_hash"] != suite["capability_protocol_hash"]
            or value.get("reviewed_arms") != [arm]
            or len(value["variants"]) != 1
            or value["variants"][0]["arm"] != arm
        ):
            raise ValueError("Scoped review contains another condition or source")
        row = value["variants"][0]
        runtime = Path(rows[arm].get("runtime_directory") or root / arm / "runtime")
        ids = {e["id"] for e in read(runtime / "episode.json")["events"]} | {
            "initial_state",
            "final_state",
            "available_cues",
        }
        if not set(row["evidence_ids"]) <= ids:
            raise ValueError("Scoped review cites absent evidence")
        return value

    def one(arm):
        outcome_path = control / "arms" / (arm + ".json")
        call_id = "scoped-" + safe_id(review_id) + "-" + safe_id(arm)
        call_dir = root / call_id
        review_path = call_dir / "review.json"
        started = control / "started" / (arm + ".json")
        if outcome_path.exists():
            outcome = sealed_read(outcome_path)
            if (
                outcome.get("review_hash")
                and digest(checked_review(arm, review_path)) != outcome["review_hash"]
            ):
                raise ValueError("Completed scoped review changed")
            return outcome
        try:
            if started.exists():
                if read(started)["context_hash"] != context_hash:
                    raise ValueError("Scoped call input changed")
                if not review_path.exists():
                    raise RuntimeError("Scoped call interrupted; no duplicate call submitted")
                value = checked_review(arm, review_path)
            elif call_dir.exists():
                raise RuntimeError("Unbound existing scoped call directory; no duplicate call submitted")
            else:
                write(started, {"context_hash": context_hash, "arm": arm, "call_id": call_id})
                review_run(directory, run_id, call_id, model, client_factory, review_arms=[arm])
                value = checked_review(arm, review_path)
            return sealed_write(
                outcome_path,
                {
                    "arm": arm,
                    "variant": value["variants"][0],
                    "review_hash": digest(value),
                    "review_path": str(review_path.resolve()),
                    "citation_normalization": value.get("citation_normalization", []),
                    "error": None,
                },
            )
        except Exception as exc:  # noqa: BLE001 -- failed scoped call remains an explicit unknown
            failure = {
                "arm": arm,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "call_directory": str(call_dir.resolve()),
                "context_hash": context_hash,
            }
            write(control / "failures" / (arm + ".json"), failure)
            return sealed_write(
                outcome_path,
                {
                    "arm": arm,
                    "variant": {
                        "arm": arm,
                        "status": "unknown",
                        "attribution": ["environment"],
                        "evidence_ids": [],
                        "reason": "该条件独立复核未完成，保留为待确认：" + str(exc),
                    },
                    "review_hash": None,
                    "review_path": None,
                    "citation_normalization": [],
                    "error": failure,
                },
            )

    with (control / "aggregate.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (control / "context.json").exists():
            if read(control / "context.json") != context:
                raise ValueError("Isolated review input/protocol changed")
        elif any(p.name != "aggregate.lock" for p in control.iterdir()):
            raise ValueError("Unbound isolated review control directory")
        else:
            write(control / "context.json", context)
        if (final_dir / "review.json").exists():
            final = sealed_read(final_dir / "review.json")
            for arm in packages:
                outcome = sealed_read(control / "arms" / (arm + ".json"))
                if outcome["content_hash"] != final["aggregation"]["arm_outcome_hashes"][arm]:
                    raise ValueError("Aggregate no longer matches scoped outcome")
                if (
                    outcome.get("review_hash")
                    and digest(checked_review(arm, Path(outcome["review_path"]))) != outcome["review_hash"]
                ):
                    raise ValueError("Aggregate scoped source changed")
            return final
        if final_dir.exists():
            raise ValueError("Existing final review directory is incomplete; preserve it for diagnosis")
        outcomes = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {pool.submit(one, arm): arm for arm in packages}
            for future in as_completed(pending):
                outcomes[pending[future]] = future.result()
        if (
            evidence_hashes() != context["evidence_hashes"]
            or digest(read(root / "run.json")) != context["run_hash"]
        ):
            raise ValueError("Evidence changed during isolated review; no aggregate published")
        variants = [outcomes[arm]["variant"] for arm in packages]
        all_valid = all(row["status"] == "valid" for row in variants)
        result = {
            "status": "accepted" if all_valid else "needs_revision",
            "summary": f"逐条件隔离复核，共 {len(variants)} 条；"
            + "、".join(f"{row['arm']}：{row['status']}" for row in variants)
            + "。每个条件只做一次独立复核，失败或未完成的复核保留待确认。",
            "variants": variants,
            "blocking_issues": [row["reason"] for row in variants if row["status"] != "valid"],
            "suite_hash": suite["content_hash"],
            "run_hash": context["run_hash"],
            "capability_protocol_hash": suite["capability_protocol_hash"],
            "reviewed_arms": list(packages),
            "citation_normalization": [
                mapping for arm in packages for mapping in outcomes[arm]["citation_normalization"]
            ],
            "aggregation": {
                "method": "one-independent-scoped-review-per-arm-1",
                "protocol_hash": digest(POST_PROTOCOL),
                "model": model,
                "arm_outcome_hashes": {arm: outcomes[arm]["content_hash"] for arm in packages},
                "arm_reviews": {
                    arm: {
                        "path": outcomes[arm]["review_path"],
                        "hash": outcomes[arm]["review_hash"],
                        "error": outcomes[arm]["error"],
                    }
                    for arm in packages
                },
            },
        }
        PostReview.model_validate(
            {key: result[key] for key in ("status", "summary", "variants", "blocking_issues")}
        )
        return sealed_write(final_dir / "review.json", result)


def reassess_run(directory, source_run="smoke-1", output_run="measurement-2", client_factory=RuntimeClient):
    """Repair declared-condition metadata on frozen traces, preserving every dialogue."""
    from copy import deepcopy

    directory = Path(directory)
    suite, packages = load_suite(directory)
    original = read(directory / "runs" / source_run / "run.json")
    if original["status"] != "completed":
        raise ValueError("Wait for completed source dialogue runs")
    output = directory / "runs" / safe_id(output_run)
    output.mkdir(parents=True, exist_ok=False)
    updated = deepcopy(original)
    updated.update(
        run_id=output_run,
        source_run_hash=digest(original),
        measurement_revision="taxonomy-1-control-metadata-2",
        reassessed_arms=[],
    )
    for row in updated["rows"]:
        arm = row["arm"]
        value = row["capability"]
        try:
            validate_condition_metadata(value, arm)
        except ValueError:
            episode = read(Path(row["runtime_directory"]) / "episode.json")
            if digest(episode) != row["episode_hash"]:
                raise ValueError("Frozen dialogue evidence changed")
            row["capability"] = assess_capabilities(
                suite,
                packages[arm],
                episode,
                output / arm / "capability",
                original["config"]["models"]["judge"],
                client_factory,
            )
            updated["reassessed_arms"].append(arm)
        write(output / arm / "result.json", row)
    write(output / "run.json", updated)
    write(
        output / "revision-provenance.json",
        {
            "source_run": source_run,
            "source_run_hash": digest(original),
            "reassessed_arms": updated["reassessed_arms"],
            "new_dialogue_runs": 0,
            "reason": "Declared case-specific goal hint is absent; shared mandate was mislabelled as a goal hint. Scores are remeasured from unchanged public traces.",
        },
    )
    return updated


def reassess_review_findings(
    directory,
    source_run="smoke-1",
    source_review="review-1",
    output_run="measurement-review-1",
    client_factory=RuntimeClient,
    include_unknown=False,
):
    """Reassess documented Judge defects against unchanged dialogues and protocol."""
    from copy import deepcopy

    directory = Path(directory)
    suite, packages = load_suite(directory)
    original = read(directory / "runs" / source_run / "run.json")
    review = read(directory / "runs" / source_run / safe_id(source_review) / "review.json")
    if original["status"] != "completed":
        raise ValueError("Completed source dialogues required")
    if review["run_hash"] != digest(original) or review["suite_hash"] != suite["content_hash"]:
        raise ValueError("Review does not belong to frozen source evidence")
    statuses = {"invalid", "unknown"} if include_unknown else {"invalid"}
    findings = {
        r["arm"]: r
        for r in review["variants"]
        if r["status"] in statuses and "capability_judge" in r["attribution"]
    }
    if not findings:
        raise ValueError("No documented capability-Judge defect to reassess")
    output = directory / "runs" / safe_id(output_run)
    output.mkdir(parents=True, exist_ok=False)
    updated = deepcopy(original)
    updated.update(
        run_id=output_run,
        source_run_hash=digest(original),
        measurement_revision="taxonomy-1-reviewed-applicability-1",
        reassessed_arms=[],
    )
    for row in updated["rows"]:
        arm = row["arm"]
        if arm in findings:
            episode = read(Path(row["runtime_directory"]) / "episode.json")
            if digest(episode) != row["episode_hash"]:
                raise ValueError("Frozen dialogue evidence changed")
            context = {
                "review_finding": findings[arm],
                "source_review_hash": digest(review),
                "instruction": "独立依据原协议与实际证据重新测量。审核意见是待核查的证据指引，不是指定分数。适用性考虑合理可发现的机会，不能只以Agent已经选择执行的行为作为前提；模型未选择探索本身可被测量。若机会缺乏实际可见依据，仍可不适用或未知。",
            }
            row["capability"] = assess_capabilities(
                suite,
                packages[arm],
                episode,
                output / arm / "capability",
                original["config"]["models"]["judge"],
                client_factory,
                measurement_context=context,
            )
            updated["reassessed_arms"].append(arm)
        write(output / arm / "result.json", row)
    write(output / "run.json", updated)
    write(
        output / "revision-provenance.json",
        {
            "source_run": source_run,
            "source_run_hash": digest(original),
            "source_review_hash": digest(review),
            "reassessed_arms": updated["reassessed_arms"],
            "new_dialogue_runs": 0,
            "reason": "Evidence-bound reassessment of documented capability-Judge defects; dialogue, case and protocol remain unchanged.",
        },
    )
    return updated


def reassess_outcome_findings(
    directory, source_run, output_run, source_review="review-1", client_factory=RuntimeClient
):
    """Correct review-identified business scoring on frozen episodes, without tools."""
    from copy import deepcopy

    from rho_bench.evaluation.judge.assess import JUDGE, judge_case
    from rho_bench.evaluation.scoring.aggregate import aggregate
    from rho_bench.evaluation.state.checks import evaluate, merge

    directory = Path(directory)
    suite, packages = load_suite(directory)
    original = read(directory / "runs" / source_run / "run.json")
    review = read(directory / "runs" / source_run / safe_id(source_review) / "review.json")
    if (
        original["status"] != "completed"
        or review["run_hash"] != digest(original)
        or review["suite_hash"] != suite["content_hash"]
    ):
        raise ValueError("Completed frozen run and matching review required")
    findings = {
        v["arm"]: v
        for v in review["variants"]
        if v["status"] == "invalid" and "outcome_judge" in v["attribution"]
    }
    if not findings:
        raise ValueError("No documented outcome-Judge defect")
    dest = directory / "runs" / safe_id(output_run)
    dest.mkdir(parents=True, exist_ok=False)
    updated = deepcopy(original)
    updated.update(
        run_id=output_run,
        source_run_hash=digest(original),
        measurement_revision="reviewed-business-evidence-1",
        reassessed_outcome_arms=[],
    )
    for row in updated["rows"]:
        arm = row["arm"]
        if arm in findings:
            episode = read(Path(row["runtime_directory"]) / "episode.json")
            if digest(episode) != row["episode_hash"]:
                raise ValueError("Frozen episode changed")
            target = dest / arm / "business-assessment"
            target.mkdir(parents=True, exist_ok=False)
            spec = packages[arm].specification()
            state = evaluate(spec["judge_rubric"], episode)
            context = {
                "finding": findings[arm],
                "source_review_hash": digest(review),
                "instruction": "依据冻结规则和实际证据独立复核意见，不预设分数。核验实际触发的流程义务与字段能力；键必须存在不等于每个值必须已知，区分null、空字符串和缺键。程序可接受性证据不能替代语义授权判断。",
            }
            semantic = judge_case(
                spec,
                episode,
                client_factory(target / "calls", timeout=1200),
                original["config"]["models"]["judge"],
                state,
                review_context=context,
            )
            judgment = merge(spec, semantic, state)
            score = aggregate(judgment, spec, {"status": row["simulation"]}, row["termination"])
            write(target / "judge.json", judgment)
            write(target / "state-checks.json", state)
            write(
                target / "provenance.json",
                {
                    "source_run_hash": digest(original),
                    "source_review_hash": digest(review),
                    "episode_hash": digest(episode),
                    "evaluation_hash": packages[arm].evaluation_hash,
                    "judge_protocol_hash": digest(JUDGE),
                    "new_dialogue": False,
                    "tools_executed": False,
                    "current_business_assessment": True,
                },
            )
            row.update(
                task_result=score["agent_result"],
                outcome=judgment["outcome"],
                assessment_directory=str(target.resolve()),
            )
            updated["reassessed_outcome_arms"].append(arm)
        write(dest / arm / "result.json", row)
    write(dest / "run.json", updated)
    return updated


def retain_review_disagreements(directory, source_run, current_run, review_id="review-consistency-1"):
    """Identical row evidence with conflicting reviews remains uncertain, not newest-wins."""
    from copy import deepcopy

    from rho_bench.application.reporting.initiative import current_review

    directory = Path(directory)
    old = read(directory / "runs" / source_run / "run.json")
    new = read(directory / "runs" / current_run / "run.json")
    if new.get("source_run_hash") != digest(old):
        raise ValueError("Measurement revision must bind the prior run")
    previous = current_review(directory, old)
    candidate = current_review(directory, new)
    if not previous or not candidate:
        raise ValueError("Both bound reviews are required")
    target = directory / "runs" / current_run / safe_id(review_id) / "review.json"
    if target.exists():
        return read(target)
    old_rows = {r["arm"]: r for r in old["rows"]}
    old_reviews = {r["arm"]: r for r in previous["variants"]}
    new_rows = {r["arm"]: r for r in new["rows"]}
    merged = deepcopy(candidate)
    conflicts = []
    merged.pop("path", None)
    for row in merged["variants"]:
        arm = row["arm"]
        prior = old_reviews[arm]
        before, after = old_rows[arm], new_rows[arm]
        same_episode = before.get("episode_hash") == after.get("episode_hash")
        unchanged_components = {
            "simulator": same_episode and before.get("simulation") == after.get("simulation"),
            "environment": same_episode,
            "case_contract": old["suite_hash"] == new["suite_hash"],
            "capability_judge": before.get("capability") == after.get("capability"),
            "outcome_judge": all(
                before.get(k) == after.get(k) for k in ("task_result", "outcome", "assessment_directory")
            ),
        }
        unresolved = any(
            unchanged_components.get(tag, False) for tag in set(row["attribution"] + prior["attribution"])
        )
        if (before == after or unresolved) and row["status"] != prior["status"]:
            conflicts.append(arm)
            row.update(
                status="unknown",
                attribution=sorted(set(row["attribution"] + prior["attribution"])),
                reason=f"未修改的相关组件证据得到不同复核，保留待校准。前次：{prior['reason']} 本次：{row['reason']}",
            )
    if not conflicts:
        return candidate
    merged.update(
        status="needs_revision",
        summary=merged["summary"] + " 固定证据复核分歧待校准：" + ", ".join(conflicts),
        blocking_issues=merged["blocking_issues"]
        + ["Unchanged measurement evidence has conflicting validity reviews: " + ", ".join(conflicts)],
        consistency_provenance={
            "source_review_hash": digest(previous),
            "candidate_review_hash": digest(candidate),
            "unchanged_conflicting_arms": conflicts,
            "policy": "preserve uncertainty; no semantic adjudication by a status-count rule",
        },
    )
    write(target, merged)
    return merged


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    author = sub.add_parser("author")
    author.add_argument("--source", required=True)
    author.add_argument("--output", required=True)
    author.add_argument("--feedback")
    author.add_argument("--experiments")
    repair = sub.add_parser("repair")
    repair.add_argument("--source", required=True)
    repair.add_argument("--previous", required=True)
    repair.add_argument("--output", required=True)
    repair.add_argument("--experiments", required=True)
    run = sub.add_parser("run")
    run.add_argument("--suite", action="append", required=True)
    run.add_argument("--run-id", default="smoke-1")
    run.add_argument("--workers", type=int, default=30)
    review = sub.add_parser("review")
    review.add_argument("--suite", required=True)
    review.add_argument("--run-id", default="smoke-1")
    review.add_argument("--review-id", default="review-1")
    rejudge = sub.add_parser("rejudge")
    rejudge.add_argument("--suite", required=True)
    rejudge.add_argument("--source-run", default="smoke-1")
    rejudge.add_argument("--run-id", default="measurement-2")
    rejudge.add_argument(
        "--source-review", help="Reassess documented capability-Judge findings from this frozen review"
    )
    args = parser.parse_args()
    if args.operation == "author":
        from rho_bench.production.initiative import author_suite

        result = author_suite(
            args.source,
            args.output,
            feedback=read(args.feedback) if args.feedback else None,
            experiments=read(args.experiments) if args.experiments else None,
        )
    elif args.operation == "repair":
        from rho_bench.production.initiative import repair_suite

        result = repair_suite(args.source, args.previous, args.output, read(args.experiments))
    elif args.operation == "run":
        result = run_many(args.suite, args.run_id, args.workers)
    elif args.operation == "rejudge":
        result = (
            reassess_review_findings(args.suite, args.source_run, args.source_review, args.run_id)
            if args.source_review
            else reassess_run(args.suite, args.source_run, args.run_id)
        )
    else:
        result = review_run(args.suite, args.run_id, args.review_id)
    print(result)


if __name__ == "__main__":
    main()
