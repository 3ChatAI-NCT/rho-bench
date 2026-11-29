"""Read-only human exports of the current static definition, never Run results."""

import json
import yaml
from rho_bench.common import read
from rho_bench.contracts.case import CasePackage, EXECUTION_FIELDS, EVALUATION_FIELDS


def attach_case_exports(cases, directory):
    for case in cases:
        spec = case.get("specification")
        if not spec:
            continue
        package = case.pop("_current_package", None)
        if package is None:
            for run in reversed(case["runtimes"]):
                if not run.get("current_version"):
                    continue
                path = (directory / run["id"] / "case-package.json").resolve()
                if not path.is_relative_to(directory) or not path.is_file():
                    continue
                try:
                    candidate = CasePackage.model_validate(read(path))
                    if candidate.specification() == spec:
                        package = candidate.model_dump()
                        break
                except (ValueError, TypeError):
                    continue
        body = package or spec
        readable = {
            "schema_version": "case-readable-export-1",
            "case": {"id": case["id"], "title": spec.get("title"), "seed": case["seed"]},
            "runtime": {
                k: spec.get(k)
                for k in ("business_time", "runtime_entry", "opening_query", "organization_instruction")
                if k in spec
            },
            "fixtures": spec.get("initial_environment", {}),
            "customer": {
                k.removeprefix("customer_"): spec.get(k, [])
                for k in (
                    "customer_facts",
                    "customer_needs",
                    "customer_response_conditions",
                    "customer_stop_conditions",
                )
            },
            "expect": {"outcomes": spec.get("expected_outcomes", []), "checks": spec.get("judge_rubric", [])},
            "sources": spec.get("source_evidence", []),
            "design": {
                k: v
                for k, v in spec.items()
                if k not in (*EXECUTION_FIELDS, *EVALUATION_FIELDS, "organization_instruction")
            },
        }
        if package:
            readable["case"]["scene"] = {"kind": package["scene_kind"], "version": package["scene_version"]}
            readable["persona"] = package["persona"]
            readable["compiled"] = {
                k: package[k]
                for k in (
                    "schema_version",
                    "scoring_policy",
                    "execution_hash",
                    "evaluation_hash",
                    "content_hash",
                    "compiled_views",
                    "compilation",
                    "assets",
                )
            }
        case["exports"] = {
            "kind": "package" if package else "specification",
            "revision": (case.get("evaluation_revision") or {}).get("id"),
            "json": json.dumps(body, ensure_ascii=False, indent=2) + "\n",
            "yaml": "# 当前静态题目的可读导出；不包含运行评分，不是 CLI 的 YAML 输入协议。\n"
            + yaml.safe_dump(readable, allow_unicode=True, sort_keys=False, width=110),
        }
