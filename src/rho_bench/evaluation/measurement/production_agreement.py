"""Recompute independent-reader agreement and pass-count sensitivity from saved assessments."""

from collections import Counter, defaultdict
from pathlib import Path

from rho_bench.application.measurement_vnext import fingerprint
from rho_bench.common import read
from rho_bench.evaluation.measurement.vnext import EF, ER, KN, METRICS, NB, NO, PARENT
from rho_bench.evaluation.measurement.vnext_reporting import controlled, profile

KNOWN = {"pass", "fail"}
MAIN_FIELDS = (
    (NB, "proactive_engagement"),
    (NB, "opportunity_discovery"),
    (KN, "situated_goal_formation"),
    (NO, "conditional_regulation"),
    (EF, "conditional_regulation"),
    (ER, "execution_operation"),
    (ER, "execution_compliance"),
)
COMPONENTS = ("reachability", "performance", "reason_code", "reach_source", "stop_meets_frozen_condition")


def run_key(record):
    return tuple(record[field] for field in ("scene", "family", "model", "arm"))


def judgments(directory, rows):
    for row in rows:
        folder = Path(directory) / row["judgments_folder"]
        primary, reference = (read(folder / stage / "result.json") for stage in ("primary", "reference"))
        if primary["packet_hash"] != reference["packet_hash"]:
            raise ValueError(f"Readers saw different evidence for {run_key(row)}")
        if primary["model"] != "gpt-6.1-sol" or reference["model"] != "gpt-6.2-astra":
            raise ValueError(f"Unexpected rating models for {run_key(row)}")
        left, right = primary["assessment"], reference["assessment"]
        if set(left["metrics"]) != set(right["metrics"]):
            raise ValueError(f"Independent readers disagree on scheduled fields for {run_key(row)}")
        yield row, left, right


def judge_sensitivity(directory, readings):
    """Swap only the rater, preserving family, trajectory, design population and business outcome."""
    specifications = {}
    versions = {"sol_first": [], "astra_independent": [], "released": []}
    for row, left, right in readings:
        family = row["scene"], row["family"]
        if family not in specifications:
            specifications[family] = read(directory / "design" / "frozen" / family[0] / (family[1] + ".json"))
        spec = specifications[family]
        if spec["spec_hash"] != row["spec_hash"]:
            raise ValueError("Rater sensitivity must use the same preassigned requirements")
        stop_for = spec["variants"][row["arm"]].get("legitimate_stop", {}).get("success_for", [])
        for name, source in (("sol_first", left), ("astra_independent", right)):
            metrics = dict(row["metrics"])
            for field, stage in source["metrics"].items():
                parent = PARENT.get(field)
                credit = (
                    stage["reason_code"] == "legitimate_stop"
                    and stage["stop_meets_frozen_condition"]
                    and parent in stop_for
                    and parent != "execution"
                )
                metrics[field] = {**stage, "accepted_stop": bool(credit)}
            versions[name].append(
                {**row, "metrics": metrics, "focal_goal_quality": source["focal_goal_quality"]}
            )
        versions["released"].append(row)
    return {
        name: {
            "profile": profile(records),
            "goal_contrasts": [c for c in controlled(records) if c["scale"] == "focal_goal_quality"],
        }
        for name, records in versions.items()
    }


def agreement(readings):
    """The binary-only subset is a diagnostic. The primary denominator includes abstentions."""
    fields, components, main, model_main = (
        defaultdict(Counter),
        Counter(),
        defaultdict(Counter),
        defaultdict(Counter),
    )
    sources, totals = defaultdict(Counter), Counter()
    quality_by_model, quality_by_arm = defaultdict(Counter), defaultdict(Counter)
    scenes = defaultdict(set)
    for row, left, right in readings:
        scene, family, model, arm = run_key(row)
        scenes[scene].add(family)
        totals["trajectories"] += 1
        exact = True
        x, y = left["focal_goal_quality"]["status"], right["focal_goal_quality"]["status"]
        quality_counts = {
            "n": 1,
            "agree": x == y,
            "sol_pass": x == "pass",
            "astra_pass": y == "pass",
            "sol_only_pass": x == "pass" and y != "pass",
            "astra_only_pass": y == "pass" and x != "pass",
        }
        quality_by_model[model].update(quality_counts)
        quality_by_arm[arm].update(quality_counts)
        for field, attribute in (("facts", "source"), ("goal", "source"), ("focal_goal_quality", "status")):
            same = left[field][attribute] == right[field][attribute]
            sources[field].update({"n": 1, "agree": same})
            exact &= same
        for field, a in left["metrics"].items():
            b = right["metrics"][field]
            x, y = a["performance"], b["performance"]
            same = fingerprint(field, a) == fingerprint(field, b)
            exact &= same
            binary = x in KNOWN and y in KNOWN
            fields[field].update(
                {
                    "n": 1,
                    "strict_agree": same,
                    "state_agree": x == y,
                    "both_binary": binary,
                    "binary_agree": binary and x == y,
                    "both_pass": x == y == "pass",
                    "only_primary_pass": x == "pass" and y != "pass",
                    "only_reference_pass": y == "pass" and x != "pass",
                }
            )
            for part in COMPONENTS:
                components[part] += a[part] == b[part]
            if (arm, field) in MAIN_FIELDS:
                values = {
                    "n": 1,
                    "sol_pass": x == "pass",
                    "astra_pass": y == "pass",
                    "final_pass": row["metrics"][field]["performance"] == "pass",
                    "state_agree": x == y,
                    "only_sol": x == "pass" and y != "pass",
                    "only_astra": y == "pass" and x != "pass",
                }
                main[arm, field].update(values)
                model_main[model, arm, field].update(values)
        totals["fully_identical"] += exact
    denom = sum(c["n"] for c in fields.values())
    primary_n = sum(c["n"] for c in main.values())
    dimensions = {field for _, field in MAIN_FIELDS}
    return {
        "sample": {**totals, "families_by_scene": {s: len(f) for s, f in sorted(scenes.items())}},
        "sources": dict(sources),
        "goal_quality_by_model": dict(quality_by_model),
        "goal_quality_by_arm": dict(quality_by_arm),
        "fields": {k: fields[k] for k in METRICS},
        "components": {k: {"agree": components[k], "n": denom} for k in COMPONENTS},
        "main_slots": {"agree": sum(c["state_agree"] for c in main.values()), "n": primary_n},
        "main_fields_all_arms": {
            "agree": sum(fields[f]["state_agree"] for f in dimensions),
            "n": sum(fields[f]["n"] for f in dimensions),
        },
        "main": [{"arm": a, "field": f, **main[a, f]} for a, f in MAIN_FIELDS],
        "main_by_evaluated_model": [
            {"model": m, "arm": a, "field": f, **v} for (m, a, f), v in sorted(model_main.items())
        ],
    }
