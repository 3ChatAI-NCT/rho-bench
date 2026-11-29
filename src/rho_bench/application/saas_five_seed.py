"""Regenerate and independently admit Seeds from a frozen scene inventory."""

import argparse
import fcntl
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from pydantic import Field

from rho_bench.common import digest, read, write
from rho_bench.contracts.base import Model
from rho_bench.contracts.behavior_guidance import (
    CUSTOMER_NATURAL_RESPONSE,
    GOAL_FORMATION_REGULATION_BOUNDARY,
)
from rho_bench.orchestration.request_budget import RequestBudget
from rho_bench.production.five_condition_seed import AdmissionReview, PlannedSeedProposal, validate_sources

PROMPTS = Path(__file__).parents[1] / "production/prompts"

AUTHOR = (
    (PROMPTS / "five-condition-seed.md").read_text()
    + CUSTOMER_NATURAL_RESPONSE
    + GOAL_FORMATION_REGULATION_BOUNDARY
)
REVIEW = (
    (PROMPTS / "five-condition-seed-review.md").read_text()
    + CUSTOMER_NATURAL_RESPONSE
    + GOAL_FORMATION_REGULATION_BOUNDARY
)


class PilotChoice(Model):
    source_seed_id: str
    reason: str


class PilotSelection(Model):
    choices: list[PilotChoice] = Field(min_length=5, max_length=5)
    coverage_reason: str


def freeze(source, output):
    source = Path(source).resolve()
    output = Path(output).resolve()
    catalog = read(source / "shared/catalog.json")
    inputs = {
        name: read(source / "shared" / f"{name}.json")
        for name in ("runtime-assets", "cards", "world", "source-manifest")
    }
    documents = {p.stem: read(p) for p in sorted((source / "shared/documents").glob("*.json"))}
    context = {
        "source": str(source),
        "catalog": catalog,
        "inputs": inputs,
        "documents": documents,
        "author_hash": digest(AUTHOR),
        "review_hash": digest(REVIEW),
        "seed_schema_hash": digest(PlannedSeedProposal.model_json_schema()),
        "review_schema_hash": digest(AdmissionReview.model_json_schema()),
    }
    path = output / "inventory.json"
    if path.exists() and read(path) != context:
        raise ValueError("Frozen inventory/protocol changed; use fresh output")
    write(path, context)
    return context


def select_pilot(context, out, client):
    path = out / "pilot-selection.json"
    allowed = {s["id"] for s in context["catalog"]["candidates"]}

    def check(value):
        ids = [v["source_seed_id"] for v in value["choices"]]
        if len(set(ids)) != 5 or not set(ids) <= allowed:
            raise ValueError("Select five distinct inventory IDs")

    if path.exists():
        value = read(path)
        check(value)
        return value
    value = client(out / "pilot-selection-calls", timeout=300).structured(
        "five-seed-pilot-selection",
        "gpt-6-sol",
        "为五条件新Seed设计选择5个不同业务主题的试点候选。只能从给定候选选ID；这些是待重新设计的意图，不是旧题包。优先覆盖信息不足、意愿边界、机会消失、需要同目标方案判断等不同路径，并说明多样性。不要选5个同类留资场景，不使用任何模型成绩。选择不代表准入，后续独立审查五条件可行性。",
        {"candidates": context["catalog"]["candidates"]},
        PilotSelection,
        extra_validator=check,
        max_tokens=6000,
    )
    write(path, value)
    return value


def admit(seed, context, out, client):
    root = out / "seeds" / seed["id"]
    root.mkdir(parents=True, exist_ok=True)
    identity = digest(
        {"inventory": digest(context), "seed": seed, "author_prompt": AUTHOR, "review_prompt": REVIEW}
    )
    final = root / "admission.json"
    if final.exists():
        result = read(final)
        if result["identity"] != identity:
            raise ValueError("Seed cache context changed")
        return result
    scene_kind = context.get("scene_kind", "saas")
    if scene_kind not in ("saas", "beauty"):
        raise ValueError("Unsupported five-condition scene")
    author_prompt = AUTHOR if scene_kind == "saas" else AUTHOR.replace("SaaS", "美妆")
    payload = {
        "source_seed": seed,
        "documents": context["documents"],
        "tools": context["inputs"]["runtime-assets"]["tools"],
        "fields": context["inputs"]["runtime-assets"]["fields"],
        "initialization": context["inputs"]["runtime-assets"].get("initialization", {}),
        "runtime_contract_amendments": context["inputs"]["runtime-assets"].get("contract_amendments", []),
        "agent_visible_contract_amendment": context["inputs"]["runtime-assets"]["documents"].get(
            "docs/runtime-contract-amendments.md"
        ),
        "amendment_note": "原始T01保持来源证据，Runtime另向Agent公开此接口补充，并提供已补齐的工具schema；审核实际运行契约，不把已公开修正当未解决冲突。",
    }
    if scene_kind == "beauty":
        payload["scene_kind"] = "beauty"
        payload["master"] = context["inputs"]["runtime-assets"]["master"]
        payload["fixture_contract"] = context["fixture_contract"]
        payload["amendment_note"] = (
            "按美妆公开资料、实际工具schema、master和fixture_contract核验SKU、价格、库存、权益及交易状态；不套用SaaS线索等级或手机号流程。原请求、需求、讨论意愿、具体下单授权分别判断。"
        )
    if context.get("material_packing") == "lossless-v1":
        from rho_bench.production.source_packet import compact_documents

        payload["documents"] = compact_documents(context["documents"])
        payload["material_format"] = "blocks若为字典则key是原location，value是完整原文；所有位置和字符保留。"
    feedback = None
    history = []
    for number in range(1, 4):
        attempt = root / f"attempt-{number}"
        if attempt.exists():
            raise ValueError("Incomplete admission preserved; diagnose before fresh recovery")
        attempt.mkdir()

        def check(value):
            if value["source_seed_id"] != seed["id"]:
                raise ValueError("Seed ID changed")
            validate_sources(value, context["documents"], payload["tools"])

        try:
            author = client(attempt / "author", timeout=600)
            author.content_repairs = 0
            proposal = author.structured(
                "five-seed-author",
                "gpt-6-sol",
                author_prompt,
                {**payload, "feedback": feedback},
                PlannedSeedProposal,
                extra_validator=check,
                max_tokens=20000,
            )
            write(attempt / "proposal.json", proposal)
            reviewer = client(attempt / "review", timeout=600)
            reviewer.content_repairs = 0
            review = reviewer.structured(
                "five-seed-review",
                "gpt-6-sol",
                REVIEW,
                {**payload, "proposal": proposal},
                AdmissionReview,
                max_tokens=10000,
            )
            write(attempt / "review.json", review)
            history.append({"attempt": number, "status": review["status"]})
            if review["status"] == "accepted" and proposal["readiness"] == "ready":
                result = {
                    "identity": identity,
                    "source_seed_id": seed["id"],
                    "status": "ready",
                    "directory": str(attempt.resolve()),
                    "proposal_hash": digest(proposal),
                    "review_hash": digest(review),
                    "history": history,
                }
                write(final, result)
                return result
            if review["status"] == "unsuitable" or proposal["readiness"] == "unsuitable":
                break
            feedback = {"proposal": proposal, "review": review}
        except Exception as error:
            row = {"attempt": number, "status": "error", "error": str(error)}
            write(attempt / "failure.json", row)
            history.append(row)
            if isinstance(error, RuntimeError):
                break
            feedback = {
                "proposal": read(attempt / "proposal.json") if (attempt / "proposal.json").exists() else None,
                "integrity_error": str(error),
            }
    result = {
        "identity": identity,
        "source_seed_id": seed["id"],
        "status": "needs_attention",
        "history": history,
    }
    write(final, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, default=100)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with (out / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        context = freeze(args.source, out)
        budget = RequestBudget(args.concurrency, out / "concurrency.json")
        client = budget.client()
        choice = select_pilot(context, out, client)
        seeds = {s["id"]: s for s in context["catalog"]["candidates"]}
        results = []
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            fs = {
                pool.submit(admit, seeds[c["source_seed_id"]], context, out, client): c["source_seed_id"]
                for c in choice["choices"]
            }
            for f in as_completed(fs):
                try:
                    result = f.result()
                except Exception as error:
                    result = {"source_seed_id": fs[f], "status": "error", "error": str(error)}
                results.append(result)
                write(out / "pilot-seed-progress.json", results)
                print("SEED", fs[f], result["status"], flush=True)
        write(
            out / "pilot-seed-result.json",
            {
                "status": "ready" if all(r["status"] == "ready" for r in results) else "needs_attention",
                "results": results,
            },
        )


if __name__ == "__main__":
    main()
