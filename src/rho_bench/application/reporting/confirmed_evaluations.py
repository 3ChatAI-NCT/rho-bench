"""Display hash-confirmed evaluation revisions over immutable dialogue evidence."""

from copy import deepcopy
from pathlib import Path
from rho_bench.common import ROOT, read, digest
from rho_bench.contracts.case import CasePackage, seal_package
from rho_bench.evaluation.scoring.aggregate import check_statistics


def apply_confirmed_evaluations(cases, directory, load, register):
    directory = Path(directory).resolve()
    index = load(directory / "confirmed-evaluations.json", "已确认的评测版本")
    if not index:
        return

    def local(value, project_relative=False):
        path = ((ROOT if project_relative else directory) / value).resolve()
        if not path.is_relative_to(directory):
            raise ValueError("Confirmed evaluation outside batch")
        return path

    for case in cases:
        entry = index.get("cases", {}).get(case["id"])
        if not entry:
            continue
        try:
            record_path = local(entry["record"])
            record = read(record_path)
            if digest(record) != entry["record_hash"] or record["case_id"] != case["id"]:
                raise ValueError("Confirmation record changed")
            package_path = local(record["package"], True)
            raw = read(package_path)
            package = CasePackage.model_validate(raw)
            sealed = seal_package(raw)
            if package.content_hash != sealed.content_hash or record["package_hash"] not in {
                digest(raw),
                package.content_hash,
            }:
                raise ValueError("Confirmed package changed")
            specification = package.specification()
            case_hash = digest(specification)
            source = local(record["source_runtime"], True)
            source_id = str(source.relative_to(directory))
            run = next(r for r in case["runtimes"] if r["id"] == source_id)
            manifest = read(source / "manifest.json")
            confirmation_path = local(record["confirmation_path"], True)
            quality_path = local(record["quality_path"], True)
            confirmation, quality = read(confirmation_path), read(quality_path)
            assessment = local(record["assessment_directory"], True)
            names = ("result", "judge", "state-checks", "llm-judge", "simulation-audit", "rejudge-provenance")
            saved = {n: read(assessment / (n + ".json")) for n in names}
            result, provenance = saved["result"], saved["rejudge-provenance"]
            valid = [
                record["status"] == "reviewed_rejudge_ready_for_publication",
                case_hash == record["case_hash"] == confirmation["tested_hash"] == quality["case_hash"],
                digest(confirmation) == record["confirmation_hash"],
                digest(quality) == record["quality_hash"],
                confirmation["status"] == "rejudged_version_confirmed",
                digest(manifest) == record["source_manifest_hash"] == provenance["source_manifest_hash"],
                digest(run["episode"])
                == result["episode_hash"]
                == provenance["episode_hash"]
                == manifest["episode_hash"],
                package.execution_hash == result["execution_hash"] == manifest["execution_hash"],
                package.evaluation_hash == result["evaluation_hash"] == provenance["new_evaluation_hash"],
                provenance["previous_evaluation_hash"] == manifest["evaluation_hash"],
                provenance["new_dialogue"] is False,
                provenance["tools_executed"] is False,
                result["eligible"] is True,
                result["simulation"] == "valid",
                saved["simulation-audit"]["status"] == "valid",
                result["statistics"] == check_statistics(saved["judge"]["checks"]),
            ]
            valid.extend(digest(saved[n]) == record["assessment_hashes"][n] for n in names)
            if confirmation.get("contract") == "immutable-case-hash-confirmation-v1":
                decision = confirmation["confirmation"]
                valid.extend(
                    [
                        decision["decision"] == "confirm_exact_reviewed_version",
                        decision["case_hash"] == case_hash,
                    ]
                )
            else:
                owner = confirmation["author"]
                valid.extend([owner["decision"] == "deliver", owner["artifact"] == specification])
            resolution_path = None
            if quality["adjudication"]["decision"] != "usable_with_limits":
                resolution_path = local(record["quality_resolution_path"], True)
                resolution = read(resolution_path)
                valid.extend(
                    [
                        resolution["decision"]
                        == "preserve_original_audit_after_independent_misattribution_review",
                        digest(resolution) == record["quality_resolution_hash"],
                        resolution["review_hash"] == digest(quality),
                        resolution["original_audit_hash"] == digest(saved["simulation-audit"]),
                        resolution["original_audit_hash"] == digest(read(source / "simulation-audit.json")),
                        resolution["episode_hash"] == result["episode_hash"],
                        resolution["execution_hash"] == package.execution_hash,
                        resolution["judge_unchanged"] is True,
                        confirmation.get("audit_resolution") == str(resolution_path),
                    ]
                )
            if not all(valid):
                raise ValueError("Confirmed evaluation integrity mismatch")
        except (KeyError, ValueError, TypeError, StopIteration, OSError) as exc:
            case["evaluation_revision_error"] = str(exc)
            continue
        evidence = [
            register(record_path, case["id"] + " · 评测版本证据"),
            register(package_path, case["id"] + " · 当前题包"),
            register(confirmation_path, case["id"] + " · 作者版本确认"),
            register(quality_path, case["id"] + " · 独立复核"),
        ]
        if resolution_path:
            evidence.append(register(resolution_path, case["id"] + " · 模拟审计归因裁决"))
        for name in names:
            evidence.append(register(assessment / (name + ".json"), case["id"] + " · 重评 / " + name))
        revision = {
            "id": entry["record"],
            "created_at": index["updated_at"],
            "source_runtime": source_id,
            "new_dialogue": False,
            "tools_executed": False,
            "previous_statistics": deepcopy(run["statistics"]),
            "files": evidence,
            "note": "同一段对话的已确认评测修订；原运行与历史评分保留。",
        }
        previous = deepcopy(run)
        case["original_specification"] = case["specification"]
        for other in case["runtimes"]:
            other["current_version"] = False
        current_manifest = {
            **manifest,
            **result,
            "case_hash": case_hash,
            "case_package_hash": package.content_hash,
            "status": "completed",
            "formal_score_ready": False,
        }
        current_manifest.pop("error", None)
        run.update({n: v for n, v in saved.items() if n != "result"})
        run.update(
            manifest=current_manifest,
            current_version=True,
            specification=specification,
            statistics=result["statistics"],
            evaluation_revision=revision,
            previous_evaluations=[previous],
        )
        case.update(
            specification=specification,
            _current_package=package.model_dump(),
            selected_runtime_id=source_id,
            evaluation_revision=revision,
            acceptance={
                "status": "accepted",
                "scope": "one_observed_run",
                "formal_certification": False,
                "artifact_hash": case_hash,
                "evidence": evidence,
            },
        )
        case["generation_stages"].append(
            {
                "id": entry["record"],
                "name": "evaluation-revision",
                "kind": "evaluation-revision",
                "status": {"started": index["updated_at"]},
                "files": evidence,
                "artifact": {"artifact": specification, "change_summary": revision["note"]},
            }
        )
