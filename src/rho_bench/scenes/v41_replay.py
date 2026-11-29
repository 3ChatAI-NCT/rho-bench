"""Replay authored witnesses against the exact V4.1 scene runtime.

This proves tools/state assertions only. Consent and source applicability require
independent semantic review; it is not an Agent evaluation episode.
"""

from copy import deepcopy
from pathlib import Path
import fcntl

from rho_bench.common import EventLog, digest, read, write
from rho_bench.evaluation.state.checks import evaluate
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.scenes.registry import get_scene


def _resolve_reference(value, results):
    """Resolve auditable result bindings before a business-tool call.

    A reference argument may use ``{"$result": index, "path": [...]}`` to
    bind to a prior successful call result. The raw binding remains in the
    case evidence, while the runtime receives the concrete value.
    """
    if isinstance(value, dict):
        if set(value) == {"$result", "path"}:
            index = value["$result"]
            if not isinstance(index, int) or index < 0 or index >= len(results):
                raise ValueError(f"Invalid result binding index: {index!r}")
            current = results[index]
            for part in value["path"]:
                current = current[part]
            return deepcopy(current)
        return {key: _resolve_reference(item, results) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_reference(item, results) for item in value]
    return value


def replay(case, assets, directory, scene_kind, client_factory=RuntimeClient, model="gpt-6-sol"):
    scene = get_scene(scene_kind, "v41")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    initial = scene.validate_execution(case, assets)
    if initial != scene.validate_execution(case, assets):
        raise ValueError("Nondeterministic V4.1 initialization")
    env = scene.create_environment(
        case,
        assets,
        directory,
        EventLog(directory),
        lambda role: client_factory(directory / (role + "-calls")),
        model,
    )
    results, error, state = [], None, None
    try:
        declared_tools = {tool["function"]["name"] for tool in env.tool_schemas()}
        for index, call in enumerate(case["reference_calls"]):
            if call["tool"] not in declared_tools:
                raise ValueError("Undeclared reference tool: " + call["tool"])
            if getattr(env, "termination_reason", None):
                raise ValueError("Reference call after environment termination")
            arguments = _resolve_reference(deepcopy(call["arguments"]), results)
            result = env.call(call["tool"], arguments, f"ref-{index}", index + 1)
            results.append(result)
            if result["status"] != call["expected_status"]:
                raise ValueError(
                    f"Reference {index + 1}: expected {call['expected_status']}, got {result['status']}"
                )
        state = evaluate(case["judge_rubric"], {"initial_state": initial, "final_state": env.state})
        bad = [(c["id"], c["status"]) for c in state["checks"] if c["status"] in ("fail", "unknown")]
        if bad:
            raise ValueError("Unresolved reference state checks: " + str(bad))
    except Exception as exc:
        error = str(exc)
    report = {
        "status": "fail" if error else "pass",
        "error": error,
        "scene_kind": scene_kind,
        "scene_version": "v41",
        "initial_hash": digest(initial),
        "final_hash": digest(env.state),
        "tool_calls_executed": len(results),
        "state_checks": state,
        "semantic_verdict": "pending_independent_review",
        "evidence_directory": str(directory.resolve()),
    }
    for name, value in [
        ("initial", initial),
        ("final", env.state),
        ("calls", case["reference_calls"]),
        ("results", results),
        ("validation", report),
    ]:
        write(directory / (name + ".json"), value)
    return report


def reference_identity(case, assets, scene_kind, model="gpt-6-sol"):
    return digest(
        {
            "scene": scene_kind,
            "version": "v41-reference-1",
            "case": {
                k: case[k]
                for k in ("initial_environment", "business_time", "reference_calls", "judge_rubric")
            },
            "assets": assets["content_hash"],
            "model": model,
        }
    )


def validate_reference(case, assets, root, scene_kind, client_factory=RuntimeClient, model="gpt-6-sol"):
    identity = reference_identity(case, assets, scene_kind, model)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    directory = root / identity
    with (root / (identity + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (directory / "validation.json").exists():
            result = read(directory / "validation.json")
        elif directory.exists():
            raise ValueError("Incomplete reference preserved: " + str(directory))
        else:
            result = replay(case, assets, directory, scene_kind, client_factory, model)
        if result["status"] != "pass":
            raise ValueError("V4.1 reference failed: " + str(result))
        return {**result, "identity": identity}
