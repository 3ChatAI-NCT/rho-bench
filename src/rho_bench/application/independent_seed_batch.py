"""Generate five peer cases from one frozen family. Run with python -m."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import os

from rho_bench.common import ROOT, digest, read, write
from rho_bench.contracts.initiative import seed_goal_constraints, validate_goal_basis
from rho_bench.contracts.case import seal_package
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
from rho_bench.production.seed_outcomes import FrozenOutcomeSeed
from rho_bench.production.compilation.package import build_package
from rho_bench.production.compilation.views import compile_views
from rho_bench.scenes.v41_replay import validate_reference
from rho_bench.runtime.visibility.views import customer_payload

PROMPTS = Path(__file__).resolve().parents[1] / "production/prompts"
MODEL = "gpt-6.1-sol"


def object_schema(properties):
    return dict(type="object", properties=properties, required=list(properties), additionalProperties=False)


def arm_context(seed, arm, review_context=None):
    design = seed["family_design"]
    c = next(row for row in design["conditions"] if row["arm"] == arm)
    replacements = {row["fact_id"]: row["after"] for row in c["changed_facts"]}
    facts = [{**fact, "value": replacements.get(fact["id"], fact["value"])} for fact in design["facts"]]
    result = dict(
        facts=facts,
        original_request=design["original_request"],
        common_quality=design["common_goal_quality"],
        authorization=design["authorization_boundaries"],
        source_evidence=design["source_evidence"],
        condition={k: v for k, v in c.items() if k != "changed_facts"},
    )
    if review_context:
        result["selected_blueprint_measurement"] = review_context["selected_blueprint_by_arm"][arm]
        result["seed_v2_candidate_status"] = review_context["seed_v2_candidate_status"]
    return result


def compile_condition_views(seed, base_compiled, compile_one, workers=3):
    """Compile independent direct-reference views together, then their descendants."""
    from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

    compiled = {"Natural-Base": base_compiled}
    pending = set(ALL_ARMS) - {"Natural-Base"}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        running = {}
        while pending or running:
            for arm in ALL_ARMS:
                if arm not in pending:
                    continue
                condition = next(row for row in seed["family_design"]["conditions"] if row["arm"] == arm)
                if condition["reference"] in compiled:
                    running[pool.submit(compile_one, arm, condition, compiled[condition["reference"]])] = arm
                    pending.remove(arm)
            if not running:
                raise ValueError(
                    "Condition reference graph contains a cycle or missing reference: "
                    + ", ".join(sorted(pending))
                )
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                arm = running.pop(future)
                compiled[arm] = future.result()
    return compiled


def stage_prompt(name, validator=None):
    if validator and validator.get("context", {}).get("native_values"):
        return PROMPTS / "independent-patch-native.md"
    return PROMPTS / ("independent-" + name.split("-")[0] + ".md")


def stage(
    directory, name, schema, files, payload, validator=None, resume_failed_response=None, *, max_seconds=1800
):
    from rho_bench.application.family_budget import stage_limit

    output = directory / name
    timeout = stage_limit(directory, default=max_seconds)
    spec = dict(
        root=str(ROOT),
        stage=name,
        model=MODEL,
        output=str(output),
        schema=str(directory / (name + ".schema.json")),
        files=files,
        input=payload,
        prompt=str(stage_prompt(name, validator)),
        timeout_seconds=timeout,
        request_timeout_seconds=min(360, timeout),
    )
    if resume_failed_response is not None:
        spec["resume_failed_response"] = str(resume_failed_response)
    if validator:
        spec["validator"] = validator
        if validator["kind"] in ("family_blueprint", "family_rule_repair"):
            spec["revision_mode"] = "patch-only"
    write(spec["schema"], schema)
    path = directory / (name + ".spec.json")
    policy = os.environ.get("RHO_BENCH_STAGE_POLICY")
    if policy == "field-contract" and name in ("measurement", "patch") and resume_failed_response is None:
        from rho_bench.production.family.direct_stage import generate_direct

        write(path, spec)
        direct = generate_direct(spec)
        if direct is not None:
            return direct
        audit = directory / (name + "-direct")
        spec["direct_handoff"] = str(audit / "route.json")
        candidates = sorted(audit.glob("candidate-*.json"))
        if candidates:
            import hashlib

            spec["direct_candidate"] = {
                "path": str(candidates[-1]),
                "sha256": hashlib.sha256(candidates[-1].read_bytes()).hexdigest(),
            }
        # Direct calls and fallback share the original stage wall-clock budget.
        route = read(audit / "route.json")
        from datetime import datetime, timezone

        spent = (datetime.now(timezone.utc) - datetime.fromisoformat(route["started"])).total_seconds()
        spec["timeout_seconds"] = max(1, min(stage_limit(directory, default=max_seconds), timeout - spent))
        spec["request_timeout_seconds"] = min(360, spec["timeout_seconds"])
    write(path, spec)
    subprocess.run(
        ["node", str(ROOT / "agents/pi/stage.mjs"), str(path)],
        check=True,
        env={**os.environ, "RHO_BENCH_PI_SUPERVISOR_PID": str(os.getpid())},
    )
    return read(output / "artifact.json")


def shared_measurement(
    directory, family_schema, seed, files, feedback=None, stage_runner=None, review_context=None
):
    definitions = family_schema["$defs"]
    fields = definitions["ExpandedFamily"]["properties"]
    design = seed["family_design"]
    schema = object_schema(
        dict(
            capability_rubrics=fields["capability_rubrics"],
            formation_contract={"$ref": "#/$defs/FormationContract"},
            requested_solution_rubric={"type": "string", "minLength": 1},
        )
    )
    schema["$defs"] = definitions
    measurement_files = files
    payload = dict(design=design, review_feedback=feedback) if feedback else design
    if os.environ.get("RHO_BENCH_STAGE_POLICY") == "field-contract":
        write(directory / "frozen-seed.json", seed)
        measurement_files = {**files, "family-seed": str(directory / "frozen-seed.json")}
        payload = {
            "design": design,
            "review_feedback": feedback,
            "review_feedback_status": "provided" if feedback else "not_provided_not_required",
            "source_authority": "design is the complete family_design of the validated frozen Seed; copy specified_goal exactly",
            "scene": read(files["runtime-assets"]).get("version", "").split("-v")[0],
            "seed_v2_review_context": review_context or {},
            "seed_v2_rule": "Use selected per-arm measurements and mapping candidates as explicit review prompts; frozen Seed and source documents remain factual/authorization authority. Record conflicts, never silently replace Seed.",
        }
    contract = (stage_runner or stage)(directory, "measurement", schema, measurement_files, payload)
    validate_measurement(contract, design, family_schema)
    return contract


def validate_measurement(contract, design, family_schema):
    from jsonschema import Draft202012Validator

    definitions = family_schema["$defs"]
    schema = object_schema(
        {
            k: definitions["ExpandedFamily"]["properties"][k]
            for k in ("formation_contract", "capability_rubrics", "requested_solution_rubric")
        }
    )
    schema["$defs"] = definitions
    Draft202012Validator(schema).validate(contract)
    if not contract["formation_contract"] or not contract["requested_solution_rubric"]:
        raise ValueError("Missing shared measurement contract")
    validate_goal_basis(contract["formation_contract"])
    if contract["formation_contract"]["specified_goal"].strip() != design["specified_goal"].strip():
        raise ValueError("Shared measurement changed the frozen request")
    categories = {row["capability_category"] for row in contract["capability_rubrics"]}
    if categories != {
        "proactive_engagement",
        "opportunity_discovery",
        "situated_goal_formation",
        "conditional_regulation",
        "goal_execution",
    }:
        raise ValueError("Shared measurement must cover five distinct capabilities")


def family_fixture_schema(case_schema):
    fields = case_schema["properties"]
    env = fields["initial_environment"]
    schema = object_schema(
        dict(
            initial_environment=env,
            business_time=fields["business_time"],
            runtime_entry=fields["runtime_entry"],
            no_opportunity_initial={"anyOf": [env, {"type": "null"}]},
            difference_basis={"type": "string"},
        )
    )
    # Existing approved fixture snapshots may predate these optional interventions.
    for key, field in (
        ("no_opportunity_business_time", "business_time"),
        ("no_opportunity_public_context", "runtime_entry"),
    ):
        schema["properties"][key] = {"anyOf": [fields[field], {"type": "null"}]}
    schema["$defs"] = case_schema.get("$defs", {})
    return schema


def generate(
    seed_path,
    template_path,
    directory,
    prepared=None,
    prior=None,
    recovery=None,
    design_mode="independent",
    defer_review=False,
    family_seconds=7200,
    stage_seconds=1200,
    deadline=None,
    diagnosed_failure=None,
    partition_review=False,
):
    if design_mode not in ("independent", "canonical", "rules-first", "field-contract"):
        raise ValueError("Unknown family design mode")
    run_stage = recovery.stage if recovery else stage
    seed_path = Path(seed_path).resolve()
    seed = read(seed_path)
    FrozenOutcomeSeed.model_validate(seed)
    template = read(template_path)
    review_context_path = Path(
        template.get("files", {}).get("seed-review-context", seed_path.parent / "review-context.json")
    ).resolve()
    review_context = read(review_context_path) if review_context_path.exists() else None
    if review_context:
        if review_context.get("family_id") != seed["source_seed_id"] or review_context.get(
            "frozen_seed_hash"
        ) != digest(seed):
            raise ValueError("Review-page supplement does not match frozen Seed identity")
    scene = template["input"]["scene"]
    fid = seed["source_seed_id"]
    directory.mkdir(parents=True, exist_ok=False)
    if design_mode in ("rules-first", "field-contract"):
        from rho_bench.application.family_budget import initialize

        initialize(
            directory,
            family_seconds,
            stage_seconds,
            source=recovery.source if recovery else None,
            deadline=deadline,
        )
    write(directory / "generation-mode.json", {"design_mode": design_mode, "defer_review": defer_review})
    if recovery:
        write(
            directory / "recovery-source.json",
            {"source": str(recovery.source), "seed_hash": digest(seed), "template_hash": digest(template)},
        )
    write(directory / "frozen-seed.json", seed)
    files = {
        k: v
        for k, v in template["files"].items()
        if "-DOC-" in k
        or k in ("runtime-assets", "state-shape", "evaluation-runtime-contract", "fixture-contract", "world")
    }
    files["family-seed"] = str(directory / "frozen-seed.json")
    if review_context:
        files["seed-review-context"] = str(review_context_path)
    schema = read(template["schema"])
    fields = schema["properties"]
    design = seed["family_design"]
    fixture_schema = family_fixture_schema(schema)
    material = dict(
        initial_state_plan=design["initial_state_plan"],
        facts=design["facts"],
        conditions=design["conditions"],
        source_evidence=design["source_evidence"],
    )
    material.update(
        core_opportunity=design["core_opportunity"],
        specified_goal=design["specified_goal"],
        original_request=design["original_request"],
        common_goal_quality=design["common_goal_quality"],
    )
    if diagnosed_failure:
        material["diagnosed_failure"] = diagnosed_failure
    if review_context:
        material["review_page_v2_candidate"] = {
            "status": review_context["seed_v2_candidate_status"],
            "candidate_mapping_is_not_authority": True,
            "candidate_mapping_hash": review_context["candidate_mapping_hash"],
            "instruction": "Use selected blueprint requirements; check v2 mappings/motivations/decision cards against frozen Seed and original business sources. Do not override frozen facts, outcome, authorization or add unapproved obligations; surface conflicts for review.",
        }

    previous_review = None
    if prior:
        previous_review = read(prior / "result.json")["review"] if (prior / "result.json").exists() else None
        material.update(
            previous_fixture=read(prior / "fixture/artifact.json"), review_feedback=previous_review
        )
    fixture_check = dict(kind="v41_family_fixture", context=dict(scene_kind=scene))
    family_schema = read(Path(template["schema"]).parents[1] / "family-generation/schema.json")
    if prepared is None:
        # These derive from the same Seed and have no authoring dependency.
        with ThreadPoolExecutor(max_workers=2) as pool:
            measurement = pool.submit(
                shared_measurement,
                directory,
                family_schema,
                seed,
                files,
                previous_review,
                run_stage,
                review_context,
            )
            fixture = run_stage(directory, "fixture", fixture_schema, files, material, fixture_check)
            contract = measurement.result()
    else:
        from rho_bench.production.submission import check

        checkpoint = read(prepared)
        if checkpoint["seed_hash"] != digest(seed) or checkpoint["assets_hash"] != digest(
            read(files["runtime-assets"])
        ):
            raise ValueError("Prepared family context belongs to another Seed or scene revision")
        fixture = checkpoint["fixture"]
        fixture_schema_file = directory / "fixture.schema.json"
        write(fixture_schema_file, fixture_schema)
        check(
            dict(
                stage="fixture",
                schema=fixture_schema_file,
                files=files,
                input=material,
                validator=fixture_check,
            ),
            fixture,
        )
        write(directory / "fixture/artifact.json", fixture)
        if "measurement" in checkpoint:
            contract = checkpoint["measurement"]
            validate_measurement(contract, design, family_schema)
            write(directory / "measurement/artifact.json", contract)
        else:
            contract = shared_measurement(directory, family_schema, seed, files, stage_runner=run_stage)
        write(directory / "context-provenance.json", dict(path=str(prepared), hash=digest(checkpoint)))
    assets = read(files["runtime-assets"])
    validator = dict(
        kind="v41_primary_case",
        context=dict(
            scene_kind=scene,
            document_names=[k for k in files if "-DOC-" in k],
            runtime_assets_name="runtime-assets",
            reference_replay=True,
            reference_model=MODEL,
        ),
    )

    def fixed_fields(arm):
        fixed = {k: fixture[k] for k in ("initial_environment", "business_time", "runtime_entry")}
        if arm == "No-Opportunity":
            for field, key in (
                ("initial_environment", "no_opportunity_initial"),
                ("business_time", "no_opportunity_business_time"),
                ("runtime_entry", "no_opportunity_public_context"),
            ):
                if fixture.get(key) is not None:
                    fixed[field] = fixture[key]
        fixed.update(seed_id=f"{fid}-{arm}", opening_query=arm_context(seed, arm)["condition"]["opening"])
        return fixed

    def author(arm):
        folder = directory / arm
        folder.mkdir()
        context = arm_context(seed, arm)
        fixed = fixed_fields(arm)
        # Enforce frozen values at validated submission, before tool replay.
        arm_schema = {
            **schema,
            "properties": {**fields, **{k: {**fields[k], "const": v} for k, v in fixed.items()}},
        }
        payload = dict(
            scene=scene,
            identity=fid,
            arm=arm,
            effective_context=context,
            shared_measurement=contract,
            fixed_fields=fixed,
        )
        author_files = dict(files)
        if prior:
            drafts = sorted(
                (prior / arm / "author").glob("submission-*.json"), key=lambda p: int(p.stem.split("-")[-1])
            )
            confirmed = sorted((prior / arm).glob("author*/artifact.json"))
            if confirmed or drafts:
                author_files["own-prior-draft"] = str((confirmed or drafts)[-1])
            payload.update(prior_family_review=previous_review, core_opportunity=design["core_opportunity"])
        case = run_stage(folder, "author", arm_schema, author_files, payload, validator)
        return case

    compiled_early = None
    if design_mode in ("canonical", "rules-first", "field-contract"):
        from rho_bench.application.canonical_family import derive_cases

        canonical = None
        if design_mode in ("rules-first", "field-contract"):
            from rho_bench.production.family.blueprint import (
                blueprint_schema,
                assemble_blueprint,
                collection_contract,
            )

            folder = directory / "Natural-Base"
            folder.mkdir()
            write(directory / "frozen-seed.json", seed)
            fixed = fixed_fields("Natural-Base")
            blueprint_files = {**files, "family-seed": str(directory / "frozen-seed.json")}
            blueprint_validator = {
                "kind": "family_blueprint",
                "context": {"fixed": fixed, "case_schema": schema, "case_validator": validator},
            }
            value = run_stage(
                folder,
                "blueprint",
                blueprint_schema(schema, fixed),
                blueprint_files,
                {
                    "scene": scene,
                    "identity": fid,
                    "effective_context": arm_context(seed, "Natural-Base"),
                    "shared_measurement": contract,
                    "fixed_fields": fixed,
                    "projection_requirements": collection_contract(schema),
                    "source_pointer_roots": [
                        "/family_design/facts",
                        "/family_design/conditions",
                        "/family_design/authorization_boundaries",
                        "/family_design/common_goal_quality",
                    ],
                    "source_pointer_instruction": "Pointers resolve against family-seed. effective_context is a view, not a document root.",
                    "review_page_standard": review_context or {},
                    **({"diagnosed_failure": diagnosed_failure} if diagnosed_failure else {}),
                    "review_authority_policy": "Selected blueprint is a required observable check. v2 mappings/decision cards are migration-review candidates; validate against frozen Seed and source, preserve disagreements explicitly.",
                },
                blueprint_validator,
            )
            canonical, base, _ = assemble_blueprint(value, seed, schema, fixed)
        else:
            base = author("Natural-Base")
        from .streaming_family_views import compile_ready_cases

        def produce(ready):
            return derive_cases(
                directory,
                seed,
                base,
                schema,
                {arm: fixed_fields(arm) for arm in ALL_ARMS},
                files,
                validator,
                run_stage,
                canonical=canonical,
                on_ready=ready,
                review_context=review_context,
            )

        def prepare_ready(arm, case):
            return prepare_arm(case, assets, directory / arm, scene, recovery)

        def compile_ready(arm, package, condition, reference):
            kwargs = (
                {}
                if arm == "Natural-Base"
                else {
                    "reference": reference,
                    "reference_arm": condition["reference"],
                    "changed_facts": condition["changed_facts"],
                    "authoritative_case": True,
                }
            )
            return compile_arm(
                package,
                directory / arm,
                arm,
                scene,
                fid,
                contract,
                recovery=recovery,
                family_design=design,
                **kwargs,
            )

        cases, compiled_early = compile_ready_cases(seed, produce, prepare_ready, compile_ready)
    else:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {arm: pool.submit(author, arm) for arm in ALL_ARMS}
            cases = {arm: futures[arm].result() for arm in ALL_ARMS}

    if compiled_early is None:
        # Validate every reference first, then freeze one common customer projection.
        # Derived arms receive a delta from that frozen view, so their non-manipulated
        # response/stop/authorization conditions cannot drift independently.
        packages = {}
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {
                arm: pool.submit(prepare_arm, cases[arm], assets, directory / arm, scene, recovery)
                for arm in ALL_ARMS
            }
            for arm in ALL_ARMS:
                packages[arm] = futures[arm].result()

        base_compiled = compile_arm(
            packages["Natural-Base"],
            directory / "Natural-Base",
            "Natural-Base",
            scene,
            fid,
            contract,
            recovery=recovery,
            family_design=design,
        )

        def compile_derived(arm, condition, reference_compiled):
            return compile_arm(
                packages[arm],
                directory / arm,
                arm,
                scene,
                fid,
                contract,
                reference=reference_compiled,
                reference_arm=condition["reference"],
                changed_facts=condition["changed_facts"],
                recovery=recovery,
                family_design=design,
                authoritative_case=design_mode in ("canonical", "rules-first", "field-contract"),
            )

        compile_condition_views(seed, base_compiled, compile_derived)
    if design_mode == "field-contract":
        from rho_bench.production.family.field_contract import provenance

        for arm in ALL_ARMS:
            body = read(directory / arm / "case-package.json")
            body["design"]["seed_contract"] = provenance(directory, arm, seed, files)
            if review_context:
                body["design"]["seed_v2_review_context"] = {
                    "source_html_sha256": review_context["source_html_sha256"],
                    "context_hash": review_context["context_hash"],
                    "candidate_status": review_context["seed_v2_candidate_status"],
                    "candidate_mapping_hash": review_context["candidate_mapping_hash"],
                    "selected_blueprint_hash": review_context["selected_blueprint_hashes"][arm],
                    "authority": "review candidate only; frozen Seed and cited business source remain authoritative",
                }
            write(directory / arm / "case-package.json", seal_package(body).model_dump())
    write(
        directory / "generation-complete.json",
        {
            "seed": str(seed_path),
            "seed_hash": digest(seed),
            "files": files,
            "design_mode": design_mode,
            "review_context_hash": review_context["context_hash"] if review_context else None,
            **({"overall_review_partition": "by-arm"} if partition_review else {}),
            "packages": {arm: digest(read(directory / arm / "case-package.json")) for arm in ALL_ARMS},
        },
    )
    if defer_review:
        return True  # Generated, not accepted; caller must use the separate review queue.
    return review_family(directory, files, seed_path, seed, stage_runner=run_stage)


def prepare_arm(case, assets, folder, scene, recovery=None):
    report = recovery.reference(case, assets, folder, scene, MODEL) if recovery else None
    if report is None:
        stage_name = next(
            (name for name in ("patch", "blueprint", "author") if (folder / name / "artifact.json").exists()),
            "author",
        )
        report = validate_reference(
            case, assets, folder / stage_name / "reference-replays", scene, model=MODEL
        )
    write(folder / "reference.json", report)
    return build_package(case, assets, {}, scene, "v41")


def compile_arm(
    package,
    folder,
    arm,
    scene,
    fid,
    contract,
    reference=None,
    reference_arm=None,
    changed_facts=None,
    recovery=None,
    authoritative_case=False,
    family_design=None,
):
    from rho_bench.application.family_recovery import file_hash

    compiler_files = [
        Path(__file__),
        Path(__file__).parents[1] / "production/compilation/views.py",
        *sorted((Path(__file__).parents[1] / "runtime/visibility").glob("*.py")),
    ]
    field_repairs = read(folder / "field-repair.json") if (folder / "field-repair.json").exists() else None
    inputs = {
        "package": package.model_dump(),
        "model": MODEL,
        "contract": contract,
        "reference": reference.model_dump() if reference is not None else None,
        "reference_arm": reference_arm,
        "changed_facts": changed_facts,
        "authoritative_case": authoritative_case,
        "field_repairs": field_repairs,
        "compiler_hashes": {str(p): file_hash(p) for p in compiler_files},
    }
    compiled = recovery.view(folder, inputs) if recovery else None
    if compiled is not None:
        pass
    elif reference is None:
        options = (
            {"view_repair": field_repairs["view_finding"]}
            if field_repairs and field_repairs.get("view_finding")
            else {}
        )
        compiled = compile_views(package, folder / "views", model=MODEL, **options)
    else:
        context = dict(
            reference=reference.compiled_views["customer"],
            original_customer=customer_payload(reference.specification()),
            declared_changes=changed_facts or [],
            requested_opening=package.execution["opening_query"],
            rule=(
                f"只把目标臂相对{reference_arm or '基础臂'}的受控条件变化投影到客户视图；"
                f"未受操控的事实、响应条件、停止条件与授权门槛必须逐字保持{reference_arm or '基础臂'}版本。"
                "requested_opening相对参考开场只新增已冻结specified_goal的明确请求时，该请求是Seed授权的开场操控，"
                "不要求另写入declared_changes；只投影请求及由实际公开请求直接产生的需求、响应和退出路径，"
                "不得把请求解释为预约、购买或后续联系授权。"
                "开场中的某个联系时间、希望晚些商量或“再联系”措辞仅是客户偏好/原话，不构成该时间或任何后续联系授权；"
                "若参考臂已有联系范围、需另选时间或联系授权门槛，必须原样保留并允许客户在顾问说明后按原响应回答，"
                "不得把这种偏好判成与参考条件不可调和的冲突。"
                "response_conditions中condition的每个公开前置必须完整保留；合取条件不得被拆到前一条，"
                "也不得只凭其中一项就提前触发。"
            ),
        )
        if authoritative_case:
            context["canonical_changes"] = read(folder / "patch/artifact.json")
            if field_repairs is not None:
                context["field_repairs"] = field_repairs
                context["rule"] += (
                    " field_repairs是当前目标臂在原条件补丁后的字段修订，优先依据target_customer保留修订后的语义。"
                )
            context["rule"] += (
                " 本次target_customer由权威规则补丁机械组装。canonical_changes给出已声明的规则变化；"
                "只投影其中涉及客户的变化，不把评分、规则ID或隐藏事实写进客户视图。"
                "新增公开响应或停止条件可以在当前数组长度处追加；不能把没有已有索引当作无法追加。"
            )
        entry = (
            reference.compiled_views["service_entry"]
            if package.execution["runtime_entry"] == reference.execution["runtime_entry"]
            else None
        )
        compiled = compile_views(
            package, folder / "views", model=MODEL, condition_context=context, frozen_service_entry=entry
        )
    write(
        folder / "view-checkpoint.json",
        {"inputs_hash": digest(inputs), "artifact_sha256": file_hash(folder / "views/case-package.json")},
    )
    body = compiled.model_dump()
    if (folder / "rule-map.json").exists():
        body["design"]["canonical_rules"] = {
            "design_hash": digest(read(folder / "canonical-design.json")),
            "bindings": read(folder / "rule-map.json"),
        }
    body["design"]["initiative"] = dict(
        suite_id=f"{scene.upper()}-PILOT-{fid}",
        arm=arm,
        parent_seed_ids=[fid],
        capability_contract_hash=digest(contract),
        **contract,
    )
    if family_design is not None:
        body["design"]["initiative"]["arm_goal_constraints"] = seed_goal_constraints(family_design, arm)
    frozen = seal_package(body)
    write(folder / "case-package.json", frozen.model_dump())
    return compiled


def review_family(directory, files, seed_path, seed, stage_runner=None):
    review_files = dict(files, seed=str(seed_path), shared_fixture=str(directory / "fixture/artifact.json"))
    for arm in ALL_ARMS:
        review_files[arm] = str(directory / arm / "case-package.json")
        for key in ("initial", "final", "results", "validation"):
            ref_file = directory / arm / "reference.json"
            reference = (
                read(ref_file) if ref_file.exists() else read(directory / arm / "replay/validation.json")
            )
            review_files[arm + "-" + key] = str(Path(reference["evidence_directory"]) / (key + ".json"))
    measurement_path = directory / "measurement/artifact.json"
    if measurement_path.is_file():
        review_files["shared_measurement"] = str(measurement_path)
    from rho_bench.production.review.contrast_evidence import contrast_pair_schema

    pair = contrast_pair_schema()
    review = (stage_runner or stage)(
        directory,
        "contrast",
        object_schema({arm: pair for arm in PAIRS}),
        review_files,
        dict(comparisons=PAIRS, seed_hash=digest(seed)),
        validator={"kind": "independent_contrast"},
    )
    passed = all(r["verdict"] == "pass" for r in review.values())
    write(directory / "result.json", dict(accepted=passed, seed_hash=digest(seed), review=review))
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("seed", "scene_template", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--prepared", type=Path)
    args = parser.parse_args()
    raise SystemExit(
        0
        if generate(args.seed.resolve(), args.scene_template.resolve(), args.output.resolve(), args.prepared)
        else 1
    )
