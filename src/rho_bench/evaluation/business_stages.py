"""Independent evidence-bound business components for a concurrent evaluation DAG.

Prompts, schemas, state checks and review context are identical to frozen_judge_batch.
The simulation audit consumes the episode, never the business judge's opinion.
"""

from pathlib import Path
from rho_bench.common import read, write
from rho_bench.evaluation.judge.assess import judge_case
from rho_bench.evaluation.scoring.business_final import adjudicate
from rho_bench.evaluation.simulation_audit.audit import audit_simulation
from rho_bench.evaluation.state.checks import evaluate, merge
from rho_bench.evaluation.scoring.aggregate import aggregate, check_statistics


def initial(package, episode, directory, client):
    if package.scene_kind not in ("beauty", "coding", "saas"):
        raise ValueError("Unsupported scene")
    if package.scene_kind == "saas" and (
        "expect_db" in package.evaluation or "expect_outcome" in package.evaluation
    ):
        raise ValueError(
            "Explicit legacy database comparison requires its own frozen scoring adapter; no silent fallback"
        )
    directory = Path(directory)
    spec = package.specification()
    state = evaluate(spec["judge_rubric"], episode)
    raw = judge_case(spec, episode, client(directory / "judge-calls", timeout=1200), "gpt-6-sol", state, None)
    value = {"raw": raw, "state": state, "initial_judge": merge(spec, raw, state), "database_checks": None}
    write(directory / "initial-judgment.json", value)
    return value


def audit(package, episode, directory, client):
    return audit_simulation(
        package.specification(),
        package.compiled_views["customer"],
        package.persona,
        episode,
        client(Path(directory) / "audit-calls", timeout=1200),
        "gpt-6-sol",
    )


def review(package, episode, candidate, directory, client):
    reviewed = judge_case(
        package.specification(),
        episode,
        client(Path(directory) / "review-calls", timeout=600),
        "gpt-6-sol",
        candidate["state"],
        {
            "candidate": candidate["raw"],
            "database_checks": candidate["database_checks"],
            "business_materials": {
                k: v for k, v in package.assets.get("documents", {}).items() if not k.endswith(".json.md")
            },
            "instruction": "独立逐项复核初评与冻结规则、真实事件；保留正确判断，证据支持时修正，证据不足用unknown。不以整体得分为目标。返回完整最终业务评分。",
        },
    )
    final = merge(package.specification(), reviewed, candidate["state"])
    result = {
        "judge": final,
        "initial_judge": candidate["initial_judge"],
        "statistics": check_statistics(final["checks"]),
    }
    if package.design.get("initiative"):
        result.update(
            adjudicate(
                package.model_dump(),
                episode,
                final,
                Path(directory) / "business-final",
                client_factory=client,
            )
        )
    return result


def assemble(package, episode, reviewed, simulation_audit):
    return {
        **reviewed,
        "audit": simulation_audit,
        "aggregate": aggregate(
            reviewed["judge"], package.specification(), simulation_audit, episode["termination"]
        ),
    }
