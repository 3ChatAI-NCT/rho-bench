import os
from pathlib import Path
import subprocess
import sys
import time
import pytest
from rho_bench.common import read, write
from rho_bench.application.family_budget import initialize, remaining, stage_limit, FamilyBudgetExceeded
from rho_bench.application.family_worker import supervise


def test_recovery_inherits_deadline_and_stage_cap(tmp_path):
    initial = initialize(tmp_path / "initial", seconds=100, stage_seconds=10)
    recovered = initialize(tmp_path / "recovered", seconds=9999, source=tmp_path / "initial")
    assert initial == recovered
    assert stage_limit(tmp_path / "recovered" / "Natural-Base") == 10
    recovered["deadline_epoch"] = time.time() - 1
    write(tmp_path / "recovered" / "execution-budget.json", recovered)
    with pytest.raises(FamilyBudgetExceeded):
        stage_limit(tmp_path / "recovered")
    write(tmp_path / "recovered" / "generation-complete.json", {})
    assert stage_limit(tmp_path / "recovered" / "acceptance") == 1800


def test_process_deadline_kills_parent_and_descendant_and_preserves_checkpoint(tmp_path):
    pidfile = tmp_path / "child.pid"
    checkpoint = tmp_path / "checkpoint.txt"
    script = """import subprocess, sys, time
from pathlib import Path
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])
Path(sys.argv[1]).write_text(str(child.pid))
Path(sys.argv[2]).write_text('durable')
time.sleep(30)
"""
    with pytest.raises(FamilyBudgetExceeded):
        supervise([sys.executable, "-c", script, str(pidfile), str(checkpoint)], tmp_path / "audit", 0.5)
    assert checkpoint.read_text() == "durable"
    assert read(tmp_path / "audit/process.json")["status"] == "budget_exhausted"
    pid = int(pidfile.read_text())
    # A killed child may briefly remain a zombie pending init reap.
    status = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()
    assert not status or status.startswith("Z")


def test_supervisor_records_nonzero_exit_without_false_success(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        supervise([sys.executable, "-c", "raise SystemExit(7)"], tmp_path, 5)
    assert read(tmp_path / "process.json")["exit_code"] == 7


def test_supervisor_refuses_overlapping_or_expired_launch(tmp_path):
    from rho_bench.application.family_worker import run_family

    directory = tmp_path / "A"
    control = tmp_path / "A.worker"
    write(control / "launch-1/process.json", {"status": "running", "pid": os.getpid()})
    with pytest.raises(ValueError, match="still alive"):
        run_family(tmp_path / "seed", tmp_path / "template", directory, resume=True)
    write(control / "launch-1/process.json", {"status": "failed", "pid": os.getpid()})
    write(control / "budget.json", {"deadline_epoch": time.time() - 1})
    with pytest.raises(FamilyBudgetExceeded):
        run_family(tmp_path / "seed", tmp_path / "template", directory, resume=True)
    assert not directory.exists()


def test_public_single_seed_cli_supervises_failure_and_preserves_budget(tmp_path):
    from rho_bench.common import ROOT

    output = tmp_path / "family"
    command = [
        sys.executable,
        "-m",
        "rho_bench.application.family_worker",
        str(tmp_path / "missing-seed"),
        str(tmp_path / "template"),
        str(output),
        "--family-seconds",
        "5",
        "--stage-seconds",
        "2",
    ]
    run = subprocess.run(
        command,
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert run.returncode != 0
    control = tmp_path / "family.worker"
    assert read(control / "budget.json")["family_seconds"] == 5
    records = list(control.glob("launch-*/process.json"))
    assert len(records) == 1 and read(records[0])["status"] == "failed"
    assert read(output / "generation-failure.json")["error_type"] == "FileNotFoundError"
