import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from rho_bench.contracts.assessment import SimulationAudit
from rho_bench.infrastructure.models.client import Client


def test_strict_format_preserves_semantic_validation_and_other_roles(tmp_path, monkeypatch):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            value = {
                "status": "valid",
                "reason": "checked",
                "evidence_ids": ["wrong" if len(requests) == 1 else "E0001"],
            }
            self.send_response(200)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": json.dumps(value)},
                            }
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

    def validate(value):
        if value["evidence_ids"] != ["E0001"]:
            raise ValueError("Evidence must come from the supplied trajectory")

    try:
        client = Client(tmp_path)
        client.strict_json_roles = {"customer-response-review"}
        result = client.structured(
            "customer-response-review", "test", "Review", {}, SimulationAudit, validate
        )
        assert result["evidence_ids"] == ["E0001"]
        assert len(requests) == 2
        assert all(r["response_format"]["json_schema"]["strict"] for r in requests)
        assert requests[0]["response_format"]["json_schema"]["schema"] == SimulationAudit.model_json_schema()
        client.structured("other-review", "test", "Review", {}, SimulationAudit)
        assert requests[-1]["response_format"] == {"type": "json_object"}
        assert len(list(tmp_path.glob("*validation-error.json"))) == 1
    finally:
        server.shutdown()
        server.server_close()
