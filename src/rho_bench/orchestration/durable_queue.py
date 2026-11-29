"""Single-owner, durable dependency queue with immutable success receipts.

The controller flock, held for its whole lifetime, is the lease. Restart only
requeues interrupted stages; handlers must verify durable evidence before use.
Errors never implicitly become successes, and unrelated dependencies continue.
"""

import json
import sqlite3
import threading
import time
from pathlib import Path
from rho_bench.common import digest, read, write


class DurableQueue:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.root / "queue.sqlite", check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT, payload TEXT, deps TEXT, state TEXT, started REAL, finished REAL, error TEXT, priority INTEGER DEFAULT 0)"
        )
        self.db.execute("CREATE TABLE IF NOT EXISTS events (id TEXT, time REAL, state TEXT, detail TEXT)")
        # Called only while the process-wide controller lock is held.
        interrupted = list(self.db.execute("SELECT id FROM jobs WHERE state='running'"))
        for (ident,) in interrupted:
            self.db.execute("UPDATE jobs SET state='pending',priority=1 WHERE id=?", (ident,))
            self.db.execute(
                "INSERT INTO events VALUES (?,?,?,?)",
                (ident, time.time(), "owner_recovered", "Verify checkpoint before executing"),
            )
        self.db.commit()

    def add(self, ident, kind, payload, deps=()):
        encoded = json.dumps(payload, sort_keys=True)
        dependencies = json.dumps(list(deps))
        with self.lock:
            old = self.db.execute("SELECT kind,payload,deps FROM jobs WHERE id=?", (ident,)).fetchone()
            if old and old != (kind, encoded, dependencies):
                raise ValueError("Job identity changed")
            self.db.execute(
                "INSERT OR IGNORE INTO jobs(id,kind,payload,deps,state) VALUES (?,?,?,?,'pending')",
                (ident, kind, encoded, dependencies),
            )
            self.db.commit()

    def claim(self):
        batch = self.claim_many(1)
        return batch[0] if batch else None

    def claim_many(self, limit):
        """Bounded atomic dispatch; one state scan/commit per batch, same priority."""
        if limit < 1:
            return []
        with self.lock:
            states = dict(self.db.execute("SELECT id,state FROM jobs"))
            ready = []
            for ident, kind, payload, deps in self.db.execute(
                "SELECT id,kind,payload,deps FROM jobs WHERE state='pending' ORDER BY priority DESC,rowid"
            ):
                if all(states.get(d) in ("done", "failed") for d in json.loads(deps)):
                    ready.append((ident, kind, json.loads(payload)))
                    if len(ready) >= limit:
                        break
            if ready:
                now = time.time()
                self.db.executemany(
                    "UPDATE jobs SET state='running',started=?,finished=NULL WHERE id=?",
                    [(now, r[0]) for r in ready],
                )
                self.db.executemany(
                    "INSERT INTO events VALUES (?,?,?,?)", [(r[0], now, "running", None) for r in ready]
                )
                self.db.commit()
            return ready

    def receipt(self, ident):
        return self.root / "receipts" / (digest(ident) + ".json")

    def finish(self, ident, value=None, error=None):
        with self.lock:
            if error is None:
                p = self.receipt(ident)
                if p.exists() and read(p) != value:
                    raise ValueError("Immutable stage result changed")
                if not p.exists():
                    write(p, value)
            state = "failed" if error is not None else "done"
            now = time.time()
            self.db.execute(
                "UPDATE jobs SET state=?,finished=?,error=? WHERE id=?", (state, now, error, ident)
            )
            self.db.execute("INSERT INTO events VALUES (?,?,?,?)", (ident, now, state, error))
            self.db.commit()

    def retry(self, ident, error, diagnosis):
        """Exactly one diagnosed stage repair, before unrelated ready work."""
        with self.lock:
            count = self.db.execute(
                "SELECT COUNT(*) FROM events WHERE id=? AND state='repair_queued'", (ident,)
            ).fetchone()[0]
            if count:
                raise ValueError("One bounded stage repair already queued")
            self.db.execute(
                "UPDATE jobs SET state='pending',priority=1,error=? WHERE id=? AND state='running'",
                (error, ident),
            )
            self.db.execute(
                "INSERT INTO events VALUES (?,?,?,?)",
                (ident, time.time(), "repair_queued", json.dumps(diagnosis, ensure_ascii=False)),
            )
            self.db.commit()

    def snapshot(self):
        with self.lock:
            return [
                dict(zip(("id", "kind", "state", "started", "finished", "error"), r))
                for r in self.db.execute("SELECT id,kind,state,started,finished,error FROM jobs")
            ]
