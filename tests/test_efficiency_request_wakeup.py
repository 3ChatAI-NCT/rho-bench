import time
from concurrent.futures import ThreadPoolExecutor
from rho_bench.common import read
from rho_bench.orchestration.request_budget import RequestBudget


def test_queued_recovery_precedes_normal_and_no_waiter_is_lost(tmp_path):
    budget = RequestBudget(1, tmp_path / "status.json")
    first = budget.acquire(tmp_path / "first", "test", {"model": "fixture"}, 0)
    order = []

    def call(i, attempt=0):
        t = budget.acquire(tmp_path / str(i), "test", {"model": "fixture"}, attempt)
        order.append(i)
        budget.release(t)

    def pending(n):
        deadline = time.monotonic() + 5
        while budget.data["pending"] < n and time.monotonic() < deadline:
            time.sleep(0.001)
        assert budget.data["pending"] == n

    with ThreadPoolExecutor(max_workers=33) as pool:
        normal = [pool.submit(call, i) for i in range(32)]
        pending(32)
        repair = pool.submit(call, "recovery", 1)
        pending(33)
        budget.release(first)
        for f in [repair, *normal]:
            f.result(timeout=5)
    assert order[0] == "recovery" and len(order) == 33
    assert budget.data["peak"] == 1 and budget.data["active"] == budget.data["pending"] == 0
    assert len(list((tmp_path / "request-timing").glob("*.json"))) == 34
    assert read(tmp_path / "status.json")["finished"] == 34
