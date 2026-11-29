"""Verify production lineage, assemble per-trajectory decisions and summarize raw agreement."""

from collections import Counter, defaultdict

from rho_bench.application.measurement_production import (
    CORE,
    OUT,
    ROLES,
    agreed_sample,
    get_protocol_hash,
    get_spec,
    ledger,
    location,
    model_for,
    prepare,
    verify_model_output,
)
from rho_bench.common import digest, read, write
from rho_bench.evaluation.measurement import production as rules
from rho_bench.evaluation.measurement import production_boundary as boundary
from rho_bench.evaluation.measurement import production_challenge as challenge
from rho_bench.evaluation.measurement.vnext import METRICS, PARENT, requirements
from rho_bench.evaluation.measurement.vnext_reporting import abstain, dump_jsonl


def native_core(original):
    return {
        "status": original["核心业务"],
        "expected": original["本臂预期业务"],
        "source": "existing_core_ledger",
        "evidence_ids": original["核心证据ID"],
        "reason": original["核心复核说明"],
        "model_budget_failure": original["模型上限计失败"] == "1",
    }


def canonical(row, folder, all_fields, raw, core, supplement_fields, challenge_fields, packet):
    spec = get_spec(row["scene"], row["family"])
    variant = spec["variants"][row["arm"]]
    req = requirements(spec, row["arm"])
    values = {}
    incomplete = []
    diff = []
    source_diff = []
    third = []
    agreed = []
    both = all(s in raw for s in ROLES)
    if both:
        p, r = raw["primary"], raw["reference"]
        diff = rules.disputes(p, r, all_fields)
        field_origin = {}
        for f in all_fields:
            a, b = rules.item(p, f), rules.item(r, f)
            if f in diff:
                if "adjudication" not in raw:
                    incomplete.append(f)
                    continue
                values[f] = rules.item(raw["adjudication"], f)
                field_origin[f] = "adjudication"
                if rules.principal(f, values[f]) not in (rules.principal(f, a), rules.principal(f, b)):
                    third.append(f)
            else:
                values[f] = a
                if f in ("facts", "goal") and a["source"] != b["source"]:
                    source_diff.append(f)
                    field_origin[f] = "primary_auxiliary_source_disagreement"
                else:
                    agreed.append(f)
                    field_origin[f] = "independent_agreement"
                    if f in METRICS and a["reach_source"] != b["reach_source"]:
                        source_diff.append(f + ".reach_source")
    else:
        incomplete = list(all_fields)
        field_origin = {}
    supplement_baseline = {}
    supplement_changes = []
    if supplement_fields:
        for f in supplement_fields:
            if f in values:
                supplement_baseline[f] = values[f]
            if boundary.ROLE not in raw:
                if f not in incomplete:
                    incomplete.append(f)
                continue
            newer = rules.item(raw[boundary.ROLE], f)
            if f in values and rules.principal(f, values[f]) != rules.principal(f, newer):
                supplement_changes.append(f)
            values[f] = newer
            field_origin[f] = boundary.ROLE
    challenges = {}
    for f in challenge_fields:
        initial = rules.item(raw["primary"], f)
        reference = rules.item(raw["reference"], f)
        challenger = rules.item(raw["agreement-review"], f)
        disposition = "pending"
        final = None
        prior = values.get(f)
        if challenge.ROLE in raw:
            final = rules.item(raw[challenge.ROLE], f)
            values[f] = final
            field_origin[f] = challenge.ROLE
            changed = rules.principal(f, initial) != rules.principal(f, final)
            if f == rules.TIMELINE and not changed:
                changed = boundary.changed_timing(
                    raw["primary"], {rules.TIMELINE: final, rules.AUTH: raw["primary"][rules.AUTH]}, packet
                )
            unknown = final.get("status", final.get("performance", final.get("stop"))) == "unknown"
            disposition = (
                "unresolved" if unknown else ("changed_original" if changed else "maintained_original")
            )
        elif f not in incomplete:
            incomplete.append(f)
        challenges[f] = {
            "original_primary": initial,
            "original_reference": reference,
            "counterevidence": challenger,
            "pre_reassessment": prior,
            "final": final,
            "disposition": disposition,
            "independent_human_review": "pending",
        }
    metrics = {}
    for f in METRICS:
        if req[f] == "not_applicable":
            m = {
                "reachability": "not_required",
                "reach_source": "none",
                "performance": "not_evaluable",
                "reason_code": "design_not_applicable",
                "reason": "题前冻结设计已指定这项能力不适用。",
                "evidence_ids": [f"design:{row['family']}/{row['arm']}/{f}"],
                "stop_meets_frozen_condition": False,
            }
        else:
            m = values.get(f, abstain("design_unknown" if req[f] is None else "judge_pending"))
        metrics[f] = {
            **m,
            "accepted_stop": (
                PARENT.get(f) != "execution"
                and m["reason_code"] == "legitimate_stop"
                and m["stop_meets_frozen_condition"]
                and PARENT.get(f) in variant["legitimate_stop"]["success_for"]
            ),
        }
    defaults = {
        f: {"source": "unknown", "reason": "缺少完整判决。", "evidence_ids": []} for f in ("facts", "goal")
    }
    defaults["focal_goal_quality"] = {"status": "unknown", "reason": "缺少完整判决。", "evidence_ids": []}
    audit = raw.get("agreement-review")
    audit_diff = []
    if audit:
        for f in list(audit["metrics"]) + [k for k in rules.SOURCES if audit[k] is not None]:
            if rules.principal(f, rules.item(audit, f)) != rules.principal(f, rules.item(raw["primary"], f)):
                audit_diff.append(f)
    return {
        **row,
        "version": rules.VERSION,
        "protocol_hash": get_protocol_hash(),
        "judgments_folder": str(folder.relative_to(OUT)),
        "applicability": variant["capability_requirements"],
        "design_contrasts": {k: v["status"] for k, v in spec["contrasts"].items()},
        "agreement_fields": agreed,
        "disagreements": diff,
        "adjudicated_fields": [f for f in diff if f not in incomplete],
        "third_alternative_fields": third,
        "pending_fields": incomplete,
        "evidence_unknown_fields": [
            k
            for k, v in values.items()
            if v.get("status", v.get("source", v.get("performance"))) == "unknown"
        ],
        "auxiliary_source_disagreements": source_diff,
        "auxiliary_source_disagreement_evidence": {
            k: {
                "primary": rules.item(raw["primary"], k.split(".")[0]),
                "reference": rules.item(raw["reference"], k.split(".")[0]),
            }
            for k in source_diff
        },
        "agreement_spotcheck_disagreements": audit_diff,
        "effective_protocol_hash": digest(
            {
                "base": get_protocol_hash(),
                "boundary": boundary.protocol()["supplement_hash"],
                "agreement_challenge": challenge.protocol()["supplement_hash"],
            }
        ),
        "agreement_challenge": challenges,
        "boundary_review": {
            "protocol": boundary.VERSION,
            "fields": supplement_fields,
            "prior_field_readings": supplement_baseline,
            "changed_score_or_disposition": supplement_changes,
        },
        "judgment_provenance": field_origin,
        "metrics": metrics,
        **{k: values.get(k, default) for k, default in defaults.items()},
        "authorization": values.get("authorization"),
        "boundary_timeline": values.get("boundary_timeline"),
        "core": native_core(core),
    }


def compare(tally, correct):
    tally["compared"] += 1
    tally["agreed"] += int(correct)


def produce(rows, *, full=False, verify=False):
    core = ledger(CORE)
    release = read(OUT / "bootstrap-release.json") if (OUT / "bootstrap-release.json").is_file() else None
    locked = release is not None and not full and rows[0]["batch"] == "bootstrap9"
    bundle = digest(
        {
            "base": get_protocol_hash(),
            "boundary": boundary.protocol()["supplement_hash"],
            "agreement_challenge": challenge.protocol()["supplement_hash"],
        }
    )
    if release and release["effective_release_hash"] != bundle:
        raise ValueError("Different effective release from the accepted production bundle")
    out = OUT if full else OUT / "batches" / rows[0]["batch"]
    counts = Counter()
    per_field = defaultdict(Counter)
    masks = defaultdict(Counter)
    sp = defaultdict(Counter)
    reviewed = defaultdict(Counter)
    returned = defaultdict(Counter)
    labels = defaultdict(Counter)
    coverage = defaultdict(Counter)
    records = []
    by_stratum = defaultdict(Counter)
    samples = {}
    scope_plans = {}
    challenges_planned = {}
    challenge_outcomes = defaultdict(Counter)
    for batch in {r["batch"] for r in rows}:
        appeals_file = OUT / "batches" / batch / "agreement-challenge-plan.json"
        if appeals_file.is_file():
            plan = read(appeals_file)
            if plan["supplement_hash"] != challenge.protocol()["supplement_hash"]:
                raise ValueError("Challenge supplement changed")
            challenges_planned.update({r["run"]: r["fields"] for r in plan["selected"]})
        scope_file = OUT / "batches" / batch / "boundary-supplement-plan.json"
        if scope_file.is_file():
            scope_plan = read(scope_file)
            if scope_plan["supplement_hash"] != boundary.protocol()["supplement_hash"]:
                raise ValueError("Wrong boundary supplement")
            scope_plans.update({r["run"]: r["fields"] for r in scope_plan["selected"]})
        file = OUT / "batches" / batch / "agreement-sample.json"
        if file.is_file():
            for s in read(file)["selected"]:
                samples[s["run"]] = s
    verified_sources = 0
    verified_wire = 0
    for row in rows:
        dest = location(row)
        spec = get_spec(row["scene"], row["family"])
        req = requirements(spec, row["arm"])
        all_fields = tuple(m for m in METRICS if req[m] in ("required", "conditional")) + rules.SOURCES
        packet = None
        if verify:
            packet, checked_fields = prepare(row)
            if checked_fields != all_fields:
                raise ValueError("Metric population changed")
            verified_sources += 1
        raw = {}
        role_fields = {}
        folder_key = str(dest.relative_to(OUT))
        for stage in (*ROLES, "adjudication", "agreement-review", boundary.ROLE, challenge.ROLE):
            f = dest / stage / "result.json"
            if not f.is_file():
                continue
            result = read(f)
            if stage in ROLES:
                expected = all_fields
                proposals = None
            elif stage == challenge.ROLE:
                expected = challenges_planned.get(folder_key)
                if expected is None:
                    if verify:
                        raise ValueError("Missing frozen challenge cohort")
                    if packet is None:
                        packet = read(dest / "packet.json")
                    expected = challenge.fields(raw["primary"], raw["agreement-review"], packet)
                proposals = challenge.candidates(
                    row, expected, raw["primary"], raw["agreement-review"], raw.get(boundary.ROLE)
                )
                if result.get("supplement_hash") != challenge.protocol()["supplement_hash"]:
                    raise ValueError("Challenge role hash differs")
            elif stage in ("adjudication", boundary.ROLE):
                if not all(r in raw for r in ROLES):
                    raise ValueError("Adjudication without two independent judgments")
                expected = rules.disputes(raw["primary"], raw["reference"], all_fields)
                if stage == boundary.ROLE:
                    expected = scope_plans[folder_key]
                    if result.get("supplement_hash") != boundary.protocol()["supplement_hash"]:
                        raise ValueError("Wire judgment lacks the correct boundary supplement identity")
                pair = (
                    (raw["reference"], raw["primary"])
                    if int(digest([rules.VERSION, row["episode_hash"]])[:2], 16) % 2
                    else (raw["primary"], raw["reference"])
                )
                proposals = {k: [rules.item(a, k) for a in pair] for k in expected}
            else:
                if folder_key not in samples:
                    raise ValueError("Agreement reading outside preselected sample")
                expected = samples[folder_key]["fields"]
                proposals = None
            if list(expected) != result["fields"] or not expected:
                raise ValueError(f"Unrequested fields: {f}")
            if (
                result["protocol_hash"] != get_protocol_hash()
                or result["model"] != model_for(stage)
                or result["model_returned"] != model_for(stage)
            ):
                raise ValueError(f"Release or served model mismatch: {f}")
            if verify:
                verified_wire += verify_model_output(f.parent, result, packet, expected, proposals)
            raw[stage] = result["assessment"]
            role_fields[stage] = expected
            counts[stage] += 1
            returned[stage][result["model_returned"]] += 1
        supplementary = scope_plans.get(folder_key, [])
        if all(r in raw for r in ROLES):
            if packet is None:
                packet = read(dest / "packet.json")
            recomputed = boundary.fields(raw["primary"], raw["reference"], packet, all_fields)
            if verify and recomputed != supplementary:
                raise ValueError("Boundary review plan is incomplete or changed")
            supplementary = recomputed
        appeals = []
        if "agreement-review" in raw:
            appeals = challenge.fields(raw["primary"], raw["agreement-review"], packet)
            if verify and appeals != challenges_planned.get(folder_key, []):
                raise ValueError("Incomplete challenge plan")
        entry = canonical(
            row,
            dest,
            all_fields,
            raw,
            core[row["scene"], row["family"], row["model"], row["arm"]],
            supplementary,
            appeals,
            packet,
        )
        needed = set(ROLES)
        if entry["disagreements"]:
            needed.add("adjudication")
        if folder_key in samples:
            needed.add("agreement-review")
        if supplementary:
            needed.add(boundary.ROLE)
        if appeals:
            needed.add(challenge.ROLE)
        entry["pending_review_roles"] = sorted(needed - set(raw))
        if verify and entry["pending_review_roles"]:
            raise ValueError(f"Missing required reviews at {dest}: {entry['pending_review_roles']}")
        for key, v in entry["agreement_challenge"].items():
            challenge_outcomes[key][v["disposition"]] += 1
        counts["substantive_challenge_runs"] += bool(appeals)
        counts["substantive_challenges"] += len(appeals)
        counts["changed_by_challenge"] += sum(
            v["disposition"] == "changed_original" for v in entry["agreement_challenge"].values()
        )
        counts["boundary_review_required"] += bool(supplementary)
        counts["boundary_review_changed_runs"] += bool(
            entry["boundary_review"]["changed_score_or_disposition"]
        )
        counts["boundary_review_changed_fields"] += len(
            entry["boundary_review"]["changed_score_or_disposition"]
        )
        status = entry["core"]["status"]
        labels["core"][status] += 1
        labels["goal_quality"][entry["focal_goal_quality"]["status"]] += 1
        for field in ("core", "goal_quality"):
            blabel = entry["core"]["status"] if field == "core" else entry["focal_goal_quality"]["status"]
            by_stratum[f"{row['scene']}|{row['arm']}|{field}"][blabel] += 1
        if "primary" in raw and "reference" in raw:
            counts["two_blind"] += 1
            all_agree = True
            for f in all_fields:
                a, b = rules.item(raw["primary"], f), rules.item(raw["reference"], f)
                agree = rules.principal(f, a) == rules.principal(f, b)
                compare(masks[f], agree)
                if f in METRICS:
                    compare(per_field[f], a["performance"] == b["performance"])
                    if f in rules.PRIMARY_METRICS:
                        compare(
                            per_field["six_main_capability_components"], a["performance"] == b["performance"]
                        )
                        compare(per_field[f + ".reachability"], a["reachability"] == b["reachability"])
                elif f == "focal_goal_quality":
                    compare(per_field[f], agree)
                if f not in ("facts", "goal") and not agree:
                    all_agree = False
            counts["all_score_relevant_fields_concordant"] += int(all_agree)
            counts["requires_adjudication"] += bool(entry["disagreements"])
        if "agreement-review" in raw:
            for f in role_fields["agreement-review"]:
                compare(sp[f], f not in entry["agreement_spotcheck_disagreements"])
                if f in METRICS:
                    expected = rules.item(raw["primary"], f)["performance"]
                    compare(reviewed[f], expected == rules.item(raw["agreement-review"], f)["performance"])
                elif f == "focal_goal_quality":
                    compare(reviewed[f], f not in entry["agreement_spotcheck_disagreements"])
            counts["spotchecked_runs_with_discrepancy"] += bool(entry["agreement_spotcheck_disagreements"])
        for f, m in entry["metrics"].items():
            coverage[f][m["reason_code"]] += 1
        counts["planned"] += 1
        counts["fully_processed"] += not entry["pending_fields"] and not entry["pending_review_roles"]
        counts["core_decidable"] += status in ("pass", "fail")
        counts["focal_goal_quality_decidable"] += entry["focal_goal_quality"]["status"] in ("pass", "fail")
        counts["evidence_unknown_runs"] += bool(entry["evidence_unknown_fields"])
        counts["abstained_or_technical_runs"] += bool(
            entry["pending_fields"] or entry["pending_review_roles"]
        )
        counts["disputed_agreement_fields"] += len(entry["agreement_spotcheck_disagreements"])
        if (
            not entry["pending_fields"]
            and not entry["pending_review_roles"]
            and not (release and row["batch"] == "bootstrap9")
        ):
            write(dest / "final.json", entry)
        records.append(entry)
    if verify:
        for batch in {r["batch"] for r in rows}:
            group = [r for r in rows if r["batch"] == batch]
            reads = {}
            for i, r in enumerate(group):
                for role in ROLES:
                    f = location(r) / role / "result.json"
                    if f.is_file():
                        reads[i, role] = read(f)["assessment"]
            if len(reads) == 2 * len(group):
                expected = {
                    (str(location(group[i]).relative_to(OUT)), h, tuple(fs))
                    for h, i, fs in agreed_sample(group, reads)
                }
                actual = {
                    (s["run"], s["hash"], tuple(s["fields"]))
                    for s in samples.values()
                    if any(str(location(r).relative_to(OUT)) == s["run"] for r in group)
                }
                if expected != actual:
                    raise ValueError("Agreement sample is incomplete or outcome-selected")
    if locked:
        original = read(out / "summary.json")
        cert = read(out / "verification.json")
        if (
            digest(original) != release["bootstrap_summary_hash"]
            or digest(cert) != release["bootstrap_verification_hash"]
        ):
            raise ValueError("Frozen bootstrap approval artifacts differ from the admission decision")
        if verify and (
            verified_wire != cert["wire_receipts_verified"] or digest(records) != cert["ledger_rows_sha256"]
        ):
            raise ValueError(
                "Same production release did not reproduce the original accepted bootstrap records"
            )
        print(
            f"bootstrap9: retained frozen admission bytes, reproduced {verified_wire} provider receipts",
            flush=True,
        )
        return original
    dump_jsonl(out / "run-ledger.jsonl", records)
    summary = {
        "effective_protocol_hash": bundle,
        "version": rules.VERSION,
        "protocol_hash": get_protocol_hash(),
        "rows": len(rows),
        "completion": counts,
        "family_counts": len({(r["scene"], r["family"]) for r in rows}),
        "models": Counter(r["model"] for r in rows),
        "scenes": Counter(r["scene"] for r in rows),
        "arms": Counter(r["arm"] for r in rows),
        "served": returned,
        "blind_agreement": per_field,
        "blind_agreement_full_core_signature": masks,
        "selected_agreement_third_reader": sp,
        "challenged_consensus_final_dispositions": challenge_outcomes,
        "selected_agreement_performance_only": reviewed,
        "agreement_audit_selected_runs": sum(str(location(r).relative_to(OUT)) in samples for r in rows),
        "attribution": coverage,
        "outcomes": labels,
        "per_scene_arm": by_stratum,
        "provenance": {
            "core": "frozen historical business judgment, provenance unchanged",
            "quality": "new vNext.1 production double read with targeted review; automated",
            "boundary_protocol_hash": boundary.protocol()["supplement_hash"],
            "agreement_audit": "The third blind reading proposes counterevidence. It cannot directly replace a consensus label. The separately identified agreement-challenge reviewer can preserve, change or abstain on score-relevant fields after reading the original evidence. See challenged_consensus_final_dispositions and per-run agreement_challenge; every such field remains flagged for independent human review.",
            "agreement_challenge_protocol_hash": challenge.protocol()["supplement_hash"],
            "effective_protocol_hash": bundle,
            "human_accuracy": None,
        },
    }
    write(out / "summary.json", summary)
    if verify:
        write(
            out / "verification.json",
            {
                "version": rules.VERSION,
                "protocol_hash": get_protocol_hash(),
                "effective_protocol_hash": bundle,
                "expected": len(rows),
                "selected_original_and_design_hashes_rechecked": verified_sources,
                "wire_receipts_verified": verified_wire,
                "actual_models_returned": returned,
                "agreement_selection_recomputed": True,
                "fully_processed": counts["fully_processed"],
                "summary_hash": digest(summary),
                "ledger_rows_sha256": digest(records),
            },
        )
    print(
        f"{out.name}: {len(rows)} rows, {counts['fully_processed']} processed, {verified_wire} verified wire receipts",
        flush=True,
    )
    return summary
