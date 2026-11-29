"""Select independently reviewed assessment revisions without changing observations."""

from pathlib import Path
import fcntl
from rho_bench.common import read, digest


def run_result(root):
    root = Path(root)
    original = read(root / "result.json")
    selected = root / "selected-result.json"
    if not selected.exists():
        return original
    value = read(selected)
    if value.get("repair", {}).get("prior_result_hash") != digest(original):
        raise ValueError("Assessment recovery is not bound to original Run result")
    for key in ("case_package_hash", "execution_hash", "evaluation_hash", "episode_hash"):
        if value["manifest"][key] != original["manifest"][key]:
            raise ValueError("Assessment recovery changed frozen Run binding")
    if (
        value["case_id"] != original["case_id"]
        or value["arm"] != original["arm"]
        or value.get("validity", {}).get("status") != "valid"
    ):
        raise ValueError("Assessment recovery identity or independent validity missing")
    directory = Path(value["repair"]["directory"])
    matching = [
        p
        for p in directory.glob("attempt-*/validity.json")
        if read(p) == value["validity"]
        and (p.parent / "capability.json").exists()
        and read(p.parent / "capability.json") == value["capability"]
    ]
    if not matching:
        raise ValueError("Selected assessment has no matching independent review evidence")
    original_business = read(root / "runtime/judge.json")
    if value["business_judge"].get("database_evidence") != original_business.get("database_evidence"):
        raise ValueError("Assessment recovery changed frozen DB evidence")
    # Later capability-only attempts carry forward the last repaired business Judge.
    business = original_business
    matched_business = False
    for attempt in sorted(directory.glob("attempt-*"), key=lambda path: int(path.name.split("-")[-1])):
        if (attempt / "judge.json").exists():
            business = read(attempt / "judge.json")
        if attempt / "validity.json" in matching and value["business_judge"] == business:
            matched_business = True
            break
    if not matched_business:
        raise ValueError("Selected business Judge has no matching recovery evidence")
    return value


def repair_run(generation, arm, client):
    from rho_bench.application.saas_adaptation_rejudge import repair

    root = Path(generation["directory"]) / "runs" / arm
    with (root / "assessment-repair.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = run_result(root)
        if current.get("validity", {}).get("status") != "invalid":
            return current
        attribution = set(current["validity"].get("attribution", []))
        if not attribution or attribution - {"capability_judge", "outcome_judge", "business_judge", "agent"}:
            return current
        if not attribution & {"capability_judge", "outcome_judge", "business_judge"}:
            return current
        if any(root.glob("*repair-1/result.json")):
            return current
        repair(generation, arm, client=client)
        return run_result(root)


def run_checked(generation, arm, client):
    from rho_bench.application.saas_variant_pilot import run_condition

    run_condition(
        generation,
        arm,
        client,
        run_config={"dialogue_turns": 20, "simulation_retries": 1, "reconcile_customer_reviews": True},
    )
    return repair_run(generation, arm, client)
