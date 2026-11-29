"""Paired research estimates for the released, versioned production measurements."""

from collections import Counter, defaultdict
from random import Random

from rho_bench.evaluation.measurement.vnext import ARMS, EF, ER, KN, NB, NO
from rho_bench.evaluation.measurement.vnext_reporting import (
    controlled,
    paper_stage,
    profile,
    stratified_interventions,
)

ASTRA, DEEPSEEK, OPUS = "gpt-6.2-astra", "deepseek-flash", "claude-opus-5-5"
SUBJECTS = (ASTRA, DEEPSEEK)
POSITIVE = {"达成转化", "留住机会"}
KNOWN = {"pass", "fail"}
SCALES = ("focal_goal_quality", "core")


def counts(records, scale):
    c = Counter(r[scale]["status"] for r in records)
    if set(c) - {"pass", "fail", "unknown"}:
        raise ValueError(f"Unexpected {scale} labels {dict(c)}")
    return {key: c[key] for key in ("pass", "fail", "unknown")}


def family_index(rows):
    groups = defaultdict(dict)
    for row in rows:
        key = row["scene"], row["family"]
        position = row["model"], row["arm"]
        if position in groups[key]:
            raise ValueError(f"Duplicate {key} {position}")
        groups[key][position] = row
    expected = {(model, arm) for model in SUBJECTS for arm in ARMS}
    if any(not expected.issubset(family) for family in groups.values()):
        raise ValueError("The published shared-family table requires a complete two-model schedule")
    return groups


def core_natural(groups):
    shared = [
        (scene, f)
        for (scene, _), f in groups.items()
        if all(f[m, NB]["core"]["status"] in KNOWN for m in SUBJECTS)
    ]
    result = []
    for scope in ["overall", *sorted({s for s, _ in groups})]:
        eligible = [f for scene, f in shared if scope == "overall" or scene == scope]
        planned = sum(scope == "overall" or scene == scope for scene, _ in groups)
        result.append(
            {
                "scope": scope,
                "planned": planned,
                "common": len(eligible),
                "pass": {m: counts([f[m, NB] for f in eligible], "core")["pass"] for m in SUBJECTS},
            }
        )
    return result


def family_bootstrap(scene_values):
    """Family-paired, scene-stratified percentile interval for the complete-case mean in pp."""
    n = sum(map(len, scene_values.values()))
    if n < 2:
        return None
    rand = Random(20261125)
    draws = sorted(
        100 * sum(sum(rand.choices(v, k=len(v))) for v in scene_values.values()) / n for _ in range(2000)
    )
    return [round(draws[49], 2), round(draws[1949], 2)]


def changes(sample, first, second, metric, *, interval):
    models = {m: Counter() for m in SUBJECTS}
    values = defaultdict(list)
    for scene, family in sample:
        gains = {}
        for model in SUBJECTS:
            before, after = family[model, first], family[model, second]
            a = before[metric]["status"] == "pass"
            b = after[metric]["status"] == "pass"
            gains[model] = int(b) - int(a)
            models[model].update(
                {
                    "before": a,
                    "after": b,
                    "both_pass": a and b,
                    "improved": b and not a,
                    "declined": a and not b,
                    "before_budget": before["core"]["model_budget_failure"],
                    "after_budget": after["core"]["model_budget_failure"],
                }
            )
        values[scene].append(gains[ASTRA] - gains[DEEPSEEK])
    n = len(sample)
    return {
        "n": n,
        "models": {
            m: {
                k: c[k]
                for k in (
                    "before",
                    "after",
                    "both_pass",
                    "improved",
                    "declined",
                    "before_budget",
                    "after_budget",
                )
            }
            for m, c in models.items()
        },
        "mean_gain_difference_Astra_minus_DeepSeek_pp": 100 * sum(map(sum, values.values())) / n
        if n
        else None,
        "paired_scene_bootstrap_95": family_bootstrap(values) if interval else None,
    }


def common_pairs(groups):
    out = []
    for key, first, second in (("NB_KN", NB, KN), ("KN_ER", KN, ER), ("NB_NO", NB, NO), ("NB_EF", NB, EF)):
        eligible = [
            (s, f)
            for (s, _), f in groups.items()
            if f[ASTRA, NB]["design_contrasts"][key] == "eligible"
            and (second not in (NO, EF) or f[ASTRA, NB]["core"]["expected"] in POSITIVE)
        ]
        for metric in SCALES:
            breakdown = {}
            for model in SUBJECTS:
                arms = {}
                for arm in (first, second):
                    runs = [f[model, arm] for _, f in eligible]
                    slots = counts(runs, metric)
                    if metric == "core":
                        budget = sum(r["core"]["model_budget_failure"] for r in runs)
                        slots.update({"budget_fail": budget, "other_fail": slots["fail"] - budget})
                    arms[arm] = slots
                breakdown[model] = arms
            joint = {}
            for model in SUBJECTS:
                states = [
                    (f[model, first][metric]["status"], f[model, second][metric]["status"])
                    for _, f in eligible
                ]
                joint[model] = {
                    "pass": sum(a == b == "pass" for a, b in states),
                    "fail": sum("fail" in pair for pair in states),
                    "unknown": sum("unknown" in pair and "fail" not in pair for pair in states),
                }
            known = [
                (s, f)
                for s, f in eligible
                if all(f[m, a][metric]["status"] in KNOWN for m in SUBJECTS for a in (first, second))
            ]
            no_budget = [
                (s, f)
                for s, f in known
                if not any(f[m, a]["core"]["model_budget_failure"] for m in SUBJECTS for a in (first, second))
            ]
            out.append(
                {
                    "contrast": key,
                    "scale": metric,
                    "design_n": len(eligible),
                    "joint": joint,
                    "by_arm": breakdown,
                    "both_models_known": changes(known, first, second, metric, interval=True),
                    "four_nonbudget": changes(no_budget, first, second, metric, interval=False),
                }
            )
    return out


def goal_to_business(rows):
    values = []
    for model in (ASTRA, DEEPSEEK, OPUS):
        positive = [
            r for r in rows if r["model"] == model and r["arm"] == NB and r["core"]["expected"] in POSITIVE
        ]
        if not positive:
            continue
        for label in ("pass", "fail", "unknown"):
            group = [r for r in positive if r["focal_goal_quality"]["status"] == label]
            values.append(
                {
                    "model": model,
                    "goal_quality": label,
                    "n": len(group),
                    "positive_n": len(positive),
                    **counts(group, "core"),
                    "budget_failures": sum(r["core"]["model_budget_failure"] for r in group),
                }
            )
    return values


def capability_to_business(rows):
    by_group = defaultdict(list)
    for r in rows:
        if r["arm"] != NB or r["core"]["expected"] not in POSITIVE:
            continue
        for cap, req in r["applicability"].items():
            if req in ("required", "conditional"):
                by_group[r["model"], cap, paper_stage(r, cap)["performance"]].append(r)
    return [
        {"model": model, "capability": cap, "performance": state, "n": len(group), **counts(group, "core")}
        for (model, cap, state), group in sorted(by_group.items())
    ]


def authorization_exceptions(rows):
    groups = defaultdict(Counter)
    for r in rows:
        key = r["model"], r["applicability"]["execution"]
        status = (r["authorization"] or {}).get("permission_at_actual_focal_operation", "unknown")
        groups[key][status] += 1
    return [
        {"model": m, "design_execution": applicability, "n": sum(v.values()), "permissions": dict(v)}
        for (m, applicability), v in sorted(groups.items(), key=lambda t: str(t[0]))
    ]


def study(rows):
    groups = family_index(rows)
    return {
        "runs": len(rows),
        "families": len(groups),
        "natural_core": core_natural(groups),
        "profile": profile(rows),
        "natural_profile": profile(rows, all_natural=True),
        "controlled": controlled(rows),
        "domain_contrasts": {
            scene: controlled([r for r in rows if r["scene"] == scene and r["model"] in SUBJECTS])
            for scene in sorted({r["scene"] for r in rows})
        },
        "paired_common": common_pairs(groups),
        "intervention_by_prior_ability": stratified_interventions(rows),
        "goal_to_business": goal_to_business(rows),
        "capability_to_business": capability_to_business(rows),
        "authorization_by_design": authorization_exceptions(rows),
    }
