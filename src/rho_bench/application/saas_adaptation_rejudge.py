"""Bounded judgment repair on the same frozen observed episode and rubric."""

from pathlib import Path
from time import monotonic
import json
from rho_bench.common import read, write, digest
from rho_bench.contracts.initiative import CapabilityAssessment, FormationCapabilityAssessment
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.application.initiative import (
    CAPABILITY_PROTOCOL,
    POST_PROTOCOL,
    validate_assessment,
    validate_condition_metadata,
)
from rho_bench.application.saas_variant_pilot import Validity, materials
from rho_bench.contracts.case import CasePackage
from rho_bench.evaluation.judge.assess import judge_case
from rho_bench.evaluation.state.checks import evaluate, merge
from rho_bench.evaluation.scoring.aggregate import aggregate, check_statistics


def repair(generation, arm, client=RuntimeClient, material_attribution=None, assessment_source=None):
    directory = Path(generation["directory"])
    root = directory / "runs" / arm
    original = read(root / "result.json")
    if (root / "selected-result.json").exists():
        return read(root / "selected-result.json")
    validity = (
        read(root / "validity-disposition.json")
        if (root / "validity-disposition.json").exists()
        else original.get("validity", {})
    )
    attribution = (
        set(validity.get("attribution", [])) if material_attribution is None else set(material_attribution)
    )
    if material_attribution is not None:
        write(
            root / "validity-repair-scope.json",
            {
                "material_attribution": sorted(attribution),
                "source_validity": validity,
                "note": "Explicit semantic scope decision; full prior findings retained for independent post-repair review.",
            },
        )
    if validity.get("status") != "invalid" or attribution - {
        "capability_judge",
        "outcome_judge",
        "business_judge",
        "agent",
    }:
        return original
    outcome_repair = bool({"outcome_judge", "business_judge"} & attribution)
    out = root / ("judgment-repair-1" if outcome_repair else "capability-repair-1")
    out.mkdir(exist_ok=True)
    family = read(directory / "family.json")
    package = CasePackage.model_validate(read(directory / "variants" / arm / "case-package.json"))
    episode = read(root / "runtime/episode.json")
    public = {**episode, "events": [e for e in episode["events"] if e["kind"] != "simulation_decision"]}
    payload = {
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
        "previous_assessment": read(Path(assessment_source)) if assessment_source else original["capability"],
        "independent_validity_findings": validity,
        "repair_instruction": "对同一冻结轨迹复核能力归因。遵守统一protocol，核实所指出的问题，不自动接受异议。不得修改业务Judge、DB失败、轨迹、题包或评分协议。区分授权后的目标执行与独立Basic错误；所有维度重新核查证据。",
    }

    def validate(v):
        try:
            validate_assessment(v, episode)
            validate_condition_metadata(v, arm)
        except ValueError as error:
            raise ValueError(
                f"{error}; allowed evidence IDs: {sorted({e['id'] for e in episode['events']} | {'initial_state', 'final_state', 'available_cues'})}"
            ) from error

    if assessment_source:
        validate(payload["previous_assessment"])
        write(
            out / "assessment-source.json",
            {
                "path": str(assessment_source),
                "assessment_hash": digest(payload["previous_assessment"]),
                "episode_hash": digest(episode),
                "reason": "Reuse the already reviewed capability correction on this frozen episode.",
            },
        )
    attempts = []
    start = monotonic()
    current_business = read(root / "runtime/judge.json")
    current_manifest = original["manifest"]
    for n in range(1, 3):
        attempt = out / f"attempt-{n}"
        if n > 1:
            attribution = set(validity.get("attribution", []))
            if attribution - {"capability_judge", "outcome_judge", "business_judge", "agent"}:
                break
        outcome_repair = bool({"outcome_judge", "business_judge"} & attribution)
        business = current_business
        manifest = current_manifest
        if outcome_repair:
            if (attempt / "judge.json").exists():
                business = read(attempt / "judge.json")
            else:
                spec = package.specification()
                state = evaluate(spec["judge_rubric"], episode)
                semantic = judge_case(
                    spec,
                    episode,
                    client(attempt / "business-calls", timeout=300),
                    "gpt-6-sol",
                    state,
                    {
                        "prior_measurement_findings": validity,
                        "database_checks": business.get("database_evidence"),
                        "business_materials": materials(package),
                        "instruction": "依据同一冻结轨迹和判据独立核验异议，不继承分数；客观DB失败不得改写。",
                    },
                )
                old_db = business.get("database_evidence")
                business = merge(spec, semantic, state)
                if old_db is not None:
                    business["database_evidence"] = old_db
                    if old_db["status"] == "fail":
                        business["outcome"] = {
                            **business["outcome"],
                            "status": "fail",
                            "reason": "冻结DB核验失败。" + business["outcome"]["reason"],
                        }
                write(attempt / "judge.json", business)
            manifest = {
                **manifest,
                **aggregate(
                    business,
                    package.specification(),
                    read(root / "runtime/simulation-audit.json"),
                    episode["termination"],
                ),
                "statistics": check_statistics(business["checks"]),
            }
        current_business, current_manifest = business, manifest
        cap = payload["previous_assessment"]
        if "capability_judge" in attribution:
            cap = (
                read(attempt / "capability.json")
                if (attempt / "capability.json").exists()
                else client(attempt / "capability-calls", timeout=300).structured(
                    "saas-capability-repair",
                    "gpt-6-sol",
                    CAPABILITY_PROTOCOL,
                    payload,
                    FormationCapabilityAssessment if family["formation_contract"] else CapabilityAssessment,
                    extra_validator=validate,
                    max_tokens=9000,
                )
            )
        write(attempt / "capability.json", cap)
        review_payload = {
            "arm": arm,
            "family": family,
            "package_specification": package.specification(),
            "customer": package.compiled_views["customer"],
            "episode": public,
            "business_judge": business,
            "capability_judge": cap,
            "simulation_audit": read(root / "runtime/simulation-audit.json"),
            "materials": materials(package),
            "database_contract": package.assets.get("initialization", {}).get("tables", {}),
            "capability_protocol": CAPABILITY_PROTOCOL,
            "prior_findings": validity,
            "review_scope": {"observed_arm": arm, "other_arms": "design context only"},
            "prior_observation_review": read(root / "prior-result.json").get("validity")
            if (root / "prior-result.json").exists()
            else None,
        }
        review_payload["review_instruction"] = (
            "独立核验历史异议，不能自动继承。每个rubric只检查其冻结的范围；expect_db中其他字段仍由完整outcome覆盖，不把outcome失败机械复制到范围更窄的单项，也不能用局部pass覆盖完整DB失败。能力归因按统一protocol分别核查。"
        )

        def validate_ids(v):
            if not set(v["evidence_ids"]) <= {e["id"] for e in episode["events"]} | {
                "initial_state",
                "final_state",
            }:
                raise ValueError("Unknown evidence")

        reviewed = (
            read(attempt / "validity.json")
            if (attempt / "validity.json").exists()
            else client(attempt / "validity-calls", timeout=300).structured(
                "saas-capability-repair-review",
                "gpt-6-sol",
                POST_PROTOCOL + "\n仅复核当前SaaS臂，保持业务失败；旧审核异议也需按真实协议独立核验。",
                review_payload,
                Validity,
                extra_validator=validate_ids,
                max_tokens=6000,
            )
        )
        write(attempt / "validity.json", reviewed)
        attempts.append(reviewed)
        if reviewed["status"] == "valid":
            result = {
                **original,
                "manifest": manifest,
                "business_judge": business,
                "capability": cap,
                "validity": reviewed,
                "repair": {
                    "type": "judgment only; frozen episode and evaluation",
                    "prior_result_hash": digest(original),
                    "directory": str(out),
                    "seconds": monotonic() - start,
                },
            }
            write(root / "selected-result.json", result)
            return result
        payload.update(previous_assessment=cap, independent_validity_findings=reviewed)
        validity = reviewed
    write(out / "result.json", {"status": "needs_attention", "reviews": attempts})
    return original
