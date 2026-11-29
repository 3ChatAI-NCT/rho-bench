"""Loopback-only report API over registered batches and source documents."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
import mistune
from rho_bench.application.reporting import direct as direct_views
from rho_bench.planning.materials.sources import document, load_sources, source_catalog
from rho_bench.infrastructure.paths import BATCHES, SOURCES, WEB, safe_id
from rho_bench.application import experiments as experiment_views


def make_server(port=8771, batches=BATCHES, experiments=experiment_views.EXPERIMENTS):
    render = mistune.create_markdown(escape=True, plugins=["table"])

    class Handler(BaseHTTPRequestHandler):
        def reply(self, value, status=200, content_type="application/json; charset=utf-8"):
            body = (
                json.dumps(value, ensure_ascii=False).encode()
                if content_type.startswith("application/json")
                else value
            )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; script-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                return self.reply({"error": "Local host required"}, 403)
            parsed = urlparse(self.path)
            parts = parsed.path.strip("/").split("/")
            try:
                static = {
                    "/": ("index.html", "text/html"),
                    "/index.html": ("index.html", "text/html"),
                    "/app.js": ("app.js", "text/javascript"),
                    "/pipeline.js": ("pipeline.js", "text/javascript"),
                    "/measurement-report.js": ("measurement-report.js", "text/javascript"),
                    "/mermaid.tiny.js": ("vendor/mermaid.tiny.js", "text/javascript"),
                    "/style.css": ("style.css", "text/css"),
                }
                static.update(
                    {
                        "/experiments": ("experiments.html", "text/html"),
                        "/experiments.js": ("experiments.js", "text/javascript"),
                        "/experiments.css": ("experiments.css", "text/css"),
                    }
                )
                if parsed.path in static:
                    filename, mime = static[parsed.path]
                    return self.reply((WEB / filename).read_bytes(), content_type=mime + "; charset=utf-8")
                if parsed.path == "/api/experiments":
                    return self.reply({"families": experiment_views.catalog(experiments)})
                if parsed.path == "/api/experiment":
                    q = parse_qs(parsed.query)
                    return self.reply(
                        experiment_views.detail(q["id"][0], q.get("run", [None])[0], experiments)
                    )
                if parsed.path == "/api/experiment-trace":
                    q = parse_qs(parsed.query)
                    return self.reply(
                        experiment_views.trace(
                            q["id"][0],
                            q["run"][0],
                            q["variant"][0],
                            int(q.get("repeat", ["1"])[0]),
                            experiments,
                        )
                    )
                if parsed.path == "/api/production":
                    return self.reply(
                        {
                            "direct_runs": direct_views.catalog(batches),
                            "sources": source_catalog(),
                        }
                    )
                if parsed.path == "/api/production-trace":
                    q = parse_qs(parsed.query)
                    return self.reply(direct_views.case_trace(q["run"][0], q["case"][0], batches))
                if parsed.path == "/api/production-direct":
                    q = parse_qs(parsed.query)
                    if "file" in q:
                        value = direct_views.artifact(q["run"][0], q["file"][0], batches)
                        value["html"] = render(value["content"]) if value["markdown"] else None
                        return self.reply(value)
                    return self.reply(direct_views.detail(q["run"][0], batches))
                if parsed.path in {"/api/source-document", "/api/source-original"}:
                    q = parse_qs(parsed.query)
                    source_id, doc_id = safe_id(q["source"][0]), safe_id(q["document"][0])
                    row = document(source_id, doc_id)
                    if parsed.path == "/api/source-original":
                        mime = {
                            ".pdf": "application/pdf",
                            ".md": "text/plain; charset=utf-8",
                            ".txt": "text/plain; charset=utf-8",
                            ".json": "application/json; charset=utf-8",
                        }
                        # reply normally serializes JSON; original JSON is deliberately plain text.
                        typ = mime.get(row["format"], "application/octet-stream")
                        if row["format"] == ".json":
                            typ = "text/plain; charset=utf-8"
                        return self.reply(
                            (SOURCES / source_id / row["original"]).read_bytes(), content_type=typ
                        )
                    content = "\n\n".join(b["text"] for b in row["blocks"])
                    return self.reply({**row, "content": content, "html": render(content)})
                if len(parts) == 3 and parts[:2] == ["api", "production-sources"]:
                    return self.reply(load_sources(safe_id(parts[2])))
                self.reply({"error": "Not found"}, 404)
            except (ValueError, KeyError, FileNotFoundError) as exc:
                self.reply({"error": str(exc)}, 404)

        def log_message(self, fmt, *args):
            print(f"HTTP {fmt % args}", flush=True)

        def do_POST(self):
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if (
                self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
                or self.headers.get("Origin") not in (None, origin)
                or self.headers.get("Content-Type", "").split(";")[0] != "application/json"
            ):
                return self.reply({"error": "Local JSON request required"}, 403)
            try:
                if self.path != "/api/experiment-run":
                    return self.reply({"error": "Not found"}, 404)
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 20000:
                    return self.reply({"error": "Invalid request length"}, 400)
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError("Expected a JSON object")
                return self.reply(experiment_views.start_run(payload["family_id"], payload, experiments), 202)
            except FileExistsError:
                self.reply({"error": "This run already exists; use a new run ID"}, 409)
            except (ValueError, KeyError, FileNotFoundError, TypeError) as exc:
                self.reply({"error": str(exc)}, 400)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server


def serve(port=8771):
    server = make_server(port)
    print(f"ρ-bench: http://127.0.0.1:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
