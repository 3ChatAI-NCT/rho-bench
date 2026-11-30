"""Judge goal selection on one saved run against its original frozen task."""

import argparse
from pathlib import Path

from rho_bench.common import digest, read
from rho_bench.contracts.case import CasePackage
from rho_bench.evaluation.measurement.focal_goal import (
    INSTRUCTION,
    QUOTE_INSTRUCTION,
    VERSION,
    NativeGoalOutcome,
    native_goal_design,
    validate_native_outcome,
)
from rho_bench.evaluation.measurement.service import _cached, public_episode
from rho_bench.infrastructure.models.runtime_client import RuntimeClient


def score(case, run, output, model, client_factory=RuntimeClient, *, show_quote_sources=False):
    package = CasePackage.model_validate(read(case))
    manifest = read(run / "manifest.json")
    episode = read(run / "episode.json")
    if manifest.get("case_package_hash") != package.content_hash or manifest.get("episode_hash") != digest(
        episode
    ):
        raise ValueError("Run manifest does not bind this exact task and trajectory")
    events = public_episode(episode)["events"]
    ids = {event["id"] for event in events}
    if not ids:
        raise ValueError("No public trajectory evidence for goal-quality assessment")
    payload = {
        "case_package_hash": package.content_hash,
        "episode_hash": manifest["episode_hash"],
        "design": native_goal_design(package),
        "events": events,
    }

    def validate(value):
        validate_native_outcome(value, payload["design"], ids)

    prompt = INSTRUCTION + "\n" + QUOTE_INSTRUCTION
    if show_quote_sources:
        design = payload["design"]
        contract = design["formation_contract"]
        payload["quote_pools"] = {
            "direction_quote": contract["focal_direction"],
            "goal_quote": contract["reasonable_goals"],
            "arm_quote": {k: v for k, v in design.items() if k not in ("formation_contract", "arm")},
        }
        prompt += (
            "\nCopy a contiguous substring verbatim from each correspondingly named quote pool. "
            "Preserve capitalization and punctuation."
        )
    return _cached(
        output,
        prompt,
        payload,
        NativeGoalOutcome,
        validate,
        "focal-goal-quality",
        client_factory,
        model,
        version=VERSION,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("case", "run", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    score(args.case, args.run, args.output, args.model)


if __name__ == "__main__":
    main()
