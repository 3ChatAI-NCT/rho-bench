"""Reuse an eligible frozen dialogue only when execution is byte-for-byte equivalent."""

from copy import deepcopy
from pathlib import Path
from shutil import copy2

from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.evaluation.service import assess
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


def reusable_run(package, source, config):
    source = Path(source)
    required = ["manifest.json", "episode.json", "case-package.json", "simulation-audit.json"]
    if not all((source / name).is_file() for name in required):
        return False
    manifest = read(source / "manifest.json")
    previous = CasePackage.model_validate(read(source / "case-package.json"))
    episode = read(source / "episode.json")
    audit = read(source / "simulation-audit.json")
    return (
        manifest.get("status") == "completed"
        and manifest.get("eligible") is True
        and manifest.get("simulation") == "valid"
        and audit.get("status") == "valid"
        and previous.case_id == package.case_id == manifest.get("seed_id")
        and previous.content_hash == manifest.get("case_package_hash")
        and previous.execution_hash == package.execution_hash == manifest.get("execution_hash")
        and previous.evaluation_hash == manifest.get("evaluation_hash")
        and manifest.get("episode_hash") == digest(episode)
        and manifest.get("config", {}).get("models") == config.models.model_dump()
    )


def reassess_frozen_run(package, source, output, config, client_factory=RuntimeClient):
    source, output = Path(source), Path(output)
    if not reusable_run(package, source, config):
        raise ValueError("Frozen run is not eligible for execution-preserving reassessment")
    original = read(source / "manifest.json")
    episode = read(source / "episode.json")
    output.mkdir(parents=True, exist_ok=False)
    # Keep original execution evidence, while scoring the new frozen evaluation contract.
    for name in [
        "episode.json",
        "events.jsonl",
        "initial-state.json",
        "final-state.json",
        "customer-visible.json",
        "agent-visible.json",
        "service-entry.json",
        "tool-schemas.json",
        "input-isolation.json",
        "customer-projection-draft.json",
    ]:
        if (source / name).is_file():
            copy2(source / name, output / name)
    write(output / "manifest.original.json", original)
    write(output / "case-package.json", package.model_dump())
    write(output / "inputs.json", {"specification": package.specification(), "persona": package.persona})
    provenance = {
        "source_run": str(source.resolve()),
        "source_manifest_hash": digest(original),
        "episode_hash": digest(episode),
        "previous_evaluation_hash": original["evaluation_hash"],
        "new_evaluation_hash": package.evaluation_hash,
        "new_dialogue": False,
        "tools_executed": False,
        "simulation_audit_preserved": True,
    }
    write(output / "reassessment-provenance.json", provenance)
    manifest = deepcopy(original)
    manifest.pop("recovery", None)
    manifest.pop("error", None)
    manifest.update(
        status="assessing",
        case_hash=digest(package.specification()),
        case_package_hash=package.content_hash,
        evaluation_hash=package.evaluation_hash,
        config=config.model_dump(),
        reassessment=provenance,
    )
    write(output / "manifest.json", manifest)
    try:
        result = assess(
            package,
            episode,
            output / "assessment",
            config,
            client_factory,
            prior_audit=read(source / "simulation-audit.json"),
        )
        manifest.update(result, status="completed")
    except Exception as exc:
        manifest.update(status="assessment_incomplete", error=str(exc))
    for name in ["judge.json", "llm-judge.json", "state-checks.json", "simulation-audit.json"]:
        if (output / "assessment" / name).is_file():
            copy2(output / "assessment" / name, output / name)
    write(output / "manifest.json", manifest)
    return manifest
