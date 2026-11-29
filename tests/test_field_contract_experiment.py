from pathlib import Path
import pytest
from rho_bench.common import write, read
from rho_bench.application import field_contract_experiment as experiment


def test_failed_families_keep_all_selected_cases_in_denominator(tmp_path, monkeypatch):
    jobs = [
        {"scene": "coding", "family": f"F{i}", "seed": str(tmp_path / f"s{i}.json"), "template": "template"}
        for i in range(20)
    ]
    panel = {"identity": "fixed", "jobs": jobs}
    write(tmp_path / "panel.json", panel)
    monkeypatch.setattr(experiment, "verify_panel", lambda p: None)
    monkeypatch.setattr(experiment, "verify_gate", lambda: {"limit": 200, "peak": 5})
    monkeypatch.setattr(experiment, "freeze_runtime", lambda output: tmp_path)

    def fail(*a, **kw):
        raise ValueError("observed incomplete source")

    monkeypatch.setattr(experiment, "run_family", fail)
    result = experiment.run(tmp_path / "panel.json", tmp_path / "out", family_workers=4, qa_workers=4)
    assert result["expected_cases"] == 100
    assert result["generated_cases"] == 0
    assert result["case_statuses"] == {"generation_failed": 100}
    assert result["usable_fraction_of_selected"] == 0
    assert len(read(tmp_path / "out/cases.json")) == 100


def test_experiment_probes_real_shared_gate_protocol(monkeypatch):
    import threading
    from rho_bench.infrastructure.models.request_gate import Gate

    with Gate(200) as gate:
        thread = threading.Thread(target=gate.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("RHO_BENCH_MODEL_GATE", f"127.0.0.1:{gate.server_address[1]}")
        assert experiment.verify_gate()["limit"] == 200
        gate.shutdown()


def test_raw_usable_is_not_release_without_design_and_valid_simulation(tmp_path, monkeypatch):
    monkeypatch.setattr(experiment, "verify_gate", lambda: {"limit": 200})
    families = {
        f"F{i}": {
            "status": "done",
            "directory": str(tmp_path / f"F{i}"),
            "generated": True,
            "design_accepted": i != 0,
        }
        for i in range(3)
    }
    cases = {}
    for i in range(3):
        cid = f"F{i}-Natural-Base"
        qa = tmp_path / "qa" / cid
        cases[cid] = {"family": f"F{i}", "qa_directory": str(qa), "status": "postrun_usable"}
        write(
            qa / "result.json",
            {
                "case_id": cid,
                "run_status": "completed",
                "review": {"case_quality": "usable", "failure_owner": "none"},
            },
        )
        write(qa / "rollout/simulation-audit.json", {"status": "invalid" if i == 1 else "valid"})
    write(tmp_path / "families.json", families)
    write(tmp_path / "cases.json", cases)
    report = experiment.report(tmp_path)
    assert report["postrun_usable"] == 3
    assert report["design_and_runtime_cleared_cases"] == 1
    assert report["design_and_runtime_cleared_case_ids"] == ["F2-Natural-Base"]
