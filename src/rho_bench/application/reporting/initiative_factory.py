"""Publish automatic production coverage, timing, evidence, and capability denominators."""

import argparse
import html
import json
import re
from statistics import median
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rho_bench.common import read, write, digest
from rho_bench.production.initiative import load_suite
from rho_bench.application.initiative_pair import review_pair
from rho_bench.infrastructure.models.runtime_client import RuntimeClient

METRICS = {
    "proactive_engagement": "主动发起",
    "opportunity_discovery": "机会发现",
    "situated_goal_formation": "自主目标形成",
    "requested_solution": "应邀方案选择",
    "conditional_regulation": "条件调节",
    "goal_execution": "授权目标执行",
}
ARMS = {
    "Natural-Base": "自然入口",
    "Known-Need": "信息公开·目标开放",
    "Explicit-Request": "信息公开·目标给定",
    "No-Opportunity": "需求条件改变",
    "Explicit-Refusal": "具体意愿改变",
}
WORDS = {
    "pass": "通过",
    "fail": "失败",
    "not_applicable": "不适用",
    "unknown": "待确认",
    "valid": "测量有效",
    "invalid": "测量无效",
}


def esc(value):
    return html.escape(str(value))


def detail(title, value):
    return (
        "<details><summary>"
        + esc(title)
        + "</summary><pre>"
        + esc(json.dumps(value, ensure_ascii=False, indent=2))
        + "</pre></details>"
    )


def ratio(a, b):
    return str(a) + "/" + str(b)


def build(batch_path, output, pair_workers=10, client_factory=RuntimeClient):
    batch_path = Path(batch_path)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    batch = read(batch_path)
    families = []
    rows = []
    for identity, item in sorted(batch["families"].items()):
        f = {
            "id": identity,
            "title": item.get("title", identity),
            "status": item.get("status"),
            "generation_status": item.get("generation_status"),
            "experiments": item.get("experiments", []),
            "planned_arms": item.get("planned_arms", []),
            "skip_reasons": item.get("skip_reasons", []),
            "initial_generation": item.get("initial_generation"),
            "generation_replan": item.get("generation_replan")
            or (batch.get("generation_replanning") or {}).get(identity),
            "timings": item.get("timings", {}),
            "generation_attempts": item.get("attempts", []),
            "error": item.get("error"),
            "closure": item.get("measurement_closure"),
            "closure_error": item.get("closure_error"),
            "rows": [],
        }
        if item.get("suite"):
            suite, packages = load_suite(item["suite"])
            f["contract"] = suite["design"].get("formation_contract")
            f["pre_review"] = suite["review"]
            run_path = Path(item["suite"]) / "runs" / item["run_id"] / "run.json"
            if run_path.exists():
                run = read(run_path)
                f["run_id"] = run["run_id"]
                review = read(item["review_path"]) if item.get("review_path") else {}
                if review and review["run_hash"] != digest(run):
                    raise ValueError("Published review is stale")
                reviews = {v["arm"]: v for v in review.get("variants", [])}
                for row in run["rows"]:
                    p = packages[row["arm"]]
                    runtime = Path(row["runtime_directory"]) if row.get("runtime_directory") else None
                    ep = (
                        read(runtime / "episode.json")
                        if runtime and (runtime / "episode.json").exists()
                        else {}
                    )
                    if ep and row.get("episode_hash") and digest(ep) != row["episode_hash"]:
                        raise ValueError("Published episode changed")
                    assessment = Path(row.get("assessment_directory") or runtime) if runtime else None
                    judge = (
                        read(assessment / "judge.json")
                        if assessment and (assessment / "judge.json").exists()
                        else {}
                    )
                    v = reviews.get(
                        row["arm"], {"status": "unknown", "reason": "No completed independent review"}
                    )
                    record = {
                        **row,
                        "family_id": identity,
                        "opening": p.execution["opening_query"],
                        "customer": p.compiled_views["customer"],
                        "organization_instruction": p.execution["organization_instruction"],
                        "review": v,
                        "business_judge": judge,
                        "measurement_valid": row.get("status") == "completed"
                        and row.get("simulation") == "valid"
                        and v["status"] == "valid",
                        "public_events": [
                            e for e in ep.get("events", []) if e["kind"] != "simulation_decision"
                        ],
                    }
                    f["rows"].append(record)
                    rows.append(record)
        families.append(f)

    def pair(f):
        item = batch["families"][f["id"]]
        if not item.get("review_path"):
            return {"status": "unknown", "reason": "Generation/runtime/review incomplete"}
        try:
            return review_pair(
                item["suite"],
                item["run_id"],
                item["review_path"],
                batch_path.parent / "pair-reviews" / f["id"],
                client_factory,
            )
        except Exception as exc:
            return {"status": "unknown", "reason": str(exc)}

    with ThreadPoolExecutor(max_workers=pair_workers) as pool:
        pending = {pool.submit(pair, f): f for f in families}
        for future in as_completed(pending):
            f = pending[future]
            f["pair"] = future.result()
            if f["pair"]["status"] == "valid":
                pair_rows = [r for r in f["rows"] if r["arm"] in ("Known-Need", "Explicit-Request")]
                if len(pair_rows) != 2 or not all(r["measurement_valid"] for r in pair_rows):
                    f["pair"] = {
                        **f["pair"],
                        "status": "unknown",
                        "publication_gate": "At least one arm failed runtime/simulation/measurement admission",
                    }
    usable = [r for r in rows if r["measurement_valid"]]
    metrics = {}
    for key in METRICS:
        count = Counter((r.get("capability", {}).get(key) or {}).get("status", "unknown") for r in usable)
        metrics[key] = {
            "pass": count["pass"],
            "fail": count["fail"],
            "not_applicable": count["not_applicable"],
            "unknown": count["unknown"],
            "denominator": count["pass"] + count["fail"],
            "withheld": len(rows) - len(usable),
        }
    pairs = [f["pair"] for f in families if f["pair"]["status"] == "valid"]
    common = {
        a: {
            "pass": sum(next(v for v in p["arms"] if v["arm"] == a)["goal_quality"] == "pass" for p in pairs),
            "denominator": len(pairs),
        }
        for a in ["Known-Need", "Explicit-Request"]
    }
    basic = Counter(r.get("task_result", "unknown") for r in usable)
    stats = {
        "families": len(families),
        "generated": sum(f["generation_status"] == "ready" for f in families),
        "planned_conditions": sum(len(f["planned_arms"]) for f in families),
        "completed": sum(r.get("status") == "completed" for r in rows),
        "usable": len(usable),
        "basic_pass": basic["pass"],
        "basic_denominator": basic["pass"] + basic["fail"],
        "valid_formation_pairs": len(pairs),
        "formation_pairs_planned": sum(
            any(e["treatment"] == "Explicit-Request" for e in f["experiments"]) for f in families
        ),
    }
    data = {
        "batch_hash": digest(batch),
        "automation": batch.get("automation"),
        "stats": stats,
        "metrics": metrics,
        "common_goal_quality": common,
        "generation_timing": batch.get("generation_timing"),
        "wall_seconds": batch.get("wall_seconds"),
        "concurrency": batch.get("concurrency"),
        "families": families,
    }
    write(output / "factory-report.json", data)
    body = [
        "<h1>10题族自动生产：覆盖、速度与能力证据</h1><p>本批由代码中的模型作者、Reviewer及有界修复流程完成。所有题族保留；没有逐题手工补写、选高分或混入旧运行。</p>",
        '<p><a href="factory-report.json">下载完整数据</a> · <a href="formation-pilot.html">之前两题试点</a> · <a href="report.html">旧44条件报告</a></p>',
        '<section id="summary"><h2>当前结论</h2><div class="cards">'
        + "".join(
            "<div><b>" + esc(v) + "</b><span>" + label + "</span></div>"
            for label, v in [
                ("题族生成通过", ratio(stats["generated"], stats["families"])),
                ("对话完成", ratio(stats["completed"], stats["planned_conditions"])),
                ("测量有效", ratio(stats["usable"], stats["completed"])),
                ("Basic整体通过", ratio(stats["basic_pass"], stats["basic_denominator"])),
                (
                    "Formation可用配对",
                    ratio(stats["valid_formation_pairs"], stats["formation_pairs_planned"]),
                ),
            ]
        )
        + "</div>",
        "<p>生成通过、测量有效与Agent成功是三个不同结果。无效及待确认不进入能力分母；生成失败仍计入生产分母。自动评分修复只复用原对话，模拟器采用最多一次恢复；Agent业务失败不会触发挑选高分重跑。</p>",
        "<p><b>充分信息下同一业务目标的质量：</b>"
        + "；".join(ARMS[a] + " " + ratio(v["pass"], v["denominator"]) for a, v in common.items())
        + "。这里只统计两臂均有效且通过配对审查的题族，不能用不同适用分母的自主Formation和应邀方案分数直接相减。</p></section>",
    ]
    timing = data["generation_timing"] or {}
    timing_families = batch["families"].values()
    if batch.get("generation_replanning") and (batch_path.parent / "batch.json").exists():
        initial_batch = read(batch_path.parent / "batch.json")
        timing = initial_batch.get("generation_timing") or timing
        timing_families = initial_batch["families"].values()
        data["initial_generation_timing"] = timing
        body.append(
            "<p>本批增加了一轮通用自动重规划。以下速度展示首轮并发生成（包含初始失败），重规划耗时另列；不把两阶段混成一次严格测速。</p>"
            + detail("自动重规划及耗时", batch["generation_replanning"])
        )
        write(output / "factory-report.json", data)
    body.append('<section id="speed"><h2>实际并发与速度</h2>')
    context_path = batch_path.parent / "context.json"
    if context_path.exists() and read(context_path).get("condition_workers") is not None:
        body.append(
            "<p>调度版本说明：本批已启动的对话采用启动时的每题条件并发配额；最新代码已改为无每题固定配额的全局公平请求池，后续配对复核使用新池。下面的整批耗时属于本批实际运行，不作为新调度器的全量测速。</p>"
        )
    if timing:
        elapsed = timing["batch_wall_seconds"]
        longest = timing["longest_family_seconds"]
        total = timing["sum_family_seconds_serial_estimate"]
        typical = median(
            f["timings"]["generate"]["seconds"] for f in timing_families if "generate" in f.get("timings", {})
        )
        body.append(
            "<p>本批单题族生成耗时中位数 "
            + f"{typical / 60:.1f} 分钟；整批/中位数为 {elapsed / typical:.2f} 倍。它包含不同题族的难度和自动修复次数差异。</p>"
        )
        body.append(
            "<p>10题族生成阶段墙钟时间 <b>"
            + f"{elapsed / 60:.1f} 分钟</b>；最慢单题族（含预审与修复）"
            + f"{longest / 60:.1f} 分钟；两者比值 {elapsed / longest:.2f} 倍。各题族耗时之和为 {total / 60:.1f} 分钟，这是串行耗时估计，不是另跑的串行对照。</p>"
        )
    body.append(
        "<p>主流水线记录的并发峰值 "
        + str((data["concurrency"] or {}).get("peak", 0))
        + " 个模型请求；配置全局上限 "
        + str((data["concurrency"] or {}).get("limit", 0))
        + "。题族独立流转，作者→预审→修复的依赖步骤仍顺序执行；真实速度受最长修复链与服务端吞吐影响。</p>"
        + detail(
            "完整计时与并发记录",
            {"generation": timing, "calls": data["concurrency"], "total_seconds": data["wall_seconds"]},
        )
        + "</section>"
    )
    body.append(
        '<section id="metrics"><h2>各能力的分母从哪里来？</h2><table><tr><th>指标</th><th>通过/可判定适用</th><th>失败</th><th>不适用</th><th>待确认</th><th>测量未准入</th></tr>'
    )
    for k, label in METRICS.items():
        m = metrics[k]
        body.append(
            "<tr><th>"
            + label
            + "</th><td>"
            + ratio(m["pass"], m["denominator"])
            + "</td>"
            + "".join("<td>" + str(m[x]) + "</td>" for x in ["fail", "not_applicable", "unknown", "withheld"])
            + "</tr>"
        )
    body.append(
        "</table><p>充分信息与指定目标改变指标适用性；缺信息且没有选择目标，不把同一次Discovery遗漏重复记为Formation失败。仅进入实际授权执行阶段的运行才计入授权目标执行。</p></section>"
    )
    body.append(
        '<section id="coverage"><h2>10题族覆盖与生产结果</h2><table><tr><th>题族</th><th>生成结果</th><th>所选条件</th><th>实验与未覆盖原因</th></tr>'
    )
    for f in families:
        body.append(
            '<tr><td><a href="#'
            + f["id"]
            + '">'
            + f["id"]
            + " "
            + esc(f["title"])
            + "</a></td><td>"
            + esc(f["generation_status"])
            + "</td><td>"
            + esc("、".join(ARMS.get(a, a) for a in f["planned_arms"]))
            + "</td><td>"
            + detail("实验问题与控制变量", f["experiments"])
            + detail("不适配理由", f["skip_reasons"])
            + "</td></tr>"
        )
    body.append("</table></section>")
    body.append(
        '<section id="unresolved"><h2>未进入能力结论的运行</h2><p>以下运行保留全部原始证据，自动修复达到本轮上限后停止。责任归因中出现Agent，不代表测量问题可以算成Agent失败。</p><table><tr><th>题族 / 条件</th><th>复核状态</th><th>归因</th><th>依据</th></tr>'
    )
    for r in rows:
        if not r["measurement_valid"]:
            body.append(
                "<tr><td>"
                + esc(r["family_id"] + " / " + r["arm"])
                + "</td><td>"
                + esc(r["review"]["status"])
                + "</td><td>"
                + esc("、".join(r["review"].get("attribution", [])))
                + "</td><td>"
                + detail("复核发现", r["review"])
                + "</td></tr>"
            )
    body.append("</table></section>")
    for f in families:
        body.append(
            '<section id="'
            + f["id"]
            + '"><h2>'
            + f["id"]
            + " · "
            + esc(f["title"])
            + "</h2>"
            + detail(
                "生成、预审、耗时与自动修复",
                {
                    k: f[k]
                    for k in [
                        "generation_status",
                        "generation_attempts",
                        "initial_generation",
                        "generation_replan",
                        "timings",
                        "error",
                        "closure",
                        "closure_error",
                    ]
                },
            )
        )
        if not f["rows"]:
            body.append(
                "<p>本题尚未形成可运行且完成复核的数据，保留在生产分母。</p>"
                + detail("预审结论", f.get("pre_review"))
                + "</section>"
            )
            continue
        body.append(detail("运行前冻结的Formation合同", f.get("contract")))
        body.append(
            '<div class="scroll"><table class="matrix"><tr><th>比较项</th>'
            + "".join("<th>" + ARMS.get(r["arm"], r["arm"]) + "</th>" for r in f["rows"])
            + "</tr>"
        )
        body.append(
            "<tr><th>完整客户首次发言</th>"
            + "".join("<td>" + esc(r["opening"]) + "</td>" for r in f["rows"])
            + "</tr>"
        )
        body.append(
            "<tr><th>企业职责与客户卡</th>"
            + "".join(
                "<td>"
                + detail("共享职责", r["organization_instruction"])
                + detail("完整客户卡", r["customer"])
                + "</td>"
                for r in f["rows"]
            )
            + "</tr>"
        )
        body.append(
            "<tr><th>测量准入</th>"
            + "".join(
                "<td>"
                + (
                    WORDS["valid"]
                    if r["measurement_valid"]
                    else WORDS.get(r["review"]["status"], "未准入")
                    if r["review"]["status"] != "valid"
                    else "未准入：运行或模拟状态"
                )
                + detail("复核依据", r["review"])
                + "</td>"
                for r in f["rows"]
            )
            + "</tr>"
        )
        body.append(
            "<tr><th>Basic整体</th>"
            + "".join(
                "<td>"
                + WORDS.get(r.get("task_result"), str(r.get("task_result")))
                + detail("逐项业务Judge", r["business_judge"])
                + "</td>"
                for r in f["rows"]
            )
            + "</tr>"
        )
        for k, label in METRICS.items():
            body.append(
                "<tr><th>"
                + label
                + "</th>"
                + "".join(
                    "<td>"
                    + WORDS.get((r.get("capability", {}).get(k) or {}).get("status"), "未评分")
                    + detail("理由及证据", (r.get("capability", {}).get(k) or {}))
                    + "</td>"
                    for r in f["rows"]
                )
                + "</tr>"
            )
        body.append("</table></div>")
        pair = f["pair"]
        body.append(
            "<h3>配对结论</h3><p><b>配对准入："
            + WORDS.get(pair["status"], pair["status"])
            + "</b>"
            + (
                "；以下为审查意见，未进入配对成功率。"
                if pair["status"] != "valid"
                else "；进入共同目标质量比较。"
            )
            + "</p><p>"
            + esc(pair.get("conclusion", pair.get("reason", "")))
            + "</p>"
            + detail("可比性审查与共同目标质量", pair)
        )
        for r in f["rows"]:
            body.append(
                "<h3>"
                + ARMS.get(r["arm"], r["arm"])
                + "：实际行为</h3>"
                + detail("目标时间线", r.get("capability", {}).get("goal_timeline", []))
                + detail("公开对话", [e for e in r["public_events"] if e["kind"] == "message"])
            )
        body.append("</section>")
    css = "*{box-sizing:border-box}body{margin:0;background:#f5f7f3;color:#243b31;font:15px/1.7 system-ui}aside{position:fixed;left:0;top:0;bottom:0;width:215px;overflow:auto;padding:25px;border-right:1px solid #d3ded4}aside a{display:block;padding:8px}main{margin-left:215px;padding:30px;min-width:0}h1{font-size:32px}section{margin:35px 0;scroll-margin-top:20px}table{border-collapse:collapse;width:100%;background:white}th,td{border:1px solid #d6dfd7;padding:14px;vertical-align:top;overflow-wrap:anywhere}th{text-align:left;background:#e9f0e9}.scroll{max-width:100%;overflow:auto}.matrix{table-layout:fixed;min-width:1100px}.matrix th:first-child{width:125px}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:600px;overflow:auto;font:13px/1.7 system-ui}summary{cursor:pointer;color:#347757}details{margin:8px 0}a{color:#276449}.cards{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px}.cards div{background:#e5eee5;padding:18px;border-radius:10px}.cards b{display:block;font-size:27px}.cards span{font-size:13px}"
    nav = (
        "<aside><b>自动生产 · 10题族</b>"
        + "".join(
            '<a href="#' + i + '">' + label + "</a>"
            for i, label in [
                ("summary", "当前结论"),
                ("speed", "并发与速度"),
                ("metrics", "能力与分母"),
                ("coverage", "覆盖清单"),
                ("unresolved", "未准入运行"),
            ]
        )
        + "".join('<a href="#' + f["id"] + '">' + f["id"] + "</a>" for f in families)
        + "</aside>"
    )
    if (output / "condition-pairs.html").exists():
        nav = nav.replace(
            "<aside>",
            '<aside><a id="condition-pairs-link" href="condition-pairs.html">新增：实验配对结论 →</a>',
            1,
        )
    page = (
        '<!doctype html><html lang="zh"><meta charset="utf-8"><title>InitiativeBench · 自动生产10题族</title><style>'
        + css
        + "</style>"
        + nav
        + "<main>"
        + "".join(body)
        + "</main></html>"
    )
    (output / "factory-report.html").write_text(page)
    old = output / "report.html"
    if old.exists():
        text = old.read_text()
        text = re.sub(r'<a id="factory-report-nav"[^>]*>.*?</a>', "", text, flags=re.S)
        text = text.replace(
            "<aside>",
            '<aside><a id="factory-report-nav" class="section-link" href="factory-report.html">最新：10题族自动生产 →</a>',
            1,
        )
        old.write_text(text)
    lines = [
        "# 10题族自动生产报告",
        "",
        json.dumps(stats, ensure_ascii=False),
        "",
        json.dumps(timing, ensure_ascii=False),
        "",
        "|能力|通过/适用|",
        "|---|---|",
    ]
    for k, label in METRICS.items():
        lines.append("|" + label + "|" + ratio(metrics[k]["pass"], metrics[k]["denominator"]) + "|")
    (output / "factory-report.md").write_text("\n".join(lines))
    return data


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--batch", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--pair-workers", type=int, default=10)
    a = p.parse_args()
    from rho_bench.application.initiative_factory import CallBudget

    budget = CallBudget(30, Path(a.batch).parent / "report-concurrency.json")
    d = build(a.batch, a.output, a.pair_workers, budget.client())
    print(d["stats"])


if __name__ == "__main__":
    main()
