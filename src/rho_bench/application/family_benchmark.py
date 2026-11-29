"""Freeze a Seed panel, run either generation mode, report comparable observed metrics."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from rho_bench.common import digest, read, write


def stamp():
    return datetime.now(timezone.utc).isoformat()


def freeze(selection, templates, output, family_ids=None):
    from .selected_seed_batch import selected_jobs, select_wave

    jobs = selected_jobs(selection, templates)
    if family_ids is None:
        # Stable panel: one family from each scene, no quality-based cherry-picking.
        by_scene = defaultdict(list)
        for job in jobs:
            by_scene[job[0]].append(job)
        jobs = [sorted(group, key=lambda job: job[1])[0] for _, group in sorted(by_scene.items())]
    else:
        jobs = select_wave(jobs, family_ids)
    hashes = {}
    for _, _, seed, template in jobs:
        spec = read(template)
        for path in [seed, template, Path(spec["schema"]), *map(Path, spec["files"].values())]:
            if path.is_file():
                hashes[str(path.resolve())] = digest(read(path))
    panel = {
        "version": 1,
        "created_at": stamp(),
        "selection": str(selection.resolve()),
        "templates": str(templates.resolve()),
        "selection_hash": digest(read(selection / "seed-selection.json")),
        "jobs": [
            {"scene": s, "family": f, "seed": str(seed.resolve()), "template": str(t.resolve())}
            for s, f, seed, t in jobs
        ],
        "input_hashes": hashes,
    }
    panel["identity"] = digest({k: v for k, v in panel.items() if k != "created_at"})
    if output.exists():
        raise ValueError("Benchmark panel already exists; preserve it or choose a new path")
    write(output, panel)
    return panel


def verify_panel(panel):
    if panel["identity"] != digest({k: v for k, v in panel.items() if k not in ("created_at", "identity")}):
        raise ValueError("Benchmark panel changed")
    if digest(read(Path(panel["selection"]) / "seed-selection.json")) != panel["selection_hash"]:
        raise ValueError("Selected Seed collection changed")
    for path, expected in panel["input_hashes"].items():
        if digest(read(path)) != expected:
            raise ValueError(f"Benchmark input changed: {path}")


def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * p
    lo, hi = int(position), min(int(position) + 1, len(values) - 1)
    return round(values[lo] + (values[hi] - values[lo]) * (position - lo), 3)


def elapsed(start, finish):
    if not start or not finish:
        return None
    return max(
        0,
        (
            datetime.fromisoformat(finish.replace("Z", "+00:00"))
            - datetime.fromisoformat(start.replace("Z", "+00:00"))
        ).total_seconds(),
    )


def summarize(output):
    output = Path(output)
    rows = read(output / "families.json")
    families = []
    stage_seconds = defaultdict(list)
    stages = Counter()
    seen_events, seen_status, seen_calls = set(), set(), set()
    calls = Counter()
    revisions = 0
    for fid, row in rows.items():
        origin = Path(row["directory"])
        attempts = (
            read(origin / "recovery-index.json")["attempts"]
            if (origin / "recovery-index.json").exists()
            else []
        )
        roots = [origin, *[Path(a["directory"]) for a in attempts]]
        complete = [root for root in roots if (root / "generation-complete.json").exists()]
        family = {
            "family": fid,
            "scene": row["scene"],
            "status": row["status"],
            "generated": bool(complete),
            "first_attempt_generated": bool(complete and complete[0] == origin),
            "recovery_attempts": len(attempts),
            "repair_status": row.get("repair_status"),
            "generation_seconds": elapsed(
                row.get("generation_started_at"), row.get("generation_finished_at")
            ),
            "release_seconds": elapsed(row.get("generation_started_at"), row.get("acceptance_finished_at")),
            "failure": row.get("error_type"),
            "original_accepted": row.get("original_accepted"),
        }
        families.append(family)
        for root in roots:
            if not root.exists():
                continue
            for path in root.rglob("status.json"):
                if path.resolve() in seen_status:
                    continue
                seen_status.add(path.resolve())
                status = read(path)
                if status.get("executor") == "verified-checkpoint-reuse":
                    stages["reused"] += 1
                    continue
                name = path.parent.name
                stages[status.get("status", "unknown")] += 1
                duration = elapsed(status.get("started"), status.get("finished"))
                if duration is not None:
                    stage_seconds[name].append(duration)
            for path in root.rglob("events.jsonl"):
                if path.resolve() in seen_events:
                    continue
                seen_events.add(path.resolve())
                for line in path.read_text().splitlines():
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        calls["incomplete_event_lines"] += 1
                        continue
                    if event.get("type") == "http_request_start":
                        calls["node_http_attempts"] += 1
                    if (
                        event.get("type") == "tool_execution_start"
                        and event.get("toolName") == "revise_artifact"
                    ):
                        revisions += 1
            for path in root.rglob("*.json"):
                # Python client emits one terminal record per actual wire attempt.
                if path.resolve() in seen_calls:
                    continue
                if path.name in ("events.jsonl",) or path.name.endswith(".retry.json"):
                    continue
                if not path.name[:4].isdigit():
                    continue
                record = read(path)
                if isinstance(record, dict) and record.get("request_sha256"):
                    seen_calls.add(path.resolve())
                    if "message" in record:
                        calls["python_successful_requests"] += 1
                    elif path.name.endswith(".error.json"):
                        calls["python_failed_attempts"] += 1
    n = len(families)
    durations = [
        row["generation_seconds"]
        for row in families
        if row["generated"] and row["generation_seconds"] is not None
    ]
    releases = [
        row["release_seconds"]
        for row in families
        if row["release_seconds"] is not None
        and row["status"] in ("accepted", "released_standard", "released_limited")
    ]
    data = {
        "created_at": stamp(),
        "families_total": n,
        "first_attempt_generated": sum(r["first_attempt_generated"] for r in families),
        "generated_after_recovery": sum(r["generated"] for r in families),
        "first_attempt_success_rate": sum(r["first_attempt_generated"] for r in families) / n if n else None,
        "eventual_generation_success_rate": sum(r["generated"] for r in families) / n if n else None,
        "status_counts": dict(Counter(r["status"] for r in families)),
        "generation_latency": {
            "samples": len(durations),
            "p50_seconds": percentile(durations, 0.5),
            "p90_seconds": percentile(durations, 0.9),
        },
        "release_latency": {
            "samples": len(releases),
            "p50_seconds": percentile(releases, 0.5),
            "p90_seconds": percentile(releases, 0.9),
        },
        "stages": dict(stages),
        "stage_attempt_latency": {
            name: {
                "samples": len(values),
                "p50_seconds": percentile(values, 0.5),
                "p90_seconds": percentile(values, 0.9),
            }
            for name, values in stage_seconds.items()
        },
        "request_counts": dict(calls),
        "explicit_revision_tool_calls": revisions,
        "families": families,
        "actual_dialogue": "not_evaluated",
        "measurement_notes": [
            "Success-rate denominator includes all selected families, including pending/failed.",
            "Latency quantiles use completed observations only; pending/failed are not assigned zero latency.",
            "Stage latency includes terminal failed attempts, validation and queue waits; reused stages excluded.",
            "HTTP attempts count once per request event/client record; no token usage summed from repeated events.",
            "Repair/recovery attempts are included in costs. Generation and release are different endpoints.",
        ],
    }
    write(output / "benchmark-report.json", data)
    lines = [
        "# 固定 Seed 生成测量",
        "",
        f"更新时间：{data['created_at']}",
        "",
        f"样本题族：{n}；首次生成完成：{data['first_attempt_generated']}；恢复后累计生成完成：{data['generated_after_recovery']}。",
        "",
        "| 阶段 | 有效耗时样本 | P50 秒 | P90 秒 |",
        "|---|---:|---:|---:|",
    ]
    for label, key in [("生成", "generation_latency"), ("放行", "release_latency")]:
        item = data[key]
        lines.append(f"| {label} | {item['samples']} | {item['p50_seconds']} | {item['p90_seconds']} |")
    lines += [
        "",
        "失败和未完成任务保留在成功率分母中；没有完整时间记录时耗时为缺失，不以0替代。",
        "阶段耗时含失败尝试、排队和修订，不等于模型纯服务时间。真实对话尚未评估。",
        "",
        "详细状态、调用数与每题族结果见 benchmark-report.json。",
    ]
    (output / "benchmark-report.md").write_text("\n".join(lines) + "\n")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    make = commands.add_parser("freeze")
    for name in ("selection", "templates", "output"):
        make.add_argument(name, type=Path)
    make.add_argument("--family", action="append")
    run = commands.add_parser("run")
    run.add_argument("panel", type=Path)
    run.add_argument("output", type=Path)
    run.add_argument("--mode", choices=("canonical", "rules-first"), default="rules-first")
    run.add_argument("--workers", type=int, default=3)
    run.add_argument("--family-seconds", type=float, default=7200)
    run.add_argument("--stage-seconds", type=float, default=1200)
    run.add_argument("--release-policy", choices=("strict", "balanced"), default="balanced")
    report = commands.add_parser("report")
    report.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.action == "freeze":
        panel = freeze(args.selection.resolve(), args.templates.resolve(), args.output.resolve(), args.family)
        print(json.dumps({"identity": panel["identity"], "families": len(panel["jobs"])}))
    elif args.action == "report":
        data = summarize(args.output)
        print(
            json.dumps(
                {k: data[k] for k in ("families_total", "generated_after_recovery", "generation_latency")}
            )
        )
    else:
        panel = read(args.panel)
        verify_panel(panel)
        args.output.mkdir(parents=True, exist_ok=True)
        binding = args.output / "benchmark-panel.json"
        if binding.exists() and read(binding) != panel:
            raise ValueError("Output belongs to another benchmark panel")
        write(binding, panel)
        from .production_queue import run_pipeline

        try:
            ok = run_pipeline(
                Path(panel["selection"]),
                Path(panel["templates"]),
                args.output.resolve(),
                concurrency=max(5, args.workers * 5),
                family_ids=[j["family"] for j in panel["jobs"]],
                recover_incomplete=True,
                review_workers=args.workers,
                family_workers=args.workers,
                design_mode=args.mode,
                release_policy=args.release_policy,
                family_seconds=args.family_seconds,
                stage_seconds=args.stage_seconds,
            )
        finally:
            if (args.output / "families.json").exists():
                summarize(args.output)
        raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
