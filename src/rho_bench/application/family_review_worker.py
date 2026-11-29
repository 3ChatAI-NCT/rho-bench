"""Run acceptance/release from the same frozen runtime as generation."""

import fcntl
import os
from pathlib import Path
import sys
import time
from rho_bench.common import read
from .family_worker import supervise


def invoke(directory, runtime_root, action, timeout=7200):
    directory, runtime_root = Path(directory).resolve(), Path(runtime_root).resolve()
    control = directory / (action + "-worker")
    control.mkdir(exist_ok=True)
    with (control / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for path in control.glob("launch-*/process.json"):
            status = read(path)
            from .family_recovery import alive

            if status.get("status") == "running" and alive(status.get("pid")):
                raise ValueError("A previous review worker is still running")
        command = [sys.executable, "-m", "rho_bench.application.family_review_worker", str(directory), action]
        supervise(
            command,
            control / f"launch-{time.time_ns()}",
            timeout,
            env={**os.environ, "PYTHONPATH": str(runtime_root / "src")},
            cwd=runtime_root,
        )
    return (
        read(directory / "result.json")["accepted"]
        if action == "review"
        else read(directory / "release/result-effective.json")
    )


if __name__ == "__main__":
    directory, action = Path(sys.argv[1]), sys.argv[2]
    if action == "review":
        from .family_acceptance import review_generated

        review_generated(directory)
    elif action == "release":
        from .family_release import release_family

        release_family(directory)
    else:
        raise ValueError("Unknown review action")
