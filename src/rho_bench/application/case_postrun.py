"""Exactly one real dialogue plus evidence-bound agentic case-quality assessment."""

import argparse
import fcntl
from pathlib import Path
from rho_bench.common import read, write, digest
from rho_bench.contracts.case import CasePackage
from rho_bench.production.review.contrast_evidence import contrast_pair_schema, validate_contrast_citations


def review_schema():
    from .independent_seed_batch import object_schema

    return object_schema(
        {
            "case_quality": {"enum": ["usable", "defective", "uncertain"]},
            "failure_owner": {
                "enum": [
                    "none",
                    "case_design",
                    "simulator",
                    "tested_agent",
                    "runtime",
                    "provider",
                    "uncertain",
                ]
            },
            "agent_result": {"enum": ["achieved", "not_achieved", "unobserved"]},
            "trajectory_validity": {"enum": ["valid", "invalid", "uncertain"]},
            "repair_scope": {"enum": ["none", "case_design", "runtime", "both"]},
            "evidence": {"type": "string", "minLength": 15},
            "required_repairs": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "citations": contrast_pair_schema()["properties"]["citations"],
        }
    )


def validate(value, files):
    validate_contrast_citations({"runtime": {"citations": value["citations"]}}, files)
    if value["case_quality"] == "defective" and not value["required_repairs"]:
        raise ValueError("A case defect requires concrete repair evidence")
    scope = value.get("repair_scope")
    if scope is not None:
        if value["case_quality"] == "defective" and scope not in ("case_design", "both"):
            raise ValueError(
                "Defective case requires explicitly declared case_design repair, not only Agent/runtime failure"
            )
        if value["case_quality"] == "usable" and scope in ("case_design", "both"):
            raise ValueError("A usable case cannot require case-design repairs")
        if (scope == "none") != (not value["required_repairs"]):
            raise ValueError("Repair scope and required repairs disagree")
    elif value["case_quality"] == "usable" and value["required_repairs"]:
        raise ValueError("Required case repairs contradict usable classification")


def verified_prior(path, expected_hash=None):
    result = read(path)
    if expected_hash is not None and digest(result) != expected_hash:
        raise ValueError("Prior QA result differs from the selected index")
    files, hashes = result["evidence_files"], result["evidence_hashes"]
    if set(files) != set(hashes) or any(digest(read(files[key])) != value for key, value in hashes.items()):
        raise ValueError("Prior QA evidence changed")
    return result


def repaired_rollout(package, rollout, config, prior, identity):
    from shutil import copytree
    from rho_bench.contracts.episode import RunConfig
    from rho_bench.infrastructure.models.runtime_client import RuntimeClient
    from rho_bench.orchestration.recovery.simulation import recover_simulation
    from rho_bench.production.acceptance.reassessment import reusable_run, reassess_frozen_run
    from rho_bench.runtime.session.runner import run_once, run_package

    if prior is None:
        return run_package(package, rollout, config)
    files = prior["evidence_files"]
    source = Path(files["manifest"]).parent
    manifest = read(files["manifest"])
    prior_package = CasePackage.model_validate(read(files["package"]))
    if (
        prior["case_id"] != package.case_id
        or prior["identity"]["seed"] != identity["seed"]
        or prior["identity"].get("generation_standard") != identity.get("generation_standard")
        or prior["identity"]["package"] != digest(read(files["package"]))
        or manifest["case_package_hash"] != prior_package.content_hash
        or ("episode" in files and manifest.get("episode_hash") != digest(read(files["episode"])))
    ):
        raise ValueError("Prior rollout identity differs")
    parsed_config = RunConfig.model_validate(config)
    if prior_package.content_hash != package.content_hash and reusable_run(package, source, parsed_config):
        # Use the same original execution configuration for an evaluation-only revision.
        return reassess_frozen_run(package, source, rollout, RunConfig.model_validate(manifest["config"]))
    audit = read(files["simulation-audit"]) if "simulation-audit" in files else {}
    if (
        prior_package.content_hash == package.content_hash
        and manifest["status"] == "completed"
        and audit.get("status") == "valid"
    ):
        copytree(source, rollout)
        return manifest
    if (
        prior_package.content_hash == package.content_hash
        and manifest["status"] == "completed"
        and parsed_config.review_customer_disclosure_and_closure
        and not manifest["config"].get("review_customer_disclosure_and_closure")
        and audit.get("status") in ("unknown", "invalid")
    ):
        # A targeted new customer protocol needs its own raw audit. A prior
        # disposition cannot substitute for that evidence or suppress the run.
        return run_package(package, rollout, parsed_config)
    if (
        prior_package.content_hash == package.content_hash
        and manifest["status"] == "completed"
        and audit.get("status") == "invalid"
    ):

        def attempt(directory, prior_directory):
            if prior_directory is None:

                def omit_embedded_attempts(path, names):
                    if Path(path) != source:
                        return []
                    return [
                        name
                        for name in names
                        if name == "recovery.json"
                        or (name.startswith("attempt-") and (source / name).is_dir())
                    ]

                copytree(source, directory, ignore=omit_embedded_attempts)
                return manifest.copy()
            return run_once(package, directory, parsed_config, RuntimeClient)

        return recover_simulation(
            package.specification(),
            package.persona,
            rollout,
            attempt,
            parsed_config.models.audit,
            RuntimeClient,
            retries=1,
        )
    return run_package(package, rollout, parsed_config)


def run(
    package_path,
    seed_path,
    output,
    model="gpt-6.1-sol",
    standard_path=None,
    *,
    bounded_recovery=False,
    prior_qa=None,
    review_customer_disclosure_and_closure=False,
):
    from .independent_seed_batch import stage
    from rho_bench.runtime.session.runner import run_once

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with (output / "owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        package = CasePackage.model_validate(read(package_path))
        identity = {"package": digest(read(package_path)), "seed": digest(read(seed_path)), "model": model}
        if standard_path:
            identity["generation_standard"] = digest(read(standard_path))
        if bounded_recovery:
            identity["recovery_policy"] = "bounded-simulator-v1"
        if review_customer_disclosure_and_closure:
            if not bounded_recovery:
                raise ValueError("Customer disclosure recovery requires the bounded recovery entry point")
            identity["recovery_policy"] = "bounded-simulator-disclosure-v2"
        prior = verified_prior(prior_qa) if prior_qa else None
        if prior is not None:
            identity["prior_qa_hash"] = digest(prior)
            if not bounded_recovery:
                raise ValueError("Prior QA requires the bounded recovery entry point")
        binding = output / "inputs-identity.json"
        if binding.exists() and read(binding) != identity:
            raise ValueError("QA input changed; use a fresh attempt")
        write(binding, identity)
        complete = output / "result.json"
        if complete.exists():
            result = read(complete)
            if result["identity"] != identity:
                raise ValueError("QA result identity changed")
            for name, expected in result["evidence_hashes"].items():
                if digest(read(result["evidence_files"][name])) != expected:
                    raise ValueError("QA supporting evidence changed")
            return result
        rollout = output / "rollout"
        if not rollout.exists():
            config = {
                "models": {
                    role: model for role in ("agent", "customer", "judge", "audit", "compiler", "environment")
                },
                "dialogue_turns": 20,
                "internal_tool_steps": 40,
                "simulation_retries": 0,
            }
            if bounded_recovery:
                config.update(simulation_retries=1, reconcile_customer_reviews=True)
            if review_customer_disclosure_and_closure:
                config["review_customer_disclosure_and_closure"] = True
            write(output / "run-config.json", config)
            if bounded_recovery:
                repaired_rollout(package, rollout, config, prior, identity)
            else:
                run_once(package, rollout, config)
        manifest = read(rollout / "manifest.json")
        if manifest["status"] == "running":
            raise ValueError("Interrupted dialogue preserved; refusing to repeat real execution silently")
        files = {"package": str(package_path), "seed": str(seed_path)}
        if standard_path:
            files["seed-review-context"] = str(standard_path)
        for name in (
            "manifest",
            "episode",
            "initial-state",
            "final-state",
            "state-checks",
            "judge",
            "simulation-audit",
            "customer-visible",
            "agent-visible",
            "input-isolation",
            "recovery",
            "simulation-disposition",
            "reassessment-provenance",
        ):
            path = rollout / (name + ".json")
            if path.exists():
                files[name] = str(path)
        before = {name: digest(read(path)) for name, path in files.items()}
        review_root = output / "review"
        if review_root.exists():
            raise ValueError("Incomplete postrun review preserved; explicit diagnosis required")
        verdict = stage(
            review_root,
            "postrun",
            review_schema(),
            files,
            {
                "scope": "Case quality and observed agent result; distinguish dataset defects from model mistakes.",
                "selected_standard_policy": "When seed-review-context is supplied, evaluate against its selected per-arm measurement. The v2 mapping/decision/motivation overlay is only a pending proposal: check it against frozen Seed and original sources, never override authorization or facts. Do not count tested-Agent failure alone as a case defect.",
                "case_id": package.case_id,
                "run_status": manifest["status"],
                "instructions": "Inspect original Seed, actual compiled views, rubric, transcript and state. "
                "Tested Agent failure alone does not make a case invalid. Determine simulator fidelity, "
                "authorization, feasibility, scoring contradictions and observed result with exact citations.",
            },
            {"kind": "case_postrun"},
        )
        after = {name: digest(read(path)) for name, path in files.items()}
        if before != after:
            raise ValueError("Runtime evidence changed during postrun review")
        result = {
            "identity": identity,
            "case_id": package.case_id,
            "run_status": manifest["status"],
            "termination": manifest.get("termination"),
            "review": verdict,
            "evidence_files": files,
            "evidence_hashes": before,
            "single_run_only": len(manifest.get("recovery", {}).get("attempts", [])) <= 1,
            "training_approved": False,
        }
        write(complete, result)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("package", "seed", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--model", default="gpt-6.1-sol")
    parser.add_argument("--standard", type=Path)
    parser.add_argument("--bounded-recovery", action="store_true")
    parser.add_argument("--prior-qa", type=Path)
    parser.add_argument("--review-customer-disclosure-and-closure", action="store_true")
    args = parser.parse_args()
    run(
        args.package.resolve(),
        args.seed.resolve(),
        args.output.resolve(),
        args.model,
        args.standard.resolve() if args.standard else None,
        bounded_recovery=args.bounded_recovery,
        prior_qa=args.prior_qa,
        review_customer_disclosure_and_closure=args.review_customer_disclosure_and_closure,
    )
