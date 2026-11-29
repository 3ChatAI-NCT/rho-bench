from pathlib import Path
import json
import pytest
from rho_bench.common import write, read, digest
from rho_bench.application.family_benchmark import summarize, verify_panel, percentile


def test_report_counts_failures_and_requests_without_repeated_message_usage(tmp_path):
    a, b = tmp_path / "coding/A", tmp_path / "coding/B"
    write(a / "generation-complete.json", {})
    write(
        tmp_path / "families.json",
        {
            "A": {
                "scene": "coding",
                "directory": str(a),
                "generation": "completed",
                "status": "accepted",
                "generation_started_at": "2026-11-17T00:00:00+00:00",
                "generation_finished_at": "2026-11-17T00:00:10+00:00",
                "acceptance_finished_at": "2026-11-17T00:00:15+00:00",
            },
            "B": {
                "scene": "coding",
                "directory": str(b),
                "generation": "failed",
                "status": "blocked",
                "error_type": "TimeoutError",
            },
        },
    )
    write(
        a / "blueprint/status.json",
        {"status": "submitted", "started": "2026-11-17T00:00:00Z", "finished": "2026-11-17T00:00:08Z"},
    )
    events = [
        {"type": "http_request_start", "request_id": 1},
        {"type": "message", "usage": {"tokens": 100}},
        {"type": "message", "usage": {"tokens": 100}},
        {"type": "tool_execution_start", "toolName": "revise_artifact"},
    ]
    (a / "blueprint/events.jsonl").write_text("\n".join(json.dumps(x) for x in events))
    data = summarize(tmp_path)
    assert data["first_attempt_success_rate"] == 0.5
    assert data["eventual_generation_success_rate"] == 0.5
    assert data["generation_latency"] == {"samples": 1, "p50_seconds": 10, "p90_seconds": 10}
    assert data["release_latency"]["p50_seconds"] == 15
    assert data["request_counts"]["node_http_attempts"] == 1
    assert data["explicit_revision_tool_calls"] == 1
    assert data["families"][1]["generation_seconds"] is None


def test_recovered_success_is_distinct_from_first_attempt(tmp_path):
    origin = tmp_path / "coding/A"
    target = tmp_path / "recovery/A"
    write(origin / "recovery-index.json", {"attempts": [{"directory": str(target)}]})
    write(target / "generation-complete.json", {})
    write(
        tmp_path / "families.json",
        {"A": {"scene": "coding", "directory": str(origin), "status": "awaiting_review"}},
    )
    data = summarize(tmp_path)
    assert data["first_attempt_generated"] == 0
    assert data["generated_after_recovery"] == 1
    assert data["generation_latency"]["samples"] == 0


def test_panel_refuses_mutated_inputs(tmp_path):
    write(tmp_path / "seed-selection.json", {"selection": 1})
    write(tmp_path / "seed.json", {"seed": 1})
    panel = {
        "selection": str(tmp_path),
        "selection_hash": digest(read(tmp_path / "seed-selection.json")),
        "input_hashes": {str(tmp_path / "seed.json"): digest(read(tmp_path / "seed.json"))},
    }
    panel["identity"] = digest(panel)
    verify_panel(panel)
    write(tmp_path / "seed.json", {"seed": 2})
    with pytest.raises(ValueError, match="input changed"):
        verify_panel(panel)
