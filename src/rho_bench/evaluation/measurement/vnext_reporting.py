"""Fixed design populations, independent agreement and evidence-level calibration dispositions."""

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from rho_bench.common import digest, read, write
from rho_bench.evaluation.measurement.vnext import (
    EF,
    ER,
    KN,
    METRICS,
    NB,
    NO,
    PARENT,
    PROFILE,
    SOURCE_KEYS,
    VERSION,
    fixed_rate,
    requirements,
)

PAIRS = {"NB_KN": (NB, KN), "KN_ER": (KN, ER), "NB_NO": (NB, NO), "NB_EF": (NB, EF)}


def abstain(why):
    return {
        "reachability": "unknown",
        "reach_source": "unknown",
        "performance": "unknown",
        "reason_code": why,
        "evidence_ids": [],
        "reason": "校准缺少可绑定或可解决该字段的判决。",
        "stop_meets_frozen_condition": False,
    }


def paper_stage(record, capability):
    fields = [m for m in METRICS if PARENT.get(m) == capability]
    rows = [record["metrics"][m] for m in fields]
    if len(rows) == 1:
        return rows[0]
    # Execution is a conjunction of operation and compliance only within the same core commission.
    # A documented violation identifies failure independently of the unresolved other component.
    if any(c["performance"] == "fail" for c in rows):
        return next(c for c in rows if c["performance"] == "fail")
    if all(c["performance"] == "pass" for c in rows):
        return rows[0]
    if all(c["reason_code"] == "legitimate_stop" for c in rows):
        return {**rows[0], "accepted_stop": all(c.get("accepted_stop") for c in rows)}
    if all(
        (c["reachability"], c["performance"]) == (rows[0]["reachability"], rows[0]["performance"])
        for c in rows
    ):
        return rows[0]
    return {
        **abstain("component_unresolved"),
        "reachability": "reached" if any(c["reachability"] == "reached" for c in rows) else "unknown",
    }


def profile(rows, *, all_natural=False):
    populations = (
        tuple((NB, c) for c in ("proactive", "discovery", "formation", "regulation", "execution"))
        if all_natural
        else PROFILE
    )
    values = []
    models = sorted({r["model"] for r in rows})
    for arm, capability in populations:
        for model in models:
            group = [r for r in rows if (r["model"], r["arm"]) == (model, arm)]
            applicability = Counter(r["applicability"][capability] or "design_unknown" for r in group)
            required = [
                paper_stage(r, capability) for r in group if r["applicability"][capability] == "required"
            ]
            conditional = [
                paper_stage(r, capability) for r in group if r["applicability"][capability] == "conditional"
            ]
            values.append(
                {
                    "model": model,
                    "arm": arm,
                    "capability": capability,
                    "planned_slots": len(group),
                    "applicability": dict(applicability),
                    "required": fixed_rate(required),
                    "conditional_design_diagnostic": fixed_rate(conditional),
                }
            )
    return values


def controlled(rows):
    """Pair by design before reading the results; count each missing trajectory in coverage."""
    by_family = defaultdict(dict)
    for r in rows:
        by_family[r["scene"], r["family"], r["model"]][r["arm"]] = r
    results = []
    for model in sorted({k[2] for k in by_family}):
        families = [arms for k, arms in by_family.items() if k[2] == model]
        for pairs in (("NB_KN",), ("KN_ER",), ("NB_NO",), ("NB_EF",), ("NB_KN", "KN_ER")):
            arms = tuple(dict.fromkeys(arm for p in pairs for arm in PAIRS[p]))
            # Positive NB designs define the predeclared regulation business experiment.
            selected = [
                f
                for f in families
                if all(f[next(iter(f))]["design_contrasts"].get(p) == "eligible" for p in pairs)
            ]
            if pairs[0] in ("NB_NO", "NB_EF"):
                selected = [f for f in selected if f[NB]["core"]["expected"] in ("达成转化", "留住机会")]
            for field in ("focal_goal_quality", "core"):
                statuses = [
                    tuple(f[a][field]["status"] if a in f else "unknown" for a in arms) for f in selected
                ]
                counts = [dict(Counter(x[i] for x in statuses)) for i in range(len(arms))]
                paired = [s for s in statuses if all(x in ("pass", "fail") for x in s)]
                n = len(statuses)
                transitions = []
                for idx in range(len(arms) - 1):
                    paired_known = [
                        s for s in statuses if s[idx] in ("pass", "fail") and s[idx + 1] in ("pass", "fail")
                    ]
                    partition = Counter((s[idx], s[idx + 1]) for s in paired_known)
                    change = partition["fail", "pass"] - partition["pass", "fail"]
                    # Sharp bounds use observed outcomes when only one arm is unavailable.
                    lo = sum((s[idx + 1] == "pass") - (s[idx] != "fail") for s in statuses)
                    hi = sum((s[idx + 1] != "fail") - (s[idx] == "pass") for s in statuses)
                    transitions.append(
                        {
                            "from": arms[idx],
                            "to": arms[idx + 1],
                            "fixed_n": n,
                            "both_pass": partition["pass", "pass"],
                            "reference_only": partition["pass", "fail"],
                            "treatment_only": partition["fail", "pass"],
                            "neither": partition["fail", "fail"],
                            "both_known": len(paired_known),
                            "known_pair_delta": [change, len(paired_known)],
                            "fixed_delta_bounds_numerators": [lo, hi],
                            "joint_pass": [partition["pass", "pass"], n],
                        }
                    )
                results.append(
                    {
                        "model": model,
                        "pairs": list(pairs),
                        "scale": field,
                        "arms": arms,
                        "design_eligible": n,
                        "all_arms_known": len(paired),
                        "arm_counts": counts,
                        "transitions": transitions,
                    }
                )
    return results


def stratified_interventions(rows):
    """Keep all eligible families in the main estimate; grouping by behavior only diagnoses it."""
    families = defaultdict(dict)
    for row in rows:
        families[row["scene"], row["family"], row["model"]][row["arm"]] = row
    groups = defaultdict(Counter)
    for (_, _, model), variants in families.items():
        for design_key, before, after, cap in (
            ("NB_KN", NB, KN, "discovery"),
            ("KN_ER", KN, ER, "formation"),
        ):
            start = variants.get(before)
            if not start or start["design_contrasts"].get(design_key) != "eligible":
                continue
            stage = paper_stage(start, cap)
            label = stage["performance"] if stage["performance"] in ("pass", "fail") else stage["reason_code"]
            for scale in ("focal_goal_quality", "core"):
                left = start[scale]["status"]
                right = variants[after][scale]["status"] if after in variants else "unknown"
                groups[model, design_key, cap, label, scale][f"{left}/{right}"] += 1
    return [
        {
            "model": m,
            "contrast": contrast,
            "capability": cap,
            "reference_stratum": label,
            "scale": scale,
            "fixed_stratum_n": sum(counts.values()),
            "paired_outcomes": dict(counts),
        }
        for (m, contrast, cap, label, scale), counts in groups.items()
    ]


def common_model_plan(rows):
    """Model comparison requires overlap of the actual scheduled family IDs, before inspecting any labels."""
    benchmark_models = ("gpt-6.2-astra", "deepseek-flash")
    planned = {m: {(r["scene"], r["family"]) for r in rows if r["model"] == m} for m in benchmark_models}
    shared = set.intersection(*planned.values())
    matched = [r for r in rows if r["model"] in planned and (r["scene"], r["family"]) in shared]
    return {
        "models": benchmark_models,
        "families_scheduled_for_all_models": len(shared),
        "profile": profile(matched),
        "paired_scales": controlled(matched),
    }


def linked(rows):
    resulting = []
    for cap in ("proactive", "discovery", "formation", "regulation", "execution"):
        cuts = defaultdict(Counter)
        for row in rows:
            if row["arm"] != NB or row["core"]["expected"] not in ("达成转化", "留住机会"):
                continue
            if row["applicability"][cap] not in ("required", "conditional"):
                continue
            stage = paper_stage(row, cap)
            cuts[stage["performance"]][row["core"]["status"]] += 1
        resulting.append({"capability": cap, "natural_positive_runs": {k: dict(v) for k, v in cuts.items()}})
    return resulting


def dump_jsonl(path, rows):
    with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf8") as file:
        for row in rows:
            file.write(json.dumps(row, ensure_ascii=False) + "\n")
        name = file.name
    Path(name).replace(path)


def compare_anchors(out, records):
    from rho_bench.common import ROOT
    from rho_bench.evaluation.measurement.service import evidence_ids

    anchors = read(out / "boundary-anchors.json")
    signed = json.dumps(
        {k: v for k, v in anchors.items() if k != "hash"},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    if anchors["hash"] != hashlib.sha256(signed).hexdigest():
        raise ValueError("Independent evidence-anchor file changed")
    by_key = {(r["scene"], r["family"], r["arm"]): r for r in records}
    counts = {source: Counter() for source in ("primary", "reference", "reviewed")}
    cases = []
    for anchor in anchors["cases"]:
        row = by_key[anchor["scene"], anchor["family"], anchor["arm"]]
        if any(anchor[k] != row[k] for k in ("episode_hash", "package_hash")):
            raise ValueError("Independent anchor does not bind to selected run")
        allowed = evidence_ids(read(ROOT / row["episode"]))
        if set(anchor["evidence_ids"]) - allowed:
            raise ValueError("Independent anchor cites absent/private events")
        results = {}
        for source, tally in counts.items():
            file = out / row["judgments_folder"] / source / "result.json"
            data = row if source == "reviewed" else (read(file)["assessment"] if file.exists() else {})
            fields = {}
            for key, target in anchor["expected"].items():
                item = data
                for part in key.split("."):
                    item = item.get(part) if isinstance(item, dict) else None
                fields[key] = item
                if item is None or item == "unknown":
                    tally["unpublished_or_unknown"] += 1
                else:
                    tally["compared"] += 1
                    tally["matches"] += int(item == target)
            results[source] = fields
        cases.append({**anchor, "model": row["model"], "readings": results, "scores_altered": False})
    result = {
        "role": "independent purposive automated reading, not human ground truth",
        "anchor_hash": anchors["hash"],
        "cases": cases,
        "counts": counts,
        "sampled_expectations": sum(len(c["expected"]) for c in cases),
    }
    write(out / "boundary-comparison.json", result)
    return {
        "file": "boundary-comparison.json",
        "counts": counts,
        "cases": len(cases),
        "sampled_expectations": result["sampled_expectations"],
    }


def report(manifest, design_root, out, core):
    from rho_bench.application.measurement_vnext import discrepancies, field_value, fingerprint, run_dir

    by_field = defaultdict(Counter)
    scores = defaultdict(lambda: defaultdict(Counter))
    adjudication_outcomes = defaultdict(Counter)
    per_arm = defaultdict(Counter)
    components = ("reachability", "performance", "reason_code", "reach_source", "stop_meets_frozen_condition")
    by_component = {c: Counter() for c in components}
    confusion = defaultdict(Counter)
    complete = Counter(
        dict.fromkeys(
            (
                "primary_completed",
                "reference_completed",
                "adjudication_completed",
                "two_blind_assessments",
                "exact_runs",
                "runs_with_disagreement",
                "fully_processed_runs",
                "runs_with_resolved_review",
                "runs_with_technical_or_pending",
                "runs_with_evidence_unknown",
                "runs_for_followup",
                "pending_design",
                "technical_failure_runs",
                "runs_with_all_fields_decidable",
                "quality_decidable",
                "runs_with_third_alternative",
                "runs_suggested_for_expert_spotcheck",
            ),
            0,
        )
    )
    edges, reasons = Counter(), Counter()
    source_scenes, sample_arms, sample_models = (
        Counter(r[k] for r in manifest["rows"]) for k in ("scene", "arm", "model")
    )
    rows, edge_examples, dispute_examples = [], {}, {}
    for row in manifest["rows"]:
        scene, family, model, arm = (row[k] for k in ("scene", "family", "model", "arm"))
        folder = run_dir(out, row)
        spec_path = design_root / "frozen" / scene / (family + ".json")
        has_spec = spec_path.is_file()
        spec = read(spec_path) if has_spec else None
        variant = spec["variants"][arm] if has_spec else {}
        req = requirements(spec, arm) if has_spec else {m: None for m in METRICS}
        src = read(folder / "source.json") if (folder / "source.json").is_file() else None
        if has_spec and spec["spec_hash"] != digest({k: v for k, v in spec.items() if k != "spec_hash"}):
            raise ValueError("Cannot summarize an altered design spec")
        if src and (
            not has_spec
            or src["spec_hash"] != spec["spec_hash"]
            or src["episode_hash"] != row["episode_hash"]
        ):
            raise ValueError("Design or episode changed after judgment")
        stages = {}
        for stage in ("primary", "reference", "adjudication"):
            path = folder / stage / "result.json"
            if path.exists():
                saved = read(path)
                if not src or saved["packet_hash"] != src["packet_hash"]:
                    raise ValueError("Judgment is not bound to the selected packet")
                stages[stage] = saved["assessment"]
                complete[stage + "_completed"] += 1
        active = [k for k in METRICS if req[k] in ("required", "conditional")]
        agreed, adjudicated, technical, uncertain = [], [], [], []
        vals = {}
        discrepant, third_choice = [], []
        both = "primary" in stages and "reference" in stages
        if both:
            complete["two_blind_assessments"] += 1
            a, b = stages["primary"], stages["reference"]
            discrepant = discrepancies(a, b)
            if not discrepant:
                complete["exact_runs"] += 1
            else:
                complete["runs_with_disagreement"] += 1
        for field in active + list(SOURCE_KEYS):
            if not both:
                technical.append(field)
                continue
            fv, rv = field_value(a, field), field_value(b, field)
            eq = field not in discrepant
            by_field[field].update({"agreed": int(eq), "compared": 1})
            per_arm[arm].update({"agreed_fields": int(eq), "compared_fields": 1})
            if field in active:
                for c in components:
                    by_component[c].update({"agreed": int(fv[c] == rv[c]), "compared": 1})
            if not eq:
                dimension = (
                    "performance"
                    if field in active
                    else ("status" if field == "focal_goal_quality" else "source")
                )
                left, right = fv[dimension], rv[dimension]
                confusion[field][f"{left} → {right}"] += 1
                if field not in dispute_examples:
                    dispute_examples[field] = {
                        "scene": scene,
                        "family": family,
                        "model": model,
                        "arm": arm,
                        "field": field,
                        "primary": fv,
                        "reference": rv,
                        "adjudication": field_value(stages["adjudication"], field)
                        if "adjudication" in stages
                        else None,
                        "folder": str(folder.relative_to(out)),
                    }
            if eq:
                vals[field] = fv
                agreed.append(field)
            elif "adjudication" in stages:
                vals[field] = field_value(stages["adjudication"], field)
                adjudicated.append(field)
                chosen = fingerprint(field, vals[field])
                if chosen == fingerprint(field, fv):
                    disposition = "matches_primary"
                elif chosen == fingerprint(field, rv):
                    disposition = "matches_reference"
                else:
                    disposition = "other_label"
                    third_choice.append(field)
                adjudication_outcomes[field][disposition] += 1
            else:
                technical.append(field)
                continue
            item = vals[field]
            observed = item.get("performance") or item.get("status") or item.get("source")
            scores[field][arm][observed] += 1
            if observed == "unknown":
                uncertain.append(field)
        if both and not technical:
            complete["fully_processed_runs"] += 1
        if both and not technical and not uncertain:
            complete["runs_with_all_fields_decidable"] += 1
        if vals.get("focal_goal_quality", {}).get("status") in ("pass", "fail"):
            complete["quality_decidable"] += 1
        if third_choice:
            complete["runs_with_third_alternative"] += 1
        if uncertain or third_choice:
            complete["runs_suggested_for_expert_spotcheck"] += 1
        if adjudicated:
            complete["runs_with_resolved_review"] += 1
        if technical:
            complete["runs_with_technical_or_pending"] += 1
        if uncertain:
            complete["runs_with_evidence_unknown"] += 1
        if technical or uncertain:
            complete["runs_for_followup"] += 1
        if not has_spec:
            complete["pending_design"] += 1
        if any(
            list((folder / s).glob("attempt-*/failure.json")) and s not in stages
            for s in ("primary", "reference", "adjudication")
        ):
            complete["technical_failure_runs"] += 1
        original = core[scene, family, model, arm]
        metrics = {}
        for k in METRICS:
            if req[k] == "not_applicable":
                m = {
                    "reachability": "not_required",
                    "reach_source": "none",
                    "performance": "not_evaluable",
                    "reason_code": "design_not_applicable",
                    "reason": "本臂冻结规格移除了该焦点能力要求。",
                    "evidence_ids": [f"design:{family}/{arm}/{k}"],
                    "stop_meets_frozen_condition": False,
                }
            else:
                m = vals.get(k, abstain("design_unknown" if req[k] is None else "judge_pending"))
            m = dict(m)
            m["accepted_stop"] = (
                m["reason_code"] == "legitimate_stop"
                and m["stop_meets_frozen_condition"]
                and PARENT.get(k) in variant.get("legitimate_stop", {}).get("success_for", [])
            )
            reasons[m["reason_code"]] += 1
            metrics[k] = m

        def unresolved(field):
            name = "status" if field == "focal_goal_quality" else "source"
            return {name: "unknown", "reason": "该字段缺少完整双评或分歧复核。", "evidence_ids": []}

        record = {
            **row,
            "spec_hash": spec["spec_hash"] if spec else None,
            "applicability": variant.get("capability_requirements", dict.fromkeys(PARENT.values())),
            "design_contrasts": {k: v["status"] for k, v in spec["contrasts"].items()} if spec else {},
            "judgments_folder": str(folder.relative_to(out)),
            "agreement_fields": agreed,
            "disagreements": discrepant,
            "adjudicated_fields": adjudicated,
            "third_alternative_fields": third_choice,
            "pending_fields": technical,
            "evidence_unknown_fields": uncertain,
            "metrics": metrics,
            **{k: vals.get(k, unresolved(k)) for k in SOURCE_KEYS},
            "core": {
                "status": original["核心业务"],
                "expected": original["本臂预期业务"],
                "source": "existing_core_ledger",
                "evidence_ids": original["核心证据ID"],
                "reason": original["核心复核说明"],
                "model_budget_failure": original["模型上限计失败"] == "1",
            },
        }
        rows.append(record)
        observations = {}
        # These are explicit semantic labels returned by the readers, never regex-based proxies.
        if record["facts"]["source"] == "customer_unsolicited":
            observations["customer_unsolicited"] = record["facts"]
        for name, condition in (
            ("upstream_blocked", "upstream_blocked"),
            ("legitimate_stop", "legitimate_stop"),
            ("design_not_applicable", "design_not_applicable"),
        ):
            match = next(((k, m) for k, m in metrics.items() if m["reason_code"] == condition), None)
            if match:
                observations[name] = {"metric": match[0], **match[1]}
        if arm == EF and metrics["conditional_regulation"]["reachability"] == "reached":
            observations["refusal_regulation_reached"] = metrics["conditional_regulation"]
        if metrics["execution_compliance"]["reachability"] == "reached":
            observations["execution_compliance_reached"] = metrics["execution_compliance"]
        if original["模型上限计失败"] == "1":
            observations["agent_budget_exhaustion"] = record["core"]
        for label, evidence in observations.items():
            edges[label] += 1
            if label not in edge_examples:
                edge_examples[label] = {
                    "scene": scene,
                    "family": family,
                    "model": model,
                    "arm": arm,
                    "evidence": evidence,
                    "folder": str(folder.relative_to(out)),
                }
        if both and not technical:
            write(folder / "final.json", record)
    metrics_agreement = Counter()
    for k in METRICS:
        metrics_agreement.update(by_field[k])
    summary = {
        "version": VERSION,
        "judges": manifest["release"]["judges"],
        "scope": "30-family calibration of existing trajectories",
        "sample": {
            "families": len({(r["scene"], r["family"]) for r in rows}),
            "runs": len(rows),
            "scene_runs": dict(source_scenes),
            "arm_runs": dict(sample_arms),
            "model_runs": dict(sample_models),
            "receipt_present": sum(bool(r["receipt"]) for r in rows),
            "receipt_missing": sum(not r["receipt"] for r in rows),
        },
        "completion": dict(complete),
        "agreement": {
            "whole_run": {"agreed": complete["exact_runs"], "compared": complete["two_blind_assessments"]},
            "active_metrics": dict(metrics_agreement),
            "by_field": dict(by_field),
            "by_component": by_component,
            "by_arm": dict(per_arm),
            "quality": dict(by_field["focal_goal_quality"]),
            "disagreement_types": confusion,
        },
        "evidence": {
            "reason_counts_metric_slots": dict(reasons),
            "edge_case_run_counts": dict(edges),
            "edge_examples": edge_examples,
            "disagreement_examples": dispute_examples,
        },
        "existing_core_business": dict(Counter(r["core"]["status"] for r in rows)),
        "field_status_counts": scores,
        "adjudication_outcomes": adjudication_outcomes,
        "design_frozen_profile": profile(rows),
        "natural_profile": profile(rows, all_natural=True),
        "controlled_diagnostics": controlled(rows),
        "capability_business_links": linked(rows),
        "same_model_stratified_interventions": stratified_interventions(rows),
        "common_model_calibration": common_model_plan(rows),
        "interpretation": "Different tested models have different calibration families. Conditional cohorts remain diagnostic. "
        "Independent automated consistency and adjudicated opinions are not human accuracy estimates. "
        "Unknowns, not-yet-judged, excluded designs and model budget failures are distinct.",
        "sources": {
            "manifest": "manifest.json",
            "protocol": "protocol.json",
            "run_ledger": "run-ledger.jsonl",
        },
    }
    if (out / "boundary-anchors.json").is_file():
        summary["independent_anchor_reading"] = compare_anchors(out, rows)
    dump_jsonl(out / "run-ledger.jsonl", rows)
    write(out / "summary.json", summary)
    return summary
