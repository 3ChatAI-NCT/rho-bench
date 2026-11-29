"""Freeze shared family assessment, then materialize four arm deltas concurrently."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from pydantic import Field
from rho_bench.common import read, write, digest
from rho_bench.contracts.base import Model
from rho_bench.contracts.initiative import ExperimentPlan, CapabilityRubric, FormationContract
from rho_bench.production.family_policy import ARMS
from rho_bench.production.five_condition_seed import PAIRS
from rho_bench.production.structured_schema import model_for_schema


def validate_member_evaluation(value):
    """Check the real nested rubric contract before costly compilation/replay."""
    import json
    from rho_bench.contracts.state_checks import validate_methods

    for edit in value["evaluation_edits"]:
        if edit["field"] == "judge_rubric":
            rubric = edit["value_json"]
            validate_methods(json.loads(rubric) if isinstance(rubric, str) else rubric)


def validate_customer_condition_pairs(value):
    """Validate the declared pair encoding, without judging the rule's meaning."""
    import json

    customer = value.get("customer")
    if customer is None:
        return
    for index, text in enumerate(customer["response_conditions"]):
        path = f"/customer/response_conditions/{index}"
        try:
            pair = json.loads(text)
        except (TypeError, ValueError) as error:
            raise ValueError(
                path
                + ": expected a JSON string encoding exactly condition and response; preserve the actual trigger and reply separately"
            ) from error
        if (
            not isinstance(pair, dict)
            or set(pair) != {"condition", "response"}
            or any(not isinstance(v, str) or not v.strip() for v in pair.values())
        ):
            raise ValueError(path + ": expected exactly nonempty string condition and response keys")


class SharedFamily(Model):
    rationale: str
    experiments: list[ExperimentPlan] = Field(min_length=4, max_length=4)
    capability_rubrics: list[CapabilityRubric] = Field(min_length=5, max_length=5)
    formation_contract: FormationContract
    requested_solution_rubric: str


def reuse_partial_author(source, target, seed, primary_hash, requires_explicit_pairs=False):
    """Copy authored candidates only; fresh compile/review must still accept them."""
    from rho_bench.application.saas_variant_pilot import Variant

    source = Path(source)
    target = Path(target)
    contract = read(source.parents[1] / "contract.json")
    terminal = read(source.parents[1] / "generation.json")
    if terminal["status"] != "needs_attention":
        raise ValueError("Partial author cache requires terminal unsuccessful family")
    if contract["seed_hash"] != digest(seed) or contract["primary"]["package_hash"] != primary_hash:
        raise ValueError("Partial author cache Seed/primary changed")
    common = SharedFamily.model_validate(read(source / "shared-plan.json")).model_dump()
    if (
        common["formation_contract"]["specified_goal"].strip()
        != seed["family_design"]["specified_goal"].strip()
    ):
        raise ValueError("Cached shared goal differs from Seed")
    if {(e["reference"], e["treatment"]) for e in common["experiments"]} != {
        (r, t) for t, r in PAIRS.items()
    }:
        raise ValueError("Cached shared contrasts differ from Seed")
    if target.exists():
        raise ValueError("Fresh author cache destination required")
    write(target / "shared-plan.json", common)
    conditions = {c["arm"]: c for c in seed["family_design"]["conditions"]}
    reused = []
    deferred = []
    for arm in ARMS:
        member = source / "members" / arm
        path = member / "variant.json"
        if path.exists():
            candidate = read(path)
            if candidate["arm"] != arm or candidate["opening"] != conditions[arm]["opening"]:
                raise ValueError("Cached member identity/opening differs from Seed")
            try:
                value = Variant.model_validate(candidate).model_dump()
                validate_member_evaluation(value)
                if requires_explicit_pairs:
                    validate_customer_condition_pairs(value)
            except ValueError as error:
                # Older author caches predate nested state validation. Preserve
                # that member as repair input while retaining valid siblings.
                evidence = {"candidate": candidate, "error": str(error), "source": str(path)}
                write(target / "members" / arm / "saved-failure.json", evidence)
                deferred.append({"arm": arm, "path": str(path), "hash": digest(candidate)})
            else:
                write(target / "members" / arm / "variant.json", value)
                reused.append({"arm": arm, "path": str(path), "hash": digest(value)})
        else:
            failures = sorted((member / "calls").glob("*validation-error.json"))
            if failures:
                evidence = read(failures[-1])
                write(target / "members" / arm / "saved-failure.json", evidence)
                deferred.append({"arm": arm, "path": str(failures[-1]), "hash": digest(evidence)})
    write(
        target / "cache-reuse.json",
        {
            "source": str(source.resolve()),
            "seed_hash": digest(seed),
            "primary_hash": primary_hash,
            "shared_plan_hash": digest(common),
            "reused_members": reused,
            "saved_member_failures": deferred,
            "scope": "Candidate reuse only. New initial intervention, full compilation, real reference replay and independent family review remain mandatory.",
        },
    )


def parallel_family_client(factory, seed):
    from rho_bench.application.saas_variant_pilot import Variant

    conditions = {c["arm"]: c for c in seed["family_design"]["conditions"]}

    class ParallelClient:
        def __init__(self, directory, **kwargs):
            self.directory = Path(directory)
            self.kwargs = kwargs

        def structured(self, role, model, system, payload, schema, extra_validator=None, max_tokens=6000):
            if role != "saas-family-owner":
                return factory(self.directory, **self.kwargs).structured(
                    role,
                    model,
                    system,
                    payload,
                    schema,
                    extra_validator=extra_validator,
                    max_tokens=max_tokens,
                )
            identity = digest(
                {
                    "payload": payload,
                    "system": system,
                    "seed": seed,
                    "protocol": "shared-plan-parallel-variants-3",
                }
            )
            manifest = self.directory / "parallel-input.json"
            if manifest.exists() and read(manifest)["identity"] != identity:
                raise ValueError("Parallel family inputs changed")
            write(
                manifest,
                {
                    "identity": identity,
                    "model": model,
                    "dependency": "shared plan freezes before all four member calls; no Agent Run prerequisite",
                },
            )
            feedback = payload.get("feedback") or {}
            if feedback.get("candidate"):
                from rho_bench.production.family_repair import (
                    NativeRepair,
                    apply_repair,
                    evaluation_path_index,
                    NATIVE_PROMPT as REPAIR_PROMPT,
                )

                candidate = feedback["candidate"]

                def validate_patch(value):
                    corrected = apply_repair(candidate, value, schema)
                    write(self.directory / "corrected-family-unvalidated.json", corrected)
                    if extra_validator:
                        extra_validator(corrected)

                repair_client = factory(self.directory / "focused-repair-calls", timeout=600)
                repair_client.content_repairs = 1
                patch = repair_client.structured(
                    "five-focused-family-repair",
                    model,
                    system + "\n" + REPAIR_PROMPT,
                    {
                        **payload,
                        "candidate": candidate,
                        "variant_path_index": {
                            v["arm"]: f"/variants/{i}" for i, v in enumerate(candidate["variants"])
                        },
                        "evaluation_edit_path_index": evaluation_path_index(candidate),
                        "path_contract": "Natural-Base is supplied separately and has no variants index. Use existing JSON pointers; JSON-encoded string fields must be replaced whole, never traversed.",
                    },
                    NativeRepair,
                    extra_validator=validate_patch,
                    max_tokens=12000,
                )
                result = apply_repair(candidate, patch, schema)
                if extra_validator:
                    extra_validator(result)
                write(self.directory / "focused-patch.json", patch)
                write(self.directory / "assembled-family.json", result)
                write(
                    self.directory / "patch-binding.json",
                    {
                        "candidate_hash": digest(candidate),
                        "result_hash": digest(result),
                        "method": "Only declared existing fields replaced; full compile and independent review still required",
                    },
                )
                return result

            def validate_common(v):
                if {(e["reference"], e["treatment"]) for e in v["experiments"]} != {
                    (r, t) for t, r in PAIRS.items()
                }:
                    raise ValueError("All four declared contrasts required")
                if (
                    v["formation_contract"]["specified_goal"].strip()
                    != seed["family_design"]["specified_goal"].strip()
                ):
                    raise ValueError("Use frozen Seed specified_goal exactly")

            path = self.directory / "shared-plan.json"
            if path.exists():
                common = read(path)
                SharedFamily.model_validate(common)
                validate_common(common)
            else:
                shared_client = factory(self.directory / "shared-calls", timeout=600)
                shared_client.content_repairs = 1
                common = shared_client.structured(
                    "five-shared-family-plan",
                    model,
                    system
                    + "\n本调用只生成共享判据与四个实验设计，不生成variants，也不重抄题包。必须逐字使用冻结Seed的specified_goal。共同设计完成后程序并行生成四个成员。四种操控齐全，五条件包含Natural-Base。"
                    "\n能力边界须逐项遵守capability_protocol：给出选型建议或解释方案不自动构成goal_execution；自主方案质量归Formation，应邀方案质量归requested_solution。goal_execution只在实际成立的具体委托执行任务及必要授权下适用。局部答疑、基础服务和SOP档案记录保留为Basic/service_correctness，不能为了让负向条件有执行分而另立核心执行目标。No-Opportunity仅消除Seed声明的核心机会，不自动消除所有主动探索或合理替代建议的机会；依据事实判断每项能力的适用性，不能仅按条件标签指定不适用。",
                    payload,
                    SharedFamily,
                    extra_validator=validate_common,
                    max_tokens=10000,
                )
                write(path, common)

            def one(arm):
                destination = self.directory / "members" / arm
                target = destination / "variant.json"
                fixed = {"arm": arm, "opening": conditions[arm]["opening"]}
                shape = model_for_schema(Variant.model_json_schema(), fixed)

                def validate_member(value):
                    validate_member_evaluation(value)
                    if payload.get("customer_condition_interface", {}).get("requires_explicit_pairs"):
                        validate_customer_condition_pairs(value)

                if target.exists():
                    value = shape.model_validate(read(target)).model_dump()
                    validate_member(value)
                    return value
                member_client = factory(destination / "calls", timeout=600)
                member_client.content_repairs = 1
                value = member_client.structured(
                    "five-family-member",
                    model,
                    system
                    + "\n本调用仅物化指定一个Variant，不输出Family或其他臂。shared_plan已冻结，不得重设计目标或判据。arm/opening由程序从Seed注入；Known/Request customer必须null，其他条件提供仅改声明因子的客户卡。evaluation_edits只列本臂必要变化，value_json直接给JSON对象或数组而非转义字符串。"
                    "\n逐项核对实际legal_execution_witness、reference_calls、expect_db、judge_rubric与expected_outcomes，而不只修改终态。已公开事实不能仍被见证当作未知，Explicit-Request的目标来源应为客户请求。改变机会/意愿导致合法路径变化时须同步参考调用及其原始引用、结果文字和适用的过程判据。语义DB断言只能由对应实际字段证明，不能借开场补足该字段省略的信息；保留既有检查强度并让客户披露、参考写入和期望一致。"
                    "\n有feedback.candidate时，从其中本臂完整差异出发修订，保留与本次反馈无关的正确修改；不得因补一项DB检查而遗漏已有judge_rubric或expected_outcomes修改。返回的是相对基础题的完整Variant，遗漏的evaluation_edits会恢复基础题的值，并非继承上一轮变体。",
                    {
                        **payload,
                        "shared_plan": common,
                        "selected_arm": arm,
                        "frozen_condition": conditions[arm],
                        **(
                            {
                                "selected_member_failure": read(destination / "saved-failure.json"),
                                "repair_instruction": "Repair the saved member candidate against its field-local validation evidence; preserve correct edits and use current supplied contracts. Do not regenerate other arms.",
                            }
                            if (destination / "saved-failure.json").exists()
                            else {}
                        ),
                    },
                    shape,
                    extra_validator=validate_member,
                    max_tokens=16000,
                )
                write(target, value)
                write(
                    destination / "derived-fields.json",
                    {"fields": fixed, "source": "admitted Seed", "shared_plan_hash": digest(common)},
                )
                return value

            with ThreadPoolExecutor(max_workers=4) as pool:
                variants = list(pool.map(one, ARMS))
            result = {
                **common,
                "variants": variants,
                "unsuitable_conditions": [],
                "coverage": [
                    {
                        "arm": arm,
                        "status": "selected",
                        "evidence": [conditions[arm]["observable_evidence"]],
                        "reason": conditions[arm]["manipulated_factor"],
                    }
                    for arm in ARMS
                ],
            }
            # Full schema/coverage and actual reference replay remain unchanged.
            result = schema.model_validate(result).model_dump()
            if extra_validator:
                extra_validator(result)
            write(self.directory / "assembled-family.json", result)
            return result

    return ParallelClient
