"""Version-bound review decisions; never mutate original evaluation evidence."""

from copy import deepcopy
from rho_bench.common import digest


def apply_judge_adjudication(runtime, decision):
    """Project an explicit, version-bound decision; never change saved evidence."""
    raw = runtime.get("judge")
    if not decision or not raw:
        return
    if (
        decision.get("artifact_hash") != runtime["manifest"].get("case_hash")
        or decision.get("judge_hash") != digest(raw)
        or decision.get("judge_path") != runtime["id"] + "/judge.json"
    ):
        return
    checks = {c["id"]: c for c in raw.get("checks", [])}
    overrides = decision.get("check_overrides", [])
    outcome_override = decision.get("outcome_override")
    overall_override = decision.get("overall_override")
    if (not overrides and not outcome_override) or len({o["id"] for o in overrides}) != len(overrides):
        return
    for item in overrides:
        if checks.get(item["id"], {}).get("method") in {"state", "hybrid"}:
            # Change the versioned evaluation contract and rejudge; never rewrite facts in a report.
            return
        if (
            item["id"] not in checks
            or checks[item["id"]]["status"] != item.get("original_status")
            or item.get("status") not in {"pass", "fail", "not_applicable"}
            or not item.get("reason")
            or not item.get("evidence_ids")
        ):
            return
    if outcome_override:
        original = raw.get("outcome", {})
        if (
            outcome_override.get("id") != original.get("id")
            or outcome_override.get("original_status") != original.get("status")
            or outcome_override.get("status") not in {"pass", "fail", "not_applicable"}
            or not outcome_override.get("reason")
            or not outcome_override.get("evidence_ids")
        ):
            return
    if overall_override and (
        overall_override.get("original_status") != runtime["manifest"].get("agent_result")
        or overall_override.get("status") not in {"pass", "fail", "unknown"}
        or not overall_override.get("reason")
        or not overall_override.get("evidence_ids")
    ):
        return
    if overall_override and overall_override["status"] == "pass":
        final_checks = {k: v["status"] for k, v in checks.items()}
        final_checks.update({o["id"]: o["status"] for o in overrides})
        final_outcome = (outcome_override or raw.get("outcome", {})).get("status")
        if final_outcome != "pass" or any(s not in {"pass", "not_applicable"} for s in final_checks.values()):
            return
    if overall_override and overall_override["status"] == "unknown":
        final_checks = {k: v["status"] for k, v in checks.items()}
        final_checks.update({o["id"]: o["status"] for o in overrides})
        final_outcome = (outcome_override or raw.get("outcome", {})).get("status")
        if final_outcome != "not_applicable" or any(s == "fail" for s in final_checks.values()):
            return
    runtime["judge_original"] = deepcopy(raw)
    runtime["judge"] = deepcopy(raw)
    projected = {c["id"]: c for c in runtime["judge"]["checks"]}
    for item in overrides:
        check = projected[item["id"]]
        check["original_judgment"] = deepcopy(check)
        check.update({k: item[k] for k in ("status", "reason", "evidence_ids")})
    if outcome_override:
        outcome = runtime["judge"]["outcome"]
        outcome["original_judgment"] = deepcopy(outcome)
        outcome.update({k: outcome_override[k] for k in ("status", "reason", "evidence_ids")})
    runtime["judge_adjudication"] = deepcopy(decision)
    if overall_override:
        runtime["manifest_original"] = deepcopy(runtime["manifest"])
        runtime["manifest"] = deepcopy(runtime["manifest"])
        runtime["manifest"]["agent_result"] = overall_override["status"]


def apply_runtime_exclusion(runtime, decision, result):
    """Apply a reviewed exclusion to the report, preserving all raw evidence."""
    if not decision or decision.get("decision") != "exclude_material_simulator_deviation":
        return
    if (
        decision.get("runtime_id") != runtime["id"]
        or decision.get("manifest_hash") != digest(runtime["manifest"])
        or decision.get("result_hash") != digest(result)
        or decision.get("episode_hash") != digest(runtime.get("episode"))
        or not decision.get("reason")
        or not decision.get("evidence_ids")
    ):
        return
    runtime["manifest_original"] = deepcopy(runtime["manifest"])
    runtime["manifest"] = deepcopy(runtime["manifest"])
    runtime["manifest"].update(eligible=False, simulation="invalid", formal_score_ready=False)
    runtime["simulation_audit_original"] = deepcopy(runtime.get("simulation-audit"))
    runtime["simulation-audit"] = {
        "status": "invalid",
        "reason": decision["reason"],
        "evidence_ids": decision["evidence_ids"],
        "source": "final_evidence_bound_adjudication",
    }
    runtime["simulation-disposition"] = deepcopy(decision)
