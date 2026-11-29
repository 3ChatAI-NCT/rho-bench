"""Immutable, pair-scoped design review with one bounded uncertainty adjudication."""

import fcntl
from pathlib import Path
from rho_bench.common import read, write, digest
from rho_bench.production.five_condition_seed import PAIRS, ALL_ARMS
from rho_bench.production.review.contrast_evidence import contrast_pair_schema


def files_for(directory, manifest, left, right):
    files = {
        **manifest["files"],
        "seed": manifest["seed"],
        "shared_fixture": str(directory / "fixture/artifact.json"),
        "shared_measurement": str(directory / "measurement/artifact.json"),
    }
    for arm in (left, right):
        files[arm] = str(directory / arm / "case-package.json")
        for filename, key in [("canonical-design.json", "rules"), ("rule-map.json", "rule-map")]:
            if (directory / arm / filename).exists():
                files[f"{arm}-{key}"] = str(directory / arm / filename)
        reference = read(directory / arm / "reference.json")
        for key in ("initial", "final", "results", "validation"):
            files[f"{arm}-{key}"] = str(Path(reference["evidence_directory"]) / (key + ".json"))
    return files


def review_generated(directory, stage_runner=None):
    from rho_bench.application.independent_seed_batch import stage, object_schema

    directory = Path(directory)
    runner = stage_runner or stage
    with (directory / "acceptance.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = read(directory / "generation-complete.json")
        hashes = {a: digest(read(directory / a / "case-package.json")) for a in ALL_ARMS}
        if manifest["packages"] != hashes or digest(read(manifest["seed"])) != manifest["seed_hash"]:
            raise ValueError("Generated package/Seed changed before acceptance")
        all_files = {}
        for arm, reference in PAIRS.items():
            all_files[arm] = files_for(directory, manifest, arm, reference)
        all_evidence = {
            arm: {key: digest(read(path)) for key, path in files.items()} for arm, files in all_files.items()
        }
        if (directory / "result.json").exists():
            final = read(directory / "result.json")
            if final.get("package_hashes") != hashes:
                raise ValueError("Acceptance belongs to another package set")
            if final.get("evidence_hashes") != all_evidence:
                raise ValueError("Acceptance supporting evidence changed or has no verified checkpoint")
            return final["accepted"]
        if manifest.get("design_mode") == "field-contract":
            from .family_overall_review import review

            return review(directory, manifest, hashes, all_files, all_evidence, runner)
        pair_schema = contrast_pair_schema(classified=True)
        review_root = directory / "acceptance"
        review_root.mkdir(exist_ok=True)
        results = {}
        for arm, reference in PAIRS.items():
            files = all_files[arm]
            evidence_hashes = all_evidence[arm]
            identity = digest({"packages": hashes, "pair": [arm, reference], "evidence": evidence_hashes})
            folder = review_root / arm
            folder.mkdir(exist_ok=True)
            committed = folder / "result.json"
            if committed.exists():
                saved = read(committed)
                if saved["identity"] != identity:
                    raise ValueError("Pair evidence changed")
                results[arm] = saved["review"]
                continue
            decisions = []
            for attempt in range(2):
                output = folder / f"attempt-{attempt + 1}"
                checkpoint = output / "decision.json"
                if checkpoint.exists():
                    saved = read(checkpoint)
                    if saved["identity"] != identity:
                        raise ValueError("Review checkpoint changed")
                    decision = saved["review"]
                else:
                    # A failed transport attempt is not silently resubmitted and cannot
                    # consume infinite model calls. Retain it for explicit diagnosis.
                    payload = {
                        "comparisons": {arm: reference},
                        "scope": "design_comparability_only",
                        "output_shape": {
                            arm: {
                                "verdict": "pass|revise|insufficient_evidence",
                                "assessment": "clear|material_defect|uncertain|inconsistent",
                                "evidence": "source-grounded reasoning",
                                "citations": [],
                            }
                        },
                        "review_policy": "Minor wording alone is not a material defect. Actual dialogue performance is unobserved, not required for design approval.",
                        "prior_review": decisions[-1] if decisions else None,
                        "adjudication": bool(attempt),
                    }
                    schema = object_schema({arm: pair_schema})
                    validator = {"kind": "independent_contrast"}
                    if output.exists():
                        # Recover a submission committed by the model process before
                        # the scheduler could write decision.json. No new model call.
                        from rho_bench.application.family_recovery import ReuseContext

                        if (
                            not (output / "contrast/status.json").exists()
                            or read(output / "contrast/status.json").get("status") != "submitted"
                        ):
                            raise ValueError(f"Incomplete acceptance attempt preserved: {output}")
                        recovered = output / "verified-recovery"
                        if recovered.exists():
                            raise ValueError(f"Interrupted checkpoint promotion preserved: {recovered}")
                        context = ReuseContext(output, recovered)
                        raw = context.stage(recovered, "contrast", schema, files, payload, validator)
                    else:
                        raw = runner(output, "contrast", schema, files, payload, validator)
                    decision = raw[arm]
                    if {key: digest(read(path)) for key, path in files.items()} != evidence_hashes:
                        raise ValueError("Evidence changed during review")
                    write(checkpoint, {"identity": identity, "review": decision})
                decisions.append(decision)
                # Only model-declared uncertainty/inconsistency earns one adjudication.
                if decision["assessment"] not in ("uncertain", "inconsistent"):
                    break
            decision = decisions[-1]
            write(committed, {"identity": identity, "review": decision, "attempts": len(decisions)})
            results[arm] = decision
            write(review_root / "progress.json", {"reviews": results, "package_hashes": hashes})
        if any(
            {key: digest(read(path)) for key, path in files.items()} != all_evidence[arm]
            for arm, files in all_files.items()
        ):
            raise ValueError("Supporting evidence changed before acceptance commit")
        accepted = all(r["verdict"] == "pass" and r["assessment"] == "clear" for r in results.values())
        write(
            directory / "result.json",
            {
                "accepted": accepted,
                "review": results,
                "package_hashes": hashes,
                "seed_hash": manifest["seed_hash"],
                "evidence_hashes": all_evidence,
                "scope": "design_only",
                "actual_dialogue": "not_evaluated",
            },
        )
        return accepted
