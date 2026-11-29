"""Share a provider/model's overload window between evaluation workers."""

import fcntl
import time
from datetime import UTC
from email.utils import parsedate_to_datetime

from rho_bench.common import digest, read, write


def retry_after(header, now):
    if header is None:
        return 0
    try:
        return max(0, int(header))
    except (TypeError, ValueError):
        try:
            date = parsedate_to_datetime(header)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            return max(0, date.timestamp() - now)
        except (TypeError, ValueError, OverflowError):
            return 0


class ProviderCooldown:
    def __init__(self, root, endpoint, model):
        self.path = root / (digest([endpoint, model]) + ".json")

    def wait(self):
        while self.path.exists():
            remaining = read(self.path)["until"] - time.time()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 30))

    def record(self, delay):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            until = time.time() + delay
            if self.path.exists() and read(self.path)["until"] >= until:
                return
            write(self.path, {"until": until})
