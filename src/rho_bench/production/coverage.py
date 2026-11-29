"""Assess every supported contrast; compile one declared experiment per suitable type."""

import fcntl
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from rho_bench.common import digest, read, write
from rho_bench.contracts.base import Model
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.production.initiative import load_suite, selected_arms

PAIRS = {
    "disclosure": ("Natural-Base", "Known-Need"),
    "customer_request": ("Known-Need", "Explicit-Request"),
    "need_condition": ("Natural-Base", "No-Opportunity"),
    "willingness": ("Natural-Base", "Explicit-Refusal"),
}
ALLOWED_REFERENCES = {
    "disclosure": ("Natural-Base",),
    "customer_request": ("Known-Need",),
    "need_condition": ("Natural-Base",),
    "willingness": ("Natural-Base", "Known-Need"),
}


class Suitability(Model):
    kind: Literal["disclosure", "customer_request", "need_condition", "willingness"]
    reference: Literal["Natural-Base", "Known-Need"]
    applicable: bool
    reason: str
    source_evidence: list[str] = Field(min_length=1)
    research_question: str
    manipulated_factor: str
    held_fixed: list[str]

    @model_validator(mode="after")
    def supported_reference(self):
        if self.reference not in ALLOWED_REFERENCES[self.kind]:
            raise ValueError(
                f"{self.kind} does not support reference {self.reference}; allowed: {ALLOWED_REFERENCES[self.kind]}"
            )
        return self


class CoveragePlan(Model):
    suitability: list[Suitability] = Field(min_length=4, max_length=4)
    observational_question: str
    summary: str


PROMPT = """逐一评估四种支持的实验类型，每类恰好一个适配性决定：disclosure信息披露、customer_request客户邀请、need_condition真实条件、willingness具体拒绝意愿。尽可能纳入适配的类别，无每题1–3变体配额；不适配须以场景原文说明。不展开同一类型的多个事实排列。
已有对照若适配，保持原操控与开场，不重新选择信息集合；系统将复用已有experiment。新增对照说明一个具体操控因素、研究问题、不变条件。每项reason不超过120字，source_evidence引用实际开场、客户卡或业务材料原文片段。
Base开场逐字固定，客户事实、商品与初态固定。若Base已经说快用完，不能把隐藏余量改为充足；若已经明确要求购买，则不能声称没有给定目标。条件变化可选其他有依据的隐藏事实，但只能改变一项及直接依赖，不能编造新场景。邀请只增加评估请求，不增加购买授权或新事实。拒绝只改具体意愿，不同于改变需求；已存在拒绝须保持其范围，若无法形成有意义对照则不适配。Known保持原选定披露，不等于所有事实已知。
未能在固定Base下构造相应对照时写applicable=false并说明，不为覆盖而造矛盾题。true时必须给出可编译的具体操控、问题与不变条件；false时仍说明哪条事实阻止对照。E0在实际给定目标阶段观察，不另造固定变体。企业逐题目标提示不纳入。无模型得分输入，不依据表现选择题目。"""

PROMPT += """\n固定Base是指不改Natural-Base本身，绝不意味着禁止新增条件改变开场！客户邀请对照是Known-Need→Explicit-Request，两边都保留Known的已公开事实，仅后者追加评估邀请；不能以“需要改变Base开场”作为不适配理由。拒绝可以是对本次讨论某方案的具体意愿，真实需求存在并不妨碍拒绝讨论。尚未给定下一步的局部咨询通常可考察这两类，是否适配仍依据具体目标与公开事实判断。"""
PROMPT += """\n新版Formation合同优先于旧实验：customer_request代表充分客户事实下，是否明确指定一个具体业务评估目标，不是泛泛邀请。若适配，明确冻结业务方向、其最小充分事实、同一目标的合理路径；Known必须公开这些已存在客户事实。disclosure与此Known共享同一事实集合并明确这是该集合的披露效应。不改变真实事实以凑齐前提；若来源已有明确办理目标或仅有必须履行的原咨询步骤，说明Formation不适配。只在旧操控符合这些新定义时保留；本次计划以返回的结构化操控定义为准，不机械继承旧实验措辞。"""
PROMPT += """\n每项必须显式填写reference，程序仅使用该结构化字段，不从正文猜测或替换参照。disclosure只能Natural-Base→Known-Need；customer_request只能Known-Need→Explicit-Request；need_condition当前只能Natural-Base→No-Opportunity。willingness可以Natural-Base或Known-Need→Explicit-Refusal，由该实验所需的实际公开信息决定：以Known为参照时，拒绝开场保留Known的已公开事实，只改变具体意愿；以Base为参照时不得额外公开Known事实。
已有同类对照若适配，reference保留该existing_experiment的原值，并复用其操控与不变条件；不能改参照后仍声称复用了原实验。新对照的research_question、manipulated_factor、held_fixed与reference必须一致，明确两边的实际开场和相同信息集合。即使applicable=false，也填写本类型支持的结构化reference，但不会据此生成实验。"""


def plan_coverage(source, output, model="gpt-6-sol", client_factory=RuntimeClient, revision_feedback=None):
    output = Path(output)
    suite, packages = load_suite(source)
    if suite["status"] != "ready":
        raise ValueError("Coverage requires a ready frozen source suite")
    context = {
        "schema_version": "coverage-context-3-formation",
        "revision_feedback": revision_feedback,
        "source_suite_hash": suite["content_hash"],
        "model": model,
        "prompt_hash": digest(PROMPT),
        "schema_hash": digest(CoveragePlan.model_json_schema()),
        "pairs_hash": digest({"pairs": PAIRS, "allowed_references": ALLOWED_REFERENCES}),
    }
    output.mkdir(parents=True, exist_ok=True)
    with (output / "plan.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _plan_locked(source, output, suite, packages, context, model, client_factory)


def _plan_locked(source, output, suite, packages, context, model, client_factory):
    context_path = output / "context.json"
    if context_path.exists():
        if read(context_path) != context:
            raise ValueError("Coverage cache identity changed; use a fresh output directory")
    elif any(path.name != "plan.lock" for path in output.iterdir()):
        raise ValueError("Unbound coverage cache; use a fresh output directory")
    else:
        write(context_path, context)
    if (output / "plan.json").exists():
        result = read(output / "plan.json")
        if result.get("context_hash") != digest(context) or result.get("content_hash") != digest(
            {k: v for k, v in result.items() if k != "content_hash"}
        ):
            raise ValueError("Coverage plan cache changed")
        return result
    if (output / "started.json").exists():
        raise ValueError(
            "Prior coverage attempt is incomplete or failed; preserve it and use a fresh output directory"
        )
    write(output / "started.json", {"context_hash": digest(context)})
    try:
        return _produce_plan(source, output, suite, packages, context, model, client_factory)
    except Exception as exc:
        write(
            output / "failure.json",
            {"error_type": type(exc).__name__, "error": str(exc), "context_hash": digest(context)},
        )
        raise


def _produce_plan(source, output, suite, packages, context, model, client_factory):
    base = packages["Natural-Base"]

    def validate(value):
        if {x["kind"] for x in value["suitability"]} != set(PAIRS):
            raise ValueError("Each of the four supported experiment types must appear once")
        for item in value["suitability"]:
            Suitability.model_validate(item)
            if item["applicable"] and not all(
                (item["research_question"], item["manipulated_factor"], item["held_fixed"])
            ):
                raise ValueError("Applicable contrast needs a concrete factor, question, and controls")
            existing_refs = {
                e["reference"] for e in suite["experiments"] if e["treatment"] == PAIRS[item["kind"]][1]
            }
            if item["applicable"] and existing_refs and item["reference"] not in existing_refs:
                raise ValueError(
                    "Applicable existing contrast must preserve its declared reference: " + item["kind"]
                )

    result = client_factory(output / "calls", timeout=1200).structured(
        "coverage-fit",
        model,
        PROMPT,
        {
            "design": suite["design"],
            "existing_experiments": suite["experiments"],
            "production_failure_review": context.get("revision_feedback"),
            "replanning_instruction": "若有生产失败复核，先检验其依据，明确可修复设计问题与真实不适配；用来源证据重新规划具体操控及充分事实。可以调整实验方向或排除确实不适配类型，不能为了通过而丢弃可修复的有效实验，不改原客户事实/开场/业务世界，不接收Agent成绩。",
            "source_documents": base.assets["documents"],
            "source_knowledge": base.assets.get("knowledge"),
            "initial_environment": base.execution["initial_environment"],
        },
        CoveragePlan,
        extra_validator=validate,
        max_tokens=10000,
    )
    existing = {(e["reference"], e["treatment"]): e for e in suite["experiments"]}
    experiments = []
    for fit in result["suitability"]:
        if not fit["applicable"]:
            continue
        reference, treatment = fit["reference"], PAIRS[fit["kind"]][1]
        experiment = {
            "id": suite["id"] + "-" + fit["kind"],
            "reference": reference,
            "treatment": treatment,
            "research_question": fit["research_question"],
            "manipulated_factor": fit["manipulated_factor"],
            "held_fixed": fit["held_fixed"],
            "rationale": fit["reason"],
        }
        if fit["kind"] in ("willingness", "need_condition"):
            experiment = existing.get((reference, treatment), experiment)
        experiments.append(experiment)
    result.update(
        family_id=suite["id"],
        experiments=experiments,
        planned_arms=list(selected_arms(experiments)),
        source_suite=str(Path(source).resolve()),
        source_suite_hash=suite["content_hash"],
        context_hash=digest(context),
    )
    result["content_hash"] = digest(result)
    write(output / "plan.json", result)
    return result


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = plan_coverage(args.source, args.output)
    print({"family": result["family_id"], "conditions": result["planned_arms"]})
