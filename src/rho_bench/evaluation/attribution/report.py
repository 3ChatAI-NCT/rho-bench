"""Collect attribution records and render one self-contained, drill-down HTML report."""

import json
from collections import Counter
from pathlib import Path

import yaml

from rho_bench.common import read
from rho_bench.evaluation.attribution.taxonomy import load

TEMPLATE = Path(__file__).resolve().parents[2] / "application" / "attribution_report.html"
CONFIDENCE = {"高": 0, "中": 1, "低": 2}


def collect(roots):
    """Every attribution.json below the given directories; the run id is its path relative to its root."""
    records = []
    for root in map(Path, roots):
        for path in sorted(root.rglob("attribution.json")):
            records.append({**read(path), "run_id": str(path.parent.relative_to(root)) or root.name})
    if not records:
        raise ValueError("No attribution.json found")
    if len({r["scene"] for r in records}) != 1:
        raise ValueError("A report covers one scene")
    return records


def summarize(records, taxonomy):
    failed = [r for r in records if r["status"] == "fail"]
    subs = Counter(r["label"]["sub"] for r in failed)
    classes = [
        {
            "code": c.code,
            "name": c.name,
            "meaning": c.meaning,
            "count": sum(subs[s.code] for s in c.subclasses),
            "subclasses": [
                {"code": s.code, "name": s.name, "meaning": s.meaning, "count": subs[s.code]}
                for s in c.subclasses
                if subs[s.code]
            ],
        }
        for c in taxonomy.classes
    ]
    variants, models = {}, {}
    for r in records:
        empty = {"runs": 0, "passed": 0, "failed": 0, "classes": Counter()}
        row = variants.setdefault(r.get("variant") or "—", empty)
        row["runs"] += 1
        row["passed"] += r["status"] == "pass"
        if r["status"] == "fail":
            row["failed"] += 1
            row["classes"][r["label"]["class"]] += 1
        agent = models.setdefault(
            r.get("model_roles", {}).get("agent") or "—",
            {"runs": 0, "unjudged": 0, "passed": 0, "previous_passed": 0},
        )
        agent["runs"] += 1
        agent["unjudged"] += r["status"] == "unjudged"
        agent["passed"] += r["status"] == "pass"
        agent["previous_passed"] += r.get("previous_result") == "pass"
    shared = sorted({role for r in records for role in r.get("model_roles", {}).get("shared_with_agent", [])})
    versions = sorted({r["evaluator_version"] for r in records if r.get("evaluator_version")})
    passed = sum(r["status"] == "pass" for r in records)
    return {
        "runs": len(records),
        "failed": len(failed),
        "passed": passed,
        "unjudged": sum(r["status"] == "unjudged" for r in records),
        "models": models,
        "classes": sorted(classes, key=lambda c: -c["count"]),
        "variants": {k: {**v, "classes": dict(v["classes"])} for k, v in variants.items()},
        "directions": dict(Counter(r["label"]["direction"] for r in failed)),
        "roles_shared_with_agent": shared,
        "evaluator_versions": versions,
    }


def key_events(evidence, label):
    """Cited events plus the customer message just before each agent or tool event."""
    events, cited, keep = evidence["events"], {label["first_event"], *label["evidence"]}, set()
    for i, e in enumerate(events):
        if e["id"] in cited:
            keep.add(i)
            prior = next((j for j in range(i - 1, -1, -1) if events[j]["who"] == "customer"), None)
            if e["who"] != "customer" and prior is not None:
                keep.add(prior)
    return [events[i]["id"] for i in sorted(keep)]


def default_conclusions(summary, records):
    """Plain findings from the three largest subclasses and one high-confidence example per class."""
    n = summary["failed"] or 1
    subs = sorted(((s, c) for c in summary["classes"] for s in c["subclasses"]), key=lambda x: -x[0]["count"])
    findings = [
        f"{c['name']} · {s['name']}：{s['count']} 次（{s['count'] / n:.1%}）。{s['meaning']}。"
        for s, c in subs[:3]
    ]
    featured = []
    for c in summary["classes"]:
        rows = [r for r in records if r["status"] == "fail" and r["label"]["class"] == c["code"]]
        if rows:
            best = min(rows, key=lambda r: (CONFIDENCE[r["label"]["confidence"]], r["run_id"]))
            featured.append(best["run_id"])
    return {"findings": findings, "featured": featured}


def render(roots, output, title=None, conclusions=None):
    records = collect(roots)
    taxonomy, notes = load(records[0]["scene"])
    summary = summarize(records, taxonomy)
    written = yaml.safe_load(Path(conclusions).read_text()) if conclusions else {}
    runs = []
    for r in records:
        row = {k: r.get(k) for k in ("run_id", "case_id", "title", "variant", "status")}
        if r["status"] == "fail":
            e = r["evidence"]
            row.update(
                label=r["label"],
                key_events=key_events(e, r["label"]),
                expected=e["expected_outcome"],
                actual=e["actual_outcome"],
                gates=e["failed_gates"],
                differences=e["record_differences"],
                events=e["events"],
                rubric=e["rubric"],
                case=e["case"],
            )
        runs.append(row)
    data = {
        "title": title or f"{summary['failed']} 次未达标对话归因",
        "taxonomy": taxonomy.brief(),
        "taxonomy_version": taxonomy.version,
        "summary": summary,
        "conclusions": {**default_conclusions(summary, records), **written},
        "runs": runs,
        "labels": {
            "variants": notes.variant_labels,
            "tables": notes.record_labels.tables,
            "fields": notes.record_labels.fields,
        },
    }
    embedded = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = TEMPLATE.read_text().replace("__DATA__", embedded)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    Path(output).write_text(page)
    return summary
