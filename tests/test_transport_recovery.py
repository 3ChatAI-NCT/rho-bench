import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from rho_bench.infrastructure.models.client import Client


def test_http_recovery_preserves_request_and_cache(tmp_path, monkeypatch):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(503 if len(requests) < 4 else 200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {"error": {"code": "service_unavailable"}}
                    if len(requests) < 4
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
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("RHO_BENCH_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("RHO_BENCH_API_KEY", "local-test")
    try:
        client = Client(tmp_path)
        client.transport_attempts = 6
        monkeypatch.setattr(client, "retry_delay", lambda attempt: 0)
        assert client.call("agent", "test", [{"role": "user", "content": "hello"}])["content"] == "OK"
        assert len(requests) == 4 and len(set(requests)) == 1
        assert len(list(tmp_path.glob("*.error.json"))) == 3
        assert len(list(tmp_path.glob("*.retry.json"))) == 3
        assert (
            Client(tmp_path).call("agent", "test", [{"role": "user", "content": "hello"}])["content"] == "OK"
        )
        assert len(requests) == 4
    finally:
        server.shutdown()
        server.server_close()


def test_retry_policy_bounded(tmp_path):
    c = Client(tmp_path)
    c.transport_attempts = 6
    assert 15 <= c.retry_delay(0) <= 20
    assert 90 <= c.retry_delay(4) <= 95
    assert not c.should_retry(400, {"error": {"message": "invalid arguments"}})
    c.transport_attempts = 7
    with pytest.raises(ValueError, match="between 1 and 6"):
        c.call("agent", "test", [])
