from copy import deepcopy
from pathlib import Path
from rho_bench.common import read, write, digest
from rho_bench.contracts.case import seal_package
from rho_bench.evaluation.scoring.aggregate import check_statistics
from rho_bench.application.reporting.evaluation_revisions import apply_evaluation_revisions
from test_modular_pipeline import package


def setup_revision(package, tmp_path):
    body = package.model_dump()
    body["evaluation"]["judge_rubric"] = [{"id": "J", "category": "record", "requirement": "No change"}]
    old = seal_package(body)
    spec = old.specification()
    episode = {"initial_state": {}, "final_state": {}, "events": []}
    manifest = {
        "case_hash": digest(spec),
        "execution_hash": old.execution_hash,
        "evaluation_hash": old.evaluation_hash,
    }
    source = tmp_path / "run"
    write(source / "manifest.json", manifest)
    judge = {"checks": [{"id": "J", "status": "pass"}], "summary": "old"}
    stats = check_statistics(judge["checks"])
    runtime = {
        "id": "run",
        "manifest": manifest,
        "episode": episode,
        "judge": judge,
        "statistics": stats,
        "current_version": True,
    }
    case = {
        "id": "Q",
        "specification": spec,
        "runtimes": [runtime],
        "generation_stages": [],
        "result": {"status": "runtime_validation_needs_attention"},
    }
    body = old.model_dump()
    body["evaluation"]["judge_rubric"][0]["evaluation"] = {"mode": "llm", "rationale": "meaning"}
    new = seal_package(body)
    write(tmp_path / "revision/package.json", new.model_dump())
    write(tmp_path / "revision/specification.json", new.specification())
    write(tmp_path / "revision/review.json", {})
    result = {
        "execution_hash": new.execution_hash,
        "evaluation_hash": new.evaluation_hash,
        "episode_hash": digest(episode),
        "statistics": stats,
    }
    saved = {
        "result": result,
        "judge": {**judge, "summary": "new"},
        "llm-judge": judge,
        "state-checks": {"checks": []},
        "simulation-audit": {},
        "rejudge-provenance": {
            "source_manifest_hash": digest(manifest),
            "episode_hash": digest(episode),
            "previous_evaluation_hash": old.evaluation_hash,
            "new_evaluation_hash": new.evaluation_hash,
            "new_dialogue": False,
            "tools_executed": False,
        },
    }
    for name, value in saved.items():
        write(tmp_path / "revision/assessment" / (name + ".json"), value)
    entry = {
        "source_runtime": "run",
        "source_manifest_hash": digest(manifest),
        "source_episode_hash": digest(episode),
        "original_specification_hash": digest(spec),
        "package": "revision/package.json",
        "specification": "revision/specification.json",
        "review": "revision/review.json",
        "assessment": "revision/assessment",
        "assessment_hashes": {k: digest(v) for k, v in saved.items()},
    }
    write(
        tmp_path / "evaluation-revisions/active.json",
        {"id": "r1", "created_at": "2026-10-29", "cases": {"Q": entry}},
    )
    return case


def project(case, tmp_path):
    apply_evaluation_revisions(
        [case],
        tmp_path,
        lambda path, label: read(path) if path.exists() else None,
        lambda path, label: {"key": str(path), "name": label},
    )


def test_revision_is_new_assessment_of_same_run_not_production_acceptance(package, tmp_path):
    case = setup_revision(package, tmp_path)
    old = deepcopy(case)
    project(case, tmp_path)
    assert not case.get("evaluation_revision_error")
    assert len(case["runtimes"]) == 1 and case["selected_runtime_id"] == "run"
    assert case["runtimes"][0]["judge"]["summary"] == "new"
    assert case["runtimes"][0]["previous_evaluations"][0]["judge"]["summary"] == "old"
    assert case["runtimes"][0]["episode"] == old["runtimes"][0]["episode"]
    assert case["acceptance"] is None and case["result"] == old["result"]
    assert case["generation_stages"][-1]["kind"] == "evaluation-revision"


def test_changed_evidence_or_scores_cannot_be_published(package, tmp_path):
    case = setup_revision(package, tmp_path)
    old = deepcopy(case)
    file = tmp_path / "revision/assessment/judge.json"
    data = read(file)
    data["summary"] = "tampered"
    write(file, data)
    project(case, tmp_path)
    assert case["evaluation_revision_error"]
    assert case["specification"] == old["specification"] and case["runtimes"] == old["runtimes"]


def test_current_case_exports_keep_revision_and_exclude_run_results(package, tmp_path):
    import json
    import yaml
    from rho_bench.application.reporting.case_exports import attach_case_exports

    case = setup_revision(package, tmp_path)
    case["seed"] = {"id": "Q", "title": "当前种子"}
    project(case, tmp_path)
    attach_case_exports([case], tmp_path)
    exported = case["exports"]
    assert exported["kind"] == "package" and exported["revision"] == "r1"
    assert json.loads(exported["json"]) == read(tmp_path / "revision/package.json")
    readable = yaml.safe_load(exported["yaml"])
    assert readable["expect"]["checks"] == case["specification"]["judge_rubric"]
    assert readable["fixtures"] == case["specification"]["initial_environment"]
    assert readable["case"]["seed"] == case["seed"]
    assert not {"judge", "statistics", "episode", "runtimes"} & readable.keys()
    assert "_current_package" not in case
    case.pop("exports")
    case["runtimes"] = []
    attach_case_exports([case], tmp_path)
    assert case["exports"]["kind"] == "specification"
    assert json.loads(case["exports"]["json"]) == case["specification"]


def setup_case_update(package, tmp_path, assessment=True):
    case = setup_revision(package, tmp_path)
    old = read(tmp_path / "evaluation-revisions/active.json")["cases"]["Q"]
    new = read(tmp_path / "revision/package.json")
    write(tmp_path / "revision/frozen.json", case["specification"])
    entry = {
        **old,
        "package_hash": new["content_hash"],
        "review_hash": digest(read(tmp_path / "revision/review.json")),
        "evidence_specification": "revision/frozen.json",
    }
    if not assessment:
        entry.pop("assessment")
    write(
        tmp_path / "updates/current.json",
        {"id": "update-1", "created_at": "2026-10-29", "cases": {"Q": entry}},
    )
    return case


def test_imported_evidence_update_keeps_same_conversation(package, tmp_path):
    from rho_bench.application.reporting.case_updates import apply_case_updates

    case = setup_case_update(package, tmp_path)
    old = deepcopy(case)
    apply_case_updates(
        [case],
        tmp_path,
        lambda p, label: read(p) if p.exists() else None,
        lambda p, label: {"key": str(p), "name": label},
    )
    assert not case.get("evaluation_revision_error")
    assert case["runtimes"][0]["episode"] == old["runtimes"][0]["episode"]
    assert case["runtimes"][0]["previous_evaluations"][0]["judge"] == old["runtimes"][0]["judge"]
    assert case["evaluation_revision"]["assessment_status"] == "completed"
    assert case["acceptance"] is None and len(case["runtimes"]) == 1


def test_static_update_cannot_reuse_old_score(package, tmp_path):
    from rho_bench.application.reporting.case_updates import apply_case_updates

    case = setup_case_update(package, tmp_path, False)
    apply_case_updates(
        [case],
        tmp_path,
        lambda p, label: read(p) if p.exists() else None,
        lambda p, label: {"key": str(p), "name": label},
    )
    assert case["evaluation_revision"]["assessment_status"] == "not_performed"
    assert not any(r["current_version"] for r in case["runtimes"])
    assert case["selected_runtime_id"] is None


def test_imported_evidence_requires_frozen_definition(package, tmp_path):
    from rho_bench.application.reporting.case_updates import apply_case_updates

    case = setup_case_update(package, tmp_path)
    original = deepcopy(case)
    frozen = read(tmp_path / "revision/frozen.json")
    frozen["opening_query"] = "changed"
    write(tmp_path / "revision/frozen.json", frozen)
    apply_case_updates(
        [case],
        tmp_path,
        lambda p, label: read(p) if p.exists() else None,
        lambda p, label: {"key": str(p), "name": label},
    )
    assert "frozen Run" in case["evaluation_revision_error"]
    assert case["specification"] == original["specification"]
