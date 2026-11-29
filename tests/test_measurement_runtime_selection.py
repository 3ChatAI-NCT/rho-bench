from pathlib import Path
from copy import deepcopy
from rho_bench.common import digest
from rho_bench.application.reporting.measurement import selected_runtime_id


def sample():
    spec = {"seed_id": "C001", "opening_query": "这次先不买"}
    result = {"status": "runtime_validated"}
    runtime = {
        "id": "run/case/runtime-1",
        "current_version": True,
        "manifest": {"status": "completed", "eligible": True},
    }
    acceptance = {"status": "accepted", "artifact_hash": digest(spec), "selected_runtime": "runtime-1"}
    return spec, result, [runtime], acceptance


def test_normal_acceptance_selects_only_current_eligible_evidence():
    spec, result, runs, acceptance = sample()
    choose = lambda: selected_runtime_id(Path("run/case"), spec, result, runs, acceptance)
    assert choose() == runs[0]["id"]
    runs[0]["manifest"]["eligible"] = False
    assert choose() is None
    runs[0]["manifest"]["eligible"] = True
    runs[0]["current_version"] = False
    assert choose() is None


def test_revision_requires_result_bound_adjudication():
    spec, result, runs, acceptance = sample()
    result["status"] = "runtime_revision_unvalidated"
    choose = lambda: selected_runtime_id(Path("run/case"), spec, result, runs, acceptance)
    assert choose() is None
    acceptance["pipeline_adjudication"] = {
        "result_hash": digest(result),
        "evidence": ["runtime-1/rejudge-provenance.json"],
    }
    assert choose() == runs[0]["id"]
    result["author"] = "changed after acceptance"
    assert choose() is None


def test_old_acceptance_cannot_select_modified_delivery():
    spec, result, runs, acceptance = sample()
    changed = deepcopy(spec)
    changed["opening_query"] = "现在我要购买"
    assert selected_runtime_id(Path("run/case"), changed, result, runs, acceptance) is None


def test_report_preserves_generation_steps_and_each_runs_frozen_rubric(tmp_path, monkeypatch):
    from shutil import copytree, copyfile
    from rho_bench.common import ROOT, write
    from rho_bench.application.reporting import measurement

    fixture = ROOT / "tests/fixtures/planning"
    copytree(fixture / "shared", tmp_path / "shared")
    for name in ["selection.json", "integration.json"]:
        copyfile(fixture / name, tmp_path / name)
    write(tmp_path / "case-validation.json", {})
    write(tmp_path / "jobs.json", [{"seed": {"id": "T001"}}])
    case = tmp_path / "run-1/case-001"
    current = {"judge_rubric": [{"id": "NEW", "requirement": "Current definition"}]}
    frozen = {"judge_rubric": [{"id": "OLD", "requirement": "Executed definition"}]}
    write(case / "delivery.json", current)
    for name, kind, started in [
        ("review-1", "review", "2026-10-29T02:00:00Z"),
        ("owner-0", "case-owner", "2026-10-29T01:00:00Z"),
        ("runtime-review-1", "runtime-review", "2026-10-29T03:00:00Z"),
    ]:
        write(case / name / "spec.json", {"stage": kind})
        write(case / name / "status.json", {"started": started})
        write(case / name / "artifact.json", {"summary": name})
        write(case / name / "conversation.json", {"private": "not a report artifact"})
    for name, snapshot in [("runtime-1", frozen), ("runtime-2", current)]:
        write(case / name / "manifest.json", {"case_hash": digest(frozen), "status": "completed"})
        write(case / name / "inputs.json", {"specification": snapshot})
        write(case / name / "judge.json", {"checks": [{"id": "OLD", "status": "pass"}]})
    monkeypatch.setattr(measurement, "ROOT", tmp_path.parent)
    report = measurement.detail(tmp_path, {})
    item = report["cases"][0]
    assert [s["name"] for s in item["generation_stages"]] == ["owner-0", "review-1", "runtime-review-1"]
    assert not any(f["key"].endswith("conversation.json") for f in report["files"])
    first, second = item["runtimes"]
    assert first["current_version"] is False
    assert first["specification"] == frozen
    assert first["statistics"]["total"] == 1
    assert second["specification"] is None  # A mismatched snapshot cannot define historical checks.
