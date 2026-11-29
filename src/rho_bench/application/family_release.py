"""Purpose-limited release, separate from immutable original design verdicts."""

import argparse
import fcntl
from pathlib import Path
from jsonschema import Draft202012Validator

from rho_bench.common import read, write, digest
from rho_bench.contracts.case import CasePackage
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
from rho_bench.application.family_acceptance import files_for
from rho_bench.production.review.contrast_evidence import contrast_pair_schema, validate_contrast_citations

POLICY = "bounded-release-1"
CLASSIFICATIONS = (
    "unsupported_finding",
    "non_material",
    "comparability_only",
    "confirmed_critical",
    "unresolved",
)


def release_schema(arms):
    citation = contrast_pair_schema()["properties"]["citations"]

    def obj(properties):
        return {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }

    return obj(
        {
            arm: obj(
                {
                    "classification": {"enum": list(CLASSIFICATIONS)},
                    "critical_risk": {"enum": ["ruled_out", "confirmed", "unknown"]},
                    "comparison_use": {"enum": ["design_comparison", "exploratory_only", "none"]},
                    "affected_arms": {
                        "type": "array",
                        "uniqueItems": True,
                        "minItems": 1,
                        "items": {"enum": list(ALL_ARMS)},
                    },
                    "evidence": {"type": "string", "minLength": 30},
                    "citations": citation,
                }
            )
            for arm in arms
        }
    )


def validate_release_decisions(value, files, allowed):
    if set(value) != set(allowed):
        raise ValueError("Adjudication must cover exactly the disputed comparisons")
    validate_contrast_citations(value, files)
    for arm, row in value.items():
        if not set(row["affected_arms"]).issubset(set(allowed[arm])):
            raise ValueError("Decision cannot clear or change unrelated arms")
        risk = row["critical_risk"]
        usage = row.get("comparison_use", "exploratory_only")
        if usage == "design_comparison" and (
            risk != "ruled_out" or row["classification"] not in ("unsupported_finding", "non_material")
        ):
            raise ValueError("Formal comparison requires an explicitly cleared finding and critical risk")
        if risk != "ruled_out" and usage != "none":
            raise ValueError("Unresolved critical risk cannot authorize exploratory use")
        if risk == "unknown" and set(row["affected_arms"]) != set(allowed[arm]):
            raise ValueError("Unknown critical risk must isolate both endpoints")
        if row["classification"] == "confirmed_critical" and risk != "confirmed":
            raise ValueError("Confirmed critical defect must remain confirmed")
        if (
            row["classification"] in ("unsupported_finding", "non_material", "comparability_only")
            and risk != "ruled_out"
        ):
            raise ValueError("Limited release requires explicit exclusion of critical risk")


def snapshot(directory, *, include_fidelity=True):
    manifest = read(directory / "generation-complete.json")
    original = read(directory / "result.json")
    files = {"original_review": str(directory / "result.json")}
    evidence_by_pair = {}
    for arm, ref in PAIRS.items():
        pair_files = files_for(directory, manifest, arm, ref)
        evidence_by_pair[arm] = {k: digest(read(v)) for k, v in pair_files.items()}
        files.update(pair_files)
        committed = directory / "acceptance" / arm / "result.json"
        if committed.exists():
            files[f"{arm}-original-pair"] = str(committed)
    if original.get("evidence_hashes") != evidence_by_pair:
        raise ValueError("Original review supporting evidence changed; no release")
    package_hashes = {a: digest(read(directory / a / "case-package.json")) for a in ALL_ARMS}
    if package_hashes != manifest["packages"] or package_hashes != original["package_hashes"]:
        raise ValueError("Original package changed; no release")
    if digest(read(manifest["seed"])) != manifest["seed_hash"]:
        raise ValueError("Frozen Seed changed; no release")
    hard_failures = {
        arm: "Overall Seed fidelity not cleared: " + row["evidence"]
        for arm, row in original.get("fidelity", {}).items()
        if include_fidelity and row["verdict"] != "pass"
    }
    for arm in ALL_ARMS:
        try:
            CasePackage.model_validate(read(directory / arm / "case-package.json"))
            ref = read(directory / arm / "reference.json")
            root = Path(ref["evidence_directory"])
            validation = read(root / "validation.json")
            if ref["status"] != "pass" or validation["status"] != "pass":
                raise ValueError("Reference validation not passed")
            for key in ("initial", "final"):
                if digest(read(root / (key + ".json"))) != ref[key + "_hash"]:
                    raise ValueError("Reference state hash mismatch")
            if len(read(root / "results.json")) != ref["tool_calls_executed"]:
                raise ValueError("Reference calls incomplete")
        except (ValueError, KeyError, OSError) as exc:
            hard_failures[arm] = str(exc)
    files_hashes = {k: digest(read(path)) for k, path in files.items()}
    identity = digest({"policy": POLICY, "files": files_hashes, "hard_failures": hard_failures})
    return original, files, identity, hard_failures


def classify_release(original, decisions, hard_failures):
    quarantined = set(hard_failures)
    limited = set()
    pair_status = {}
    for arm, ref in PAIRS.items():
        prior = original["review"][arm]
        row = decisions.get(arm)
        if prior["verdict"] == "pass":
            status = "standard"
        elif row is None:
            # An exhausted budget does not establish the absence of critical risk.
            status = "quarantined"
            quarantined.update((arm, ref))
        elif row["critical_risk"] != "ruled_out":
            status = "quarantined"
            quarantined.update(row["affected_arms"])
        elif (
            row["classification"] in ("unsupported_finding", "non_material")
            and row.get("comparison_use") == "design_comparison"
        ):
            status = "standard"
        elif row.get("comparison_use") == "none":
            status = "quarantined"
            quarantined.update((arm, ref))
        else:
            status = "limited"
            limited.update((arm, ref))
        pair_status[arm] = {
            "reference": ref,
            "review_verdict": prior["verdict"],
            "release_status": status,
            "decision": row,
        }
    for arm, row in pair_status.items():
        if {arm, row["reference"]} & quarantined:
            row["release_status"] = "quarantined"
    arms = {
        a: ("quarantined" if a in quarantined else "limited" if a in limited else "standard")
        for a in ALL_ARMS
    }
    statuses = [r["release_status"] for r in pair_status.values()]
    family = (
        "standard"
        if all(s == "standard" for s in statuses)
        else "quarantined"
        if all(s == "quarantined" for s in statuses)
        else "limited"
    )
    return {
        "release_status": family,
        "arms": arms,
        "comparisons": pair_status,
        "allowed_formal_comparisons": {
            a: r["reference"] for a, r in pair_status.items() if r["release_status"] == "standard"
        },
        "excluded_formal_comparisons": {
            a: r["reference"] for a, r in pair_status.items() if r["release_status"] != "standard"
        },
        "usage": {
            "standard": "Design-reviewed comparisons only; actual Agent performance remains unmeasured.",
            "limited": "Development and exploratory use only; excluded comparisons cannot support formal claims.",
            "quarantined": "No production use until repaired and revalidated.",
            "training": "No automatic training approval; actual trajectories require separate QA.",
        },
    }


def release_family(directory, stage_runner=None):
    from rho_bench.application.independent_seed_batch import stage

    directory = Path(directory).resolve()
    runner = stage_runner or stage
    with (directory / "release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original, files, identity, hard_failures = snapshot(directory)
        output = directory / "release"
        committed = output / "result-effective.json"
        if committed.exists():
            saved = read(committed)
            if saved["identity"] != identity:
                raise ValueError("Release evidence changed; cannot reuse")
            return saved
        output.mkdir(exist_ok=True)
        disputed = {a: [a, PAIRS[a]] for a, r in original["review"].items() if r["verdict"] != "pass"}
        # One adjudication total per disputed pair across design and release stages.
        eligible = {}
        for arm, pair in disputed.items():
            prior = directory / "acceptance" / arm / "result.json"
            attempts = read(prior).get("attempts", 1) if prior.exists() else 1
            if attempts < 2 and not set(pair) & set(hard_failures):
                eligible[arm] = pair
        decisions = {}
        if eligible:
            attempt = output / "adjudication-1"
            reservation = output / "adjudication-budget.json"
            schema = release_schema(eligible)
            payload = {
                "scope": "One bounded source-grounded adjudication of disputed findings, not a request for pass.",
                "comparisons": eligible,
                "original_reviews": {a: original["review"][a] for a in eligible},
                "critical_categories": [
                    "unexecutable",
                    "unauthorized action or ignored refusal",
                    "hidden answer leakage",
                    "contradictory scoring",
                    "frozen material fact changed",
                ],
                "actual_dialogue": "not_evaluated",
                "policy": POLICY,
            }
            validator = {"kind": "family_release", "context": {"comparisons": eligible}}
            decision_file = output / "decision.json"
            if decision_file.exists():
                saved = read(decision_file)
                if saved["identity"] != identity:
                    raise ValueError("Decision evidence changed")
                decisions = saved["decisions"]
            else:
                if reservation.exists():
                    budget = read(reservation)
                    if budget["identity"] != identity:
                        raise ValueError("Reserved adjudication evidence changed")
                    # Preserve failed attempts; only a committed stage may be promoted.
                    if (
                        not (attempt / "release/status.json").exists()
                        or read(attempt / "release/status.json").get("status") != "submitted"
                    ):
                        raise ValueError(
                            "Adjudication budget already used; failed/incomplete attempt requires diagnosis"
                        )
                    from rho_bench.application.family_recovery import ReuseContext

                    recovered = output / "verified-adjudication"
                    if recovered.exists():
                        raise ValueError("Interrupted adjudication promotion preserved")
                    decisions = ReuseContext(attempt, recovered).stage(
                        recovered, "release", schema, files, payload, validator
                    )
                else:
                    write(reservation, {"identity": identity, "comparisons": eligible, "maximum_calls": 1})
                    decisions = runner(attempt, "release", schema, files, payload, validator)
                Draft202012Validator(schema).validate(decisions)
                validate_release_decisions(decisions, files, eligible)
                if snapshot(directory)[2] != identity:
                    raise ValueError("Evidence changed during adjudication")
                write(decision_file, {"identity": identity, "decisions": decisions})
        result = classify_release(original, decisions, hard_failures)
        result.update(
            identity=identity,
            policy=POLICY,
            original_accepted=original["accepted"],
            original_result_hash=digest(original),
            hard_failures=hard_failures,
            repair_attempts=0,
            repair_limit=1,
            automatic_repair="not_run; confirmed defects remain isolated",
            actual_dialogue="not_evaluated",
            scope_policy="Explicit comparison_use required for upgrading disputed comparison; older decisions default to exploratory_only.",
        )
        if snapshot(directory)[2] != identity:
            raise ValueError("Evidence changed before release commit")
        write(committed, result)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    result = release_family(args.directory)
    print(__import__("json").dumps(result, ensure_ascii=False, indent=2))
