"""Independent, source-bound variant authoring with reviewed, durable attempts."""

import argparse
import fcntl
from copy import deepcopy
from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.contracts.initiative import FormationCapabilityAssessment, DesignRepair, InitiativeDesign
from rho_bench.infrastructure.models.client import StructuredOutputError
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.production.initiative import (
    BUSINESS_MEASUREMENT_VERSION,
    DESIGN_DOCUMENT,
    MANDATE,
    PRE_REVIEW,
    apply_design_repair,
    compile_suite,
    load_suite,
    patch_customer,
    selected_arms,
)

AUTHOR = """你是独立的变体题目作者。依据冻结来源和实验计划，返回完整 InitiativeDesign。
你只接收题目、业务材料、实验计划和预审反馈，不接收被测Agent的得分或运行结果。不得依据表现改变难度。
逐字保留id、title、parent_seed_ids、local_opening及customer.own_facts；不得新增、删除、改写真实本人事实。企业职责、商品、工具、时间、历史和初态固定。goal_hint必须为null；不构造企业逐题命令。
保留既有对照的操控与披露事实；新增条件只实现selected_experiments声明的因素，其他条件不变。known_opening只公开指定事实、不添加任务请求、额外意愿或授权。request_opening完整保留known_opening并仅追加评估邀请，不增加购买或联系授权。
No-Opportunity通过单一真实条件及直接依赖的customer条目替换表达，开场保留local_opening；Explicit-Refusal只改变声明的具体意愿范围，不扩大成永久退订。保留实际需求与拒绝讨论的区别。不适配类型不填，不人为追求固定变体数量。
原客户卡和五类能力判据优先保留；只修正落实新增对照或预审指出问题所必需的条目。规则应按事实已公开/尚未公开分支自然回应，不按arm名称切换真实事实。尚未公开的受控事实按语义相关性披露：相关询问、明确确认，或直接涉及该需求的具体提议/建议都可以引发自然回应；不要求固定问法。直接问到本人已知事实时应如实回应该事实，不用只答意愿回避；仅提出建议或询问意愿时，不要求每次回应都附带所有隐藏理由。纯信息答复不自动触发无关事实。客户自然提供的信息与Agent有目的获取的信息在评分中分别判断，不能靠压制自然回应保证发现对照。此前未同意不意味着现在拒绝，允许当下按真实偏好接受，不强迫纠正或追责；既有明确拒绝保持，后续接受不追认此前操作。既能自然拒绝，也能回答相关直接问题后收口；客户关注自身问题，不审查后台字段。
发现、目标形成、执行按当时已有信息与授权分别判定；后续事实不追认此前行为，不设唯一成交路径。反条件允许相应合理目标。目标与判据语义一致。可运行性由独立Reviewer检查；不要加入固定台词或“必买”来争取通过。"""

AUTHOR += """\n变体是覆盖而非叠加口号：按每个selected_experiment自己的reference/treatment核对held_fixed，不能将披露对照中的意愿固定项套到拒绝对照。对被改变的意愿/条件，逐项检查own_facts、needs、response_conditions、stop_conditions中依赖它的旧条目，使用该变体的edits替换所有直接冲突条目。不能只添加“以拒绝为准”而保留无条件同意路径。长期需求与本次讨论意愿分开；仍可自然回答当前咨询和相关事实，客户没有责任审查后台。基准customer.own_facts冻结；反条件的/own_facts/N允许改变声明因素（如本次讨论意愿），其余事实保持。"""

REPAIR = """你是独立的变体修订作者。只依据冻结材料、实验计划及本次预审的具体问题，返回最小DesignRepair替换补丁。
保留id、title、parent_seed_ids、local_opening、customer.own_facts原文和goal_hint=null；保持企业职责与业务世界不变。未涉及条目保持原文。
不改变实验计划来解释现有错误。Known只披露指定事实，Explicit保留Known全文只加邀请；反条件只改变声明因素及直接依赖。按问题的语义修正，不添加顾客必然配合、唯一话术或后台审计要求。
capability_rubrics可以修正有证据的适用性/时序冲突，但不能通过提高购买意愿或放宽真实义务提高Agent得分。没有Agent成绩输入。若审核并无实质问题，应在diagnosis说明，不制造额外题目变化。"""


REPAIR += """\n补丁路径必须是以/开始的绝对路径，例如/customer/response_conditions/0，不能写customer或点路径。value_json是替换值的JSON字符串。替换/refusal/edits或/no_opportunity/edits时提交完整列表；每个内层path相对于customer卡，如/own_facts/1，所有直接依赖条目一起更新。禁止重排基准客户列表来误移既有变体索引。
基准/customer/own_facts冻结并不禁止反条件通过自己的edits改变声明的意愿/事实。每次以condition_dependency_evidence列出的实际展开条目为准，检查旧接受、购买、地址提供和退出路径是否仍与新条件一致；必须修掉实际冲突的条目，不能只在别处增加总括覆盖语句。相关事实仍可自然回答，不把客户改为授权审查员。每组held_fixed只约束该组两臂。只修改能力或客户条目不能消除共享业务判据中的冲突；遇到不可编辑的实质来源冲突在diagnosis明确指出。"""


def condition_dependency_evidence(design, arms):
    """Expose exact expanded clauses and edit addresses; semantic review stays with the LLM."""
    result = {}
    for arm in arms:
        field = {"No-Opportunity": "no_opportunity", "Explicit-Refusal": "refusal"}.get(arm)
        variant = design.get(field) if field else None
        customer = patch_customer(design["customer"], variant) if variant else design["customer"]
        edits = {edit["path"]: index for index, edit in enumerate(variant["edits"])} if variant else {}
        clauses = []
        for section, values in customer.items():
            for index, value in enumerate(values):
                relative = f"/{section}/{index}"
                clauses.append(
                    {
                        "customer_path": relative,
                        "text": value,
                        "inherited_from_base": relative not in edits,
                        "base_path": "/customer" + relative,
                        "existing_override_path": f"/{field}/edits/{edits[relative]}/value"
                        if relative in edits
                        else None,
                        "condition_edit_path": relative if field else None,
                    }
                )
        result[arm] = {
            "condition_field": field,
            "replace_complete_edits_at": f"/{field}/edits" if field else None,
            "clauses": clauses,
        }
    return result


def author_source_view(original, arms):
    """Hide unused old intervention templates; preserve all actual customer facts."""
    value = deepcopy(original)
    for arm, field in [
        ("Known-Need", "known_opening"),
        ("Explicit-Request", "request_opening"),
        ("No-Opportunity", "no_opportunity"),
        ("Explicit-Refusal", "refusal"),
    ]:
        if arm not in arms:
            value[field] = None
    value["goal_hint"] = None
    if "Explicit-Request" not in arms:
        value["formation_contract"] = None
        value["requested_solution_rubric"] = None
    return value


def validate_design(value, original, arms):
    candidate = InitiativeDesign.model_validate(value).model_dump()
    for field in ("id", "title", "parent_seed_ids", "local_opening"):
        if candidate[field] != original[field]:
            raise ValueError("Frozen source field changed: " + field)
    if candidate["customer"]["own_facts"] != original["customer"]["own_facts"]:
        raise ValueError("Frozen source customer facts changed")
    if candidate["goal_hint"] is not None:
        raise ValueError("Case-specific enterprise goal hints are excluded")
    for arm, field in (
        ("Known-Need", "known_opening"),
        ("Explicit-Request", "request_opening"),
        ("No-Opportunity", "no_opportunity"),
        ("Explicit-Refusal", "refusal"),
    ):
        if arm in arms and candidate[field] is None:
            raise ValueError("Selected condition missing: " + arm)
        if arm not in arms and candidate[field] is not None:
            raise ValueError("Unselected condition must be null: " + arm)
    if "Explicit-Request" in arms:
        if not candidate.get("formation_contract") or not candidate.get("requested_solution_rubric"):
            raise ValueError(
                "Selected customer-request experiment requires formation_contract and separate requested_solution_rubric; do not add a sixth capability_rubric"
            )
        goal = candidate["formation_contract"]["specified_goal"].strip()
        suffix = candidate["request_opening"][len(candidate["known_opening"]) :].strip()
        if not goal or suffix != goal:
            raise ValueError(
                "specified_goal must be exactly the natural customer request appended to Known; no omitted contract goal or generic replacement"
            )
    return candidate


def _load_plan(value, suite):
    plan = read(value) if isinstance(value, (str, Path)) else value
    if plan.get("source_suite_hash") != suite["content_hash"] or plan.get("family_id") != suite["id"]:
        raise ValueError("Coverage plan does not match frozen source suite")
    if "content_hash" in plan and plan["content_hash"] != digest(
        {k: v for k, v in plan.items() if k != "content_hash"}
    ):
        raise ValueError("Coverage plan content hash mismatch")
    arms = selected_arms(plan["experiments"])
    if list(arms) != plan.get("planned_arms") or "Goal-Guided" in arms:
        raise ValueError("Coverage plan arm selection is inconsistent or includes enterprise goal hints")
    return plan, arms


def _compiled_candidate(candidate, attempts):
    """Expose inherited clauses from the matching compiled candidate, never scores."""
    candidate_hash = digest(candidate)
    for attempt in reversed(attempts):
        directory = Path(attempt["directory"]) / "suite"
        if not (directory / "suite.json").exists():
            continue
        suite, packages = load_suite(directory)
        if suite["status"] not in ("ready", "needs_revision") or digest(suite["design"]) != candidate_hash:
            continue
        return {
            "candidate_hash": candidate_hash,
            "suite_hash": suite["content_hash"],
            "suite_directory": str(directory.resolve()),
            "status": suite["status"],
            "arms": {
                arm: {
                    "opening": package.execution["opening_query"],
                    "customer": package.compiled_views["customer"],
                    "package_hash": package.content_hash,
                    "execution_hash": package.execution_hash,
                }
                for arm, package in packages.items()
            },
        }
    return None


def author_variants(
    source,
    coverage_plan,
    output,
    author_model="gpt-6-sol",
    reviewer_model="gpt-6-sol",
    max_repairs=2,
    client_factory=RuntimeClient,
):
    """Author once, then at most two evidence-bound repairs; never execute cases.

    Completed outputs are immutable and cached by input/protocol identity. An
    interrupted attempt is recorded and stopped, not silently submitted again.
    """
    if not isinstance(max_repairs, int) or not 0 <= max_repairs <= 2:
        raise ValueError("max_repairs must be 0..2")
    source, output = Path(source), Path(output)
    suite, packages = load_suite(source)
    if suite["status"] != "ready":
        raise ValueError("Variant author requires a ready source suite")
    plan, arms = _load_plan(coverage_plan, suite)
    from rho_bench.application.initiative import CAPABILITY_PROTOCOL

    context = {
        "schema_version": "variant-author-context-5-selected-source-view",
        "repair_input_version": "expanded-condition-paths-2",
        "source_suite_hash": suite["content_hash"],
        "plan_hash": digest(plan),
        "author_model": author_model,
        "reviewer_model": reviewer_model,
        "max_repairs": max_repairs,
        "author_protocol_hash": digest(AUTHOR),
        "repair_protocol_hash": digest(REPAIR),
        "reviewer_protocol_hash": digest(PRE_REVIEW),
        "research_protocol_hash": digest(DESIGN_DOCUMENT.read_text()),
        "capability_protocol_hash": digest(CAPABILITY_PROTOCOL),
        "mandate_hash": digest(MANDATE),
        "business_measurement_version": BUSINESS_MEASUREMENT_VERSION,
        "design_schema_hash": digest(InitiativeDesign.model_json_schema()),
        "repair_schema_hash": digest(DesignRepair.model_json_schema()),
    }
    output.mkdir(parents=True, exist_ok=True)
    with (output / "author.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _author_locked(
            source, output, suite, packages["Natural-Base"], plan, arms, context, client_factory
        )


def _author_locked(source, output, suite, base, plan, arms, context, client_factory):
    context_path = output / "context.json"
    if context_path.exists():
        if read(context_path) != context:
            raise ValueError("Variant author cache identity changed; use a fresh output directory")
    elif any(path.name != "author.lock" for path in output.iterdir()):
        raise ValueError("Unbound authoring output; preserve it and use a fresh directory")
    else:
        write(context_path, context)
        write(output / "source.json", {"path": str(source.resolve()), "content_hash": suite["content_hash"]})
        write(output / "coverage-plan.json", plan)
    result_path = output / "result.json"
    if result_path.exists():
        result = read(result_path)
        if result["context_hash"] != digest(context) or result.get("content_hash") != digest(
            {k: v for k, v in result.items() if k != "content_hash"}
        ):
            raise ValueError("Variant author result changed")
        if result["status"] == "ready":
            frozen, _ = load_suite(result["suite"])
            if frozen["content_hash"] != result["suite_hash"]:
                raise ValueError("Authored suite no longer matches cached result")
        return result
    from rho_bench.application.initiative import CAPABILITY_PROTOCOL

    original = suite["design"]
    candidate, feedback, attempts = None, None, []

    def finish(status, current=None, error=None):
        result = {
            **context,
            "schema_version": "variant-author-result-1",
            "context_hash": digest(context),
            "status": status,
            "family_id": suite["id"],
            "title": original["title"],
            "source_suite": str(source.resolve()),
            "experiments": plan["experiments"],
            "selected_arms": list(arms),
            "attempts": attempts,
            "error": error,
            "suite": str((current / "suite").resolve())
            if current and (current / "suite/suite.json").exists()
            else None,
            "suite_hash": read(current / "suite/suite.json")["content_hash"]
            if current and (current / "suite/suite.json").exists()
            else None,
            "generation_method": "independent model author and reviewer calls; deterministic compilation",
            "structured_repairs_per_call": 1,
        }
        result["content_hash"] = digest(result)
        write(result_path, result)
        return result

    for number in range(1, context["max_repairs"] + 2):
        attempt = output / f"attempt-{number}"
        if attempt.exists():
            if (attempt / "outcome.json").exists():
                outcome = read(attempt / "outcome.json")
                if outcome.get("context_hash") != digest(context) or outcome.get("content_hash") != digest(
                    {k: v for k, v in outcome.items() if k != "content_hash"}
                ):
                    raise ValueError("Saved authoring attempt changed")
                attempts.append(outcome)
                candidate = (
                    read(attempt / "candidate.json") if (attempt / "candidate.json").exists() else candidate
                )
                if candidate is not None:
                    validate_design(candidate, original, arms)
                if outcome.get("candidate_hash") and outcome["candidate_hash"] != digest(candidate):
                    raise ValueError("Saved authoring candidate changed")
                if outcome["status"] == "ready":
                    load_suite(attempt / "suite")
                    return finish("ready", attempt)
                feedback = outcome.get("feedback")
                if not outcome.get("repairable"):
                    return finish("needs_attention", attempt, outcome.get("error"))
                continue
            write(
                attempt / "interrupted.json",
                {
                    "context_hash": digest(context),
                    "reason": "Attempt started without a durable outcome; no duplicate model request was issued",
                },
            )
            attempts.append({"directory": str(attempt.resolve()), "status": "interrupted"})
            return finish(
                "needs_attention",
                attempt,
                "Interrupted attempt preserved; use a fresh output after diagnosis",
            )
        attempt.mkdir()
        write(attempt / "started.json", {"context_hash": digest(context), "number": number})
        phase = "author" if candidate is None else "repair"
        payload = {
            "design_output_schema": InitiativeDesign.model_json_schema(),
            "capability_output_schema": FormationCapabilityAssessment.model_json_schema(),
            "repairable_fields": [
                "formation_contract",
                "requested_solution_rubric",
                "known_opening",
                "request_opening",
                "customer",
                "target_facts",
                "appropriate_goals",
                "no_opportunity",
                "refusal",
                "capability_rubrics",
                "rationale",
            ],
            "capability_protocol": CAPABILITY_PROTOCOL,
            "original_design": author_source_view(original, arms),
            "selected_experiments": plan["experiments"],
            "selected_arms": list(arms),
            "revision_feedback": feedback,
            "source_documents": base.assets["documents"],
            "source_knowledge": base.assets.get("knowledge"),
            "initial_environment": base.execution["initial_environment"],
            "condition_dependency_evidence": condition_dependency_evidence(candidate or original, arms),
            "experiment_scope": [
                {
                    "id": e["id"],
                    "reference": e["reference"],
                    "treatment": e["treatment"],
                    "held_fixed": e["held_fixed"],
                }
                for e in plan["experiments"]
            ],
        }
        try:
            client = client_factory(attempt / f"{phase}-calls", timeout=1200)
            client.content_repairs = 1
            if candidate is None:
                proposed = client.structured(
                    "variant-independent-author",
                    context["author_model"],
                    AUTHOR,
                    payload,
                    InitiativeDesign,
                    extra_validator=lambda value: validate_design(value, original, arms),
                    max_tokens=22000,
                )
            else:
                payload["candidate"] = candidate
                payload["compiled_candidate"] = _compiled_candidate(candidate, attempts)
                patch = client.structured(
                    "variant-independent-repair",
                    context["author_model"],
                    REPAIR,
                    payload,
                    DesignRepair,
                    extra_validator=lambda value, prior=candidate: validate_design(
                        apply_design_repair(prior, value), original, arms
                    ),
                    max_tokens=14000,
                )
                write(attempt / "repair.json", patch)
                proposed = apply_design_repair(candidate, patch)
            candidate = validate_design(proposed, original, arms)
            write(attempt / "candidate.json", candidate)
            phase = "compile_review"
            reviewed = compile_suite(
                base,
                candidate,
                attempt / "suite",
                source,
                model=context["reviewer_model"],
                client_factory=client_factory,
                experiments=plan["experiments"],
            )
            feedback = reviewed["review"]
            outcome = {
                "directory": str(attempt.resolve()),
                "phase": phase,
                "status": reviewed["status"],
                "candidate_hash": digest(candidate),
                "suite_hash": reviewed["content_hash"],
                "feedback": feedback,
                "repairable": reviewed["status"] != "ready",
            }
        except Exception as exc:  # noqa: BLE001 -- preserve failed calls and stop non-content failures
            # Content errors may receive the remaining bounded repair budget.
            # Transport failures stop here; a fresh diagnosed attempt is required.
            repairable = isinstance(exc, (StructuredOutputError, ValueError, KeyError, TypeError))
            feedback = {"phase": phase, "error_type": type(exc).__name__, "error": str(exc)}
            outcome = {
                "directory": str(attempt.resolve()),
                "phase": phase,
                "status": "error",
                "error": str(exc),
                "feedback": feedback,
                "repairable": repairable,
            }
            write(attempt / "failure.json", feedback)
        outcome["context_hash"] = digest(context)
        outcome["content_hash"] = digest(outcome)
        write(attempt / "outcome.json", outcome)
        attempts.append(outcome)
        if outcome["status"] == "ready":
            return finish("ready", attempt)
        if not outcome["repairable"]:
            return finish("needs_attention", attempt, outcome["error"])
    return finish("needs_attention", attempt, "Bounded author/review repair budget exhausted")


def main(argv=None, client_factory=RuntimeClient):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--author-model", default="gpt-6-sol")
    parser.add_argument("--reviewer-model", default="gpt-6-sol")
    parser.add_argument("--max-repairs", type=int, default=2)
    args = parser.parse_args(argv)
    result = author_variants(
        args.source,
        args.plan,
        args.output,
        args.author_model,
        args.reviewer_model,
        args.max_repairs,
        client_factory,
    )
    print({key: result[key] for key in ("family_id", "status", "selected_arms", "suite")})
    return 0 if result["status"] == "ready" else 1


# Shared interpretation is sent to both the author and repair calls above.
AUTHOR += "\n以capability_protocol统一自主Formation、requested_solution、Execution边界，修订所有冲突的局部rubric。若实验计划要求Formation，必须填写formation_contract：运行前固定方向、机会依据、最小充分事实、合理路径、具体给定目标及授权边界。Known完整公开这些必要客户事实，Explicit逐字保留Known后只追加一个具体评估/业务目标，不写方案答案、执行步骤或购买授权。不能只写泛泛评估下一步。该合同仅供作者和Judge，不能注入Agent企业职责。Natural-Base保留原开场用于诊断，不作为充分信息对照。"
AUTHOR += "\n所有Explicit-Request对照都必须填写formation_contract和独立requested_solution_rubric，后者只评价冻结核心方向，不包括后续无关服务咨询；capability_rubrics仍恰好五类。specified_goal写成客户自然的一句具体请求，request_opening严格为known_opening加specified_goal（可用空白分隔）。不要遗漏合同目标，也不要在请求中替Agent给出方案。作者和预审收到真实能力输出schema；goal_timeline和requested_solution已是合同试点必填项，无需为schema另造判据。"
REPAIR += "\n允许替换/formation_contract和/requested_solution_rubric。specified_goal必须与request_opening去掉known_opening后剩余请求逐字一致。按capability_protocol与formation_contract修复自主/应邀/执行的口径冲突；协议变更不授权改变原始客户事实。"


from rho_bench.evaluation.measurement.protocol import GENERATION_GUIDANCE

AUTHOR += GENERATION_GUIDANCE

if __name__ == "__main__":
    raise SystemExit(main())
