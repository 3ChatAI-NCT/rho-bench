"""Reference execution and observable DB differences; text meaning remains pending LLM review."""

from copy import deepcopy
from pathlib import Path
from rho_bench.common import EventLog, digest, write
from .adapter import SaaSScene
from .fixtures import build_initial


from rho_bench.evaluation.state.saas_db import compare_db, compare_value, outcome


def replay(execution, assets, calls, expected, expected_outcome, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    first = build_initial(execution["initial_environment"], assets, execution["business_time"])
    second = build_initial(execution["initial_environment"], assets, execution["business_time"])
    if first != second:
        raise ValueError("Nondeterministic initial state")
    log = EventLog(directory)
    env = SaaSScene().create_environment(execution, assets, directory, log, None, None)
    results = []
    for i, c in enumerate(calls):
        if c["tool"] not in assets["tools"]:
            raise ValueError("Reference call must use a business tool")
        if env.termination_reason:
            raise ValueError("Reference call after transfer termination")
        result = env.call(c["tool"], deepcopy(c["arguments"]), f"reference-{i + 1}", i + 1)
        results.append(result)
        if result["status"] != c.get("expected_status", "success"):
            raise ValueError(f"Reference call {i + 1} unexpected result: {result}")
    comparison = compare_db(first, env.state, expected, assets["initialization"]["tables"]["tables"])
    actual_outcome = outcome(env.state)
    report = {
        "initial_hash": digest(first),
        "deterministic": True,
        "comparison": comparison,
        "expected_outcome": expected_outcome,
        "actual_outcome": actual_outcome,
        "status": "fail"
        if actual_outcome != expected_outcome or comparison["status"] == "fail"
        else comparison["status"],
        "scope": "reference execution and observable facts; semantic_checks require evidence-bound LLM review",
    }
    for name, value in [
        ("initial", first),
        ("final", env.state),
        ("calls", calls),
        ("results", results),
        ("validation", report),
    ]:
        write(directory / (name + ".json"), value)
    return report


def validate_reference(case, assets, root=None):
    """Cache immutable replay evidence by all reference inputs and asset identity."""
    import fcntl
    import tempfile
    from rho_bench.common import read

    fields = ("initial_environment", "business_time", "reference_calls", "expect_db", "expect_outcome")
    missing = [k for k in fields if k not in case]
    if missing:
        raise ValueError("Missing SaaS reference contract fields: " + str(missing))
    identity = digest(
        {
            "case": {k: case[k] for k in fields},
            "assets": assets["content_hash"],
            "version": "saas-reference-1",
        }
    )
    if root is None:
        with tempfile.TemporaryDirectory(prefix="saas-reference-") as directory:
            return validate_reference(case, assets, directory)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    directory = root / identity
    with (root / (identity + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (directory / "validation.json").exists():
            report = read(directory / "validation.json")
        elif directory.exists():
            raise ValueError("Incomplete reference replay preserved for diagnosis: " + str(directory))
        else:
            try:
                report = replay(
                    case,
                    assets,
                    case["reference_calls"],
                    case["expect_db"],
                    case["expect_outcome"],
                    directory,
                )
            except Exception as exc:
                report = {"status": "fail", "error": str(exc)}
                write(directory / "validation.json", report)
        if report["status"] == "fail":
            raise ValueError("Reference replay failed: " + str(report))
        return {**report, "evidence_directory": str(directory), "identity": identity}
