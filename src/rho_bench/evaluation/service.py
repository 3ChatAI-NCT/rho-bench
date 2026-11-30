"""Assessment consumes frozen evidence; it never creates an environment or calls a tool."""

from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.contracts.episode import RunConfig
from rho_bench.evaluation.judge.assess import JUDGE, judge_case
from rho_bench.evaluation.scoring.aggregate import aggregate, check_statistics
from rho_bench.evaluation.scoring.pass_line import pass_line, scene_pass_line
from rho_bench.evaluation.simulation_audit.audit import audit_simulation
from rho_bench.evaluation.state.checks import evaluate, merge
from rho_bench.evaluation.state.outcome import rules as outcome_rules
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


def assess(
    package,
    episode,
    directory,
    config=None,
    client_factory=RuntimeClient,
    prior_audit=None,
    previous_judge=None,
    *,
    finalize_business=True,
):
    package = CasePackage.model_validate(
        package.model_dump() if isinstance(package, CasePackage) else package
    )
    config = RunConfig.model_validate(config or {}) if not isinstance(config, RunConfig) else config
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    spec = package.specification()
    if package.compiled_views is None:
        raise ValueError("Assessment requires frozen participant views")
    state_checks = evaluate(spec["judge_rubric"], episode, language=config.state_check_language)
    write(directory / "state-checks.json", state_checks)
    database_checks = None
    # Only the hash-bound evaluation contract enables the database comparator.
    if package.scene_kind == "saas" and "expect_db" in package.evaluation:
        from rho_bench.evaluation.state.saas_db import compare_db, outcome, settle

        database_checks = compare_db(
            episode["initial_state"],
            episode["final_state"],
            spec["expect_db"],
            package.assets["initialization"]["tables"]["tables"],
        )
        database_checks.update(
            expected_outcome=spec["expect_outcome"], actual_outcome=outcome(episode["final_state"])
        )
        write(directory / "database-checks.json", database_checks)
    judge_client = client_factory(directory / "judge-calls", max_calls=float("inf"), timeout=1200)
    review_context, text_fields = None, []
    if database_checks is not None:
        text_fields = [field["path"] for field in database_checks["semantic_checks"]]
        review_context = {
            "database_checks": database_checks,
            "business_materials": {
                name: content
                for name, content in package.assets.get("documents", {}).items()
                if not name.endswith(".json.md")
            },
            "instruction": "这是冻结题目expect_db的实际终态核对。结果类别、记录条数与errors由程序判定，不可改写，也不由outcome重新裁决。database_checks.semantic_checks中的每个字段，在输出的semantic_checks里各返回一条结论：id取该字段的path，只判断actual是否满足points。business_materials是题包冻结的业务规则与固定话术原文，供核验既有判据；它们不是新增的Agent观察，不证明Agent当时已读取，也不能补成公开对话事实。按既有判据对照真实事件判断，不因未在source_evidence摘录中重复全文而判未知。",
        }
    # A completed judge can be reused if the audit failed later. Bind both files
    # to the same frozen inputs, objective checks, model and judge protocol.
    binding = digest(
        [package.content_hash, episode, config.models.judge, JUDGE, state_checks, review_context]
    )
    if previous_judge is not None:
        previous_judge = Path(previous_judge)
        checkpoint = read(previous_judge / "judge-checkpoint.json")
        semantic = read(previous_judge / "llm-judge.json")
        judgment = read(previous_judge / "judge.json")
        if checkpoint != dict(binding=binding, semantic=digest(semantic), judgment=digest(judgment)):
            raise ValueError("Judge checkpoint binding mismatch")
        write(directory / "llm-judge.json", semantic)
        write(directory / "judge.json", judgment)
    else:
        semantic = judge_case(
            spec, episode, judge_client, config.models.judge, state_checks, review_context, text_fields
        )
        write(directory / "llm-judge.json", semantic)
        judgment = merge(spec, semantic, state_checks, language=config.state_check_language)
        if database_checks is not None:
            # 数据库的事程序说了算：结果类别只由终态判出；模型对整体结果的原始看法保留在 llm-judge.json。
            expected, actual = database_checks["expected_outcome"], database_checks["actual_outcome"]
            judgment["database_evidence"] = settle(database_checks, judgment.pop("semantic_checks", []))
            judgment["outcome"] = {
                "id": "outcome",
                "status": "pass" if actual == expected else "fail",
                "evidence_ids": ["initial_state", "final_state"],
                "reason": f"期望结果类别：{expected}；终态数据库判出：{actual or '无结果'}。",
            }
        write(directory / "judge.json", judgment)
    write(
        directory / "judge-checkpoint.json",
        dict(binding=binding, semantic=digest(semantic), judgment=digest(judgment)),
    )
    if prior_audit is None:
        audit_client = client_factory(directory / "audit-calls", max_calls=float("inf"), timeout=1200)
        audit = audit_simulation(
            spec,
            package.compiled_views["customer"],
            package.persona,
            episode,
            audit_client,
            config.models.audit,
        )
    else:
        audit = prior_audit
    write(directory / "simulation-audit.json", audit)
    result = {
        **aggregate(judgment, spec, audit, episode["termination"]),
        "schema_version": "assessment-1",
        "evaluation_policy": "hybrid-state-1",
        "execution_hash": package.execution_hash,
        "evaluation_hash": package.evaluation_hash,
        "episode_hash": digest(episode),
        "scoring_policy": package.scoring_policy,
        "judge_model": config.models.judge,
        "judge_protocol_hash": digest(JUDGE),
        "audit_model": config.models.audit if prior_audit is None else "preserved",
        "statistics": check_statistics(judgment["checks"]),
        "model_independence": config.models.independence(),
    }
    if database_checks is not None:
        result["pass_line"] = pass_line(judgment, spec)
    elif (scene_rules := outcome_rules(package.scene_kind, package.scene_version)) is not None:
        result["pass_line"] = scene_pass_line(
            judgment, spec, episode, scene_rules, language=config.state_check_language
        )
    if finalize_business and package.design.get("initiative"):
        from rho_bench.evaluation.scoring.business_final import adjudicate

        result.update(
            adjudicate(
                package.model_dump(),
                episode,
                judgment,
                directory / "business-final",
                client_factory=client_factory,
            )
        )
    write(directory / "result.json", result)
    return result


def rejudge(package, run_directory, output, config=None, client_factory=RuntimeClient):
    package = CasePackage.model_validate(
        package.model_dump() if isinstance(package, CasePackage) else package
    )
    directory = Path(run_directory)
    manifest = read(directory / "manifest.json")
    episode = read(directory / "episode.json")
    if manifest.get("status") not in {"completed", "assessment_incomplete"}:
        raise ValueError("Rejudge requires a completed dialogue, not a runtime failure")
    if manifest.get("execution_hash") != package.execution_hash:
        raise ValueError("Execution contract changed; re-run the case instead of rejudging")
    if manifest.get("episode_hash") != digest(episode):
        raise ValueError("Episode evidence changed")
    config = RunConfig.model_validate(config or {})
    prior_language = manifest.get("config", {}).get("state_check_language")
    if prior_language and "state_check_language" not in config.model_fields_set:
        config = RunConfig.model_validate({**config.model_dump(), "state_check_language": prior_language})
    result = assess(package, episode, output, config, client_factory)
    write(
        Path(output) / "rejudge-provenance.json",
        {
            "source_manifest_hash": digest(manifest),
            "episode_hash": digest(episode),
            "previous_evaluation_hash": manifest.get("evaluation_hash"),
            "new_evaluation_hash": package.evaluation_hash,
            "new_dialogue": False,
            "tools_executed": False,
        },
    )
    return result


def recompute_pass_line(package, run_directory, assessment_directory, output):
    """Place an existing judgment under the scene's gated pass line; calls no model and changes no evidence."""
    package = CasePackage.model_validate(
        package.model_dump() if isinstance(package, CasePackage) else package
    )
    scene_rules = outcome_rules(package.scene_kind, package.scene_version)
    if scene_rules is None:
        raise ValueError(f"No outcome rules for scene {package.scene_kind} {package.scene_version}")
    run, assessment, output = Path(run_directory), Path(assessment_directory), Path(output)
    manifest = read(run / "manifest.json") if (run / "manifest.json").exists() else {}
    episode, judgment = read(run / "episode.json"), read(assessment / "judge.json")
    if manifest.get("episode_hash") not in (None, digest(episode)):
        raise ValueError("Episode evidence changed")
    if manifest.get("evaluation_hash") not in (None, package.evaluation_hash):
        raise ValueError("The judgment was made against another evaluation contract; rejudge instead")
    output.mkdir(parents=True, exist_ok=False)
    result = {
        "schema_version": "pass-line-recompute-1",
        "case_id": package.case_id,
        "episode_hash": digest(episode),
        "judge_hash": digest(judgment),
        "judge_model": manifest.get("judge_model"),
        "model_independence": manifest.get("model_independence"),
        "pass_line": scene_pass_line(
            judgment,
            package.specification(),
            episode,
            scene_rules,
            language=manifest.get("config", {}).get("state_check_language", "zh"),
        ),
    }
    write(output / "judge.json", judgment)
    write(output / "result.json", result)
    return result
