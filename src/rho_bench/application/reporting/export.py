"""Export a settled current batch as one network-free HTML report."""

from pathlib import Path
from urllib.parse import urlencode, urlsplit, parse_qsl
import argparse
import base64
import gzip
import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
import mistune

from rho_bench.common import ROOT, read, write
from rho_bench.application.reporting.measurement import detail
from rho_bench.infrastructure.paths import BATCHES, WEB


def key(path):
    p = urlsplit(path)
    return p.path + ("?" + urlencode(sorted(parse_qsl(p.query))) if p.query else "")


def js(text):
    return re.sub(r"</script", r"<\\/script", text, flags=re.I)


def export(batch, output, start="materials"):
    directory = BATCHES / batch
    manifest = read(directory / "run.json")
    if manifest.get("report_state") != "settled":
        raise ValueError("Wait for settled evidence before exporting")
    report = detail(directory, manifest)
    api = {
        key("/api/production-direct?" + urlencode({"run": batch})): report,
        "/api/production": {
            "direct_runs": [
                {
                    "id": batch,
                    "execution_mode": manifest["execution_mode"],
                    "complete": manifest["full_pipeline_complete"],
                    "report_state": "settled",
                }
            ],
            "sources": [],
        },
    }
    render = mistune.create_markdown(escape=True, plugins=["table"])
    for f in report["files"]:
        p = ROOT / f["key"]
        content = p.read_text()
        md = p.suffix == ".md"
        api[key("/api/production-direct?" + urlencode({"run": batch, "file": f["key"]}))] = {
            "name": p.name,
            "key": f["key"],
            "content": content,
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "markdown": md,
            "html": render(content) if md else None,
        }
    for c in report["cases"]:
        api[key("/api/production-trace?" + urlencode({"run": batch, "case": c["id"]}))] = {
            "format": "seed-measurement-trace-1",
            "run_id": batch,
            "case_id": c["id"],
        }
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    meta = {
        "batch": batch,
        "exported_at": now.isoformat(),
        "cases": len(report["cases"]),
        "validation": report["validation"],
        "start": start,
        "mode": "offline-read-only",
        "complete": manifest["full_pipeline_complete"],
    }
    data = json.dumps(
        {"api": api, "binary": {}, "meta": meta}, ensure_ascii=False, separators=(",", ":")
    ).encode()
    payload = base64.b64encode(gzip.compress(data, compresslevel=9, mtime=0)).decode()
    boot = (
        (Path(__file__).with_name("offline_boot.js"))
        .read_text()
        .replace("__BATCH_JSON__", json.dumps(batch))
        .replace("__PAYLOAD__", payload)
    )
    boot = boot.replace(
        "location.hash = '#production-direct/' + OFFLINE_BATCH;",
        "location.hash = '#production-direct/' + OFFLINE_BATCH + " + json.dumps("/" + start) + ";",
    )
    shell = (WEB / "index.html").read_text()
    shell = shell.replace(
        "<title>ρ-bench · 生产与评测</title>", f"<title>ρ-bench · {len(report['cases'])} 题生产与评测</title>"
    )
    shell = shell.replace(
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'\">",
    )
    shell = shell.replace(
        '<link rel="stylesheet" href="/style.css">', "<style>" + (WEB / "style.css").read_text() + "</style>"
    )
    nav = "".join(
        f'<a href="#production-direct/{batch}/{k}">{v}</a>'
        for k, v in [
            ("materials", "1 · 场景材料"),
            ("world", "2 · 有向状态机"),
            ("blueprint", "3 · 蓝图与偏好"),
            ("production", "4 · 题目生产"),
            ("collection", "5 · 本批题集"),
            ("runtime", "6 · 运行与评测"),
        ]
    )
    nav += f'<a href="#personas/{batch}">Persona · 客户类型</a>'
    shell = re.sub(r'<nav id="nav">.*?</nav>', '<nav id="nav">' + nav + "</nav>", shell, flags=re.S)
    shell = shell.replace('href="#"', 'href="#production-direct/' + batch + '"', 1).replace(
        "<strong>rho_bench</strong>", "<strong>ρ-bench</strong>"
    )
    shell = re.sub(
        r'<div class="side-foot">.*?</div>',
        '<div class="side-foot"><small id="conn">离线报告 · 无需服务</small></div>',
        shell,
        flags=re.S,
    )
    shell = shell.replace(">刷新</button>", ">重置当前视图</button>")
    shell = shell.replace(
        '<script src="/mermaid.tiny.js"></script>',
        "<script>" + js(boot) + '</script><script src="/mermaid.tiny.js"></script>',
    )

    def inline(match):
        name = match.group(1)
        p = WEB / ("vendor/" + name if name == "mermaid.tiny.js" else name)
        source = p.read_text()
        if name == "app.js":
            source = source.replace(
                "$('#conn').textContent = '本地实时数据'", "$('#conn').textContent = '离线快照 · 无需服务'"
            )
        return "<script>" + js(source) + "</script>"

    shell = re.sub(r'<script src="/([^"]+)"></script>', inline, shell)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(shell)
    write(
        output.with_suffix(".manifest.json"),
        {
            **meta,
            "bytes": output.stat().st_size,
            "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
            "uncompressed_evidence_bytes": len(data),
        },
    )
    return output
