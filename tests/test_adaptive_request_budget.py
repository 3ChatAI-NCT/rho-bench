from rho_bench.orchestration.request_budget import RequestBudget


def test_rate_limit_releases_permit_and_reduces_once(tmp_path):
    budget = RequestBudget(10, tmp_path / "budget.json", adaptive=True)
    client = budget.client()(tmp_path / "calls")
    first = client.before_attempt("agent", {"model": "test"}, 0)
    client.after_attempt(first, error="HTTP 429")
    assert budget.data["limit"] == 5
    assert budget.data["active"] == 0
    assert budget.data["rate_limit_reductions"] == 1
    assert budget.cooldown_until > budget.last_reduction
    client.after_attempt(first, error="HTTP 429")
    assert budget.data["active"] == 0
    assert budget.data["limit"] == 5


def test_default_budget_unchanged(tmp_path):
    budget = RequestBudget(10, tmp_path / "budget.json")
    client = budget.client()(tmp_path / "calls")
    ticket = client.before_attempt("agent", {"model": "test"}, 0)
    client.after_attempt(ticket, error="HTTP 429")
    assert budget.data["limit"] == 10
    assert budget.data["active"] == 0


def test_real_http_429_cools_down_and_recovers(tmp_path, monkeypatch):
    import json
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    stamps = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            stamps.append(time.monotonic())
            self.send_response(429 if len(stamps) == 1 else 200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {"error": {"code": "rate_limit_exceeded"}}
                    if len(stamps) == 1
                    else {
                        "choices": [
                            {"finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}
                        ],
                        "usage": {},
                    }
                ).encode()
            )

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("RHO_BENCH_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("RHO_BENCH_API_KEY", "local-test")
    budget = RequestBudget(
        10, tmp_path / "budget.json", adaptive=True, recovery_successes=2, recovery_interval=0
    )
    client = budget.client()(tmp_path / "calls")
    try:
        assert client.call("agent", "test", [{"role": "user", "content": "hello"}])["content"] == "OK"
        assert len(stamps) == 2 and stamps[1] - stamps[0] >= 60
        assert budget.data["limit"] == 5 and budget.data["active"] == 0
        assert len(list((tmp_path / "calls").glob("*.error.json"))) == 1
        assert client.call("agent", "test", [{"role": "user", "content": "next"}])["content"] == "OK"
        assert budget.data["limit"] == 6
        assert budget.data["rate_limit_recoveries"] == 1
        assert budget.data["active"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_recovery_requires_stable_window_and_resets_on_errors(tmp_path, monkeypatch):
    import rho_bench.orchestration.request_budget as module

    clock = [1000.0]
    monkeypatch.setattr(module, "monotonic", lambda: clock[0])
    budget = RequestBudget(
        4, tmp_path / "budget.json", adaptive=True, recovery_successes=2, recovery_interval=120
    )
    client = budget.client()(tmp_path / "calls")

    def attempt(at, error=None):
        clock[0] = at
        ticket = client.before_attempt("agent", {"model": "test"}, 0)
        client.after_attempt(ticket, error=error)
        assert budget.data["active"] == 0

    attempt(1000, "HTTP 429")
    assert budget.data["limit"] == 2
    attempt(1061)
    attempt(1062)
    assert budget.data["limit"] == 2  # enough successes, not enough stable time
    attempt(1121, "HTTP 503")
    attempt(1242)
    assert budget.data["limit"] == 2  # error reset the success count
    attempt(1243)
    assert budget.data["limit"] == 3
    attempt(1244)
    attempt(1245)
    assert budget.data["limit"] == 3  # increases are spaced out
    attempt(1364)
    assert budget.data["limit"] == 4
    attempt(1485)
    attempt(1486)
    assert budget.data["limit"] == 4  # never exceeds the original ceiling
