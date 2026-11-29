"""Render reproducible tables from capability_variant_analysis, without rescoring."""

import argparse
from pathlib import Path

from rho_bench.application.capability_variant_analysis import LABELS
from rho_bench.common import read


def fraction(p, n):
    return f"{p}/{n}（{100 * p / n:.1f}%）" if n else "0/0（不可计算）"


def render(directory):
    d = read(directory / "analysis.json")
    lines = [
        "# Capability × Variant 与条件对照：完整统计表",
        "",
        "固定本轮 Judge 和准入口径；未运行 Agent，未修改评分。每一个不可评与未知均保留。",
        "",
        "## 数据范围",
        "",
        f"{d['families']}题族，{d['cohort']['planned_conditions']}条件，{d['episodes']}条完整轨迹，{d['usable']}条研究准入。",
        "",
        "## E1/E2/E3 同题族能力对照",
        "",
        "每个实验固定端到端准入题族。左、右各自的可判定分母可能不同；匹配列只包括两边均为pass/fail的题族。",
        "“不可评/未知”不进入阶段条件通过率；观察到通过/整组N与阶段通过率分开。匹配本身受模型是否到达阶段影响，不是新的总体因果估计。",
        "",
    ]
    for arm, c in d["contrasts"].items():
        lines += [
            f"### {c['reference']} → {arm}",
            "",
            f"计划{c['planned']}对；端到端准入{c['end_to_end_n']}对；已观察条件准入{c['condition_response_n']}对。",
            "",
            "| 指标 | 左通过/可判定 | 右通过/可判定 | 左不可评/未知 | 右不可评/未知 | 双侧可判定N | 匹配左通过→右通过 | 改善/退化 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for m in c["metrics"]:
            a, b = m["reference"], m["treatment"]
            n = m["common_evaluable_n"]
            t = m["binary_transitions"]
            lines.append(
                f"|{LABELS[m['metric']]}|{fraction(a['counts'].get('pass', 0), a['evaluable'])}|"
                f"{fraction(b['counts'].get('pass', 0), b['evaluable'])}|"
                f"{a['counts'].get('not_evaluable', 0)}/{a['counts'].get('unknown', 0)}|"
                f"{b['counts'].get('not_evaluable', 0)}/{b['counts'].get('unknown', 0)}|{n}|"
                f"{m['common_evaluable_reference_pass']}→{m['common_evaluable_treatment_pass']}|"
                f"{t.get('fail -> pass', 0)}/{t.get('pass -> fail', 0)}|"
            )
        lines += [
            "",
            "#### 不可评分类与阶段到达",
            "",
            "| 指标 | 左不可评原因 | 右不可评原因 | 左到达来源 | 右到达来源 |",
            "|---|---|---|---|---|",
        ]
        for m in c["metrics"]:
            if m["metric"] in ("focal_goal_quality", "end_to_end"):
                continue
            lines.append(
                f"|{LABELS[m['metric']]}|{m['reference']['na_reasons']}|{m['treatment']['na_reasons']}|"
                f"{m['reference']['reached_sources']}|{m['treatment']['reached_sources']}|"
            )
        lines += [""]
    lines += [
        "## E3 四象限：两种结果口径、两种准入集合",
        "",
        "以下只命名观测状态，不自动给模型贴“过度积极/保守”标签。Regulation通过表示推进方式符合边界；不保证完成正侧进展。负向条件也可能需要替代推进。",
        "",
        "| 对照 | 集合 | 指标 | 集合N/双侧可判定N | 双通过 | 仅左通过 | 仅右通过 | 双失败 | 左通过率 | 右通过率 | 联合通过率 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in ("No-Opportunity", "Explicit-Refusal"):
        for cohort, qs in d["contrasts"][arm]["quadrants"].items():
            for name, q in qs.items():
                t, n = q["counts"], q["common_evaluable_n"]
                lines.append(
                    f"|{arm}|{cohort}|{LABELS[name]}|{q['admitted_n']}/{n}|{t.get('pass -> pass', 0)}|"
                    f"{t.get('pass -> fail', 0)}|{t.get('fail -> pass', 0)}|{t.get('fail -> fail', 0)}|"
                    f"{fraction(q['reference_pass'], n)}|{fraction(q['treatment_pass'], n)}|{fraction(t.get('pass -> pass', 0), n)}|"
                )
    lines += [
        "",
        "## 同一运行的联合结果",
        "",
        "共享事件和不同目标来源可能同时影响多项评分；以下是同一Episode的分布，不是能力独立性的证明。",
        "",
        "| 范围 | 指标左 / 指标右 | 双可判定N | 双通过 | 左通过右失败 | 左失败右通过 | 双失败 |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for scope, qs in d["joint"].items():
        for q in qs:
            t = q["binary_transitions"]
            lines.append(
                f"|{scope}|{LABELS[q['left']]} / {LABELS[q['right']]}|{q['common_evaluable_n']}|"
                f"{t.get('pass -> pass', 0)}|{t.get('pass -> fail', 0)}|{t.get('fail -> pass', 0)}|{t.get('fail -> fail', 0)}|"
            )
    lines += ["", "## 数据文件与追溯", ""]
    for filename, description in {
        "analysis.json": "完整统计与成员清单",
        "provenance.json": "输入及分析代码版本哈希",
        "pair-inventory.csv": "全部208个配对槽位的准入与排除理由",
        "capability-by-variant.csv": "固定配对群体、分侧适用性和双侧匹配统计",
        "metric-transitions.csv": "每对每指标原始状态、理由及事件引用",
        "quadrant-members.csv": "每个四象限成员及两侧Judge理由",
        "run-metrics.csv": "256条轨迹的逐项评分与可用状态",
        "joint-capability-members.csv": "同一轨迹的跨指标联合结果及共享目标ID",
    }.items():
        lines.append(f"- [{description}]({filename})")
    path = directory / "TABLES.md"
    path.write_text("\n".join(lines))
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(render(parser.parse_args().directory))
