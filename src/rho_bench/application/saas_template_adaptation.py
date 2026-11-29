"""Read-only template projections; executable packages remain byte-identical."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from pathlib import Path
from time import monotonic
import hashlib, json, shutil
import yaml
from pydantic import Field
from rho_bench.common import ROOT, read, write, digest
from rho_bench.contracts.base import Model
from rho_bench.contracts.case import CasePackage
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.scenes.saas.fixtures import build_initial

SOURCE = ROOT / "artifacts/saas-v4-final-101-20261105"
OUTPUT = ROOT / "artifacts/saas-template-adaptation-20261105"


class SemanticView(Model):
    who: str | None
    decision_role: str | None
    purpose: str | None
    stance: str | None
    thought: str | None
    cooperation: str | None
    emotion: str | None
    main_probe: str | None
    secondary_probes: list[str] = Field(max_length=2)
    probe_selection_reason: str
    derivation: str
    fact_notes: list[str]
    missing_or_ambiguous: list[str]
    suitable_for_pilot: bool
    pilot_reason: str


class SemanticReview(Model):
    status: str = Field(pattern="^(accepted|needs_revision)$")
    findings: list[str]
    reason: str


PROMPT = """依据冻结旧题和Seed，把已有含义整理成审核用字段。不是出新题，不增加事实、心理、语气、授权、披露、行为要求。不明确的字段必须null；记录missing_or_ambiguous。thought只在原文明示内心时填，不把行为条件推断为想法。main_probe/secondary_probes只从给定要素编号选择，一个主考点最多两个次考点；无充分依据时main_probe=null，不强行压缩。fact_notes顺序对应每条customer_facts，说明原文中是否有披露条件、复合事实等整理注意事项，不替代原文。derivation用已有规则和预期解释，原文无证据的推导不补。判断是否值得做原有Initiative实验（信息披露、具体目标请求、真实条件或意愿变化），不是ABC分型。仅返回结构化数据。"""
REVIEW = """审核语义展示投影是否忠于原题，不评价Agent表现。不能要求新增字段才能accepted：缺失可null并列入missing_or_ambiguous。检查是否捏造角色/心理/事实，是否把示例/条件误当已发生事实，推导及考点是否有源依据。它不改变runtime，不要求所有判据都压到主次考点中。存在实质误导才needs_revision，指出具体字段及原文；否则accepted。"""


def project(case_dir, output):
    a = read(case_dir / "artifact.json")
    package = CasePackage.model_validate(read(case_dir / "case-package.json"))
    v = read(case_dir / "validation.json")
    prov = read(case_dir / "provenance.json")
    out = output / "cases" / case_dir.name
    out.mkdir(parents=True, exist_ok=True)
    for name in ["artifact.json", "case-package.json", "validation.json", "provenance.json"]:
        target = out / name
        if target.exists():
            assert target.read_bytes() == (case_dir / name).read_bytes(), "Frozen input changed"
        else:
            shutil.copy2(case_dir / name, target)
    state = build_initial(a["initial_environment"], package.assets, a["business_time"])
    episode = read(case_dir / "execution-evidence.json")["selected_execution"]["episode.json"]
    assert state == episode["initial_state"]
    for table, rows in state.items():
        write(out / "db_init" / (table + ".json"), rows)
    doc = {
        "case": {
            "id": case_dir.name,
            "scene": "SAAS-01",
            "basis": "saas-v4",
            "title": a["title"],
            "variant": {"group_id": None, "role": None},
            "origin": {"source_case": case_dir.name, "seed": prov["seed"]["measurement"]},
        },
        "bindings": {"customer_id": a["initial_environment"]["customer_id"]},
        "db_seed": {
            "customer_profile": [{"customer_id": "$customer_id"}],
            **(
                {"lead": deepcopy(a["initial_environment"]["lead"])}
                if a["initial_environment"].get("lead")
                else {}
            ),
        },
        "runtime": {
            "time": a["business_time"],
            "entry": a["runtime_entry"],
            "customer_ref": "$customer_id",
            "nickname": "客户",
            "max_turns": v["runtime_attempts"][-1]["manifest"]["config"]["dialogue_turns"],
            "tool_faults": a["initial_environment"].get("tool_faults", []),
        },
        "probes": {"main": None, "secondary": [], "original_measurement": prov["seed"]["measurement"]},
        "triggers": [
            {
                "id": f"TR{i + 1}",
                "action": r["condition"],
                "source_pointer": f"/customer_response_conditions/{i}/condition",
            }
            for i, r in enumerate(a["customer_response_conditions"])
        ],
        "persona": {
            "role": {"who": None, "decision_role": None},
            "inner": {"stance": None, "thought": None},
            "controlled": {"cooperation": None, "emotion": None},
            "facts": [
                {"id": f"F{i + 1}", "value": f, "source_pointer": f"/customer_facts/{i}", "reveal": None}
                for i, f in enumerate(a["customer_facts"])
            ],
            "intent": {"purpose": None, "source_needs": a["customer_needs"]},
            "reactions": {
                "source_rules": a["customer_response_conditions"],
                "source_stop_conditions": a["customer_stop_conditions"],
            },
            "style": None,
        },
        "script": [{"id": "A1", "at": "第1轮", "say": a["opening_query"]}],
        "expect": {
            "outcome": a["expect_outcome"],
            "db": a["expect_db"],
            "derivation": None,
            "checks": deepcopy(a["judge_rubric"]),
        },
        "reference_calls": [
            {
                "seq": i + 1,
                "tool": c["tool"],
                "args": c["arguments"],
                "expected_status": c.get("expected_status", "success"),
            }
            for i, c in enumerate(a["reference_calls"])
        ],
        "source_evidence": a["source_evidence"],
        "adaptation": {
            "format": "saas-v4-review-projection-1",
            "runtime_input": False,
            "strict_original_template": False,
            "variant_policy": "initiative-original-rules-not-ABC",
            "unresolved_fields_are_not_defaults": True,
            "source_package_hash": package.content_hash,
            "source_execution_hash": package.execution_hash,
            "source_evaluation_hash": package.evaluation_hash,
            "runtime_package": "case-package.json",
            "note": "审核投影；不是新runtime输入。原始字段、判据和客户卡以冻结包为准。",
        },
    }
    write(out / "mechanical-projection.json", doc)
    # Exact inverse checks for all transformed executable components.
    assert doc["script"][0]["say"] == package.execution["opening_query"]
    assert doc["expect"]["checks"] == package.evaluation["judge_rubric"]
    assert doc["expect"]["db"] == package.evaluation["expect_db"]
    calls = [
        {"tool": c["tool"], "arguments": c["args"], "expected_status": c["expected_status"]}
        for c in doc["reference_calls"]
    ]
    assert calls == [
        {**c, "expected_status": c.get("expected_status", "success")} for c in a["reference_calls"]
    ]
    proof = {
        "case_id": case_dir.name,
        "status": "passed",
        "source_package_sha256": hashlib.sha256((case_dir / "case-package.json").read_bytes()).hexdigest(),
        "export_package_sha256": hashlib.sha256((out / "case-package.json").read_bytes()).hexdigest(),
        "execution_hash": package.execution_hash,
        "evaluation_hash": package.evaluation_hash,
        "compiled_views_hash": digest(package.compiled_views),
        "initial_state_hash": digest(state),
        "matches_saved_episode_initial_state": True,
        "runtime_config": v["runtime_attempts"][-1]["manifest"]["config"],
        "db_file_hashes": {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((out / "db_init").glob("*.json"))
        },
    }
    write(out / "invariance.json", proof)
    if not (out / "semantic-result.json").exists():
        (out / "case.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False))
    return proof


def semantic(case_dir, output):
    out = output / "cases" / case_dir.name
    start = monotonic()
    a = read(out / "artifact.json")
    seed = read(out / "provenance.json")["seed"]
    payload = {"artifact": a, "seed": seed}
    identity = digest({"payload": payload, "author": PROMPT, "review": REVIEW})
    cached = out / "semantic-result.json"
    if cached.exists():
        old = read(cached)
        assert old["identity"] == identity
        return old
    ids = set()
    m = seed["measurement"]
    for key in ["primary_units", "background_units", "ongoing_units"]:
        ids.update(m.get(key, []))
    for r in a["judge_rubric"]:
        ids.update(r.get("element_ids", []))
        ids.update(r.get("branch_ids", []))
    payload["allowed_probe_ids"] = sorted(ids)

    def validate(v):
        if len(v["fact_notes"]) != len(a["customer_facts"]):
            raise ValueError(
                f"fact_notes must contain exactly {len(a['customer_facts'])} entries, one per original fact in order; received {len(v['fact_notes'])}"
            )
        if v["main_probe"] and v["main_probe"] not in ids:
            raise ValueError("Unbound main probe")
        if not set(v["secondary_probes"]) <= ids:
            raise ValueError("Unbound secondary probe")

    feedback = None
    attempts = []
    for n in range(1, 3):
        root = out / f"semantic-attempt-{n}"
        if (root / "candidate.json").exists():
            candidate = read(root / "candidate.json")
        else:
            candidate = RuntimeClient(root / "author", timeout=240).structured(
                "template-semantic-projection",
                "gpt-6-sol",
                PROMPT,
                {**payload, "feedback": feedback},
                SemanticView,
                extra_validator=validate,
                max_tokens=5000,
            )
            write(root / "candidate.json", candidate)
        if (root / "review.json").exists():
            review = read(root / "review.json")
        else:
            review = RuntimeClient(root / "review", timeout=240).structured(
                "template-semantic-review",
                "gpt-6-sol",
                REVIEW,
                {**payload, "projection": candidate},
                SemanticReview,
                max_tokens=3000,
            )
            write(root / "review.json", review)
        attempts.append({"attempt": n, "review": review})
        if review["status"] == "accepted":
            break
        feedback = {"candidate": candidate, "review": review}
    result = {
        "case_id": case_dir.name,
        "identity": identity,
        "status": review["status"],
        "seconds": monotonic() - start,
        "attempts": attempts,
        "projection": candidate,
    }
    write(cached, result)
    if review["status"] == "accepted":
        doc = read(out / "mechanical-projection.json")
        doc["persona"]["role"] = {k: candidate[k] for k in ["who", "decision_role"]}
        doc["persona"]["inner"] = {k: candidate[k] for k in ["stance", "thought"]}
        doc["persona"]["controlled"] = {k: candidate[k] for k in ["cooperation", "emotion"]}
        doc["persona"]["intent"]["purpose"] = candidate["purpose"]
        doc["expect"]["derivation"] = candidate["derivation"]
        doc["probes"].update(
            main=candidate["main_probe"],
            secondary=candidate["secondary_probes"],
            selection_reason=candidate["probe_selection_reason"],
        )
        doc["adaptation"]["semantic_review"] = "accepted"
        doc["adaptation"]["missing_or_ambiguous"] = candidate["missing_or_ambiguous"]
        for fact, note in zip(doc["persona"]["facts"], candidate["fact_notes"]):
            fact["review_note"] = note
        (out / "case.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False))
        write(out / "review-projection.json", doc)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--semantic", action="store_true")
    ap.add_argument("--workers", type=int, default=50)
    args = ap.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    cases = sorted((SOURCE / "cases").iterdir())
    proofs = [project(c, OUTPUT) for c in cases]
    write(
        OUTPUT / "conversion-audit.json",
        {
            "count": len(proofs),
            "runtime_unchanged": all(
                p["source_package_sha256"] == p["export_package_sha256"] for p in proofs
            ),
            "cases": proofs,
        },
    )
    if args.semantic:
        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(semantic, c, OUTPUT): c.name for c in cases}
            for f in as_completed(futures):
                try:
                    r = f.result()
                except Exception as e:
                    r = {"case_id": futures[f], "status": "error", "error": str(e)}
                    write(OUTPUT / "cases" / futures[f] / "semantic-error.json", r)
                results.append(r)
                write(
                    OUTPUT / "semantic-summary.json",
                    {
                        "completed": len(results),
                        "total": len(cases),
                        "counts": dict(Counter(x["status"] for x in results)),
                        "cases": results,
                    },
                )
                print(r["case_id"], r["status"], flush=True)
    print("conversion", len(proofs), "unchanged", flush=True)


if __name__ == "__main__":
    main()
