"""Publish validated static definitions and optional assessments of imported evidence."""

from copy import deepcopy
from rho_bench.common import read, digest
from rho_bench.contracts.case import CasePackage, EXECUTION_FIELDS
from rho_bench.evaluation.scoring.aggregate import check_statistics


def apply_case_updates(cases, directory, load, register):
    index = load(directory / "updates/current.json", "当前题包更新")
    if not index:
        return
    for case in cases:
        entry = index.get("cases", {}).get(case["id"])
        if not entry:
            continue

        def local(value):
            path = (directory / value).resolve()
            if not path.is_relative_to(directory):
                raise ValueError("Case update outside batch")
            return path

        try:
            package = CasePackage.model_validate(read(local(entry["package"])))
            spec = package.specification()
            original = case["specification"]
            if digest(original) != entry["original_specification_hash"]:
                raise ValueError("Original case definition changed")
            if package.content_hash != entry["package_hash"]:
                raise ValueError("Updated package hash changed")
            if {k: v for k, v in original.items() if k != "judge_rubric"} != {
                k: v for k, v in spec.items() if k != "judge_rubric"
            }:
                raise ValueError("Only evaluation methods may change in this update")
            strip = lambda rows: [{k: v for k, v in r.items() if k != "evaluation"} for r in rows]
            if strip(original["judge_rubric"]) != strip(spec["judge_rubric"]):
                raise ValueError("Original Judge requirements changed")
            review = read(local(entry["review"]))
            if digest(review) != entry["review_hash"]:
                raise ValueError("Definition review changed")
            run = None
            if entry.get("assessment"):
                run = next(r for r in case["runtimes"] if r["id"] == entry["source_runtime"])
                source = read(local(entry["source_runtime"]) / "manifest.json")
                if (
                    digest(source) != entry["source_manifest_hash"]
                    or digest(run["episode"]) != entry["source_episode_hash"]
                ):
                    raise ValueError("Imported evidence changed")
                # Definition equivalence is bound explicitly, never inferred from the final score.
                frozen = read(local(entry["evidence_specification"]))
                if digest(frozen) != source["case_hash"]:
                    raise ValueError("Imported definition does not match frozen Run")
                if any(frozen[k] != spec[k] for k in EXECUTION_FIELDS):
                    raise ValueError("Execution definition changed; a new conversation is required")
                if (
                    strip(frozen["judge_rubric"]) != strip(original["judge_rubric"])
                    or frozen["expected_outcomes"] != spec["expected_outcomes"]
                ):
                    raise ValueError("Run rubric or outcomes differ from current definition")
                saved = {
                    name: load(
                        local(entry["assessment"]) / (name + ".json"), case["id"] + " · 新评测 / " + name
                    )
                    for name in (
                        "result",
                        "judge",
                        "llm-judge",
                        "state-checks",
                        "simulation-audit",
                        "rejudge-provenance",
                    )
                }
                if any(digest(v) != entry["assessment_hashes"][k] for k, v in saved.items()):
                    raise ValueError("Assessment evidence changed")
                result = saved["result"]
                prov = saved["rejudge-provenance"]
                if (
                    result["episode_hash"] != entry["source_episode_hash"]
                    or result["evaluation_hash"] != package.evaluation_hash
                    or result["execution_hash"] != package.execution_hash
                    or result["statistics"] != check_statistics(saved["judge"]["checks"])
                    or prov["source_manifest_hash"] != entry["source_manifest_hash"]
                    or prov["episode_hash"] != entry["source_episode_hash"]
                    or prov["new_dialogue"] is not False
                    or prov["tools_executed"] is not False
                ):
                    raise ValueError("Assessment provenance mismatch")
        except (KeyError, ValueError, TypeError, StopIteration, OSError) as exc:
            case["evaluation_revision_error"] = str(exc)
            continue
        revision = {
            "id": index["id"],
            "created_at": index["created_at"],
            "assessment_status": "completed" if run else "not_performed",
            "note": entry.get("note", ""),
            "files": [
                register(local(entry["package"]), case["id"] + " · 最新题包"),
                register(local(entry["review"]), case["id"] + " · 断言设计依据"),
            ],
        }
        case["original_specification"] = original
        case["specification"] = spec
        case["_current_package"] = package.model_dump()
        case["evaluation_revision"] = revision
        case["acceptance"] = None
        case["selected_runtime_id"] = None
        for r in case["runtimes"]:
            r["current_version"] = False
        if run:
            previous = deepcopy(run)
            run.update({k: v for k, v in saved.items() if k != "result"})
            run.update(
                current_version=True,
                specification=spec,
                statistics=result["statistics"],
                evaluation_revision=revision,
                previous_evaluations=[previous],
                manifest={**run["manifest"], **result, "case_hash": digest(spec), "status": "completed"},
            )
            case["selected_runtime_id"] = run["id"]
        case["generation_stages"].append(
            {
                "id": index["id"] + "/" + case["id"],
                "name": "evaluation-revision",
                "kind": "evaluation-revision",
                "status": {"started": index["created_at"]},
                "files": revision["files"],
                "artifact": {
                    "artifact": spec,
                    "change_summary": "在原题基础上补充状态断言和LLM分工，导出当前版本题包与YAML。"
                    + revision["note"],
                },
            }
        )
