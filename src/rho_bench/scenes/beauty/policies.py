"""Expose explicitly registered business decisions, never the authoring world."""

from copy import deepcopy
from pathlib import Path
import re

from rho_bench.common import ROOT, digest, read

REGISTRY = ROOT / "materials/policies"


def authorized_record(record, registry):
    if record.get("source_kind") == "explicit_user_instruction":
        return record.get("status") == "resolved_by_user"
    if (
        record.get("source_kind") != "delegated_agent_judgment"
        or record.get("status") != "resolved_under_delegation"
    ):
        return False
    key = record.get("authorization_hash", "")
    if not re.fullmatch(r"[0-9a-f]{64}", key):
        return False
    authorization = read(Path(registry) / "authorizations" / f"{key}.json")
    return (
        digest(authorization) == key
        and authorization.get("source_kind") == "explicit_user_delegation"
        and bool(authorization.get("user_quote"))
        and record.get("case_id") in authorization.get("case_ids", [])
        and bool(record.get("rationale"))
    )


def public_policies(package, registry=REGISTRY):
    policies = []
    seen = set()
    world = package.get("world_snapshot", {})
    for ref in world.get("human_decisions", []) + world.get("delegated_decisions", []):
        key = ref.get("record_hash", "")
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("Invalid business decision reference")
        if key in seen:
            continue
        seen.add(key)
        # Do not follow arbitrary author-provided record_path values.
        policy = read(registry / f"{key}.json")
        if digest({k: v for k, v in policy.items() if k != "content_hash"}) != policy["content_hash"]:
            raise ValueError("Registered business policy changed")
        if (
            policy["decision_hash"] != key
            or digest(policy["decision_record"]) != key
            or not authorized_record(policy["decision_record"], registry)
            or policy["source_hash"] != package["source_hash"]
            or policy["source_id"] != package["source_id"]
            or not policy["public_text"].strip()
        ):
            raise ValueError("Business policy authority/source mismatch")
        policies.append(policy)
    return policies


def policy_evidence(package):
    return [
        {
            "source_kind": p["decision_record"]["source_kind"],
            "decision_hash": p["decision_hash"],
            "policy_hash": p["content_hash"],
            "source_text": p["public_text"],
        }
        for p in public_policies(package)
    ]


def with_public_policies(assets, package, registry=REGISTRY):
    policies = public_policies(package, registry)
    if not policies:
        return assets
    result = deepcopy(assets)
    result.pop("content_hash")
    result["business_policy_hashes"] = [p["content_hash"] for p in policies]
    paths = []
    for policy in policies:
        path = f"docs/business-decision-{policy['decision_hash']}.md"
        result["documents"][path] = policy["public_text"] + "\n"
        paths.append(path)
    result["documents"]["README.md"] += (
        "\n## 已确认的补充业务口径\n\n请先阅读以下补充规则；其明确事项按补充口径执行，其他规则保持原文。\n"
        + "\n".join(f"- {p}" for p in paths)
        + "\n"
    )
    return {**result, "content_hash": digest(result)}
