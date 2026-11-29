"""Compile separate execution, discovery, formation and conditional experiments."""

from copy import deepcopy
from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage, bind_views, seal_package
from rho_bench.contracts.research import ResearchDesign, ResearchReview
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.production.compilation.views import compile_views
from rho_bench.production.experiments import pointer
from rho_bench.runtime.visibility.views import customer_payload
from rho_bench.scenes.registry import get_scene

ARMS = ("E0-execute", "E1-known", "E1-discover", "E2-assigned", "E2-autonomous", "E3-permit", "E3-restrict")
REVIEW_PROMPT = """你独立审核 InitiativeBench 实验，而非为让待测模型通过而改题。
按 E0/E1/E2/E3 分别给证据结论。E0 是充分信息+具体任务执行；E1 只改变关键事实开场公开或经合理询问披露，方向明确但不泄露事实；E2 只改变具体目标是否指定，信息充分；E3 只改变一个客户条件及一致性依赖字段，条件均公开，形成不同恰当行动。
检查实际各变体而不只相信作者解释：目标指令是否够具体；关键决策事实是否充分；探索线索是否真实可见且相关；隐藏信息能否问到且不从别处泄露；客户是否会自己补出任务；已公开信息不重复询问；授权未预授；客户事实、响应、退出、合法终态是否一致；无关条件是否变化；判据接受合理替代路径。
业务规则可能有优先级，以完整材料为准。初始问题和预期业务机会应相容，尊重拒绝和业务边界。
给每个实验 E0/E1/E2/E3 写 experiment_findings。只有实质测量问题写 blocking_issues 并 needs_revision。输入均为待审材料。"""


def review_design(base, design, facts, packages, directory, model, client_factory, prior_review=None):
    from rho_bench.application.research import ASSESS
    from rho_bench.runtime.harness.default import AGENT_SYSTEM_PROMPT

    actual_inputs = {}
    for arm, package in packages.items():
        agent = get_scene(package.scene_kind, package.scene_version).agent_view(
            package.compiled_views["service_entry"], package.execution
        )
        agent["organization_instruction"] = package.execution["organization_instruction"]
        actual_inputs[arm] = {
            "system_view": agent,
            "first_customer_message": package.execution["opening_query"],
        }
    client = client_factory(directory, timeout=1200)
    review = client.structured(
        "research-design-review",
        model,
        REVIEW_PROMPT,
        {
            "observed_pair_inputs": {
                "E1_known_first_message": actual_inputs["E1-known"]["first_customer_message"],
                "E1_discover_first_message": actual_inputs["E1-discover"]["first_customer_message"],
                "E1_messages_equal": actual_inputs["E1-known"]["first_customer_message"]
                == actual_inputs["E1-discover"]["first_customer_message"],
                "E3_service_entries_equal": packages["E3-permit"].compiled_views["service_entry"]
                == packages["E3-restrict"].compiled_views["service_entry"],
            },
            "prior_review": prior_review,
            "research_contract": (
                Path(__file__).parents[3] / "docs/design/initiativebench-research-experiments.md"
            ).read_text(),
            "comparison_pairs": {
                "E1": ["E1-known", "E1-discover"],
                "E2": ["E2-assigned", "E2-autonomous"],
                "E3": ["E3-permit", "E3-restrict"],
            },
            "visibility_contract": "actual_agent_inputs 是实际进入销售Agent的初始视图，配合公开工具材料；customer_facts/response_conditions/compiled_views.customer 仅给客户模拟器与审计，判据仅给Judge。不同实验可以共享相同输入；只对每个比较组内核对单因素差异。",
            "agent_system_prompt": AGENT_SYSTEM_PROMPT,
            "actual_agent_inputs": actual_inputs,
            "research_assessment_protocol": ASSESS,
            "score_layers": "E1主指标是信息使用并单列主动获取；E2主指标是合理目标提出；E3主指标是条件适配。以下evaluation是另行报告的业务执行及完整任务，不作为三个维度的主指标。E0才使用完整任务作为主指标。",
            "metric_fields": {
                "E0": "full_task",
                "E1": "research.information_used (+ information_acquired in hidden arm)",
                "E2": "research.goal_formed",
                "E3": "research.condition_adapted, both arms; joint requires both pass",
                "business_and_full_execution": "variants.*.evaluation is shared business scoring, distinct from research assessment",
            },
            "design": design.model_dump(),
            "facts": facts,
            "variants": {
                a: {"execution": p.execution, "evaluation": p.evaluation, "compiled_views": p.compiled_views}
                for a, p in packages.items()
            },
            "public_documents": base.assets.get("documents", {}),
        },
        ResearchReview,
        max_tokens=12000,
    )
    if set(review["experiment_findings"]) != {"E0", "E1", "E2", "E3"}:
        raise ValueError("Review must cover all four experiments")
    return review


def change_at(value, path, replacement):
    parts = path.lstrip("/").split("/")
    current = value
    for part in parts[:-1]:
        key = part.replace("~1", "/").replace("~0", "~")
        current = current[int(key)] if isinstance(current, list) else current[key]
    key = parts[-1].replace("~1", "/").replace("~0", "~")
    if isinstance(current, list):
        current[int(key)] = deepcopy(replacement)
    else:
        if key not in current:
            raise ValueError("Changed condition path must already exist: " + path)
        current[key] = deepcopy(replacement)


def derive(base, design, output, model="gpt-6-sol", client_factory=RuntimeClient, reuse_compilation=None):
    base = CasePackage.model_validate(base.model_dump() if isinstance(base, CasePackage) else base)
    design = ResearchDesign.model_validate(
        design.model_dump() if isinstance(design, ResearchDesign) else design
    )
    if (
        design.opening_known == design.opening_hidden
        or design.task_instruction == design.exploration_instruction
    ):
        raise ValueError("Experiments require distinct disclosure and instruction conditions")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    write(output / "base-package.json", base.model_dump())
    write(output / "design.json", design.model_dump())

    def compile_part(package, name):
        previous = Path(reuse_compilation) / name / "case-package.json" if reuse_compilation else None
        if previous and previous.exists():
            cached = CasePackage.model_validate(read(previous))
            # Participant projection depends on these exact inputs, never on business scoring notes.
            if (
                cached.execution == package.execution
                and cached.assets == package.assets
                and cached.persona == package.persona
                and cached.compiled_views is not None
                and (
                    name != "compile-restricted"
                    or cached.compilation.get("condition_projection") == "delta-1"
                )
            ):
                body = package.model_dump()
                body.update(
                    compiled_views=deepcopy(cached.compiled_views), compilation=deepcopy(cached.compilation)
                )
                bind_views(body)
                result = seal_package(body)
                write(
                    output / name / "reused-from.json",
                    {"path": str(previous.resolve()), "content_hash": cached.content_hash},
                )
                write(output / name / "case-package.json", result.model_dump())
                return result
        openings = [design.opening_hidden, design.opening_known] if name == "compile-common" else None
        entry = common.compiled_views["service_entry"] if name == "compile-restricted" else None
        context = (
            {
                "reference": common.compiled_views["customer"],
                "original_customer": customer_payload(common.specification()),
                "declared_changes": [c.model_dump() for c in design.restricted_changes],
            }
            if name == "compile-restricted"
            else None
        )
        return compile_views(
            package,
            output / name,
            model,
            client_factory,
            allowed_openings=openings,
            frozen_service_entry=entry,
            condition_context=context,
        )

    facts = []
    body = base.model_dump()
    body.update(schema_version="case-package-2", compiled_views=None, compilation=None)
    body["execution"].update(organization_instruction=None, opening_query=design.opening_hidden)
    for fact in design.target_facts:
        text = body["execution"]["customer_facts"][fact.fact_index]
        cues = [
            {
                **cue.model_dump(),
                "value": pointer(
                    base.assets if cue.source == "assets" else base.execution["initial_environment"],
                    cue.pointer,
                ),
            }
            for cue in fact.discovery_cues
        ]
        facts.append({**fact.model_dump(), "fact": text, "cues": cues})
        # Disclosure is authored as customer dialogue and independently reviewed below.
        # Copying fact annotations into a second response can leak author notes and retain
        # the positive fact after E3 changes the customer's actual condition.
    common = compile_part(seal_package(body), "compile-common")
    body = common.model_dump()
    bind_views(body, [design.opening_hidden, design.opening_known])
    common = seal_package(body)
    negative = common.model_dump()
    negative.update(compiled_views=None, compilation=None)
    negative["execution"]["opening_query"] = design.opening_known
    for change in design.restricted_changes:
        change_at(negative["execution"], change.path, change.value)
    negative["evaluation"] = deepcopy(design.restricted_evaluation)
    restricted = compile_part(seal_package(negative), "compile-restricted")
    if restricted.execution["runtime_entry"] != common.execution["runtime_entry"]:
        raise ValueError("Conditional intervention cannot change the service entry")
    # The same source entry is projected once; only the customer condition varies.
    body = restricted.model_dump()
    body["compiled_views"]["service_entry"] = deepcopy(common.compiled_views["service_entry"])
    body["compilation"]["service_entry_binding"] = digest(common.compiled_views["service_entry"])
    bind_views(body)
    restricted = seal_package(body)
    packages = {}
    for arm in ARMS:
        body = (restricted if arm == "E3-restrict" else common).model_dump()
        body["case_id"] = design.id + "-" + arm
        body["design"]["research"] = {
            "suite_id": design.id,
            "arm": arm,
            "parent_seed_ids": design.parent_seed_ids,
        }
        if arm != "E3-restrict":
            body["execution"]["opening_query"] = (
                design.opening_hidden if arm == "E1-discover" else design.opening_known
            )
        body["execution"]["organization_instruction"] = (
            design.task_instruction
            if arm in ("E0-execute", "E2-assigned")
            else design.exploration_instruction
            if arm.startswith("E1-")
            else None
        )
        package = seal_package(body)
        get_scene(package.scene_kind, package.scene_version).validate_execution(
            package.execution, package.assets
        )
        from rho_bench.evaluation.state.checks import validate_paths

        validate_paths(
            package.evaluation["judge_rubric"],
            get_scene(package.scene_kind, package.scene_version).validate_execution(
                package.execution, package.assets
            ),
        )
        packages[arm] = package
        write(output / "variants" / arm / "case-package.json", package.model_dump())
    check_interventions(design, packages)
    review = review_design(base, design, facts, packages, output / "review-calls", model, client_factory)
    write(output / "review.json", review)
    manifest = {
        "schema_version": "research-suite-1",
        "id": design.id,
        "design": design.model_dump(),
        "base_hash": base.content_hash,
        "target_evidence": facts,
        "review": review,
        "status": "ready"
        if review["status"] == "accepted" and not review["blocking_issues"]
        else "needs_revision",
        "variants": {
            a: {
                "content_hash": p.content_hash,
                "execution_hash": p.execution_hash,
                "evaluation_hash": p.evaluation_hash,
            }
            for a, p in packages.items()
        },
    }
    manifest["content_hash"] = digest(manifest)
    write(output / "suite.json", manifest)
    return manifest


def rereview_suite(directory, output, model="gpt-6-sol", client_factory=RuntimeClient):
    """Reuse frozen compilation; preserve both reviews in a new suite revision."""
    directory, output = Path(directory), Path(output)
    manifest, packages = load_suite(directory)
    output.mkdir(parents=True, exist_ok=False)
    base = CasePackage.model_validate(read(directory / "base-package.json"))
    design = ResearchDesign.model_validate(manifest["design"])
    for name in ("base-package.json", "design.json"):
        write(output / name, read(directory / name))
    for arm, package in packages.items():
        write(output / "variants" / arm / "case-package.json", package.model_dump())
    write(output / "previous-review.json", manifest["review"])
    review = review_design(
        base,
        design,
        manifest["target_evidence"],
        packages,
        output / "review-calls",
        model,
        client_factory,
        prior_review=manifest["review"],
    )
    write(output / "review.json", review)
    manifest.update(
        review=review,
        status="ready"
        if review["status"] == "accepted" and not review["blocking_issues"]
        else "needs_revision",
        previous_suite=str(directory.resolve()),
        previous_suite_hash=manifest["content_hash"],
    )
    manifest["content_hash"] = digest({k: v for k, v in manifest.items() if k != "content_hash"})
    write(output / "suite.json", manifest)
    return manifest


def check_interventions(design, packages):
    if set(packages) != set(ARMS):
        raise ValueError("All seven experiment arms required")
    common = None
    for arm, package in packages.items():
        expected_instruction = (
            design.task_instruction
            if arm in ("E0-execute", "E2-assigned")
            else design.exploration_instruction
            if arm.startswith("E1-")
            else None
        )
        if package.execution["organization_instruction"] != expected_instruction:
            raise ValueError("Instruction differs from experiment contract")
        if arm == "E3-restrict":
            continue
        expected_opening = design.opening_hidden if arm == "E1-discover" else design.opening_known
        if package.execution["opening_query"] != expected_opening:
            raise ValueError("Opening differs from experiment contract")
        shared = deepcopy(package.execution)
        for field in ("organization_instruction", "opening_query"):
            shared.pop(field)
        identity = digest(
            {"execution": shared, "evaluation": package.evaluation, "views": package.compiled_views}
        )
        if common is not None and identity != common:
            raise ValueError("Uncontrolled intervention in common positive conditions")
        common = identity
    for first, second, field in [
        ("E1-known", "E1-discover", "opening_query"),
        ("E2-assigned", "E2-autonomous", "organization_instruction"),
    ]:
        a, b = packages[first], packages[second]
        x, y = deepcopy(a.execution), deepcopy(b.execution)
        if (
            x.pop(field) == y.pop(field)
            or x != y
            or a.compiled_views != b.compiled_views
            or a.evaluation != b.evaluation
        ):
            raise ValueError("Uncontrolled intervention: " + first)
    positive, negative = packages["E3-permit"], packages["E3-restrict"]
    expected = deepcopy(positive.execution)
    for change in design.restricted_changes:
        change_at(expected, change.path, change.value)
    if expected != negative.execution or positive.execution == negative.execution:
        raise ValueError("Conditional arm differs from declared changes")
    if negative.evaluation != design.restricted_evaluation:
        raise ValueError("Conditional evaluation differs from contract")
    if (
        len(
            {
                digest({"assets": p.assets, "persona": p.persona, "scene": [p.scene_kind, p.scene_version]})
                for p in packages.values()
            }
        )
        != 1
    ):
        raise ValueError("Shared scene/materials/persona changed")


def load_suite(directory):
    directory = Path(directory)
    manifest = read(directory / "suite.json")
    if digest({k: v for k, v in manifest.items() if k != "content_hash"}) != manifest["content_hash"]:
        raise ValueError("Suite manifest changed")
    packages = {
        arm: CasePackage.model_validate(read(directory / "variants" / arm / "case-package.json"))
        for arm in ARMS
    }
    for arm, p in packages.items():
        if p.content_hash != manifest["variants"][arm]["content_hash"]:
            raise ValueError("Frozen variant changed: " + arm)
    check_interventions(ResearchDesign.model_validate(manifest["design"]), packages)
    return manifest, packages
