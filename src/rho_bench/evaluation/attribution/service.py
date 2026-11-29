"""Attribute one assessed run. Passing runs are recorded too, so reports can show completion rates."""

import warnings
from pathlib import Path

from rho_bench.common import read, write
from rho_bench.contracts.base import Model
from rho_bench.contracts.case import CasePackage
from rho_bench.contracts.episode import independence
from rho_bench.evaluation.attribution import evidence as ev
from rho_bench.evaluation.attribution.label import attribute, review
from rho_bench.evaluation.attribution.taxonomy import load
from rho_bench.infrastructure.models.runtime_client import RuntimeClient

SCHEMA = "attribution-1"


class AttributionConfig(Model):
    model: str
    review_model: str | None = None
    evaluator_version: str | None = None


def attribute_run(package, run_directory, assessment_directory, output, config, client_factory=RuntimeClient):
    if not isinstance(package, CasePackage):
        package = CasePackage.model_validate(package)
    config = config if isinstance(config, AttributionConfig) else AttributionConfig.model_validate(config)
    run, assessment, output = Path(run_directory), Path(assessment_directory), Path(output)
    output.mkdir(parents=True, exist_ok=False)
    manifest = read(run / "manifest.json") if (run / "manifest.json").exists() else {}
    judged = (assessment / "result.json").exists()
    result = read(assessment / "result.json") if judged else {}
    judge = result.get("judge_model") or manifest.get("judge_model")
    roles = independence(
        manifest.get("model"), judge=judge, attribution=config.model, review=config.review_model
    )
    if not roles["independent"]:
        shared = ", ".join(roles["shared_with_agent"])
        warnings.warn(f"{package.case_id}: evaluator shares the tested model ({shared})")
    base = {
        "schema_version": SCHEMA,
        "case_id": package.case_id,
        "scene": package.scene_kind,
        "title": package.design.get("title") or package.case_id,
        "variant": (package.design.get("initiative") or {}).get("arm"),
        "model_roles": roles,
        "evaluator_version": config.evaluator_version,
        "previous_result": manifest.get("agent_result"),
    }
    if not judged:
        # 运行出错或判分未完成：计入分母、记为未达标，但没有判分证据可供归因。
        record = {**base, "status": "unjudged", "run_status": manifest.get("status")}
        write(output / "attribution.json", record)
        return record
    if not ev.failed_gates(result):
        record = {**base, "status": "pass"}
        write(output / "attribution.json", record)
        return record
    taxonomy, notes = load(package.scene_kind)
    bundle = ev.bundle(package, read(run / "episode.json"), read(assessment / "judge.json"), result, notes)
    client = client_factory(output / "calls", max_calls=6, timeout=600)
    label = attribute(bundle, taxonomy, notes, client, config.model)
    checked = None
    if config.review_model:
        checked = review(bundle, label, taxonomy, notes, client, config.review_model)
    record = {
        **base,
        "status": "fail",
        "taxonomy_version": taxonomy.version,
        "evidence": bundle,
        "label": label,
        "review": checked,
    }
    write(output / "attribution.json", record)
    return record
