"""Lossless references around large tool payloads, with ordinary run evidence inline."""

from copy import deepcopy
import json
from pathlib import Path

from rho_bench.common import read, digest


def reference_execution_evidence(report, candidate):
    """Expose the separate, already-executed reference trace, without rerunning it."""
    directory = Path(report["evidence_directory"])
    calls = read(directory / "calls.json")
    results = read(directory / "results.json")
    initial = read(directory / "initial.json")
    final = read(directory / "final.json")
    validation = read(directory / "validation.json")
    if calls != candidate["reference_calls"] or len(calls) != len(results):
        raise ValueError("Reference execution does not match current declared calls")
    if digest(initial) != report["initial_hash"] or any(report.get(k) != v for k, v in validation.items()):
        raise ValueError("Reference execution report identity mismatch")
    if any(r["status"] != c.get("expected_status", "success") for c, r in zip(calls, results)):
        raise ValueError("Reference execution contains unexpected tool result")
    return {
        "execution_role": "reference_calls; not the evaluated agent episode",
        "identity": report["identity"],
        "calls": calls,
        "results": results,
        "initial_state": initial,
        "final_state": final,
        "evidence_hash": digest({"calls": calls, "results": results, "initial": initial, "final": final}),
        "scope": "Actual cached reference tool execution; does not prove customer dialogue or semantic authorization",
    }


def runtime_review_view(evidence):
    def value(item, pointer, limit=4000):
        length = len(json.dumps(item, ensure_ascii=False))
        if length <= limit:
            return deepcopy(item)
        return {"read_input_pointer": pointer, "available_in_full": True, "serialized_characters": length}

    def escape(key):
        return key.replace("~", "~0").replace("/", "~1")

    episode = evidence.get("episode", {})
    events = episode.get("events", [])
    view = {
        "events": [
            {
                key: value(item, f"/runtime_evidence/episode/events/{i}/{escape(key)}")
                for key, item in event.items()
            }
            for i, event in enumerate(events)
        ],
        "event_count": len(events),
        "instruction": "所有事件保持原顺序和原ID，内联值为原文。大字段仅替换为read_input精确指针，不代表缺失、不适用或已审核。按需回查完整证据，不能把材料读取工具的大结果当作公开对话。",
    }
    for key in ("initial_state", "final_state", "termination"):
        if key in episode:
            view[key] = value(episode[key], "/runtime_evidence/episode/" + key, 12000)
    for key in (
        "judge",
        "simulation-audit",
        "simulation-disposition",
        "reference_replay",
        "reference_execution",
        "reference_review_instruction",
    ):
        if key in evidence:
            view[key] = value(evidence[key], "/runtime_evidence/" + escape(key), 12000)
    database_evidence = evidence.get("judge", {}).get("database_evidence")
    if database_evidence is not None:
        view["database_evidence"] = value(
            database_evidence, "/runtime_evidence/judge/database_evidence", 12000
        )
    return view
