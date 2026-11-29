"""Per-model request permits, recovery priority and measured adaptive backoff.

No start-rate throttle on a healthy endpoint. Cache hits never acquire a permit.
A caller sleeping for transport recovery holds no permit. One controller owns
this budget; a separate shared proxy enforces the physical cross-process cap.
"""

from collections import deque
from datetime import datetime, UTC
from pathlib import Path
from threading import Condition, Event
from time import monotonic
from uuid import uuid4
from rho_bench.common import write
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


class RequestBudget:
    def __init__(self, limit, path, adaptive=False, recovery_successes=50, recovery_interval=120):
        if not 1 <= limit <= 300:
            raise ValueError("Model request limit must be 1..300")
        if recovery_successes < 1 or recovery_interval < 0:
            raise ValueError("Recovery requires positive successes and nonnegative interval")
        self.path = Path(path)
        self.condition = Condition()
        self.normal = deque()
        self.recovery = deque()
        self.waiters = {}
        self.adaptive = adaptive
        self.maximum_limit = limit
        self.recovery_successes = recovery_successes
        self.recovery_interval = recovery_interval
        self.success_streak = 0
        self.last_failure = monotonic()
        self.last_increase = 0.0
        self.last_reduction = -float("inf")
        self.cooldown_until = 0.0
        self.data = dict(
            limit=limit,
            active=0,
            peak=0,
            started=0,
            finished=0,
            failed=0,
            pending=0,
            queue_wait_seconds=0.0,
            model_seconds=0.0,
            active_requests={},
            scheduler="ready-requests-recovery-first-no-default-rate-throttle",
        )

    @staticmethod
    def family(directory):
        parts = Path(directory).parts
        for marker in ("seeds", "families", "pilot", "pair-reviews"):
            if marker in parts and parts.index(marker) + 1 < len(parts):
                return parts[parts.index(marker) + 1]
        return "shared"

    def _wake_next(self):
        # Only the eligible queue head can acquire a permit. Waking hundreds of
        # other waiters creates contention without advancing another request.
        ready = self.recovery or self.normal
        if ready and self.data["active"] < self.data["limit"]:
            self.waiters[ready[0]].set()

    def acquire(self, directory, role, body, attempt):
        queued = monotonic()
        ident = uuid4().hex
        wake = Event()
        ticket = {"id": ident, "released": False}
        queue = self.recovery if attempt else self.normal
        with self.condition:
            queue.append(ident)
            self.waiters[ident] = wake
            self.data["pending"] += 1
        while True:
            with self.condition:
                now = monotonic()
                ready = self.recovery or self.normal
                if (
                    ready[0] == ident
                    and self.data["active"] < self.data["limit"]
                    and now >= self.cooldown_until
                ):
                    queue.popleft()
                    self.waiters.pop(ident)
                    ticket["started"] = monotonic()
                    row = dict(
                        directory=str(directory),
                        family=self.family(directory),
                        role=role,
                        model=body.get("model"),
                        attempt=attempt,
                        started_at=datetime.now(UTC).isoformat(),
                        queue_seconds=monotonic() - queued,
                    )
                    self.data["pending"] -= 1
                    self.data["active"] += 1
                    self.data["started"] += 1
                    self.data["peak"] = max(self.data["peak"], self.data["active"])
                    self.data["queue_wait_seconds"] += row["queue_seconds"]
                    self.data["active_requests"][ident] = row
                    write(self.path, self.data)
                    self._wake_next()
                    return ticket
                wake.clear()
                timeout = (
                    max(0.01, self.cooldown_until - now)
                    if ready[0] == ident and now < self.cooldown_until
                    else None
                )
            wake.wait(timeout=timeout)

    def release(self, ticket, usage=None, error=None):
        if ticket is None:
            return
        with self.condition:
            if ticket["released"]:
                return
            ticket["released"] = True
            now = monotonic()
            row = self.data["active_requests"].pop(ticket["id"])
            elapsed = now - ticket["started"]
            row.update(
                elapsed_seconds=elapsed, error=error, usage=usage, finished_at=datetime.now(UTC).isoformat()
            )
            write(self.path.parent / "request-timing" / f"{ticket['id']}.json", row)
            self.data["active"] -= 1
            self.data["finished"] += 1
            self.data["failed"] += int(error is not None)
            self.data["model_seconds"] += elapsed
            if error:
                self.success_streak = 0
                self.last_failure = now
            else:
                self.success_streak += 1
            if self.adaptive and error == "HTTP 429":
                if now - self.last_reduction >= 60:
                    self.data["limit"] = max(1, self.data["limit"] // 2)
                    self.last_reduction = now
                    self.cooldown_until = now + 60
                    self.data["rate_limit_reductions"] = self.data.get("rate_limit_reductions", 0) + 1
            elif (
                self.adaptive
                and not error
                and self.data["limit"] < self.maximum_limit
                and self.success_streak >= self.recovery_successes
                and now - max(self.last_failure, self.last_increase) >= self.recovery_interval
            ):
                self.data["limit"] = min(
                    self.maximum_limit, self.data["limit"] + max(1, self.data["limit"] // 4)
                )
                self.last_increase = now
                self.success_streak = 0
                self.data["rate_limit_recoveries"] = self.data.get("rate_limit_recoveries", 0) + 1
            write(self.path, self.data)
            self._wake_next()

    def client(self, base=RuntimeClient):
        budget = self

        class BudgetedClient(base):
            def __init__(self, directory, **kwargs):
                self.request_tickets = []
                super().__init__(directory, **kwargs)

            def before_attempt(self, role, body, attempt):
                ticket = budget.acquire(self.directory, role, body, attempt)
                self.request_tickets.append(ticket)
                return ticket

            def after_attempt(self, ticket, *, usage=None, error=None):
                budget.release(ticket, usage, error)

            def call(self, *args, **kwargs):
                first = len(self.request_tickets)
                try:
                    return super().call(*args, **kwargs)
                finally:
                    for ticket in self.request_tickets[first:]:
                        budget.release(ticket, error="request did not finish normally")

        return BudgetedClient
