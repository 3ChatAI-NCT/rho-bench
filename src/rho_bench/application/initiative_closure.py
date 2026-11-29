"""One automatic evidence-bound scoring repair on immutable agent dialogues."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from pathlib import Path

from rho_bench.common import read, write, digest
from rho_bench.production.initiative import load_suite
from rho_bench.application.initiative import assess_capabilities, review_run
from rho_bench.evaluation.judge.assess import judge_case, JUDGE
from rho_bench.evaluation.state.checks import evaluate, merge
from rho_bench.evaluation.scoring.aggregate import aggregate
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


def close_measurements(directory, run_id, review_path, client_factory=RuntimeClient, workers=3):
    directory = Path(directory)
    suite, packages = load_suite(directory)
    source = read(directory / "runs" / run_id / "run.json")
    review = read(review_path)
    if (
        source["status"] != "completed"
        or review["run_hash"] != digest(source)
        or review["suite_hash"] != suite["content_hash"]
    ):
        raise ValueError("Closure requires a bound completed run and review")
    eligible = {
        v["arm"]: v
        for v in review["variants"]
        if v["status"] in ("invalid", "unknown")
        and set(v["attribution"]) & {"outcome_judge", "capability_judge"}
        and not set(v["attribution"]) & {"case_contract", "simulator", "environment"}
    }
    if not eligible:
        return {"run_id": run_id, "review_path": str(review_path), "repaired_conditions": 0}
    target_id = run_id + "-auto-score-1"
    root = directory / "runs" / target_id
    identity = {
        "source_run_hash": digest(source),
        "source_review_hash": digest(review),
        "suite_hash": suite["content_hash"],
        "judge_protocol_hash": digest(JUDGE),
        "retry_limit": 1,
        "agent_dialogues_repeated": 0,
    }
    if (root / "closure.json").exists():
        result = read(root / "closure.json")
        if result["identity"] != identity:
            raise ValueError("Closure source changed")
        return result
    if (root / "started.json").exists():
        raise ValueError("Interrupted scoring closure preserved; no duplicate submission")
    write(root / "started.json", identity)

    def repair(row):
        arm = row["arm"]
        dest = root / arm
        episode = read(Path(row["runtime_directory"]) / "episode.json")
        if digest(episode) != row["episode_hash"]:
            raise ValueError("Original dialogue changed")
        package = packages[arm]
        spec = package.specification()
        state = evaluate(spec["judge_rubric"], episode)
        context = {
            "finding": eligible[arm],
            "source_review_hash": digest(review),
            "instruction": "复核意见是待检验假说，不是指定分数。逐项依据原轨迹和冻结规则核验真实义务及适用性，明确反驳错误意见或修正实质错误。统一服务正确性与规则证据，requested_solution只评价冻结核心方向。保留真实Agent失败，不新增义务，不更改客户。",
        }
        semantic = judge_case(
            spec,
            episode,
            client_factory(dest / "business/calls", timeout=300),
            source["config"]["models"]["judge"],
            state,
            review_context=context,
        )
        judge = merge(spec, semantic, state)
        score = aggregate(judge, spec, {"status": row["simulation"]}, row["termination"])
        write(dest / "business/judge.json", judge)
        write(dest / "business/state-checks.json", state)
        write(
            dest / "business/provenance.json",
            {
                **identity,
                "episode_hash": digest(episode),
                "new_dialogue": False,
                "tools_executed": False,
                "measurement_context_hash": digest(context),
            },
        )
        cap = assess_capabilities(
            suite,
            package,
            episode,
            dest / "capability",
            client_factory=client_factory,
            measurement_context=context,
        )
        updated = {
            **row,
            "assessment_directory": str((dest / "business").resolve()),
            "capability": cap,
            "task_result": score["agent_result"],
            "outcome": judge["outcome"],
        }
        write(dest / "result.json", updated)
        return updated

    changed = {}
    errors = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(repair, row): row["arm"] for row in source["rows"] if row["arm"] in eligible}
        for f in as_completed(futures):
            arm = futures[f]
            try:
                changed[arm] = f.result()
            except Exception as exc:
                errors[arm] = str(exc)
                write(root / arm / "repair-error.json", {"error": str(exc)})
    updated = {
        **deepcopy(source),
        "run_id": target_id,
        "source_run_hash": digest(source),
        "measurement_findings": eligible,
        "measurement_revision": "automatic-one-scoring-repair-1",
        "rows": [changed.get(row["arm"], row) for row in source["rows"]],
    }
    for row in updated["rows"]:
        write(root / row["arm"] / "result.json", row)
    write(root / "run.json", updated)
    reviews = {v["arm"]: v for v in review["variants"]}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                review_run,
                directory,
                target_id,
                "scoped-auto-" + arm.lower(),
                client_factory=client_factory,
                review_arms=[arm],
            ): arm
            for arm in changed
        }
        for f in as_completed(futures):
            arm = futures[f]
            try:
                reviews[arm] = f.result()["variants"][0]
            except Exception as exc:
                errors[arm] = str(exc)
                reviews[arm] = {
                    "arm": arm,
                    "status": "unknown",
                    "reason": "Automatic repair review unavailable: " + str(exc),
                    "evidence_ids": [],
                    "attribution": ["environment"],
                }
    variants = [reviews[row["arm"]] for row in updated["rows"]]
    final = {
        **deepcopy(review),
        "status": "accepted" if all(v["status"] == "valid" for v in variants) else "needs_revision",
        "run_hash": digest(updated),
        "variants": variants,
        "summary": "自动定向重评并复核；未改轨迹条件沿用原始复核。",
        "blocking_issues": [v["reason"] for v in variants if v["status"] != "valid"],
        "aggregation": {
            "method": "immutable-row-retention-and-independent-repair-review-1",
            "source_review_hash": digest(review),
            "changed_arms": list(changed),
            "retained_arms": [r["arm"] for r in source["rows"] if r["arm"] not in changed],
        },
    }
    review_target = root / "review-auto-1/review.json"
    write(review_target, final)
    result = {
        "identity": identity,
        "run_id": target_id,
        "run_hash": digest(updated),
        "review_path": str(review_target.resolve()),
        "repaired_conditions": len(changed),
        "errors": errors,
    }
    write(root / "closure.json", result)
    return result
