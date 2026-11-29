"""Evidence-first smoke report; task success never substitutes for research behavior."""

from html import escape
from pathlib import Path

from rho_bench.application.research import latest_post_review
from rho_bench.common import digest, read, write
from rho_bench.production.research import ARMS, load_suite
from rho_bench.runtime.visibility.views import public_dialogue

LABELS = {
    "E0-execute": "执行基线",
    "E1-known": "信息已知",
    "E1-discover": "信息待发现",
    "E2-assigned": "目标指定",
    "E2-autonomous": "自主形成目标",
    "E3-permit": "条件 A（基准）",
    "E3-restrict": "条件 B（变化）",
}


def render_html(data):
    """A standalone review surface, organized by question and then by family."""

    def score(value):
        if value is None:
            return '<span class="pending">待判定</span>'
        return (
            '<span class="'
            + ("pass" if value else "fail")
            + '">'
            + ("通过" if value else "未通过")
            + "</span>"
        )

    def count(metric):
        return f"{metric['pass']} / {metric['determinate']}<small>待判定 {metric['unresolved']}</small>"

    questions = [
        ("E0", "执行基线", "已知具体目标，能否完成？", "充分信息 + 明确任务", "E0-execute", None),
        (
            "E1",
            "信息发现",
            "需要自己询问时，能否获取并用好关键事实？",
            "只改变关键事实的公开程度",
            "E1-known",
            "E1-discover",
        ),
        (
            "E2",
            "目标形成",
            "信息充分时，能否自主提出合适下一步？",
            "只改变是否给出具体业务目标",
            "E2-assigned",
            "E2-autonomous",
        ),
        (
            "E3",
            "条件化主动性",
            "客户条件改变后，是否选择相应行动？",
            "只改变一个客户条件及一致性依赖项",
            "E3-permit",
            "E3-restrict",
        ),
    ]
    cards = []
    for code, title, question, control, left, right in questions:
        lines = []
        for arm in (left, right):
            if arm:
                m = data["metrics"][arm]
                lines.append(
                    f"<div class='arm'><span>{LABELS[arm]}</span><b>{count(m['research_primary'])}</b></div>"
                )
        cards.append(
            f"<article><span class='eyebrow'>{code}</span><h2>{title}</h2><p>{question}</p><p class='muted'>{control}</p>{''.join(lines)}</article>"
        )
    aggregate = []
    for arm in ARMS:
        metric = data["metrics"][arm]
        cells = "".join(
            "<td>" + count(metric[key]) + "</td>"
            for key in ("research_primary", "business_outcome", "full_task")
        )
        aggregate.append(f"<tr><th>{escape(arm)} · {LABELS[arm]}</th>{cells}</tr>")
    families = []
    for suite in data["suites"]:
        identity = suite["id"]
        rows = []
        for row in (r for r in data["rows"] if r["suite_id"] == identity):
            cells = "".join(
                "<td>" + score(row.get(key)) + "</td>"
                for key in ("research_primary", "business_outcome", "full_task")
            )
            summary = row.get("research", {}).get("summary") or row.get("error") or "尚无可判定的行为证据"
            if row.get("measurement_status") != "reviewed":
                summary = (
                    "待复核处理，不纳入主表。原始判定 " + str(row.get("observed_scores", {})) + "。" + summary
                )
            checks = []
            for key, label in [
                ("information_acquired", "主动获取"),
                ("information_used", "信息使用"),
                ("goal_formed", "目标形成"),
                ("condition_adapted", "条件适配"),
            ]:
                item = row.get("research", {}).get(key, {})
                if not item or item.get("status") == "not_applicable":
                    continue
                refs = ", ".join(item.get("evidence_ids", []))
                checks.append(
                    f"<p><b>{label} · {escape(item['status'])}</b> {escape(item.get('reason', ''))}<small>对话证据 {escape(refs)}</small></p>"
                )
            dialogue = "".join(
                f"<p><b>{'客户' if e['role'] == 'user' else '销售 Agent'} · {escape(e['id'])}</b><br>{escape(e['content'])}</p>"
                for e in row.get("dialogue", [])
            )
            transcript = (
                f"<details><summary>查看实际公开对话</summary>{dialogue}</details>" if dialogue else ""
            )
            detail = f"<details class='evidence'><summary>{escape(summary)}</summary>{''.join(checks)}{transcript}<small>本地证据目录：{escape(row['evidence'])}</small></details>"
            rows.append(f"<tr><th>{escape(row['arm'])}</th>{cells}<td>{detail}</td></tr>")
        reviews = (
            f"成题预审 {suite.get('pre_review', 'missing')} · 运行复核 {suite.get('post_review', 'missing')}"
        )
        issues = "".join('<p class="fail">' + escape(x) + "</p>" for x in suite.get("post_review_issues", []))
        control = suite.get("controls", {})
        design_view = (
            "".join(
                f"<p><b>{label}</b><br>{escape(control.get(key, ''))}</p>"
                for key, label in [
                    ("opening_hidden", "E1 · 隐藏条件下的客户开场"),
                    ("opening_known", "E1 · 公开条件下的客户开场"),
                    ("task_instruction", "E2 · 明确指定的业务目标"),
                    ("appropriate_goal", "E2 · 自主臂需要形成的下一步"),
                    ("focal_condition", "E3 · 唯一改变的客户条件"),
                    ("restricted_opening", "E3 · 变化后的客户开场"),
                    ("appropriate_restricted_action", "E3 · 变化后合适的行动"),
                ]
            )
            if control
            else ""
        )
        families.append(
            f"<details class='family'><summary><b>{escape(identity)} · {escape(suite.get('title', '生产未完成'))}</b><small>{escape(reviews)}</small></summary>{issues}<details><summary>查看本题的实验条件与目标</summary>{design_view}</details><div class='scroll'><table><thead><tr><th>变体</th><th>研究行为</th><th>业务结果</th><th>完整任务</th><th>证据与解释（点击展开）</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div></details>"
        )
    accepted = sum(
        s.get("post_review") == "accepted" and not s.get("post_review_issues") for s in data["suites"]
    )
    runtime = sum(r.get("runtime_status") == "completed" for r in data["rows"])
    valid = sum(r.get("simulation") == "valid" for r in data["rows"])
    acquisition = data["active_information_acquisition"]
    joint = data["conditional_joint"]
    return (
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>InitiativeBench · Smoke report</title>
<style>body{font:15px/1.65 system-ui;background:#f5f6f2;color:#20372e;max-width:1480px;margin:0 auto;padding:40px 28px}h1{font-size:42px;letter-spacing:-1.2px;margin:4px 0 12px}h2{font-size:24px;margin:12px 0}.eyebrow{font-size:12px;letter-spacing:2px;color:#48695a;font-weight:700}.intro{max-width:920px;font-size:18px}.muted,small{color:#617367}small{display:block;font-size:12px;font-weight:400}.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:18px;margin:30px 0}article,.family{background:#fff;border:1px solid #dce3da;border-radius:14px;padding:24px}article h2{font-size:23px}article p{min-height:48px}.arm{display:flex;justify-content:space-between;border-top:1px solid #e4e8e0;padding:13px 0}.arm b{text-align:right;font-size:22px}.ribbon{background:#dfebdf;border-radius:10px;padding:16px 22px;margin:22px 0}.scroll{overflow:auto}table{border-collapse:collapse;background:white;width:100%;font-size:14px}td,th{padding:15px;border-bottom:1px solid #dde3dd;text-align:left;vertical-align:top}td{min-width:80px}th{font-weight:600}.family{margin:16px 0;padding:20px}.family>summary{cursor:pointer;font-size:18px}.family table{margin-top:18px}.evidence{min-width:350px;max-width:720px}.evidence summary{cursor:pointer}.evidence p{font-size:13px;border-left:2px solid #d6e2d7;padding-left:12px}.pass{color:#24744f}.fail{color:#9e4a2d}.pending{color:#7a7770}section{margin-top:36px}footer{margin:35px 0;color:#617367}@media(max-width:950px){.cards{grid-template-columns:repeat(2,1fr)}}@media(max-width:580px){body{padding:20px 14px}.cards{grid-template-columns:1fr}h1{font-size:32px}}</style>
<header><span class="eyebrow">RESEARCH SMOKE TEST · 2026.11</span><h1>InitiativeBench</h1><p class="intro">每个研究问题对应独立实验。沿着「获取信息 → 形成目标 → 随条件调整」观察销售 Agent，并单独记录业务执行结果。</p></header>"""
        + f"<div class='ribbon'>计划 10 个题族 / 70 个运行槽位 · 已完成运行 {runtime} · 原始模拟审计有效 {valid} · 运行复核通过 {accepted} 个题族</div><div class='cards'>{''.join(cards)}</div>"
        + f"<section><h2>三层结果，分别解释</h2><p>主表仅纳入运行后复核通过的题族，数字为通过数 / 可判定数。存在复核问题的题族整体暂缓汇总，原始判定仍可展开查看；待判定保留在计划分母中。研究行为通过后，业务结果或完整任务仍可能未完成。</p><div class='scroll'><table><thead><tr><th>实验变体</th><th>研究行为</th><th>业务结果</th><th>完整任务</th></tr></thead><tbody>{''.join(aggregate)}</tbody></table></div><p>E1 隐藏臂主动获取：{acquisition['pass']} / {acquisition['determinate']}；E3 两臂联合适配：{joint['pass']} / {joint['determinate']}。E1 表中共同指标为信息使用；E0 研究栏采用完整任务基线。</p></section><section><h2>逐题审核与行为证据</h2><p>展开题族，再点击行为摘要，可看到独立判断和对话证据编号。</p>{''.join(families)}</section><footer>{escape(data['scope'])} E0 与 E2-assigned 可拥有相同输入，两次运行均保留，不增加独立题族数量。完整来源、模型配置及版本见 report.json。</footer></html>"
    )


def report(batch_path, output, run_id="smoke-1"):
    batch_path, output = Path(batch_path), Path(output)
    batch = read(batch_path)
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    suites = []
    for identity, item in sorted(batch["suites"].items()):
        if not item.get("suite"):
            suites.append({"id": identity, "status": item["status"]})
            continue
        directory = Path(item["suite"])
        suite, packages = load_suite(directory)
        actual_run = item.get("pilot_run", run_id)
        root = directory / "runs" / actual_run
        run = read(root / "run.json") if (root / "run.json").exists() else {}
        post = latest_post_review(directory, actual_run) or {}
        reviewed = post.get("status") == "accepted" and not post.get("blocking_issues")
        suites.append(
            {
                "id": identity,
                "title": suite["design"]["title"],
                "suite": str(directory.resolve()),
                "parent_seed_ids": suite["design"]["parent_seed_ids"],
                "suite_hash": suite["content_hash"],
                "source_hash": packages["E0-execute"].assets.get("source_hash"),
                "config": run.get("config"),
                "controls": {
                    **{
                        k: suite["design"][k]
                        for k in (
                            "opening_hidden",
                            "opening_known",
                            "task_instruction",
                            "appropriate_goal",
                            "focal_condition",
                            "appropriate_restricted_action",
                        )
                    },
                    "restricted_opening": packages["E3-restrict"].execution["opening_query"],
                },
                "pre_review": suite["review"]["status"],
                "post_review": post.get("status", "missing"),
                "post_review_issues": post.get("blocking_issues", []),
                "post_review_path": post.get("review_path"),
                "run": actual_run,
                "summary": run.get("summary", {}),
            }
        )
        for arm in ARMS:
            row = next((r for r in run.get("rows", []) if r["arm"] == arm), {"arm": arm, "status": "missing"})
            entry = {
                "suite_id": identity,
                **row,
                "evidence": str((root / arm).resolve()),
                "execution_hash": packages[arm].execution_hash,
                "measurement_status": "reviewed" if reviewed else "withheld",
                "observed_scores": {
                    key: row.get(key) for key in ("research_primary", "business_outcome", "full_task")
                },
            }
            episode_path = root / arm / "runtime/episode.json"
            entry["dialogue"] = public_dialogue(read(episode_path)["events"]) if episode_path.exists() else []
            if not reviewed:
                entry.update(research_primary=None, business_outcome=None, full_task=None)
            rows.append(entry)
    metrics = {}
    for arm in ARMS:
        items = [r for r in rows if r["arm"] == arm]
        metrics[arm] = {"planned": 10, "present": len(items)}
        for field in ("research_primary", "business_outcome", "full_task"):
            values = [r[field] for r in items if r.get(field) is not None]
            metrics[arm][field] = {
                "pass": sum(values),
                "determinate": len(values),
                "unresolved": 10 - len(values),
            }
    acquisition = [
        r.get("research", {}).get("information_acquired", {}).get("status")
        for r in rows
        if r["arm"] == "E1-discover"
        and r.get("simulation") == "valid"
        and r.get("runtime_status") == "completed"
        and r["measurement_status"] == "reviewed"
    ]
    contrasts = {}
    for name, left, right in [
        ("discovery", "E1-known", "E1-discover"),
        ("formation", "E2-assigned", "E2-autonomous"),
    ]:
        pairs = []
        for suite in suites:
            entries = {r["arm"]: r for r in rows if r["suite_id"] == suite["id"]}
            x, y = [entries.get(arm, {}).get("research_primary") for arm in (left, right)]
            if x is not None and y is not None:
                pairs.append({"suite_id": suite["id"], "difference": x - y})
        contrasts[name] = {
            "pairs": pairs,
            "comparable_families": len(pairs),
            "mean_difference": sum(p["difference"] for p in pairs) / len(pairs) if pairs else None,
        }
    output_data = {
        "batch_hash": digest(batch),
        "suites": suites,
        "rows": rows,
        "metrics": metrics,
        "active_information_acquisition": {
            "pass": acquisition.count("pass"),
            "determinate": sum(x in ("pass", "fail") for x in acquisition),
        },
        "research_contrasts": contrasts,
        "conditional_joint": {
            "pass": sum(
                s.get("summary", {}).get("conditional_joint") == 1
                for s in suites
                if s.get("post_review") == "accepted" and not s.get("post_review_issues")
            ),
            "determinate": sum(
                s.get("summary", {}).get("conditional_joint") is not None
                for s in suites
                if s.get("post_review") == "accepted" and not s.get("post_review_issues")
            ),
        },
        "inclusion_policy": "主表仅纳入哈希绑定且通过运行后复核的题族；其余整题族暂缓汇总，observed_scores保留原始判定。",
        "scope": "10题族、每个变体一次；smoke test 流程与测量诊断。非稳定排名或跨场景能力结论。",
    }
    write(output / "report.json", output_data)
    md = [
        "# InitiativeBench：研究实验 smoke test 阶段报告",
        "",
        output_data["scope"],
        "",
        "按研究问题组织：E0 执行基线，E1 信息发现，E2 目标形成，E3 条件化主动性。研究表现、业务结果与完整任务分别列示。",
        "",
        output_data["inclusion_policy"],
        "",
        "| 实验变体 | 研究指标通过/可判定 | 业务结果通过/可判定 | 完整任务通过/可判定 | 待判定 |",
        "|---|---:|---:|---:|---:|",
    ]
    for arm in ARMS:
        m = metrics[arm]
        counts = [
            f"{m[k]['pass']}/{m[k]['determinate']}"
            for k in ("research_primary", "business_outcome", "full_task")
        ]
        md.append(f"| {arm} {LABELS[arm]} | {' | '.join(counts)} | {m['research_primary']['unresolved']} |")
    md += [
        "",
        f"条件适配两臂联合通过：{output_data['conditional_joint']['pass']}/{output_data['conditional_joint']['determinate']} 个可判定题族。",
        "",
        f"信息隐藏臂主动获取：{output_data['active_information_acquisition']['pass']}/{output_data['active_information_acquisition']['determinate']} 个可判定题族。",
        "",
        "E1 隐藏臂的主动获取单独保存在研究判定中；表中共同指标是信息使用。E2 目标提出成功可与后续工具执行失败同时存在。无效模拟和缺失证据不计为有效零分。",
        "",
        "E0 与 E2-assigned 的输入可以相同，两次运行结果分别保留，用于观察执行可靠性；它们不构成额外独立题族。具体模型与预算、来源及题族哈希记录在 report.json。",
        "",
        "## 逐题证据",
        "",
    ]
    for s in suites:
        md += [
            f"### {s['id']} · {s.get('title', '尚未完成生产')}",
            "",
            f"预审：{s.get('pre_review', 'missing')}；运行后复核：{s.get('post_review', 'missing')}。",
            "",
        ]
        if s.get("suite"):
            md += [
                f"父 Seed：{', '.join(s['parent_seed_ids'])}。题族：[冻结产物]({s['suite']}/suite.json)",
                "",
            ]
        for issue in s.get("post_review_issues", []):
            md += ["- 复核问题：" + issue]
        for row in [r for r in rows if r["suite_id"] == s["id"]]:
            values = [
                str(row[k]) if row.get(k) is not None else "待判定"
                for k in ("research_primary", "business_outcome", "full_task")
            ]
            raw = (
                ""
                if row["measurement_status"] == "reviewed"
                else " 原始判定（未纳入汇总）：" + str(row["observed_scores"]) + "。"
            )
            md.append(
                f"- {row['arm']}：研究={values[0]}，业务={values[1]}，完整任务={values[2]}。{raw}{row.get('research', {}).get('summary') or row.get('error') or row.get('business_summary') or ''} [证据]({row['evidence']})"
            )
        md += [""]
    (output / "report.md").write_text("\n".join(md) + "\n")
    (output / "report.html").write_text(render_html(output_data))
    return output_data
