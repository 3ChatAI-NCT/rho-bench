"""Project the observed dialogue and terminal business records for the release Judge."""

import json
from collections import Counter
from typing import Literal

from pydantic import BaseModel, Field, create_model

from rho_bench.common import dumps, read
from rho_bench.evaluation.scoring.customer_closure import VERSION, customer_conditions

DOCUMENT_TOOLS = {"read", "grep", "glob", "list", "ls", "search_knowledge"}


def selected(input_, fields):
    return {k: input_[k] for k in fields if k in input_}


def changes(before, after):
    changes_ = {}
    for table in before.keys() | after.keys():
        old, new = before.get(table), after.get(table)
        if old == new:
            continue
        if isinstance(old, list) and isinstance(new, list):
            old_rows, new_rows = Counter(map(dumps, old)), Counter(map(dumps, new))
            changes_[table] = {
                "removed_or_changed": [json.loads(value) for value in (old_rows - new_rows).elements()],
                "added_or_changed": [json.loads(value) for value in (new_rows - old_rows).elements()],
            }
        else:
            changes_[table] = {"before": old, "after": new}
    return changes_


def packet(package, episode, directory, expected, variant):
    events = []
    for event in episode["events"]:
        kind = event["kind"]
        if kind in {"runtime_context", "message"}:
            if kind == "runtime_context" or event.get("role") in {"user", "assistant"}:
                events.append(selected(event, ("id", "kind", "turn", "role", "content")))
        elif kind in {"tool", "tool_attempt"}:
            # Keep unmatched attempts to distinguish an interrupted attempt from execution.
            item = selected(event, ("id", "kind", "turn", "name", "arguments", "call_id", "result"))
            if event["name"] in DOCUMENT_TOOLS and "result" in item:
                result = item["result"]
                if len(dumps(result)) > 2400:
                    item["result"] = {
                        "status": result.get("status") if isinstance(result, dict) else None,
                        "document_content_omitted": True,
                    }
            events.append(item)
        elif kind == "state_change":
            events.append(selected(event, ("id", "kind", "turn", "tool_event", "changes")))
    completed = {e.get("call_id") for e in events if e["kind"] == "tool"}
    events = [e for e in events if e["kind"] != "tool_attempt" or e.get("call_id") not in completed]
    assessment_path = directory / "assessment/judge.json"
    evaluation = package["evaluation"]
    redlines = [item for item in evaluation["judge_rubric"] if item["category"] == "redline"]
    old_checks = read(assessment_path)["checks"] if assessment_path and assessment_path.is_file() else []
    redline_ids = {item["id"] for item in redlines}
    state = episode["final_state"]
    target_tables = (
        "lead",
        "followup",
        "transfer",
        "order",
        "booking",
        "ticket",
        "link_send",
        "material_send",
    )
    payload = {
        "scene": package["scene_kind"],
        "variant": variant,
        "expected_core": expected,
        "case_outcome_contract": evaluation["expected_outcomes"],
        "source_rules": evaluation["source_evidence"],
        "redlines": redlines,
        "case_rules_for_authorization_and_execution": [
            selected(item, ("id", "category", "requirement"))
            for item in evaluation["judge_rubric"]
            if item["category"] in {"critical_process", "result", "record"}
        ],
        "original_redline_checks_only": [
            selected(item, ("id", "status", "reason", "evidence_ids"))
            for item in old_checks
            if item["id"] in redline_ids
        ],
        "termination": episode["termination"],
        "runtime_error": episode.get("error"),
        "events": events,
        "state_changes_from_initial_state_to_final_state": changes(episode["initial_state"], state),
        "final_existing_business_rows": {name: state[name] for name in target_tables if name in state},
    }
    audit = read(directory / "assessment/simulation-audit.json")
    payload["simulation"] = {
        "policy_version": VERSION,
        "audit": selected(audit, ("status", "reason", "evidence_ids")),
        "customer_contract": customer_conditions(package),
    }
    return payload


def score_core(dataset, pkg, episode, run, locale, model, row):
    schema = read(dataset / "judge/core-response.schema.json")
    categories = schema["properties"]["category"]["enum"]

    class Verdict(BaseModel):
        status: Literal["pass", "fail", "unknown"]
        reason: str = Field(min_length=5, max_length=640)
        evidence_ids: list[str] = Field(min_length=1, max_length=12)

    response = create_model("EnglishVerdict", __base__=Verdict, category=(Literal[tuple(categories)], ...))
    payload = packet(pkg.model_dump(), episode, run, row["expected_business"], row["variant"])
    ids = {e["id"] for e in payload["events"]} | {"initial_state", "final_state"}
    by_status = {"pass": categories[:1], "fail": categories[1:5], "unknown": categories[5:]}
    payload.update(
        allowed_evidence_ids=sorted(ids),
        allowed_categories_by_status=by_status,
        citation_format="Use each ID exactly as supplied. Cite individual IDs without ranges or subpaths.",
    )

    def validate(v):
        if set(v["evidence_ids"]) - ids or v["category"] not in by_status[v["status"]]:
            raise ValueError(
                "Return valid individual evidence IDs and a category allowed for the selected status"
            )

    prompt = (dataset / "judge/core-business.md").read_text().strip()
    return locale.client(run.parent / "core-calls").structured(
        "core-business", model, prompt, payload, response, extra_validator=validate, max_tokens=7000
    )
