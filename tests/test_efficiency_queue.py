import json, os, tempfile, threading, time, unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from rho_bench.common import read
from rho_bench.orchestration.durable_queue import DurableQueue
from rho_bench.orchestration.request_budget import RequestBudget


class Integration(unittest.TestCase):
    def test_real_http_concurrency_retry_and_cache(self):
        counters = {"active": 0, "peak": 0, "posts": 0, "failed": False}
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with lock:
                    counters["posts"] += 1
                    counters["active"] += 1
                    counters["peak"] = max(counters["peak"], counters["active"])
                    fail = body["messages"][0]["content"] == "recover" and not counters["failed"]
                    if fail:
                        counters["failed"] = True
                time.sleep(0.05)
                value = (
                    {"error": {"code": "overloaded"}}
                    if fail
                    else {
                        "choices": [
                            {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
                        ],
                        "usage": {},
                    }
                )
                self.send_response(503 if fail else 200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())
                with lock:
                    counters["active"] -= 1

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        saved = {k: os.environ.get(k) for k in ("RHO_BENCH_BASE_URL", "RHO_BENCH_API_KEY")}
        os.environ["RHO_BENCH_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
        os.environ["RHO_BENCH_API_KEY"] = "test-local-only"
        try:
            with tempfile.TemporaryDirectory() as d:
                root = Path(d)
                budget = RequestBudget(4, root / "status.json", adaptive=True)
                client = budget.client()

                def call(i):
                    c = client(root / str(i))
                    c.transport_attempts = 3
                    c.recovery_cooldown_seconds = 0.02
                    return c.call(
                        "test", "local", [{"role": "user", "content": "recover" if i == 0 else str(i)}]
                    )

                started = time.monotonic()
                with ThreadPoolExecutor(max_workers=8) as pool:
                    list(pool.map(call, range(8)))
                self.assertLess(
                    time.monotonic() - started, 2, "healthy requests must not have 1/sec throttle"
                )
                self.assertGreaterEqual(counters["peak"], 3)
                self.assertLessEqual(counters["peak"], 4)
                self.assertEqual(counters["posts"], 9)
                call(0)
                self.assertEqual(counters["posts"], 9, "successful response must be reused")
                self.assertEqual(budget.data["active"], 0)
                self.assertEqual(budget.data["failed"], 1)
                timings = [read(p) for p in (root / "request-timing").glob("*.json")]
                self.assertEqual(len(timings), 9)
                self.assertTrue(any(r["attempt"] == 1 for r in timings))
        finally:
            server.shutdown()
            server.server_close()
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_transport_budget_persists_across_fresh_client(self):
        count = [0]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                count[0] += 1
                self.send_response(504)
                self.end_headers()
                self.wfile.write(b'{"error":{"code":"overloaded"}}')

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        saved = {k: os.environ.get(k) for k in ("RHO_BENCH_BASE_URL", "RHO_BENCH_API_KEY")}
        os.environ["RHO_BENCH_BASE_URL"] = f"http://127.0.0.1:{server.server_port}"
        os.environ["RHO_BENCH_API_KEY"] = "local-fixture"
        try:
            with tempfile.TemporaryDirectory() as d:
                budget = RequestBudget(2, Path(d) / "status.json")
                factory = budget.client()
                for _ in range(2):
                    c = factory(Path(d) / "calls")
                    c.transport_attempts = 3
                    c.recovery_cooldown_seconds = 0.01
                    with self.assertRaises(RuntimeError):
                        c.call("test", "local", [{"role": "user", "content": "original failed request"}])
                self.assertEqual(count[0], 3, "fresh client must not reset exhausted request attempts")
                self.assertEqual(budget.data["active"], 0)
                self.assertEqual(len(list((Path(d) / "calls").glob("*.error.json"))), 3)
        finally:
            server.shutdown()
            server.server_close()
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_durable_dependency_failure_and_restart(self):
        with tempfile.TemporaryDirectory() as d:
            q = DurableQueue(d)
            q.add("a", "dialogue", {})
            q.add("b", "business", {}, ["a"])
            q.add("c", "measurement", {}, ["a"])
            q.add("d", "final", {}, ["b", "c"])
            self.assertEqual(q.claim()[0], "a")
            self.assertIsNone(q.claim())
            q.finish("a", {"ok": 1})
            self.assertEqual(q.claim()[0], "b")
            self.assertEqual(q.claim()[0], "c")
            q.finish("b", error="bounded error")
            q.db.close()
            q = DurableQueue(d)
            self.assertEqual(q.claim()[0], "c")
            q.finish("c", {"ok": 2})
            self.assertEqual(q.claim()[0], "d")
            q.finish("d", {"incomplete": True})
            self.assertEqual([x["state"] for x in q.snapshot()], ["done", "failed", "done", "done"])
            self.assertEqual(read(q.receipt("a")), {"ok": 1})
            with self.assertRaises(ValueError):
                q.add("a", "dialogue", {"changed": 1})
            with self.assertRaises(ValueError):
                q.finish("a", {"changed": 1})
            q.db.close()


if __name__ == "__main__":
    unittest.main()
