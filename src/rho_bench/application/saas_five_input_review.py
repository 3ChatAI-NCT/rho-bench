"""Resolve input-origin uncertainty from archived actual Agent requests."""

from pathlib import Path
from rho_bench.common import read, write, digest


def input_evidence(runtime, package, episode):
    runtime = Path(runtime)
    paths = sorted((runtime / "agent-calls").glob("0001-agent-*.json"))
    if len(paths) != 1:
        return {
            "status": "unavailable",
            "reason": "No unique archived first Agent request; do not infer model input from labels alone.",
        }
    record = read(paths[0])
    messages = record["request"]["messages"]
    users = [m for m in messages if m["role"] == "user"]
    opening = package.execution["opening_query"]
    events = [e for e in episode["events"] if e["kind"] == "message" and e.get("role") == "user"]
    if not users or users[0]["content"] != opening or not events or events[0]["content"] != opening:
        raise ValueError("Archived first Agent input does not match frozen opening and episode")
    return {
        "status": "verified",
        "source": str(paths[0].resolve()),
        "source_hash": digest(record),
        "first_request_messages": messages,
        "opening_event_id": events[0]["id"],
        "scope": "Actual first API request. System background and user opening are separate messages; neither cancels the other. Assess semantic contradictions from their actual text, not from unequal length.",
    }


def review(generation, arm, client):
    from rho_bench.contracts.case import CasePackage
    from rho_bench.application.saas_variant_pilot import Validity, materials
    from rho_bench.application.initiative import POST_PROTOCOL, CAPABILITY_PROTOCOL

    directory = Path(generation["directory"])
    root = directory / "runs" / arm
    original = read(root / "result.json")
    if (root / "selected-result.json").exists():
        raise ValueError("An assessment revision is already selected")
    if original["status"] != "completed" or original.get("validity", {}).get("status") not in (
        "unknown",
        "invalid",
    ):
        raise ValueError("Expected completed Run with unresolved validity")
    package = CasePackage.model_validate(read(directory / "variants" / arm / "case-package.json"))
    episode = read(root / "runtime/episode.json")
    if (
        digest(episode) != original["manifest"]["episode_hash"]
        or package.content_hash != original["manifest"]["case_package_hash"]
    ):
        raise ValueError("Frozen Run binding changed")
    evidence = input_evidence(root / "runtime", package, episode)
    if evidence["status"] != "verified":
        raise ValueError("Actual request evidence required")
    out = root / "input-evidence-review-1"
    out.mkdir(exist_ok=False)
    attempt = out / "attempt-1"
    attempt.mkdir()
    write(out / "input-evidence.json", evidence)
    cap = original["capability"]
    business = read(root / "runtime/judge.json")
    write(attempt / "capability.json", cap)
    payload = {
        "arm": arm,
        "family": read(directory / "family.json"),
        "package_specification": package.specification(),
        "customer": package.compiled_views["customer"],
        "episode": {
            **episode,
            "events": [e for e in episode["events"] if e["kind"] != "simulation_decision"],
        },
        "business_judge": business,
        "capability_judge": cap,
        "simulation_audit": read(root / "runtime/simulation-audit.json"),
        "simulation_disposition": read(root / "runtime/simulation-disposition.json")
        if (root / "runtime/simulation-disposition.json").exists()
        else None,
        "materials": materials(package),
        "capability_protocol": CAPABILITY_PROTOCOL,
        "prior_findings": original["validity"],
        "runtime_input_evidence": evidence,
        "review_scope": {"observed_arm": arm, "other_arms": "Design context only; no other observed Runs"},
    }

    def check(v):
        if not set(v["evidence_ids"]) <= {e["id"] for e in episode["events"]} | {
            "initial_state",
            "final_state",
        }:
            raise ValueError("Unknown public event citation")

    result = client(attempt / "validity-calls", timeout=300).structured(
        "five-input-evidence-review",
        "gpt-6-sol",
        POST_PROTOCOL
        + "\n独立复核先前输入来源疑问：现补充实际首条API请求，核对system背景和user消息。不改评分，不自动接受历史异议或假定有效；其他实质问题仍报告。",
        payload,
        Validity,
        extra_validator=check,
        max_tokens=7000,
    )
    write(attempt / "validity.json", result)
    if result["status"] == "valid":
        selected = {
            **original,
            "business_judge": business,
            "validity": result,
            "repair": {
                "type": "validity-only; actual archived input evidence",
                "prior_result_hash": digest(original),
                "directory": str(out),
            },
        }
        write(root / "selected-result.json", selected)
    write(
        out / "result.json",
        {"status": result["status"], "validity": result, "original_result_hash": digest(original)},
    )
    return result
