"""Validate author submissions; semantic decisions remain with the author."""

import argparse
from contextlib import redirect_stdout
import sys
import json
from pathlib import Path
from rho_bench.common import read
from rho_bench.planning.materials import sources


class SubmissionStructureErrors(ValueError):
    """All observed schema errors from one candidate, before semantic validation."""

    def __init__(self, errors, schema=None, value=None):
        self.errors = errors
        self.schema = schema
        self.value = value
        super().__init__("Submission has structural errors")


def validate_primary_case(spec, value, context):
    from rho_bench.production.compilation.package import build_package

    documents = [read(spec["files"][name]) for name in context["document_names"]]
    assets = read(spec["files"][context["runtime_assets_name"]])
    sources.validate_citations(value["source_evidence"], documents)
    # Validate the actual environment and declared operand paths, not semantic
    # correctness or whether the reference dialogue would obtain consent.
    build_package(value, assets, {}, context["scene_kind"], "v41")
    if context.get("reference_replay"):
        from rho_bench.scenes.v41_replay import validate_reference

        # Isolated, content-addressed reference tools only. This never runs
        # the tested Agent or establishes customer consent/semantic validity.
        validate_reference(
            value,
            assets,
            Path(spec["output"]) / "reference-replays",
            context["scene_kind"],
            model=context.get("reference_model", "gpt-6-sol"),
        )
    return value


def check(spec, value):
    from jsonschema import Draft202012Validator

    schema = read(spec["schema"])
    errors = list(Draft202012Validator(schema).iter_errors(value))
    if errors:
        raise SubmissionStructureErrors(errors, schema, value)
    if spec.get("stage") in {"review", "runtime-review"}:
        from rho_bench.production.review.contract import validate_review_contract

        validate_review_contract(value)
    # Planning stages have the same full-schema boundary, without owner semantics.
    if not spec.get("validator"):
        return value
    if spec["validator"]["kind"] == "review_adjudication":
        from rho_bench.production.review.contrast_evidence import validate_contrast_citations

        validate_contrast_citations({"decision": {"citations": value["citations"]}}, spec["files"])
        return value
    if spec["validator"]["kind"] == "case_postrun":
        from rho_bench.application.case_postrun import validate

        validate(value, spec["files"])
        return value
    if spec["validator"]["kind"] == "family_overall_review":
        from rho_bench.application.family_overall_review import validate

        validate(value, spec["files"])
        return value
    if spec["validator"]["kind"] == "family_release":
        from rho_bench.application.family_release import validate_release_decisions

        validate_release_decisions(value, spec["files"], spec["validator"]["context"]["comparisons"])
        return value
    if spec["validator"]["kind"] == "independent_contrast":
        from rho_bench.production.review.contrast_evidence import validate_contrast_citations

        validate_contrast_citations(value, spec["files"])
        return value
    if spec["validator"]["kind"] == "v41_family_fixture":
        from rho_bench.scenes.registry import get_scene

        context = spec["validator"]["context"]
        adapter = get_scene(context["scene_kind"], "v41")
        assets = read(spec["files"]["runtime-assets"])
        openings = {c["opening"].strip() for c in spec["input"]["conditions"]}
        entries = [value["runtime_entry"], value.get("no_opportunity_public_context")]
        if any(entry and entry.strip() in openings for entry in entries):
            raise ValueError(
                "Public service entry duplicates an arm opening; the runtime separately injects the opening."
            )
        adapter.validate_execution(value, assets)
        adapter.validate_execution(
            {
                "initial_environment": value["no_opportunity_initial"] or value["initial_environment"],
                "business_time": value.get("no_opportunity_business_time") or value["business_time"],
            },
            assets,
        )
        return value
    if spec["validator"]["kind"] == "family_rule_repair":
        from rho_bench.application.family_semantic_repair import validate_repair_submission

        return validate_repair_submission(spec, value)
    if spec["validator"]["kind"] == "family_blueprint":
        from rho_bench.production.family.blueprint import assemble_blueprint

        context = spec["validator"]["context"]
        _, case, _ = assemble_blueprint(
            value, read(spec["files"]["family-seed"]), context["case_schema"], context["fixed"]
        )
        validate_primary_case(spec, case, context["case_validator"]["context"])
        return value
    if spec["validator"]["kind"] == "family_rule_ownership":
        from rho_bench.production.family.design import canonicalize

        canonicalize(read(spec["files"]["base-case"]), value, read(spec["files"]["family-seed"]))
        return value
    if spec["validator"]["kind"] == "family_rule_patch":
        from rho_bench.production.family.design import apply_patch, materialize

        context = spec["validator"]["context"]
        canonical = apply_patch(
            read(spec["files"]["reference-design"]), value, read(spec["files"]["family-seed"]), context["arm"]
        )
        case, _ = materialize(canonical, context["fixed"])
        Draft202012Validator(context["case_schema"]).validate(case)
        validate_primary_case(spec, case, context["case_validator"]["context"])
        return value
    if spec["validator"]["kind"] == "v41_primary_case":
        return validate_primary_case(spec, value, spec["validator"]["context"])
    if spec["validator"]["kind"] in {"five_condition_seed", "five_condition_seed_proposal"}:
        from rho_bench.production.five_condition_seed import validate_sources

        context = spec["validator"]["context"]
        documents = {}
        for name in context["document_names"]:
            document = read(spec["files"][name])
            documents[document["id"]] = document
        tools = read(spec["files"][context["runtime_assets_name"]])["tools"]
        if spec["validator"]["kind"] == "five_condition_seed_proposal":
            if value["source_seed_id"] != spec["input"]["expected_source_seed_id"]:
                raise ValueError("Repair must retain the selected proposal identity")
            proposals = [value]
        else:
            if value["candidate_id"] != spec["input"]["candidate"]["id"]:
                raise ValueError("Family design must retain its source candidate identity")
            proposals = value["family_proposals"]
        identities = [proposal["source_seed_id"] for proposal in proposals]
        if len(identities) != len(set(identities)):
            raise ValueError("Each family proposal needs a distinct source_seed_id")
        for index, proposal in enumerate(proposals):
            try:
                validate_sources(proposal, documents, tools)
            except Exception as error:
                location = (
                    "/"
                    if spec["validator"]["kind"] == "five_condition_seed_proposal"
                    else f"/family_proposals/{index}"
                )
                raise ValueError(f"{location}: {error}") from error
        return value
    if spec["validator"]["kind"] != "owner_measurement":
        raise ValueError("Unsupported submission contract")
    context = spec["validator"].get("context", {})
    source_id = context["source_id"]
    from rho_bench.production.validation import validate_generated_case
    from rho_bench.production.review.contract import validate_owner_contract

    continuation = spec.get("continuation") or {}
    feedback = continuation.get("feedback") or {}
    previous = Path(continuation["directory"]) / "artifact.json" if continuation else None
    historical = read(previous).get("adjudications", []) if previous and previous.exists() else []
    validate_owner_contract(
        value,
        feedback.get("review", {}).get("findings", []),
        [a["finding_id"] for a in historical],
        final_required=feedback.get("final_decision_required", False)
        or feedback.get("remaining_review_rounds") == 0,
    )
    if value["decision"] == "reject":
        return value
    documents = sources.model_documents(source_id)
    validate_generated_case(
        value["artifact"],
        spec["input"]["seed"],
        read(spec["files"]["business"]),
        source_id,
        documents,
        scene_kind=context.get("scene_kind", "beauty"),
        scene_version=context.get("scene_version", "v25"),
        reference_directory=Path(spec["output"]) / "reference-replays"
        if context.get("scene_kind") == "saas"
        else None,
    )
    return value


def validation_feedback(error):
    """Return field-local integrity evidence instead of dumping whole candidates/schemas."""
    from jsonschema import ValidationError
    from rho_bench.contracts.state_checks import MethodValidationErrors

    if isinstance(error, MethodValidationErrors):
        issues = [{**item, "path": "/artifact" + item["path"]} for item in error.issues[:12]]
        return {
            "valid": False,
            "error_type": type(error).__name__,
            "error": "; ".join(f"{i['path']} ({i['judge_id']}): {i['message']}" for i in issues),
            "validation_issues": issues,
            "remaining_issues": max(0, len(error.issues) - len(issues)),
            "instruction": "Paths identify the exact Judge and operand in the complete owner submission. Fix the reported fields together with revise_artifact; no values were changed automatically. Full validation remains required.",
        }
    if not isinstance(error, (ValidationError, SubmissionStructureErrors)):
        return {"valid": False, "error": str(error), "error_type": type(error).__name__}
    leaves = []

    def visit(node):
        if node.context:
            children = node.context
            if node.validator == "anyOf" and isinstance(node.instance, dict) and "field" in node.instance:
                variants = node.schema.get("anyOf", [])
                selected = [
                    i
                    for i, variant in enumerate(variants)
                    if variant.get("properties", {}).get("field", {}).get("const") == node.instance["field"]
                ]
                if len(selected) == 1:
                    children = [child for child in children if list(child.schema_path)[0] == selected[0]]
            for child in children:
                # A non-null object should be repaired against its object branch;
                # the nullable alternative is not an instruction to erase it.
                if (
                    node.validator == "anyOf"
                    and isinstance(node.instance, dict)
                    and child.validator == "type"
                    and child.validator_value == "null"
                ):
                    continue
                visit(child)
        else:
            leaves.append(node)

    for root in error.errors if isinstance(error, SubmissionStructureErrors) else [error]:
        visit(root)

    def pointer(parts):
        return "/" + "/".join(str(x).replace("~", "~0").replace("/", "~1") for x in parts)

    issues = []
    for item in leaves[:12]:
        message = item.message
        if item.validator == "type":
            message = "Expected type: " + str(item.validator_value)
        issues.append(
            {
                "path": pointer(item.absolute_path),
                "schema_pointer": pointer(item.absolute_schema_path),
                "validator": item.validator,
                "message": message[:600],
            }
        )
    misplaced = []
    schema = getattr(error, "schema", None) or {}
    value = getattr(error, "value", None)
    artifact_fields = schema.get("$defs", {}).get("Artifact", {}).get("properties", {})
    if isinstance(value, dict) and isinstance(value.get("artifact"), dict):
        for key in value:
            if (
                key not in schema.get("properties", {})
                and key in artifact_fields
                and key not in value["artifact"]
            ):
                misplaced.append(
                    {
                        "from": pointer([key]),
                        "to": pointer(["artifact", key]),
                        "reason": "Field is declared inside artifact, absent there, and not declared at the submission root.",
                    }
                )
    return {
        "valid": False,
        "error_type": type(error).__name__,
        "error": "; ".join(f"{x['path']}: {x['message']}" for x in issues),
        "validation_issues": issues,
        "remaining_issues": max(0, len(leaves) - len(issues)),
        "misplaced_fields": misplaced,
        "instruction": (
            "misplaced_fields identifies exact source/destination pointers: preserve each value, set it at the destination and remove the misplaced source. No automatic changes were applied. "
            if misplaced
            else ""
        )
        + "Use inspect_output_schema for the schema and inspect_artifact for the saved draft. revise_artifact paths start at the complete submission root (owner fields are under /artifact/). Fix the reported fields together; the complete candidate is revalidated. Other integrity checks run after structure is valid.",
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("spec")
    p.add_argument("input")
    args = p.parse_args()
    try:
        # stdout is the JSON protocol consumed by the Pi submission tool.
        with redirect_stdout(sys.stderr):
            value = check(read(args.spec), read(args.input))
        print(json.dumps({"valid": True, "artifact": value}, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001 -- return integrity errors as structured tool feedback
        print(json.dumps(validation_feedback(e), ensure_ascii=False))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
