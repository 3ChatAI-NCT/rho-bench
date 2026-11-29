"""Real queue/thread-pool check: scoring must start during a large dispatch."""

import json
import threading
from types import SimpleNamespace
from rho_bench.application import efficiency_batch as batch
from rho_bench.orchestration.durable_queue import DurableQueue


def test_completed_dialogues_are_drained_before_all_dialogues_dispatch(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "case.json").write_text(json.dumps({"content_hash": "fixture"}))
    rows = [
        {
            "model": {"model": "fixture"},
            "entry": {"family_id": str(i), "arm": "base", "path": "case.json", "content_hash": "fixture"},
        }
        for i in range(128)
    ]
    plan = {"rows": rows, "models": [{"model": "fixture"}]}
    (source / "plan.json").write_text(json.dumps(plan))
    state = {"started": set(), "first_review_after_dialogues": None}
    lock = threading.Lock()

    class Pipeline:
        key = staticmethod(lambda row: row["entry"]["family_id"])

        def __init__(self, source, output, cohort):
            self.queue = DurableQueue(output)
            for row in cohort["rows"]:
                key = self.key(row)
                self.queue.add(key + "/dialogue", "dialogue", row)
                self.queue.add(key + "/review", "review", row, [key + "/dialogue"])

        def execute(self, ident, kind, row):
            with lock:
                if kind == "dialogue":
                    state["started"].add(ident)
                elif state["first_review_after_dialogues"] is None:
                    state["first_review_after_dialogues"] = len(state["started"])
            return {"id": ident, "kind": kind}

    monkeypatch.setattr(batch, "Pipeline", Pipeline)
    monkeypatch.setattr(
        batch,
        "CasePackage",
        SimpleNamespace(model_validate=lambda v: SimpleNamespace(content_hash=v["content_hash"])),
    )
    monkeypatch.setattr(batch, "freeze_runtime_measurement", lambda _: {"fixture": True})
    monkeypatch.setenv("RHO_BENCH_BASE_URL", "fixture-only")
    monkeypatch.setattr(
        "sys.argv",
        [
            "efficiency_batch",
            "--source",
            str(source),
            "--plan",
            str(source / "plan.json"),
            "--output",
            str(tmp_path / "run"),
            "--workers",
            "200",
        ],
    )
    batch.main()
    assert 0 < state["first_review_after_dialogues"] < 128
    q = DurableQueue(tmp_path / "run")
    assert len(q.snapshot()) == 256 and all(j["state"] == "done" for j in q.snapshot())
    q.db.close()
