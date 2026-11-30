"""Run one hash-bound case from the English Hugging Face release."""

import argparse
from pathlib import Path
from shutil import copytree

from rho_bench.application.focal_goal_quality import score
from rho_bench.common import digest, read, write
from rho_bench.infrastructure.models.client import StructuredOutputError
from rho_bench.runtime.session.runner import run_once

from .core import score_core
from .recovery import recovered_clients
from .release import load_case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--agent-model", default="gpt-6.2-sol")
    parser.add_argument("--helper-model", default="gpt-6.1-sol")
    parser.add_argument(
        "--resume-from", type=Path, help="Reuse completed API calls from a terminal incomplete attempt"
    )
    args = parser.parse_args()
    dataset = args.dataset.resolve()
    pkg, locale, scene, row = load_case(dataset, args.case)
    config = dict(read(dataset / "manifest.json")["rollout_defaults"], state_check_language="en")
    config["models"] = {
        role: args.helper_model for role in ("customer", "environment", "compiler", "audit", "judge")
    }
    config["models"]["agent"] = args.agent_model
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    if args.resume_from:
        locale.client = recovered_clients(
            locale.client, args.resume_from, dest, pkg.content_hash, config["models"]
        )
        write(
            dest / "recovery.json",
            {"source": str(args.resume_from.resolve()), "package_hash": pkg.content_hash},
        )
    run = dest / "run"
    if args.resume_from and read(args.resume_from / "run/manifest.json")["status"] == "completed":
        previous_run = args.resume_from / "run"
        manifest = read(previous_run / "manifest.json")
        if digest(read(previous_run / "episode.json")) != manifest["episode_hash"]:
            raise ValueError("Completed episode differs from prior manifest")
        copytree(previous_run, run)
    else:
        manifest = run_once(
            pkg, run, config, locale.client, scene_adapter=scene, resolve_uncertain_reply=True
        )
    if manifest["status"] != "completed":
        raise RuntimeError(f"Run stopped: {manifest.get('error') or manifest}")
    episode = read(run / "episode.json")
    core = score_core(dataset, pkg, episode, run, locale, args.helper_model, row)
    write(
        dest / "core.json",
        {"episode_hash": digest(episode), "package_hash": pkg.content_hash, "assessment": core},
    )
    try:
        focal = score(run / "case-package.json", run, dest / "focal", args.helper_model, locale.client)
    except StructuredOutputError as exc:
        if "design quote must occur verbatim" not in str(exc):
            raise
        focal = score(
            run / "case-package.json",
            run,
            dest / "focal-quote-repair",
            args.helper_model,
            locale.client,
            show_quote_sources=True,
        )
    result = {
        "case_id": pkg.case_id,
        "package_hash": pkg.content_hash,
        "episode_hash": digest(episode),
        "models": config["models"],
        "core": core,
        "focal_goal_quality": focal["assessment"],
    }
    write(dest / "result.json", result)
    print(dest / "result.json")


if __name__ == "__main__":
    main()
