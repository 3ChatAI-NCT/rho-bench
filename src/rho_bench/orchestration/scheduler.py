"""Shared cross-process job slots; one slot covers a complete case workflow."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import fcntl
import os
import time
from rho_bench.common import ROOT, read, write, digest


class Scheduler:
    def __init__(self, root=None, limit=None):
        limit = int(os.environ.get("RHO_BENCH_WORKERS", "30")) if limit is None else limit
        if not 1 <= limit <= 50:
            raise ValueError("Concurrency must be between 1 and 50")
        self.root = Path(
            root or os.environ.get("RHO_BENCH_SCHEDULER_ROOT") or ROOT / ".cache/workflow-scheduler"
        )
        self.root.mkdir(parents=True, exist_ok=True)
        self.limit = limit
        # All processes sharing a coordinator must agree on its capacity.
        with (self.root / ".config.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            config = self.root / "config.json"
            if config.exists() and read(config)["limit"] != limit:
                raise ValueError("Scheduler capacity differs from existing coordinator")
            if not config.exists():
                write(config, {"limit": limit})

    @contextmanager
    def slot(self):
        while True:
            for i in range(self.limit):
                handle = (self.root / f"slot-{i}.lock").open("a")
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    handle.close()
                    continue
                try:
                    yield
                finally:
                    handle.close()
                return
            time.sleep(0.1)

    def map(self, function, values, workers=30):
        if not 1 <= workers <= self.limit:
            raise ValueError("Workers exceed scheduler capacity")

        def execute(value):
            with self.slot():
                return function(value)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(execute, values))

    def durable(self, key, request, function):
        directory = self.root / "tasks" / digest(key)
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            request_hash = digest(request)
            state = directory / "status.json"
            if state.exists():
                old = read(state)
                if old["request_hash"] != request_hash:
                    raise ValueError("Task key reused with different inputs")
                if old["status"] == "completed":
                    return read(directory / old["attempt"] / "result.json")
            index = len(list(directory.glob("attempt-*"))) + 1
            attempt = directory / f"attempt-{index}"
            attempt.mkdir()
            row = {"request_hash": request_hash, "attempt": attempt.name, "status": "running"}
            write(state, row)
            write(attempt / "request.json", request)
            try:
                result = function(attempt)
                write(attempt / "result.json", result)
                row["status"] = "completed"
                return result
            except Exception as exc:
                row.update(status="failed", error=str(exc))
                raise
            finally:
                write(attempt / "status.json", row)
                write(state, row)
