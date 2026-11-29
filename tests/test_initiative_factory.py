import pytest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import sleep

from test_modular_pipeline import package  # noqa: F401
from test_initiative_pipeline import initiative  # noqa: F401
from test_variant_author import AuthorTransport, source_plan  # noqa: F401
from rho_bench.application.initiative_factory import CallBudget, factory
from rho_bench.application.initiative_closure import close_measurements
from rho_bench.application.initiative import run_many
from rho_bench.common import read, write, digest


def test_global_request_budget_bounds_calls_and_releases_after_failure(tmp_path):
    class Transport:
        def __init__(self, *args, **kwargs):
            pass

        def call(self, n):
            sleep(0.01)
            if n == 4:
                raise RuntimeError("transport failure")
            return n

    budget = CallBudget(3, tmp_path / "budget.json")
    client = budget.client(Transport)

    def call(n):
        try:
            return client(tmp_path / str(n)).call(n)
        except RuntimeError:
            return "failed"

    with ThreadPoolExecutor(max_workers=15) as pool:
        results = list(pool.map(call, range(15)))
    assert len(results) == 15 and results[4] == "failed"
    assert budget.data["peak"] == 3 and budget.data["active"] == 0
    assert budget.data["finished"] == 15 and budget.data["failed"] == 1


def test_factory_runs_all_phases_and_resumes_without_model_calls(source_batch, tmp_path):
    result = factory(source_batch, tmp_path / "factory", 2, 3, 3, AuthorTransport)
    item = result["families"]["INI-test"]
    assert item["generation_status"] == "ready"
    assert item["review_status"] == "accepted"
    assert set(item["timings"]) == {"generate", "run", "review", "measurement_closure"}
    count = len(AuthorTransport.calls)
    again = factory(source_batch, tmp_path / "factory", 2, 3, 3, AuthorTransport)
    assert len(AuthorTransport.calls) == count
    assert again["families"]["INI-test"]["run_id"] == item["run_id"]


def test_automatic_scoring_repair_keeps_episodes_and_original_scores(initiative, tmp_path):
    suite = read(initiative / "suite.json")
    run = run_many([initiative], run_id="repair-test", workers=3, client_factory=AuthorTransport)[0]
    originals = {
        Path(r["runtime_directory"]) / "episode.json": (
            Path(r["runtime_directory"]) / "episode.json"
        ).read_bytes()
        for r in run["rows"]
    }
    review = {
        "status": "needs_revision",
        "summary": "One scorer defect",
        "blocking_issues": ["scoring"],
        "suite_hash": suite["content_hash"],
        "run_hash": digest(run),
        "variants": [
            {
                "arm": r["arm"],
                "status": "invalid" if n == 0 else "valid",
                "attribution": ["capability_judge"] if n == 0 else ["agent"],
                "evidence_ids": ["E0002"],
                "reason": "Recheck evidence",
            }
            for n, r in enumerate(run["rows"])
        ],
    }
    path = initiative / "runs/repair-test/review-1/review.json"
    write(path, review)
    result = close_measurements(initiative, "repair-test", path, AuthorTransport, workers=3)
    assert result["repaired_conditions"] == 1
    assert read(result["review_path"])["status"] == "accepted"
    assert all(p.read_bytes() == before for p, before in originals.items())
    assert read(initiative / "runs/repair-test/run.json") == run
    calls = len(AuthorTransport.calls)
    assert close_measurements(initiative, "repair-test", path, AuthorTransport, workers=3) == result
    assert len(AuthorTransport.calls) == calls


def test_report_uses_current_bound_measurements_and_keeps_denominators(source_batch, tmp_path, monkeypatch):
    from rho_bench.application.reporting import initiative_factory as reporting

    factory(source_batch, tmp_path / "factory-report", 1, 3, 3, AuthorTransport)
    monkeypatch.setattr(
        reporting,
        "review_pair",
        lambda *a, **k: {"status": "unknown", "reason": "Pair measurement unavailable"},
    )
    data = reporting.build(
        tmp_path / "factory-report/batch.json", tmp_path / "web", client_factory=AuthorTransport
    )
    assert data["stats"]["families"] == 1 and data["stats"]["completed"] == 4
    assert data["stats"]["usable"] == 4 and data["stats"]["valid_formation_pairs"] == 0
    assert data["metrics"]["situated_goal_formation"]["denominator"] == 0
    assert data["metrics"]["situated_goal_formation"]["not_applicable"] == 4
    assert "完整客户首次发言" in (tmp_path / "web/factory-report.html").read_text()


def test_failed_generation_replans_once_without_exposing_runtime_scores(source_batch, tmp_path):
    AuthorTransport.reject_review = 3
    result = factory(source_batch, tmp_path / "replanned-factory", 1, 2, 3, AuthorTransport)
    item = result["families"]["INI-test"]
    assert item["generation_status"] == "ready" and item["review_status"] == "accepted"
    assert item["initial_generation"]["generation_status"] == "needs_attention"
    assert item["generation_replan"]["identity"]["cycles"] == 1
    plans = [
        p
        for role, _, p in AuthorTransport.calls
        if role == "coverage-fit" and p.get("production_failure_review")
    ]
    assert len(plans) == 1 and plans[0]["production_failure_review"]["reviews"]
    assert "not for author" not in str(plans)
    assert not list(
        (tmp_path / "replanned-factory/families/INI-test/scale").glob("**/attempt-*/suite/runs/*")
    )


def test_global_queue_round_robins_waiting_families(tmp_path):
    from time import monotonic

    served = []

    class Transport:
        def __init__(self, *a, **k):
            pass

        def call(self, label):
            served.append(label)
            return label

    budget = CallBudget(1, tmp_path / "fair.json")
    Client = budget.client(Transport)
    budget.enter("blocker")
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [pool.submit(Client(tmp_path / "families/A" / str(i)).call, "A") for i in range(6)]
        deadline = monotonic() + 3
        while budget.data["pending"] < 6 and monotonic() < deadline:
            sleep(0.005)
        jobs.append(pool.submit(Client(tmp_path / "families/B/call").call, "B"))
        while budget.data["pending"] < 7 and monotonic() < deadline:
            sleep(0.005)
        assert budget.data["pending"] == 7
        budget.leave(0, False)
        assert all(j.result() in ("A", "B") for j in jobs)
    assert served[:2] == ["A", "B"]
    assert budget.data["peak"] == 1 and budget.data["active"] == 0


def test_ready_variants_have_no_three_per_family_quota(source_batch, tmp_path, monkeypatch):
    import rho_bench.application.initiative_scale as scaling

    original = scaling.run_many
    observed = []

    def capture(*args, **kwargs):
        observed.append(kwargs["workers"])
        return original(*args, **kwargs)

    monkeypatch.setattr(scaling, "run_many", capture)
    result = factory(
        source_batch,
        tmp_path / "global-ready",
        family_workers=1,
        max_model_calls=10,
        client_factory=AuthorTransport,
    )
    assert result["families"]["INI-test"]["runtime_status"] == "completed"
    assert observed == [4]  # Every one of this fixture's four selected variants is ready.
    assert read(tmp_path / "global-ready/context.json")["condition_workers"] is None


# Copied from a test module that covered removed experiment code.
@pytest.fixture
def source_batch(source_plan, tmp_path):  # noqa: F811
    source, _ = source_plan
    path = tmp_path / "source-batch.json"
    write(
        path,
        {"families": {"INI-test": {"suite": str(source), "status": "completed", "score": "not for author"}}},
    )
    return path
