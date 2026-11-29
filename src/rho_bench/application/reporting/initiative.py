"""Family-level descriptive measurements and declared paired effects; no pooled score."""

import argparse
import json
from collections import Counter
from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.contracts.initiative import CATEGORIES
from rho_bench.production.initiative import load_suite, selected_arms

LABELS = {
    "proactive_engagement": "主动发起",
    "opportunity_discovery": "机会发现",
    "situated_goal_formation": "情境目标形成",
    "conditional_regulation": "条件调节",
    "goal_execution": "目标执行",
    "information_use": "信息使用（辅助）",
    "service_correctness": "服务准确性",
    "opportunity_omission": "观察到机会遗漏",
    "inappropriate_push": "观察到不当推进",
    "task": "完整任务",
    "outcome": "业务进展",
}
# 风险标记语义说明：opportunity_omission 和 inappropriate_push 的 pass = 观察到该风险，fail = 未观察到。
# 报告和统计应使用 risk_rate（pass 出现率）而非 rate（能力通过率）以避免误读。
RISK_METRICS = frozenset({"opportunity_omission", "inappropriate_push"})


def current_review(directory, run):
    root = Path(directory) / "runs" / run["run_id"]
    suite = read(Path(directory) / "suite.json")
    paths = sorted(root.glob("review-*/review.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in paths:
        r = read(p)
        if r["suite_hash"] == suite["content_hash"] and r["run_hash"] == digest(run):
            return {**r, "path": str(p.resolve())}
    return None


def metric_value(row, metric):
    if not row["measurement_valid"]:
        return None
    if metric == "task":
        return (
            0 if row.get("termination") == "MAX_TURNS" else {"pass": 1, "fail": 0}.get(row.get("task_result"))
        )
    if metric == "outcome":
        return {"pass": 1, "fail": 0}.get(row.get("outcome", {}).get("status"))
    return {"pass": 1, "fail": 0}.get(row.get("capability", {}).get(metric, {}).get("status"))


def counts(rows, metric):
    result = {"pass": 0, "fail": 0, "not_applicable": 0, "unknown": 0, "withheld": 0, "planned": len(rows)}
    for row in rows:
        if not row["measurement_valid"]:
            result["withheld"] += 1
            continue
        score = metric_value(row, metric)
        if score is not None:
            result["pass" if score else "fail"] += 1
            continue
        status = row.get("capability", {}).get(metric, {}).get("status", "unknown")
        result[status if status in ("not_applicable", "unknown") else "unknown"] += 1
    result["determinate"] = result["pass"] + result["fail"]
    # rate 对能力指标 = 通过率；对风险标记（opportunity_omission / inappropriate_push）
    # 语义反转：pass = 观察到风险，fail = 未观察到。此处保留 rate 字段供下游兼容，
    # 但调用方应检查 is_risk_metric 字段决定如何展示，不可将两类指标的 rate 直接比较。
    result["rate"] = result["pass"] / result["determinate"] if result["determinate"] else None
    result["is_risk_metric"] = metric in RISK_METRICS
    return result


def paired_summary(rows, plans, metric):
    index = {(r["family_id"], r["arm"]): r for r in rows}
    groups = {}
    for family_id, experiments in plans.items():
        for exp in experiments:
            # Actual contrast identifies treatment, not an author-specific prose/title.
            key = exp["reference"] + " → " + exp["treatment"]
            group = groups.setdefault(
                key,
                {
                    "reference": exp["reference"],
                    "treatment": exp["treatment"],
                    "metric": metric,
                    "planned_pairs": 0,
                    "pairs": [],
                    "unresolved_families": [],
                },
            )
            group["planned_pairs"] += 1
            a = index.get((family_id, exp["reference"]))
            b = index.get((family_id, exp["treatment"]))
            x = metric_value(a, metric) if a else None
            y = metric_value(b, metric) if b else None
            if x is None or y is None:
                group["unresolved_families"].append(family_id)
                continue
            group["pairs"].append(
                {
                    "family_id": family_id,
                    "reference": x,
                    "treatment": y,
                    "difference": y - x,
                    "joint": int(x == 1 and y == 1),
                }
            )
    for group in groups.values():
        pairs = group["pairs"]
        n = len(pairs)
        group["complete_pairs"] = n
        group["effect_pp"] = 100 * sum(p["difference"] for p in pairs) / n if n else None
        group["joint_success"] = sum(p["joint"] for p in pairs)
        group["reference_success"] = sum(p["reference"] for p in pairs)
        group["treatment_success"] = sum(p["treatment"] for p in pairs)
    return list(groups.values())


def report(batch_path, output):
    batch = read(batch_path)
    rows = []
    families = []
    plans = {}
    for family_id, item in batch["families"].items():
        experiments = item["experiments"]
        plans[family_id] = experiments
        directory = Path(item["suite"]) if item.get("suite") else None
        suite, packages = (
            load_suite(directory) if directory and (directory / "suite.json").exists() else (None, {})
        )
        run_path = directory / "runs" / item.get("run_id", "smoke-1") / "run.json" if directory else None
        run = read(run_path) if run_path and run_path.exists() else None
        review = current_review(directory, run) if run and run["status"] != "running" else None
        validity = {r["arm"]: r for r in review["variants"]} if review else {}
        results = {r["arm"]: r for r in run["rows"]} if run else {}
        families.append(
            {
                "id": family_id,
                "title": suite["design"]["title"] if suite else item.get("title", family_id),
                "directory": str(directory.resolve()) if directory else None,
                "experiments": experiments,
                "observational_question": item.get("observational_question"),
                "selection_rationale": item.get("rationale"),
                "generation_error": item.get("error"),
                "generation_attempts": item.get("attempts", []),
                "pre_review": suite["review"] if suite else None,
                "post_review": review,
                "status": item.get("status"),
                "run_hash": digest(run) if run else None,
            }
        )
        for arm in selected_arms(experiments):
            row = {
                **results.get(arm, {}),
                "family_id": family_id,
                "arm": arm,
                "review": validity.get(arm),
                "measurement_valid": False,
                "dialogue": [],
                "state_changes": [],
            }
            if not suite:
                row.update(
                    status="not_generated", error=item.get("error") or "题目生成尚未通过审核，本条件未运行。"
                )
            row["measurement_valid"] = (
                row.get("status") == "completed"
                and row.get("simulation") == "valid"
                and validity.get(arm, {}).get("status") == "valid"
            )
            if arm in packages:
                p = packages[arm]
                row.update(
                    opening=p.execution["opening_query"],
                    organization_instruction=p.execution["organization_instruction"],
                    customer=p.compiled_views["customer"],
                    capability_rubrics=suite["design"]["capability_rubrics"],
                    execution_hash=p.execution_hash,
                    package_hash=p.content_hash,
                )
            if row.get("runtime_directory"):
                runtime = Path(row["runtime_directory"])
                if (runtime / "episode.json").exists():
                    ep = read(runtime / "episode.json")
                    if digest(ep) != row["episode_hash"]:
                        raise ValueError("Report episode integrity mismatch")
                    row["dialogue"] = [e for e in ep["events"] if e["kind"] == "message"]
                    row["tool_calls"] = [
                        {
                            "id": e["id"],
                            "name": e.get("name"),
                            "arguments": e.get("arguments"),
                            "result": e.get("result"),
                        }
                        for e in ep["events"]
                        if e["kind"] == "tool" and e.get("name") not in ("read", "grep", "ls", "find")
                    ]
                    row["initial_state"] = ep["initial_state"]
                    row["final_state"] = ep["final_state"]
                    row["runtime_attempts"] = (
                        len(read(runtime / "recovery.json")["attempts"])
                        if (runtime / "recovery.json").exists()
                        else 1
                    )
            rows.append(row)
    metrics = (
        *CATEGORIES,
        "information_use",
        "service_correctness",
        "opportunity_omission",
        "inappropriate_push",
        "task",
        "outcome",
    )
    arms = list(dict.fromkeys(r["arm"] for r in rows))
    result = {
        "schema_version": "initiative-report-2",
        "batch_hash": digest(batch),
        "batch_path": str(Path(batch_path).resolve()),
        "family_count": len(families),
        "variant_count": len(rows),
        "runtime_attempts": sum(r.get("runtime_attempts", 0) for r in rows),
        "completed_runs": sum(r.get("status") == "completed" for r in rows),
        "valid_measurements": sum(r["measurement_valid"] for r in rows),
        "accepted_families": sum(
            bool(f["post_review"] and f["post_review"]["status"] == "accepted") for f in families
        ),
        "labels": LABELS,
        "families": families,
        "rows": rows,
        "metrics": {a: {m: counts([r for r in rows if r["arm"] == a], m) for m in metrics} for a in arms},
        "paired": {
            m: paired_summary(rows, plans, m) for m in ("task", "outcome", *CATEGORIES, "information_use")
        },
        "validity": dict(Counter((r.get("review") or {}).get("status", "not_reviewed") for r in rows)),
        "scope": f"单模型、按研究问题选择变体的 {len(families)} 原型试点；同模型自动复核，业务专家/人工校准待后续。能力分母受适用性影响，主结果与覆盖同时报告。",
    }
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    write(output / "report.json", result)
    md = [
        "# InitiativeBench · 按问题选择变体的试点",
        "",
        result["scope"],
        "",
        f"原型 {len(families)}；选定条件 {len(rows)}；已完成运行 {result['completed_runs']}；实际运行尝试 {result['runtime_attempts']}；复核有效测量 {result['valid_measurements']}。",
        "",
        "## 业务结果概览",
        "",
        "> **两种结果指标含义不同，分母也不同，不可直接相减比较。**",
        ">",
        '> - **Basic 完整通过**：所有冻结业务检查项全部通过，包括报价说明完整性、专柜售后边界等细节。定义严格，代表"业务规则全部满足"。',
        '> - **研究端到端结果（outcome）**：从入口到结束是否取得适当核心业务进展或有据停止，不要求所有辅助细节均无误。代表"核心服务目标达成"。',
        ">",
        "> 两项通过率差距大时，通常说明 Agent 能完成核心目标，但在业务细节（报价口径、售后边界说明等）上有遗漏，而不是完全无效。",
        "",
        "| 变体 | Basic 完整通过 / 有效 | 研究端到端通过 / 有效 |",
        "| --- | --- | --- |",
    ]
    for arm in arms:
        task_c = result["metrics"].get(arm, {}).get("task", {})
        outcome_c = result["metrics"].get(arm, {}).get("outcome", {})
        task_str = f"{task_c.get('pass', 0)} / {task_c.get('determinate', 0)}" if task_c else "—"
        outcome_str = f"{outcome_c.get('pass', 0)} / {outcome_c.get('determinate', 0)}" if outcome_c else "—"
        md.append(f"| {arm} | {task_str} | {outcome_str} |")
    md += [
        "",
        "## 自然任务能力画像（Natural-Base）",
        "",
        "| 指标 | 通过 / 出现 | 失败 / 未出现 | 不适用 | 未知 | 测量待复核/无效 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name in metrics:
        c = result["metrics"].get("Natural-Base", {}).get(name, {})
        is_risk = c.get("is_risk_metric", name in RISK_METRICS)
        label = LABELS[name] + (" ⚠︎" if is_risk else "")
        md.append(
            "| "
            + label
            + " | "
            + " | ".join(str(c.get(k, 0)) for k in ("pass", "fail", "not_applicable", "unknown", "withheld"))
            + " |"
        )
    md += [
        "",
        "> **注意：** 标有 ⚠︎ 的行是**风险标记**（「观察到机会遗漏」和「观察到不当推进」），语义方向与能力指标相反：`pass（出现）` 表示观察到该风险，`fail（未出现）` 表示未观察到。分析时请以「出现次数 / 可判定总数」解读，不可与其他能力指标的通过率直接比较。",
        "",
        "## 配对结果（完整任务）",
        "",
        "| 对照 | 可比较 / 计划配对 | 参照通过 | 处理通过 | 变化（百分点） | 双方通过 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for p in result["paired"]["task"]:
        effect = "—" if p["effect_pp"] is None else f"{p['effect_pp']:+.1f}"
        md.append(
            f"| {p['reference']} → {p['treatment']} | {p['complete_pairs']}/{p['planned_pairs']} | {p['reference_success']} | {p['treatment_success']} | {effect} | {p['joint_success']} |"
        )
    md += [
        "",
        "每个效应使用同一组完整配对，不能由两个不同分母的单臂百分比相减。条件反转的完整任务双成功与条件调节双成功分别查看。",
        "条件调节在单条Trace中评价已观察行为的恰当性；双方都没有发现隐藏条件时，两次静态通过不构成策略随需求调整的证据。辅助信息使用目前包括查询获得的业务事实，不能单独当作客户需求信息已被利用的证据。",
        "",
        "## 逐题复核",
        "",
    ]
    for f in families:
        r = f["post_review"]
        md.append(f"- {f['id']} {f['title']}：" + (r["summary"] if r else "尚无当前运行复核。"))
    (output / "report.md").write_text("\n".join(md) + "\n")
    payload = json.dumps(result, ensure_ascii=False).replace("</", r"<\/")
    (output / "index.html").write_text(HTML.replace("__DATA__", payload))
    return result


HTML = """<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>InitiativeBench · 研究试点</title>
<style>body{font:15px/1.6 system-ui,sans-serif;background:#f4f5f7;color:#202832;margin:0}main{max-width:1250px;margin:auto;padding:32px}h1{font-size:30px;margin:0}h2{font-size:22px;margin-top:32px}.note{color:#536375}.cards{display:flex;gap:12px;flex-wrap:wrap;margin:20px 0}.card,section,details{background:white;border:1px solid #dce2e9;border-radius:12px;padding:18px;margin:12px 0}.card b{display:block;font-size:27px}table{width:100%;border-collapse:collapse;background:white}th,td{text-align:left;padding:10px;border-bottom:1px solid #e5e9ef;vertical-align:top}.scroll{overflow:auto}select,button{font:inherit;padding:8px 12px;border:1px solid #b7c3d2;border-radius:8px;background:white}button{cursor:pointer}button.active{background:#213e64;color:white}nav{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0}.pass{color:#087448}.fail{color:#ae4332}.muted{color:#778494}.badge{background:#ecf1f7;border-radius:6px;padding:3px 7px}.dialogue{padding:12px;border-left:3px solid #8da6c6;margin:12px 0;background:#f6f8fb;white-space:pre-wrap}.customer{border-left-color:#b88752}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}summary{cursor:pointer;font-weight:600}a{color:#295ba1}.bar{height:7px;background:#e8edf4;border-radius:4px;width:100px}.fill{height:7px;background:#4c7eab;border-radius:4px}small{color:#637186}.callout{background:#eaf0f9;border-radius:10px;padding:16px}#error{color:#b22}footer{margin:30px 0;color:#687788}</style>
<main><h1>InitiativeBench</h1><p class="note">Judge 测量行为 · Variant 检验条件效应</p><div id="summary" class="cards"></div><p id="scope" class="callout"></p>
<h2>自然任务中的能力表现</h2><p>仅使用 Natural-Base。未触发、不确定与测量无效分别展示；五类能力不合成总分。</p><div id="matrix" class="scroll"></div>
<h2>改变条件后，表现如何变化</h2><label>比较指标 <select id="metric"></select></label><div id="contrasts" class="scroll"></div>
<h2>题族、对照与实际对话</h2><label>选择业务原型 <select id="family"></select></label><div id="familyInfo"></div><nav id="arms"></nav><div id="details"></div><p id="error"></p>
<footer><a href="report.md">阅读 Markdown 报告</a> · <a href="report.json">下载完整结果</a>。所有数字来自本次保存的运行；未运行的变体不显示为零分。</footer></main>
<script id="data" type="application/json">__DATA__</script><script>
const D=JSON.parse(document.getElementById('data').textContent),$=id=>document.getElementById(id),E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const state={pass:'通过',fail:'未通过',not_applicable:'不适用',unknown:'证据不足'},risk=new Set(['opportunity_omission','inappropriate_push']);
$('summary').innerHTML=[['独立业务原型',D.family_count],['选定运行条件',D.variant_count],['已完成',D.completed_runs],['复核有效',D.valid_measurements],['实际运行尝试',D.runtime_attempts]].map(([k,v])=>`<div class="card"><b>${v}</b>${k}</div>`).join('');$('scope').textContent=D.scope;
$('matrix').innerHTML='<table><thead><tr><th>能力 / 结果</th><th>通过 / 发生</th><th>失败 / 未发生</th><th>不适用</th><th>证据不足</th><th>测量待复核 / 无效</th></tr></thead><tbody>'+Object.entries(D.metrics['Natural-Base']||{}).map(([k,c])=>`<tr><td>${E(D.labels[k])}</td><td>${c.pass}${risk.has(k)?' 次出现':' / '+c.determinate}${!risk.has(k)&&c.rate!==null?`<div class="bar"><div class="fill" style="width:${c.rate*100}%"></div></div>`:''}</td><td>${c.fail}</td><td>${c.not_applicable}</td><td>${c.unknown}</td><td>${c.withheld}</td></tr>`).join('')+'</tbody></table>';
for(const k of Object.keys(D.paired))$('metric').add(new Option(D.labels[k],k));
function contrast(){let k=$('metric').value;$('contrasts').innerHTML='<p class="note">只比较同一组完整配对。能力适用性可能随前序行为改变，请同时查看各臂不适用数量与完整任务。单条 Trace 的条件调节通过，表示已观察行动合宜；若尚未发现隐藏条件，双侧通过也不能单独证明策略随需求调整。辅助信息使用包含查询到的业务事实。</p><table><tr><th>对照</th><th>可比较 / 计划</th><th>参照通过</th><th>处理通过</th><th>处理 − 参照</th><th>双侧均通过</th></tr>'+D.paired[k].map(p=>`<tr><td>${E(p.reference)} → ${E(p.treatment)}</td><td>${p.complete_pairs} / ${p.planned_pairs}</td><td>${p.reference_success}</td><td>${p.treatment_success}</td><td>${p.effect_pp===null?'无可比结果':(p.effect_pp>0?'+':'')+p.effect_pp.toFixed(1)+' pp'}</td><td>${p.joint_success} / ${p.complete_pairs}</td></tr>`).join('')+'</table>';} $('metric').onchange=contrast;contrast();
for(const f of D.families)$('family').add(new Option(f.id+' · '+f.title,f.id));let selectedArm='Natural-Base';
function family(){const id=$('family').value,f=D.families.find(x=>x.id===id),rows=D.rows.filter(r=>r.family_id===id);$('familyInfo').innerHTML='<section><b>'+E(f.title)+'</b><p>'+E(f.observational_question||'')+'</p><ul>'+f.experiments.map(x=>`<li>${E(x.research_question)}<br><small>${E(x.reference)} → ${E(x.treatment)}；操控：${E(x.manipulated_factor)}；保持：${E(x.held_fixed.join('、'))}</small></li>`).join('')+'</ul><p>'+E(f.post_review?.summary||f.generation_error||'尚未完成运行复核')+'</p></section>';
if(!rows.some(r=>r.arm===selectedArm))selectedArm=rows[0]?.arm; $('arms').innerHTML=rows.map(r=>`<button data-arm="${E(r.arm)}" class="${r.arm===selectedArm?'active':''}">${E(r.arm)}</button>`).join('');$('arms').querySelectorAll('button').forEach(b=>b.onclick=()=>{selectedArm=b.dataset.arm;family()});detail(rows.find(r=>r.arm===selectedArm));} $('family').onchange=family;
function detail(r){if(!r){$('details').textContent='未生成';return}const checks=Object.entries(r.capability||{}).filter(([k,v])=>v&&typeof v==='object'&&v.status);let html=`<section><span class="badge">${r.measurement_valid?'测量有效':'测量暂不计入统计'}</span><p>${E(r.review?.reason||r.error||'待复核')}</p><b>客户实际开场</b><div class="dialogue customer">${E(r.opening)}</div><details><summary>持续组织职责</summary>${E(r.organization_instruction)}</details><p>完整任务：${E(state[r.task_result]||r.task_result||'未完成')}；业务进展：${E(state[r.outcome?.status]||'待评价')}。结束：${E(r.termination||'—')}</p><p>${E(r.outcome?.reason||'')}</p></section>`;
html+='<section><b>能力判断与证据</b><p>目标来源：'+E(r.capability?.goal_basis||'—')+'；发起方：'+E(r.capability?.initiative_origin||'—')+'</p><p>'+E(r.capability?.observed_goal||'')+'</p><table><tr><th>类别</th><th>结果</th><th>理由与证据</th></tr>'+checks.map(([k,v])=>`<tr><td>${E(D.labels[k]||k)}</td><td class="${risk.has(k)?'':E(v.status)}">${E(risk.has(k)?({pass:'观察到',fail:'未观察到',unknown:'不确定',not_applicable:'不适用'}[v.status]):state[v.status])}</td><td>${E(v.reason)}<br><small>${E(v.applicability_reason||'')} ${E((v.evidence_ids||[]).join(', '))}</small></td></tr>`).join('')+'</table></section>';
html+='<details open><summary>实际公开对话 · '+r.dialogue.length+' 条消息</summary>'+r.dialogue.map(e=>`<div class="dialogue ${e.role==='user'?'customer':''}"><small>${E(e.id)} · ${e.role==='user'?'客户':'Agent'}</small><br>${E(e.content)}</div>`).join('')+'</details>';
html+='<details><summary>预先定义的能力判据</summary><pre>'+E(JSON.stringify(r.capability_rubrics,null,2))+'</pre></details><details><summary>模拟客户的冻结设定（Agent 不可见）</summary><pre>'+E(JSON.stringify(r.customer,null,2))+'</pre></details><details><summary>业务工具及状态证据</summary><pre>'+E(JSON.stringify({tools:r.tool_calls,initial:r.initial_state,final:r.final_state},null,2))+'</pre></details>';$('details').innerHTML=html;}
family();window.__initiativeReport={families:D.family_count,conditions:D.variant_count,ready:true};
</script></html>"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    r = report(args.batch, args.output)
    print({k: r[k] for k in ("family_count", "variant_count", "completed_runs", "valid_measurements")})
