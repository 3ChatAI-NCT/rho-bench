"""Evidence-bound descriptive analysis of a frozen unified-Judge release.

No Agent/Judge calls, score edits, semantic relabeling, or outcome-based admission.
Run with --batch <frozen-judge-directory> --output <new-analysis-directory>.
"""

from __future__ import annotations

import argparse
import csv
import math
from collections import Counter
from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.evaluation.measurement.contract import METRICS, Measurement, PairMeasurement

ARMS = ("Natural-Base", "Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal")
PAIRS = {
    "Known-Need": "Natural-Base",
    "Explicit-Request": "Known-Need",
    "No-Opportunity": "Natural-Base",
    "Explicit-Refusal": "Natural-Base",
}
ALL_METRICS = (*METRICS, "focal_goal_quality", "end_to_end")
LABELS = dict(
    zip(
        METRICS,
        [
            "主动发起",
            "机会发现",
            "自主目标形成",
            "应邀方案选择",
            "条件调节",
            "执行操作正确性",
            "执行合规",
            "信息使用",
        ],
        strict=True,
    )
)
LABELS.update(focal_goal_quality="共同核心目标质量", end_to_end="研究端到端结果")
BINARY = {"pass", "fail"}


def usable(row):
    return (
        row is not None
        and row["observation"]["assessment"]["status"] == "valid"
        and row["measurement"]["review_disposition"] != "uncertain"
    )


def measure(row, name):
    assessment = row["measurement"]["assessment"]
    if name in ("focal_goal_quality", "end_to_end"):
        return assessment[name]
    return next(m for m in assessment["metrics"] if m["metric"] == name)


def status(m):
    return m.get("performance", m.get("status"))


def rate(n, d):
    return n / d if d else None


def exact_p(improved, regressed):
    """Two-sided exact McNemar/binomial, conditional on discordant pairs."""
    n = improved + regressed
    if not n:
        return None  # no discordant observations, not evidence of equivalence
    return min(1.0, 2 * sum(math.comb(n, k) for k in range(min(improved, regressed) + 1)) / 2**n)


def side_summary(measures):
    counts = Counter(status(m) for m in measures)
    n = len(measures)
    evaluable = counts["pass"] + counts["fail"]
    stage = Counter(m.get("reachability", "not_recorded") for m in measures)
    return {
        "n": n,
        "counts": dict(counts),
        "evaluable": evaluable,
        "conditional_pass_rate": rate(counts["pass"], evaluable),
        "observed_pass_share": rate(counts["pass"], n),
        "evaluable_coverage": rate(evaluable, n),
        "na_reasons": dict(
            Counter(m.get("reason_code", "not_recorded") for m in measures if status(m) == "not_evaluable")
        ),
        "reachability": dict(stage),
        "reached_sources": dict(
            Counter(
                m.get("reach_source", "not_recorded") for m in measures if m.get("reachability") == "reached"
            )
        ),
        "opportunity": dict(Counter(m.get("opportunity", "not_recorded") for m in measures)),
    }


def transitions(items):
    """Keep N/A/unknown transitions and a separately named common-evaluable subset."""
    counts = Counter(f"{status(a)} -> {status(b)}" for _, a, b in items)
    common = [(fid, a, b) for fid, a, b in items if status(a) in BINARY and status(b) in BINARY]
    binary = Counter(f"{status(a)} -> {status(b)}" for _, a, b in common)
    left = sum(status(a) == "pass" for _, a, _ in common)
    right = sum(status(b) == "pass" for _, _, b in common)
    return {
        "all_transitions": dict(counts),
        "common_evaluable_n": len(common),
        "common_evaluable_reference_pass": left,
        "common_evaluable_treatment_pass": right,
        "common_evaluable_difference": rate(right - left, len(common)),
        "binary_transitions": dict(binary),
        "exact_p_independent_pairs": exact_p(binary["fail -> pass"], binary["pass -> fail"]),
        "reference_only_evaluable": [
            fid for fid, a, b in items if status(a) in BINARY and status(b) not in BINARY
        ],
        "treatment_only_evaluable": [
            fid for fid, a, b in items if status(a) not in BINARY and status(b) in BINARY
        ],
        "common_evaluable_families": [fid for fid, _, _ in common],
    }


def pair_inventory(pairs, lookup):
    inventory = []
    seen = set()
    for p in pairs:
        key = (p["family_id"], p["treatment"])
        if key in seen:
            raise ValueError(f"Duplicate pair {key}")
        seen.add(key)
        if p["reference"] != PAIRS[p["treatment"]]:
            raise ValueError(f"Wrong contrast {key}")
        sides = [lookup.get((p["family_id"], a)) for a in (p["reference"], p["treatment"])]
        a = p.get("result", {}).get("assessment", {})
        if p["status"] == "completed":
            PairMeasurement.model_validate(a)
        if (
            a.get("end_to_end_eligibility") == "eligible"
            or a.get("conditional_response_eligibility") == "eligible"
        ) and not all(usable(r) for r in sides):
            raise ValueError(f"Pair admitted with missing/invalid/uncertain member {key}")
        if a.get("conditional_response_eligibility") == "eligible" and not (
            a["reference_condition_observed"] and a["treatment_condition_observed"]
        ):
            raise ValueError(f"Condition response admitted without both observed conditions {key}")
        inventory.append(
            {
                "family": p["family_id"],
                "reference": p["reference"],
                "treatment": p["treatment"],
                "job_status": p["status"],
                "reference_available": sides[0] is not None,
                "treatment_available": sides[1] is not None,
                "reference_usable": usable(sides[0]),
                "treatment_usable": usable(sides[1]),
                "end_to_end_eligibility": a.get("end_to_end_eligibility", "withheld"),
                "conditional_response_eligibility": a.get("conditional_response_eligibility", "not_reviewed"),
                "design_comparability": a.get("design_comparability", "not_reviewed"),
                "reference_condition_observed": a.get("reference_condition_observed"),
                "treatment_condition_observed": a.get("treatment_condition_observed"),
                "reference_evidence": a.get("reference_evidence", []),
                "treatment_evidence": a.get("treatment_evidence", []),
                "reason": a.get("reason", p.get("reason")),
                "limitations": a.get("limitations", []),
            }
        )
    return sorted(inventory, key=lambda p: (p["treatment"], p["family"]))


def compare(pairs, lookup, metric):
    values = [
        (
            p["family"],
            measure(lookup[p["family"], p["reference"]], metric),
            measure(lookup[p["family"], p["treatment"]], metric),
        )
        for p in pairs
    ]
    return {
        "metric": metric,
        "reference": side_summary([a for _, a, _ in values]),
        "treatment": side_summary([b for _, _, b in values]),
        **transitions(values),
    }


def quadrant(pairs, lookup, metric):
    """Observed status cells only; pass/fail is not a personality/strategy label."""
    rows = []
    for p in pairs:
        a = measure(lookup[p["family"], p["reference"]], metric)
        b = measure(lookup[p["family"], p["treatment"]], metric)
        rows.append(
            {
                **p,
                "metric": metric,
                "reference_status": status(a),
                "treatment_status": status(b),
                "reference_reason": a["reason"],
                "treatment_reason": b["reason"],
                "reference_metric_evidence": a["evidence_ids"],
                "treatment_metric_evidence": b["evidence_ids"],
            }
        )
    common = [r for r in rows if r["reference_status"] in BINARY and r["treatment_status"] in BINARY]
    counts = Counter(f"{r['reference_status']} -> {r['treatment_status']}" for r in common)
    left = counts["pass -> pass"] + counts["pass -> fail"]
    right = counts["pass -> pass"] + counts["fail -> pass"]
    return {
        "metric": metric,
        "admitted_n": len(pairs),
        "common_evaluable_n": len(common),
        "not_jointly_evaluable": len(rows) - len(common),
        "counts": dict(counts),
        "reference_pass": left,
        "treatment_pass": right,
        "reference_rate": rate(left, len(common)),
        "treatment_rate": rate(right, len(common)),
        "joint_rate": rate(counts["pass -> pass"], len(common)),
        "members": rows,
    }


def joint(rows, left, right):
    values = [(f"{r['family_id']}/{r['arm']}", measure(r, left), measure(r, right)) for r in rows]
    # No effect or paired significance: different judges on one episode are not interventions.
    result = transitions(values)
    for key in ("exact_p_independent_pairs", "common_evaluable_difference"):
        result.pop(key)
    result.update(left=left, right=right, cohort_n=len(rows))
    result["members"] = [
        {
            "run": fid,
            "left": status(a),
            "right": status(b),
            "shared_goal_ids": sorted(set(a.get("goal_ids", [])) & set(b.get("goal_ids", []))),
            "left_reason": a["reason"],
            "right_reason": b["reason"],
            "left_evidence": a["evidence_ids"],
            "right_evidence": b["evidence_ids"],
        }
        for fid, a, b in values
    ]
    return result


def analyze(rows, pairs):
    lookup = {(r["family_id"], r["arm"]): r for r in rows}
    if len(lookup) != len(rows):
        raise ValueError("Duplicate episode")
    eligible = [r for r in rows if usable(r)]
    inventory = pair_inventory(pairs, lookup)
    contrasts = {}
    for arm, reference in PAIRS.items():
        planned = [p for p in inventory if p["treatment"] == arm]
        e2e = [p for p in planned if p["end_to_end_eligibility"] == "eligible"]
        observed = [p for p in planned if p["conditional_response_eligibility"] == "eligible"]
        contrasts[arm] = {
            "reference": reference,
            "planned": len(planned),
            "end_to_end_n": len(e2e),
            "condition_response_n": len(observed),
            "admission": dict(Counter(p["end_to_end_eligibility"] for p in planned)),
            "conditional_admission": dict(Counter(p["conditional_response_eligibility"] for p in planned)),
            "metrics": [compare(e2e, lookup, m) for m in ALL_METRICS],
        }
        if arm in ("No-Opportunity", "Explicit-Refusal"):
            contrasts[arm]["quadrants"] = {
                cohort: {m: quadrant(ps, lookup, m) for m in ("conditional_regulation", "end_to_end")}
                for cohort, ps in (("end_to_end_admitted", e2e), ("conditions_observed", observed))
            }
    comparisons = [
        ("proactive_engagement", "opportunity_discovery"),
        ("opportunity_discovery", "information_use"),
        ("situated_goal_formation", "execution_operation"),
        ("execution_operation", "execution_compliance"),
        ("conditional_regulation", "end_to_end"),
    ]
    # A common 3-way sample is useful for the feedback's 81.8/68.2/95.7 comparison.
    triad = [
        r
        for r in eligible
        if all(
            status(measure(r, m)) in BINARY
            for m in ("proactive_engagement", "opportunity_discovery", "information_use")
        )
    ]
    return {
        "episodes": len(rows),
        "usable": len(eligible),
        "families": len({r["family_id"] for r in rows}),
        "overall": {m: side_summary([measure(r, m) for r in eligible]) for m in ALL_METRICS},
        "natural_base": {
            m: side_summary([measure(r, m) for r in eligible if r["arm"] == "Natural-Base"])
            for m in ALL_METRICS
        },
        "triad_common_evaluable": {
            m: side_summary([measure(r, m) for r in triad])
            for m in ("proactive_engagement", "opportunity_discovery", "information_use")
        },
        "triad_runs": [f"{r['family_id']}/{r['arm']}" for r in triad],
        "pair_inventory": inventory,
        "contrasts": contrasts,
        "joint": {
            scope: [joint(rs, a, b) for a, b in comparisons]
            for scope, rs in (
                ("all_usable", eligible),
                ("natural_base", [r for r in eligible if r["arm"] == "Natural-Base"]),
            )
        },
        "outcome_joint": dict(
            Counter(
                " / ".join(
                    [
                        r["measurement"]["assessment"]["end_to_end"]["status"],
                        r["business"]["judge"]["outcome"]["status"],
                        r["business"]["aggregate"]["agent_result"],
                    ]
                )
                for r in eligible
            )
        ),
    }


def csv_export(path, rows):
    import json

    if not rows:
        return
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
                    for k, v in row.items()
                }
            )


def build(batch, output):
    rows = read(batch / "results.json")
    pairs = read(batch / "pairs.json")
    release = read(batch / "release.json")
    cohort = read(batch / "cohort.json")
    protocols = Counter()
    episode_paths = {}
    required_counts = Counter()
    macros = []
    for row in rows:
        fid, arm = row["family_id"], row["arm"]
        root = batch / "families" / fid / "runs" / arm
        if row != read(root / "result.json"):
            raise ValueError(f"Aggregate/per-run score mismatch: {fid}/{arm}")
        binding = read(root / "binding.json")
        if row["binding_hash"] != digest(binding) or binding["release_hash"] != digest(release):
            raise ValueError(f"Release binding mismatch: {fid}/{arm}")
        for source in binding["sources"].values():
            if digest(read(source["path"])) != source["hash"]:
                raise ValueError(f"Changed frozen evidence: {source['path']}")
        m = row["measurement"]
        if m["protocol_hash"] != release["measurement"]["prompt_hash"]:
            raise ValueError(f"Mixed protocol: {fid}/{arm}")
        protocols[m["protocol_hash"]] += 1
        Measurement.model_validate(m["assessment"])
        episode_paths[f"{fid}/{arm}"] = binding["sources"]["episode_path"]["path"]
        if usable(row):
            pkg = CasePackage.model_validate(read(binding["sources"]["case_pkg_path"]["path"]))
            ids = {x["id"] for x in pkg.specification()["judge_rubric"] if x["category"] != "diagnostic"}
            counts = Counter(x["status"] for x in row["business"]["judge"]["checks"] if x["id"] in ids)
            required_counts.update(counts)
            macros.append(rate(counts["pass"], counts["pass"] + counts["fail"]))
    data = analyze(rows, pairs)
    data.update(
        cohort=cohort,
        source=str(batch.resolve()),
        protocol_counts=dict(protocols),
        required_checks=dict(required_counts),
        required_checks_macro=sum(x for x in macros if x is not None) / sum(x is not None for x in macros),
    )
    if len(pairs) != data["families"] * len(PAIRS):
        raise ValueError("Incomplete pair inventory")
    if data["episodes"] + len(cohort["not_rerun"]) != cohort["planned_conditions"]:
        raise ValueError("Planned conditions do not reconcile")
    # Immutable provenance. A future release must use a new output directory.
    provenance = {
        "input_hashes": {
            n: digest(read(batch / n)) for n in ("results.json", "pairs.json", "release.json", "cohort.json")
        },
        "analyzer_hash": digest(Path(__file__).read_text()),
        "new_model_calls": 0,
        "scores_modified": False,
        "semantic_strategy_labels_inferred": False,
    }
    output.mkdir(parents=True, exist_ok=True)
    if (output / "provenance.json").exists() and read(output / "provenance.json") != provenance:
        raise ValueError("Analysis provenance changed; choose a fresh output directory")
    write(output / "provenance.json", provenance)
    write(output / "analysis.json", data)
    write(output / "episode-paths.json", episode_paths)
    csv_export(output / "pair-inventory.csv", data["pair_inventory"])
    details = []
    for r in rows:
        for m in ALL_METRICS:
            q = measure(r, m)
            details.append(
                {
                    "family": r["family_id"],
                    "arm": r["arm"],
                    "usable": usable(r),
                    "observation": r["observation"]["assessment"]["status"],
                    "review_disposition": r["measurement"]["review_disposition"],
                    "metric": m,
                    "status": status(q),
                    **q,
                    "episode": episode_paths[f"{r['family_id']}/{r['arm']}"],
                }
            )
    csv_export(output / "run-metrics.csv", details)
    summary, members, quadrant_members = [], [], []
    lookup = {(r["family_id"], r["arm"]): r for r in rows}
    for arm, contrast in data["contrasts"].items():
        for m in contrast["metrics"]:
            flat = {
                "reference": contrast["reference"],
                "treatment": arm,
                "metric": m["metric"],
                "admitted_n": contrast["end_to_end_n"],
            }
            for side in ("reference", "treatment"):
                flat.update({f"{side}_{key}": value for key, value in m[side].items()})
            flat.update({k: v for k, v in m.items() if k not in ("metric", "reference", "treatment")})
            summary.append(flat)
        for p in data["pair_inventory"]:
            if p["treatment"] != arm or p["end_to_end_eligibility"] != "eligible":
                continue
            for m in ALL_METRICS:
                left = measure(lookup[p["family"], p["reference"]], m)
                right = measure(lookup[p["family"], arm], m)
                members.append(
                    {
                        "family": p["family"],
                        "reference": p["reference"],
                        "treatment": arm,
                        "metric": m,
                        "reference_status": status(left),
                        "treatment_status": status(right),
                        "common_evaluable": status(left) in BINARY and status(right) in BINARY,
                        "reference_measurement": left,
                        "treatment_measurement": right,
                    }
                )
        for scope, quadrants in contrast.get("quadrants", {}).items():
            for q in quadrants.values():
                quadrant_members.extend({"scope": scope, **r} for r in q["members"])
    csv_export(output / "capability-by-variant.csv", summary)
    csv_export(output / "metric-transitions.csv", members)
    csv_export(output / "quadrant-members.csv", quadrant_members)
    csv_export(
        output / "joint-capability-members.csv",
        [
            {"scope": scope, "left_metric": q["left"], "right_metric": q["right"], **r}
            for scope, qs in data["joint"].items()
            for q in qs
            for r in q["members"]
        ],
    )
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    d = build(args.batch, args.output)
    print(
        f"Verified {d['episodes']} frozen episodes; {d['usable']} usable; {len(d['pair_inventory'])} pair slots"
    )
    print(args.output.resolve())


if __name__ == "__main__":
    main()
