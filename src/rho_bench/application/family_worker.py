"""Supervise one family process tree with a deadline spanning diagnosed recovery."""

import argparse
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from rho_bench.common import ROOT, read, write
from .family_budget import FamilyBudgetExceeded, remaining


def supervise(command, directory, timeout, env=None, cwd=None):
    """A new session owns all Node/Python children; timeout cannot leave orphans."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "worker.log").open("ab") as log:
        process = subprocess.Popen(
            command, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=cwd or ROOT, start_new_session=True
        )
        write(
            directory / "process.json",
            {
                "pid": process.pid,
                "started_epoch": time.time(),
                "timeout_seconds": timeout,
                "status": "running",
            },
        )
        try:
            code = process.wait(timeout=timeout)
        except BaseException as exc:
            # Kill the entire session even if the parent already exited.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            status = "budget_exhausted" if isinstance(exc, subprocess.TimeoutExpired) else "interrupted"
            write(
                directory / "process.json",
                {"pid": process.pid, "status": status, "finished_epoch": time.time()},
            )
            if isinstance(exc, subprocess.TimeoutExpired):
                raise FamilyBudgetExceeded(
                    "Family process deadline reached; entire process group stopped"
                ) from exc
            raise
        write(
            directory / "process.json",
            {
                "pid": process.pid,
                "exit_code": code,
                "status": "completed" if code == 0 else "failed",
                "finished_epoch": time.time(),
            },
        )
        if code:
            raise subprocess.CalledProcessError(code, command)


def run_family(
    seed,
    template,
    directory,
    *,
    design_mode="rules-first",
    resume=False,
    family_seconds=7200,
    stage_seconds=1200,
    runtime_root=None,
):
    if family_seconds <= 0 or stage_seconds <= 0:
        raise ValueError("Family and stage budgets must be positive")
    directory = Path(directory).resolve()
    control = directory.parent / (directory.name + ".worker")
    control.mkdir(parents=True, exist_ok=True)
    with (control / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for record in control.glob("launch-*/process.json"):
            previous = read(record)
            if previous.get("status") == "running":
                from .family_recovery import alive

                if alive(previous.get("pid")):
                    raise ValueError("Previous family worker is still alive; refusing overlapping execution")
        if directory.exists() and not resume:
            raise ValueError("Existing incomplete family requires diagnosed recovery")
        if runtime_root is None:
            from .family_runtime import freeze_runtime

            runtime_root = freeze_runtime(control)
        runtime_root = Path(runtime_root).resolve()
        reservation = control / "budget.json"
        if reservation.exists():
            budget = read(reservation)
            timeout = remaining(budget)
            deadline = budget["deadline_epoch"]
        elif (directory / "execution-budget.json").exists():
            budget = read(directory / "execution-budget.json")
            timeout = remaining(budget)
            deadline = budget["deadline_epoch"]
        else:
            timeout, deadline = family_seconds, time.time() + family_seconds
        if not reservation.exists():
            write(
                reservation,
                {
                    "deadline_epoch": deadline,
                    "family_seconds": family_seconds,
                    "stage_seconds": stage_seconds,
                },
            )
        command = [
            sys.executable,
            "-m",
            "rho_bench.application.family_worker",
            str(seed),
            str(template),
            str(directory),
            "--child",
            "--design-mode",
            design_mode,
            "--family-seconds",
            str(family_seconds),
            "--stage-seconds",
            str(stage_seconds),
            "--deadline",
            str(deadline),
        ]
        if resume:
            command.append("--resume")
        # Preserve each supervisor invocation, including rejected/failed attempts.
        attempt = control / f"launch-{time.time_ns()}"
        supervise(
            command,
            attempt,
            timeout,
            env={
                **os.environ,
                "PYTHONPATH": str(runtime_root / "src"),
                "RHO_BENCH_STAGE_POLICY": "field-contract" if design_mode == "field-contract" else "pi",
            },
            cwd=runtime_root,
        )


def main():
    from .independent_seed_batch import generate
    from .family_recovery import recover_family

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("seed", "template", "directory"):
        parser.add_argument(name, type=Path)
    parser.add_argument(
        "--design-mode",
        default="rules-first",
        choices=("rules-first", "field-contract", "canonical", "independent"),
    )
    parser.add_argument("--family-seconds", type=float, default=7200)
    parser.add_argument("--stage-seconds", type=float, default=1200)
    parser.add_argument("--deadline", type=float)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.child:
        run_family(
            args.seed.resolve(),
            args.template.resolve(),
            args.directory.resolve(),
            design_mode=args.design_mode,
            resume=args.resume,
            family_seconds=args.family_seconds,
            stage_seconds=args.stage_seconds,
        )
        return
    if args.directory.exists():
        if not args.resume:
            parser.error("Existing directory requires --resume")
        recover_family(
            args.seed, args.template, args.directory, design_mode=args.design_mode, defer_review=True
        )
        return
    try:
        generate(
            args.seed,
            args.template,
            args.directory,
            design_mode=args.design_mode,
            defer_review=True,
            family_seconds=args.family_seconds,
            stage_seconds=args.stage_seconds,
            deadline=args.deadline,
        )
    except Exception as exc:
        write(
            args.directory / "generation-failure.json", {"error": str(exc), "error_type": type(exc).__name__}
        )
        if not args.resume:
            raise
        recover_family(
            args.seed, args.template, args.directory, design_mode=args.design_mode, defer_review=True
        )


if __name__ == "__main__":
    main()
