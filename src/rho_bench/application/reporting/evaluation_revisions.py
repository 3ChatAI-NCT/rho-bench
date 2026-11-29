"""Project a published assessment revision onto the same immutable conversation."""

from copy import deepcopy
from rho_bench.common import read, digest
from rho_bench.contracts.case import CasePackage
from rho_bench.evaluation.scoring.aggregate import check_statistics


def apply_evaluation_revisions(cases, directory, load, register):
    index = load(directory / "evaluation-revisions/active.json", "当前评测修订清单")
    if not index:
        return
    for case in cases:
        entry = index.get("cases", {}).get(case["id"])
        if not entry:
            continue

        def local(relative):
            path = (directory / relative).resolve()
            if not path.is_relative_to(directory):
                raise ValueError("Evaluation revision outside batch")
            return path

        try:
            run = next(r for r in case["runtimes"] if r["id"] == entry["source_runtime"])
            source = local(entry["source_runtime"])
            old_manifest = read(source / "manifest.json")
            episode = run["episode"]
            package = CasePackage.model_validate(read(local(entry["package"])))
            spec = read(local(entry["specification"]))
            assessment = local(entry["assessment"])
            saved = {
                name: load(assessment / (name + ".json"), case["id"] + " · 重评 / " + name)
                for name in [
                    "result",
                    "judge",
                    "llm-judge",
                    "state-checks",
                    "simulation-audit",
                    "rejudge-provenance",
                ]
            }
            prov, result = saved["rejudge-provenance"], saved["result"]
            checks = [
                digest(old_manifest) == entry["source_manifest_hash"],
                digest(episode) == entry["source_episode_hash"],
                digest(case["specification"]) == entry["original_specification_hash"],
                spec == package.specification(),
                package.execution_hash == old_manifest["execution_hash"],
                prov["source_manifest_hash"] == digest(old_manifest),
                prov["episode_hash"] == digest(episode),
                prov["previous_evaluation_hash"] == old_manifest["evaluation_hash"],
                prov["new_evaluation_hash"] == package.evaluation_hash,
                prov["new_dialogue"] is False,
                prov["tools_executed"] is False,
                result["episode_hash"] == digest(episode),
                result["execution_hash"] == package.execution_hash,
                result["evaluation_hash"] == package.evaluation_hash,
                result["statistics"] == check_statistics(saved["judge"]["checks"]),
            ]
            for name, value in saved.items():
                checks.append(digest(value) == entry["assessment_hashes"][name])
            original = case["specification"]
            checks.append(
                {k: v for k, v in spec.items() if k != "judge_rubric"}
                == {k: v for k, v in original.items() if k != "judge_rubric"}
            )
            checks.append(
                [{k: v for k, v in r.items() if k != "evaluation"} for r in spec["judge_rubric"]]
                == original["judge_rubric"]
            )
            if not all(checks):
                raise ValueError("Evaluation revision integrity mismatch")
        except (KeyError, ValueError, TypeError, StopIteration, OSError) as exc:
            case["evaluation_revision_error"] = str(exc)
            continue
        previous = deepcopy(run)
        case["original_specification"] = case["specification"]
        case["specification"] = spec
        case["delivery_file"] = register(local(entry["specification"]), case["id"] + " · 题包（含状态断言）")
        revision = {
            "id": index["id"],
            "created_at": index["created_at"],
            "source_runtime": run["id"],
            "new_dialogue": False,
            "tools_executed": False,
            "previous_statistics": previous["statistics"],
            "files": [
                register(local(entry[k]), case["id"] + " · " + label)
                for k, label in [
                    ("specification", "修订题包"),
                    ("package", "可执行题包"),
                    ("review", "断言依据与自检"),
                ]
            ],
        }
        case["evaluation_revision"] = revision
        case["_current_package"] = package.model_dump()
        for r in case["runtimes"]:
            r["current_version"] = False
        run.update(
            {
                name: saved[name]
                for name in ["judge", "llm-judge", "state-checks", "simulation-audit", "rejudge-provenance"]
            }
        )
        run.update(
            current_version=True,
            specification=spec,
            statistics=result["statistics"],
            evaluation_revision=revision,
            previous_evaluations=[previous],
            manifest={**run["manifest"], **result, "case_hash": digest(spec), "status": "completed"},
        )
        case["selected_runtime_id"] = run["id"]
        case["acceptance"] = None  # Evaluation-only publication is not new production acceptance.
        case["generation_stages"].append(
            {
                "id": index["id"] + "/" + case["id"],
                "name": "evaluation-revision",
                "kind": "evaluation-revision",
                "status": {"started": index["created_at"]},
                "files": revision["files"],
                "artifact": {
                    "artifact": spec,
                    "change_summary": "补充程序状态断言及LLM分工；客户事实、对话和原判据文字不变。",
                },
            }
        )
