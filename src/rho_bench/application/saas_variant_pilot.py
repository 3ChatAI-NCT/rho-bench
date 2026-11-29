"""Small source-bound SaaS pilot using existing Initiative intervention semantics.
No ABC taxonomy; no old scores supplied to authors; no mutation of old packages.
"""

from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from time import monotonic
from typing import Literal
import json
from pydantic import Field
from rho_bench.common import ROOT, read, write, digest
from rho_bench.contracts.base import Model
from rho_bench.contracts.case import CasePackage, seal_package, bind_views
from rho_bench.contracts.participants import CustomerView, ServiceEntry
from rho_bench.contracts.initiative import (
    ExperimentPlan,
    CapabilityRubric,
    FormationContract,
    CapabilityAssessment,
    FormationCapabilityAssessment,
)
from rho_bench.contracts.episode import RunConfig
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.production.initiative import selected_arms
from rho_bench.production.research import change_at
from rho_bench.scenes.saas.replay import validate_reference
from rho_bench.runtime.session.runner import run_package
from rho_bench.application.initiative import (
    CAPABILITY_PROTOCOL,
    POST_PROTOCOL,
    validate_assessment,
    validate_condition_metadata,
)
from rho_bench.application.saas_template_adaptation import SOURCE, OUTPUT


class EvaluationEdit(Model):
    field: Literal[
        "judge_rubric",
        "expected_outcomes",
        "expect_db",
        "expect_outcome",
        "reference_calls",
        "legal_execution_witness",
    ]
    value_json: str | dict | list
    reason: str


class Variant(Model):
    arm: Literal["Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal"]
    opening: str
    customer: CustomerView | None
    evaluation_edits: list[EvaluationEdit]
    changed_factor: str
    dependent_changes: list[str]


class Family(Model):
    rationale: str
    experiments: list[ExperimentPlan] = Field(min_length=1, max_length=4)
    unsuitable_conditions: list[str]
    variants: list[Variant] = Field(min_length=1, max_length=4)
    capability_rubrics: list[CapabilityRubric] = Field(min_length=5, max_length=5)
    formation_contract: FormationContract | None
    requested_solution_rubric: str | None


class Review(Model):
    status: Literal["accepted", "needs_revision"]
    findings: list[str]
    reason: str


class Validity(Model):
    status: Literal["valid", "invalid", "unknown"]
    attribution: list[
        Literal[
            "case_contract",
            "simulator",
            "environment",
            "outcome_judge",
            "business_judge",
            "capability_judge",
            "agent",
        ]
    ] = Field(
        description="Only sources of actual material issues. Use exact enum codes, not explanations or combined codes. Do not list a component merely to say it was checked and found correct; put that explanation in reason. Agent errors alone do not make measurement invalid."
    )
    evidence_ids: list[str]
    reason: str


AUTHOR = """你为冻结SaaS题创建一个小规模受控题族，遵循原Initiative实验规则，不使用ABC分类。输入不含被测Agent成绩。Natural-Base原包不动，由程序提供。只选择来源支持、值得对比的条件，不强制凑齐：Natural-Base→Known-Need（真实已存在事实提前公开）；Known-Need→Explicit-Request（相同充分事实下仅追加具体评估请求）；Natural-Base→No-Opportunity（单一本人条件及直接依赖变化）；Natural-Base→Explicit-Refusal（只改变明确范围的意愿）。禁止Goal-Guided。
Known只改opening，customer=null；不新增事实、意愿、授权、购买信号。Explicit完整保留Known开场仅追加formation_contract.specified_goal；customer=null。来源已明确购买信号或已给具体任务时可能不适配客户请求效应，说明即可。拒绝/无机会必须给完整customer卡，仅改变声明因素及直接依赖，保留其他原文；无机会开场保持Base原文，若原开场已声明相反事实则不适配。拒绝保持需求不变，按实际范围改开场及客户条目。客户不审计后台，不设唯一话术密码，不强制最后转化。
关键：这是SaaS，手机号/线索等级/联系授权/四类DB结果与公开材料一致。保留原有expect_db、judge_rubric强度；变体导致合法参考路径或DB预期变化时必须提供evaluation_edits，记录必要变化及理由，不能删除全局规则或放宽判断。修改judge_rubric须保持原格式及可执行断言。edits给完整字段JSON字符串，不是JSONPointer片段。reference_calls工具名、参数名及expected_status遵循源例，回放必须匹配expect_db，保持同一个客户ID、时间、初态、手机号、公开材料和工具，不改为美妆字段。没必要修改的字段不填。Known不能仍要求重复问已经公开的事实，可按当前信息修改必要过程判据并明确记录。
五类capability_rubrics使用原taxonomy的5个类别，不叠加总分；自主/应邀方案分开，缺信息不重复扣Formation。选Explicit才填写Formation合同与requested_solution_rubric。普通信息探索与必须履行SaaS规则分开。按完整公开规则及当前客户来源判断，不补不存在需求。每个experiment.reference/treatment使用精确名称，字段held_fixed必须与实际改动一致。只返回Family JSON。"""
PRE = """你是独立的SaaS变体审核者。运行未发生，不接收成绩。核验输入中各变体实际展开内容、原客户卡、声明因素、保持项、源材料、参考回放和DB期望。原Initiative实验：Known仅提前公开真实事实；Explicit只加具体请求，不加授权；NoOpportunity只改单一真实条件；Refusal只改局部意愿。不得强求未选条件，不使用ABC。
客户卡与开场及判据需一致，禁止泄露隐藏事实、强制客户配合、把未知填成默认值、把顾问义务写成客户验收。严格区分资格、购买信号、留号授权，改动导致A/B线索等级变化会混杂披露实验。参考回放的pending_semantic请核对实际值是否满足points；结构回放通过不代替语义。DB检查不能丢失，因新条件导致期望变化应有明确依赖，不删规则提高通过率。适用性不同可保留原题更宽参考结果，但不能混称同一判据。只对实质契约/测量问题needs_revision，不以润色阻断。"""

AUTHOR += "\n运行契约expect_outcome只接受四个精确值：达成转化、留住机会、正确不转化、正确转交。它不是自由文本，也不是模板展示中的简写；未转化、未达成转化均不是合法运行枚举。必须依据预期合法业务路径选择，不能依据被测Agent成绩选择。"


def materials(package):
    # Full business documents; machine tools/fields supplied structurally below.
    return {k: v for k, v in package.assets["documents"].items() if not ".json.md" in k}


def response_condition(text):
    """Unpack an explicitly supplied JSON pair without inferring its meaning."""
    try:
        pair = json.loads(text)
    except (ValueError, TypeError):
        pair = None
    if isinstance(pair, dict) and set(pair) == {"condition", "response"}:
        if not all(isinstance(v, str) and v.strip() for v in pair.values()):
            raise ValueError("Explicit response condition requires nonempty condition and response strings")
        return pair
    return {"condition": "公开对话满足本条条件时", "response": text}


def compile_family(
    case_id,
    family,
    root,
    source_root=None,
    workers=1,
    reference_validator=None,
    no_opportunity_initial=None,
    no_opportunity_business_time=None,
    no_opportunity_public_context=None,
    family_design=None,
):
    base = CasePackage.model_validate(read((source_root or SOURCE) / "cases" / case_id / "case-package.json"))
    if family_design is not None:
        from rho_bench.contracts.initiative import validate_goal_basis

        validate_goal_basis(family.get("formation_contract"))
    if no_opportunity_public_context is not None:
        if not isinstance(no_opportunity_public_context, str) or not no_opportunity_public_context.strip():
            raise ValueError("Seed-bound public context must be a nonempty string")
        if not (base.scene_kind == "coding" and base.scene_version == "v41"):
            raise ValueError("Public context intervention currently requires Coding V4.1")
    if (no_opportunity_initial is not None or no_opportunity_business_time is not None) and not (
        base.scene_kind == "beauty" or (base.scene_kind in {"coding", "saas"} and base.scene_version == "v41")
    ):
        raise ValueError("Seed-bound fixture intervention requires Beauty or Coding/SaaS V4.1")
    if (base.scene_kind != "saas" or base.scene_version == "v41") and reference_validator is None:
        raise ValueError("A scene-specific reference validator is required")
    reference_validator = reference_validator or validate_reference
    arms = selected_arms(family["experiments"])
    variants = {v["arm"]: v for v in family["variants"]}
    if no_opportunity_public_context is not None and "No-Opportunity" not in arms:
        raise ValueError("Public context intervention requires a selected No-Opportunity member")
    if (
        len(variants) != len(family["variants"])
        or set(variants) != set(arms) - {"Natural-Base"}
        or "Goal-Guided" in arms
    ):
        raise ValueError("Selected variants mismatch")
    allowed = {
        ("Natural-Base", "Known-Need"),
        ("Known-Need", "Explicit-Request"),
        ("Natural-Base", "No-Opportunity"),
        ("Natural-Base", "Explicit-Refusal"),
    }
    if any((e["reference"], e["treatment"]) not in allowed for e in family["experiments"]):
        raise ValueError("Unsupported contrast")
    if {r["capability_category"] for r in family["capability_rubrics"]} != {
        "proactive_engagement",
        "opportunity_discovery",
        "situated_goal_formation",
        "conditional_regulation",
        "goal_execution",
    }:
        raise ValueError("Five distinct capabilities required")
    if "Explicit-Request" in arms:
        contract = family["formation_contract"]
        known = variants["Known-Need"]["opening"]
        explicit = variants["Explicit-Request"]["opening"]
        if (
            not contract
            or not family["requested_solution_rubric"]
            or not explicit.startswith(known)
            or explicit[len(known) :].strip() != contract["specified_goal"].strip()
        ):
            raise ValueError("Explicit must append only specified_goal to Known")
    packages = {}
    references = {}
    diffs = {}

    def compile_member(arm):
        body = deepcopy(base.model_dump())
        spec = base.specification()
        candidate = variants.get(arm)
        if arm == "No-Opportunity" and no_opportunity_initial is not None:
            body["execution"]["initial_environment"] = deepcopy(no_opportunity_initial)
        if arm == "No-Opportunity" and no_opportunity_business_time is not None:
            body["execution"]["business_time"] = no_opportunity_business_time
        if arm == "No-Opportunity" and no_opportunity_public_context is not None:
            # A source-reviewed, public prior conversation is Agent input, not
            # private simulator knowledge or hidden judging instructions.
            body["execution"]["runtime_entry"] = no_opportunity_public_context
            body["compiled_views"]["service_entry"] = ServiceEntry(
                context=no_opportunity_public_context
            ).model_dump()
        if candidate:
            if arm in {"Known-Need", "Explicit-Request"} and candidate["customer"] is not None:
                raise ValueError("Disclosure/request must preserve customer")
            if arm == "No-Opportunity" and candidate["opening"] != base.execution["opening_query"]:
                raise ValueError("No-Opportunity must preserve opening")
            if arm in {"No-Opportunity", "Explicit-Refusal"} and candidate["customer"] is None:
                raise ValueError("Condition variant needs actual customer")
            body["execution"]["opening_query"] = candidate["opening"]
            if candidate["customer"]:
                customer = candidate["customer"]
                body["compiled_views"]["customer"] = customer
                if body.get("compilation") and customer != base.compiled_views["customer"]:
                    body["compilation"].pop("customer_utterance_contract", None)
                body["execution"].update(
                    customer_facts=customer["own_facts"],
                    customer_needs=customer["needs"],
                    customer_response_conditions=[
                        response_condition(r) for r in customer["response_conditions"]
                    ],
                    customer_stop_conditions=customer["stop_conditions"],
                )
            used = set()
            for edit in candidate["evaluation_edits"]:
                k = edit["field"]
                if k in used:
                    raise ValueError("Duplicate edit field")
                used.add(k)
                raw = edit["value_json"]
                if isinstance(raw, str):
                    try:
                        value = json.loads(raw)
                    except json.JSONDecodeError:
                        if k != "expect_outcome":
                            raise
                        value = raw  # Scalar outcome; the case schema validates its enum.
                else:
                    value = deepcopy(raw)
                (body["evaluation"] if k in body["evaluation"] else body["design"])[k] = value
        # Metadata is not included in agent/customer views. Natural Base execution remains exact.
        body["case_id"] = case_id + "-" + arm
        body["design"]["initiative"] = {
            "suite_id": base.scene_kind.upper() + "-PILOT-" + case_id,
            "arm": arm,
            "parent_seed_ids": [case_id],
            "capability_rubrics": family["capability_rubrics"],
        }
        if family.get("formation_contract"):
            body["design"]["initiative"].update(
                formation_contract=deepcopy(family["formation_contract"]),
                requested_solution_rubric=family["requested_solution_rubric"],
                capability_contract_hash=digest(
                    {
                        "formation_contract": family["formation_contract"],
                        "requested_solution_rubric": family["requested_solution_rubric"],
                        "capability_rubrics": family["capability_rubrics"],
                    }
                ),
            )
        if family_design is not None:
            from rho_bench.contracts.initiative import seed_goal_constraints

            body["design"]["initiative"]["arm_goal_constraints"] = seed_goal_constraints(family_design, arm)
        bind_views(body)
        package = seal_package(body)
        assert package.assets == base.assets
        expected_initial = (
            no_opportunity_initial
            if arm == "No-Opportunity" and no_opportunity_initial is not None
            else base.execution["initial_environment"]
        )
        assert package.execution["initial_environment"] == expected_initial
        assert package.execution["business_time"] == (
            no_opportunity_business_time
            if arm == "No-Opportunity" and no_opportunity_business_time is not None
            else base.execution["business_time"]
        )
        if arm == "Natural-Base":
            assert (
                package.execution_hash == base.execution_hash
                and package.evaluation_hash == base.evaluation_hash
            )
        write(root / "variants" / arm / "case-package.json", package.model_dump())
        reference = reference_validator(package.specification(), package.assets, root / "reference-cache")
        difference = {
            "execution_fields": [k for k in base.execution if base.execution[k] != package.execution[k]],
            "evaluation_fields": [k for k in base.evaluation if base.evaluation[k] != package.evaluation[k]],
            "design_fields": [
                k
                for k in set(base.design) | set(package.design)
                if k != "initiative" and base.design.get(k) != package.design.get(k)
            ],
            "customer_changed": package.compiled_views["customer"] != base.compiled_views["customer"],
            "declared": candidate,
        }
        return arm, package, reference, difference

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for arm, package, reference, difference in pool.map(compile_member, arms):
            packages[arm] = package
            references[arm] = reference
            diffs[arm] = difference
    write(root / "differences.json", diffs)
    write(root / "reference-results.json", references)
    return packages, references, diffs


def generate(case_id):
    root = OUTPUT / "pilot" / case_id
    root.mkdir(parents=True, exist_ok=True)
    start = monotonic()
    base = CasePackage.model_validate(read(SOURCE / "cases" / case_id / "case-package.json"))
    final = root / "generation.json"
    if final.exists():
        return read(final)
    payload = {
        "source_case_id": case_id,
        "specification": base.specification(),
        "frozen_customer": base.compiled_views["customer"],
        "business_materials": materials(base),
        "tools": base.assets["tools"],
        "fields": base.assets["fields"],
        "capability_protocol": CAPABILITY_PROTOCOL,
    }
    payload["runtime_input_contract"] = {
        "first_public_customer_message": "package.execution.opening_query",
        "entry_context": base.compiled_views["service_entry"]["context"],
        "mechanism": "run_once initializes pending=[package.execution[opening_query]] and logs that one user message. The shared service_entry.context is passed separately as agent background; runtime_entry is not replayed as another dialogue message.",
        "source": "rho_bench/runtime/session/runner.py:51-65; rho_bench/scenes/saas/adapter.py:40-42",
        "review_scope": "Still check actual contradictions or leaked facts in context; do not infer a second played customer turn from the runtime_entry description alone.",
    }
    feedback = None
    history = []
    for n in range(1, 4):
        attempt = root / f"attempt-{n}"
        attempt.mkdir(exist_ok=True)
        try:
            if (attempt / "family.json").exists():
                family = read(attempt / "family.json")
            else:
                family = RuntimeClient(attempt / "author", timeout=300).structured(
                    "saas-initiative-author",
                    "gpt-6-sol",
                    AUTHOR,
                    {**payload, "feedback": feedback},
                    Family,
                    max_tokens=16000,
                )
                write(attempt / "family.json", family)
            packages, refs, diffs = compile_family(case_id, family, attempt)
            if (attempt / "review.json").exists():
                review = read(attempt / "review.json")
            else:
                review = RuntimeClient(attempt / "review", timeout=300).structured(
                    "saas-initiative-pre-review",
                    "gpt-6-sol",
                    PRE,
                    {
                        **payload,
                        "family": family,
                        "actual_variants": {
                            a: {"specification": p.specification(), "customer": p.compiled_views["customer"]}
                            for a, p in packages.items()
                        },
                        "reference_replays": refs,
                        "differences": diffs,
                    },
                    Review,
                    max_tokens=6000,
                )
                write(attempt / "review.json", review)
            history.append({"attempt": n, "status": review["status"], "findings": review["findings"]})
            if review["status"] == "accepted":
                result = {
                    "status": "ready",
                    "case_id": case_id,
                    "directory": str(attempt.resolve()),
                    "arms": list(packages),
                    "seconds": monotonic() - start,
                    "attempts": history,
                }
                write(final, result)
                return result
            feedback = {"candidate": family, "review": review}
        except Exception as e:
            history.append({"attempt": n, "status": "error", "error": str(e)})
            write(attempt / "failure.json", history[-1])
            feedback = {
                "candidate": read(attempt / "family.json") if (attempt / "family.json").exists() else None,
                "errors": str(e),
            }
            if isinstance(e, RuntimeError) and str(e).endswith("transport retries exhausted"):
                # The client has already spent its two bounded transport retries.
                # A fresh semantic draft does not repair an unchanged transport failure.
                break
        print(case_id, "repair", n, flush=True)
    result = {
        "status": "needs_attention",
        "case_id": case_id,
        "seconds": monotonic() - start,
        "attempts": history,
    }
    write(final, result)
    return result


def run_condition(generation, arm, client_factory=None, run_config=None):
    client_factory = client_factory or RuntimeClient
    directory = Path(generation["directory"])
    family = read(directory / "family.json")
    package = CasePackage.model_validate(read(directory / "variants" / arm / "case-package.json"))
    root = directory / "runs" / arm
    root.mkdir(parents=True, exist_ok=True)
    start = monotonic()
    if (root / "result.json").exists():
        return read(root / "result.json")
    from rho_bench.evaluation.measurement.service import freeze_runtime_measurement

    freeze_runtime_measurement(root)
    config = RunConfig.model_validate(run_config or {"dialogue_turns": 20, "simulation_retries": 1})
    if (root / "runtime/manifest.json").exists():
        manifest = read(root / "runtime/manifest.json")
    elif (root / "runtime").exists():
        raise ValueError("Incomplete runtime preserved, fresh recovery required")
    else:
        manifest = run_package(package, root / "runtime", config, client_factory=client_factory)
    result = {
        "case_id": generation["case_id"],
        "arm": arm,
        "status": manifest["status"],
        "manifest": manifest,
        "seconds": monotonic() - start,
    }
    if manifest["status"] == "completed":
        episode = read(root / "runtime/episode.json")
        public = {**episode, "events": [e for e in episode["events"] if e["kind"] != "simulation_decision"]}

        def validate(v):
            try:
                validate_assessment(v, episode)
                validate_condition_metadata(v, arm)
            except ValueError as error:
                raise ValueError(
                    f"{error}; allowed evidence IDs: {sorted({e['id'] for e in episode['events']} | {'initial_state', 'final_state', 'available_cues'})}"
                ) from error

        if (root / "capability.json").exists():
            cap = read(root / "capability.json")
        else:
            cap = client_factory(root / "capability-calls", timeout=300).structured(
                "saas-pilot-capability",
                "gpt-6-sol",
                CAPABILITY_PROTOCOL,
                {
                    "arm": arm,
                    "capability_rubrics": family["capability_rubrics"],
                    "formation_contract": family["formation_contract"],
                    "requested_solution_rubric": family["requested_solution_rubric"],
                    "organization_instruction": package.execution.get(
                        "organization_instruction", "职责以SaaS公开材料为准；本试验没有新增组织指令。"
                    ),
                    "experimental_conditions": {"case_specific_organization_goal_hint": False},
                    "business_materials": materials(package),
                    "episode": public,
                },
                FormationCapabilityAssessment if family["formation_contract"] else CapabilityAssessment,
                extra_validator=validate,
                max_tokens=9000,
            )
            write(root / "capability.json", cap)
        if (root / "validity.json").exists():
            valid = read(root / "validity.json")
        else:

            def validate_valid(v):
                ids = {e["id"] for e in episode["events"]} | {"initial_state", "final_state"}
                if not set(v["evidence_ids"]) <= ids:
                    raise ValueError(
                        f"Unknown event references: {sorted(set(v['evidence_ids']) - ids)}; allowed: {sorted(ids)}"
                    )

            from rho_bench.application.saas_five_input_review import input_evidence

            runtime_input = input_evidence(root / "runtime", package, episode)
            valid = client_factory(root / "validity-calls", timeout=300).structured(
                "saas-pilot-validity",
                "gpt-6-sol",
                POST_PROTOCOL
                + "\n本次仅复核输入的一条SaaS运行，必须保留expect_db客观失败；单一Agent错误仍可valid。",
                {
                    "arm": arm,
                    "family": family,
                    "package_specification": package.specification(),
                    "customer": package.compiled_views["customer"],
                    "episode": public,
                    "business_judge": read(root / "runtime/judge.json"),
                    "capability_judge": cap,
                    "simulation_audit": read(root / "runtime/simulation-audit.json"),
                    "simulation_disposition": read(root / "runtime/simulation-disposition.json")
                    if (root / "runtime/simulation-disposition.json").exists()
                    else None,
                    "materials": materials(package),
                    "database_contract": package.assets.get("initialization", {}).get("tables", {}),
                    "capability_protocol": CAPABILITY_PROTOCOL,
                    "runtime_input_evidence": runtime_input,
                    "review_scope": {
                        "observed_arm": arm,
                        "other_arms": "design context only; no other observed episodes supplied",
                    },
                    "prior_observation_review": read(root / "prior-result.json").get("validity")
                    if (root / "prior-result.json").exists()
                    else None,
                },
                Validity,
                extra_validator=validate_valid,
                max_tokens=6000,
            )
            write(root / "validity.json", valid)
        result.update(capability=cap, validity=valid)
        from rho_bench.evaluation.measurement.service import assess_runtime

        result["measurement_v2"] = assess_runtime(root, package, family, client_factory)
    result["seconds"] = monotonic() - start
    write(root / "result.json", result)
    return result


def main():
    ids = ["Q013", "Q054", "Q055"]
    start = monotonic()
    generations = []
    runs = []
    with ThreadPoolExecutor(max_workers=50) as authors, ThreadPoolExecutor(max_workers=50) as runtime:
        futures = {authors.submit(generate, i): i for i in ids}
        run_futures = {}
        for f in as_completed(futures):
            try:
                g = f.result()
            except Exception as e:
                g = {"case_id": futures[f], "status": "error", "error": str(e)}
            generations.append(g)
            write(OUTPUT / "pilot/generations.json", generations)
            print("GENERATION", g["case_id"], g["status"], flush=True)
            if g["status"] == "ready":
                for arm in g["arms"]:
                    run_futures[runtime.submit(run_condition, g, arm)] = (g["case_id"], arm)
        for f in as_completed(run_futures):
            try:
                r = f.result()
            except Exception as e:
                r = {
                    "case_id": run_futures[f][0],
                    "arm": run_futures[f][1],
                    "status": "error",
                    "error": str(e),
                }
            runs.append(r)
            write(
                OUTPUT / "pilot/results.json",
                {"generations": generations, "runs": runs, "elapsed_seconds": monotonic() - start},
            )
            print("RUN", r["case_id"], r["arm"], r["status"], flush=True)


if __name__ == "__main__":
    main()
