"""Durable elapsed-time budgets shared by a family and its recovery attempts."""

import time
from pathlib import Path
from rho_bench.common import read, write


class FamilyBudgetExceeded(TimeoutError):
    pass


def initialize(directory, seconds=7200, stage_seconds=1200, source=None, deadline=None):
    if seconds <= 0 or stage_seconds <= 0:
        raise ValueError("Family and stage budgets must be positive")
    path = Path(directory) / "execution-budget.json"
    if source is not None and (Path(source) / "execution-budget.json").exists():
        budget = read(Path(source) / "execution-budget.json")
    else:
        now = time.time()
        budget = {
            "version": 1,
            "started_epoch": now,
            "deadline_epoch": deadline if deadline is not None else now + seconds,
            "family_seconds": seconds,
            "stage_seconds": stage_seconds,
        }
    if path.exists() and read(path) != budget:
        raise ValueError("Cannot reset an existing family budget")
    write(path, budget)
    remaining(budget)
    return budget


def remaining(budget):
    seconds = budget["deadline_epoch"] - time.time()
    if seconds <= 0:
        raise FamilyBudgetExceeded("Family elapsed-time budget exhausted; checkpoints preserved")
    return seconds


def stage_limit(directory, default=1800):
    directory = Path(directory).resolve()
    for parent in (directory, *directory.parents):
        path = parent / "execution-budget.json"
        if path.exists():
            # Review has a separate worker/budget; generation deadlines do not apply.
            if (parent / "generation-complete.json").exists():
                return default
            budget = read(path)
            return min(default, budget["stage_seconds"], remaining(budget))
    return default
