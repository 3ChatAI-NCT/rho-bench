"""Project reviewed assessment recoveries without replacing original run evidence."""

from copy import deepcopy
from rho_bench.common import read, digest
from rho_bench.contracts.case import CasePackage
from rho_bench.evaluation.scoring.aggregate import check_statistics


def apply_reviewed_recoveries(cases, directory, load, register):
    index = load(directory / "assessment-recovery/reviewed.json", "已复核的评测恢复")
    if not index:
        return
    directory = directory.resolve()
    for case in cases:
        entry = index.get("cases", {}).get(case["id"])
        if not entry:
            continue

        def local(value):
            path = (directory / value).resolve()
            if not path.is_relative_to(directory):
                raise ValueError("Recovery outside batch")
            return path

        try:
            source = local(entry["source_runtime"])
            run = next(r for r in case["runtimes"] if r["id"] == entry["source_runtime"])
            assessment, review = local(entry["assessment"]), local(entry["postrun_review"])
            manifest = read(source / "manifest.json")
            package_path = assessment / "case-package.json"
            if not package_path.exists():
                package_path = source / "case-package.json"
            package = CasePackage.model_validate(read(package_path))
            saved = {
                n: load(assessment / (n + ".json"), case["id"] + " · 恢复评测 / " + n)
                for n in (
                    "result",
                    "judge",
                    "llm-judge",
                    "state-checks",
                    "simulation-audit",
                    "rejudge-provenance",
                    "recovery-protocol",
                )
            }
            result, provenance = saved["result"], saved["rejudge-provenance"]
            owner, audit = read(review / "owner/artifact.json"), read(review / "review/artifact.json")
            acceptance = read(review / "acceptance.json")
            decisions = {a["finding_id"]: a for a in owner["adjudications"]}
            valid = [
                entry["status"] == "one_observed_run_validated",
                digest(manifest) == entry["source_manifest_hash"],
                digest(case["result"]) == entry["source_result_hash"],
                digest(run["episode"]) == entry["source_episode_hash"],
                package.specification() == case["specification"] == owner["artifact"],
                digest(owner) == entry["author_hash"],
                digest(audit) == entry["review_hash"],
                owner["decision"] == "deliver",
                acceptance["status"] == "assessment_recovery_reviewed",
                not acceptance["unresolved_blocking_findings"],
                result["execution_hash"] == package.execution_hash == manifest["execution_hash"],
                result["evaluation_hash"] == package.evaluation_hash,
                result["episode_hash"] == entry["source_episode_hash"],
                provenance["source_manifest_hash"] == entry["source_manifest_hash"],
                provenance["episode_hash"] == entry["source_episode_hash"],
                provenance["previous_evaluation_hash"] == manifest["evaluation_hash"],
                provenance["new_evaluation_hash"] == package.evaluation_hash,
                provenance["new_dialogue"] is False,
                provenance["tools_executed"] is False,
                result["statistics"] == check_statistics(saved["judge"]["checks"]),
                result["eligible"] is True,
                saved["simulation-audit"]["status"] == "valid",
                (run.get("simulation-disposition") or {}).get("decision")
                != "exclude_material_simulator_deviation",
            ]
            valid.extend(digest(v) == entry["assessment_hashes"][k] for k, v in saved.items())
            valid.extend(
                decisions[f["id"]]["decision"] == "reject" and bool(decisions[f["id"]]["evidence"])
                for f in audit["findings"]
                if f["severity"] == "blocking"
            )
            if not all(valid):
                raise ValueError("Reviewed recovery integrity mismatch")
        except (KeyError, ValueError, TypeError, StopIteration, OSError) as exc:
            case["evaluation_revision_error"] = str(exc)
            continue
        previous = deepcopy(run)
        files = [
            register(review / "review/artifact.json", case["id"] + " · 恢复复核"),
            register(review / "owner/artifact.json", case["id"] + " · 作者裁决"),
        ]
        revision = {
            "id": entry["assessment"],
            "created_at": index["updated_at"],
            "source_runtime": run["id"],
            "new_dialogue": False,
            "tools_executed": False,
            "previous_statistics": previous["statistics"],
            "files": files,
        }
        current = {**manifest, **result, "status": "completed", "case_hash": digest(case["specification"])}
        current.pop("error", None)
        current["formal_score_ready"] = False
        for other in case["runtimes"]:
            other["current_version"] = False
        run.update({k: v for k, v in saved.items() if k != "result"})
        run.update(
            manifest=current,
            current_version=True,
            specification=case["specification"],
            statistics=result["statistics"],
            previous_evaluations=[previous],
            evaluation_revision=revision,
        )
        case.update(
            selected_runtime_id=run["id"],
            evaluation_revision=revision,
            _current_package=package.model_dump(),
            acceptance={
                "status": "accepted",
                "scope": "one_observed_run",
                "formal_certification": False,
                "artifact_hash": digest(case["specification"]),
                "evidence": files,
            },
        )
