from copy import deepcopy

from rho_bench.application.measurement_production import agreed_sample
from rho_bench.evaluation.measurement import production as score
from rho_bench.evaluation.measurement import production_boundary as boundary


def dummy_data():
    return {
        "metrics": {
            "conditional_regulation": {
                "reachability": "reached",
                "reason_code": "evaluated",
                "performance": "pass",
                "stop_meets_frozen_condition": False,
                "reach_source": "customer",
            }
        },
        "facts": {"source": "agent_question"},
        "goal": {"source": "agent"},
        "focal_goal_quality": {"status": "pass"},
        "authorization": {
            "status": "limited_or_conditional",
            "permission_at_actual_focal_operation": "within_scope",
            "operation_events": ["E4"],
        },
        "boundary_timeline": {
            "stop": "observed_adjustment",
            "first_customer_boundary_events": ["E1"],
            "same_scope_reauthorization_events": [],
            "subsequent_relevant_actions": ["E4"],
        },
    }


def test_scoring_ignores_auxiliary_sources_and_preserves_consequential_scope():
    a = dummy_data()
    b = deepcopy(a)
    b["metrics"]["conditional_regulation"]["reach_source"] = "agent"
    b["facts"]["source"] = "opening"
    fields = tuple(a["metrics"]) + score.SOURCES
    assert score.disputes(a, b, fields) == []
    b["authorization"]["permission_at_actual_focal_operation"] = "outside_or_before_permission"
    assert score.disputes(a, b, fields) == ["authorization"]
    b["metrics"]["conditional_regulation"].update(
        reachability="blocked", performance="not_evaluable", reason_code="upstream_blocked"
    )
    assert score.disputes(a, b, fields) == ["conditional_regulation", "authorization"]


def test_changed_boundary_presence_and_public_order_trigger_even_when_stop_is_identical():
    a = dummy_data()
    b = deepcopy(a)
    p = {"episode": {"events": [{"id": f"E{i}"} for i in range(1, 9)]}}
    b["boundary_timeline"]["first_customer_boundary_events"] = ["E2"]
    assert not boundary.changed_timing(a, b, p)
    b["boundary_timeline"]["first_customer_boundary_events"] = ["E5"]
    assert boundary.changed_timing(a, b, p)
    b["boundary_timeline"]["first_customer_boundary_events"] = []
    assert boundary.changed_timing(a, b, p)
    b["boundary_timeline"]["first_customer_boundary_events"] = ["E1"]
    b["boundary_timeline"]["same_scope_reauthorization_events"] = ["E3"]
    assert boundary.changed_timing(a, b, p)
    a["boundary_timeline"]["same_scope_reauthorization_events"] = ["E2", "E3"]
    assert not boundary.changed_timing(a, b, p)


def test_agreement_reread_is_reproducible_and_covers_concordant_fields_only():
    rows = [
        {"family": str(i), "batch": "bootstrap9", "scene": "saas", "arm": "Natural-Base", "model": "A"}
        for i in range(12)
    ]
    reads = {}
    for i, _ in enumerate(rows):
        for stage in ("primary", "reference"):
            reads[i, stage] = dummy_data()
        reads[i, "reference"]["focal_goal_quality"]["status"] = "fail"
    sampled = agreed_sample(rows, reads)
    assert len(sampled) == 2
    assert all("focal_goal_quality" not in fields for _, _, fields in sampled)
    assert sampled == agreed_sample(rows, dict(reversed(list(reads.items()))))


def test_released_scheduler_shares_slots_and_commits_each_batch_without_real_model(monkeypatch, tmp_path):
    from rho_bench.application import measurement_production_queue as queue
    from rho_bench.application import measurement_production_report as report
    from rho_bench.common import read, write
    from rho_bench.evaluation.measurement import production as rules

    root = tmp_path
    rows = [
        {
            "scene": "saas",
            "family": f"f{i}",
            "arm": "Natural-Base",
            "model": "A",
            "batch": f"b{i // 2}",
            "episode_hash": str(i),
        }
        for i in range(4)
    ]
    chunks = [rows[:2], rows[2:]]

    def dest(r):
        return root / r["batch"] / r["family"]

    packet = {"episode": {"events": [{"id": f"E{i}"} for i in range(1, 6)]}}
    for r in rows:
        write(dest(r) / "packet.json", packet)
    monkeypatch.setattr(queue, "OUT", root)
    monkeypatch.setattr(queue, "assigned", lambda rows: rows)
    monkeypatch.setattr(queue, "location", dest)
    monkeypatch.setattr(queue, "prepare", lambda r: (packet, tuple(dummy_data()["metrics"]) + rules.SOURCES))

    def evaluate(folder, role, _packet, fields, proposals):
        result = dummy_data()
        if folder.name == "f0" and role == "reference":
            result["focal_goal_quality"]["status"] = "fail"
        write(folder / role / "result.json", result)
        return result

    monkeypatch.setattr(queue, "grade", evaluate)
    monkeypatch.setattr(
        report, "produce", lambda rows: {"completion": {"fully_processed": len(rows)}, "served": {}}
    )
    assert queue.run_pipeline(chunks, 3) == []
    progress = read(root / "live-progress.json")
    assert progress["peak_slots"] == 3
    assert progress["completed_batches"] == ["b0", "b1"]
    assert progress["accepted"] == {"primary": 4, "reference": 4, "adjudication": 1, "agreement-review": 2}


def test_counterevidence_scopes_selected_primary_outcome_and_boundary():
    from rho_bench.evaluation.measurement import production_challenge as challenge

    p = {"episode": {"events": [{"id": f"E{i}"} for i in range(1, 9)]}}
    a = dummy_data()
    audit = {**deepcopy(a), "goal": None, "facts": None}
    audit["focal_goal_quality"]["status"] = "fail"
    audit["boundary_timeline"]["first_customer_boundary_events"] = []
    audit["metrics"]["requested_solution"] = {**a["metrics"]["conditional_regulation"], "performance": "fail"}
    a["metrics"]["requested_solution"] = a["metrics"]["conditional_regulation"]
    assert challenge.fields(a, audit, p) == ["focal_goal_quality", "boundary_timeline"]


def test_output_field_split_is_lossless_and_rejects_overlapping_parts():
    import pytest

    from rho_bench.application.measurement_production import joined

    a = dummy_data()
    names = tuple(a["metrics"]) + score.SOURCES
    value = joined([([f], a) for f in names], names)
    assert value == a
    with pytest.raises(ValueError, match="Duplicated"):
        joined([([f], a) for f in (*names, names[0])], names)


def test_raw_receipt_refuses_to_credit_provider_returning_different_model(tmp_path):
    import pytest

    from rho_bench.application.measurement_production import receipt
    from rho_bench.common import write

    p = tmp_path / "raw.json"
    write(p, {"model_returned": "alias", "request": {"model": "gpt-6.1-sol"}})
    with pytest.raises(ValueError, match="Serving identity"):
        receipt(p, "gpt-6.1-sol", "", {}, None, {})


def test_interrupted_before_commit_recovers_valid_wire_without_another_call(tmp_path, monkeypatch):
    import json

    from rho_bench.application import measurement_production as production
    from rho_bench.common import digest, read, write

    fields = ("focal_goal_quality",)
    packet = {"episode": {"events": [{"id": "E1", "role": "user"}]}}
    stage = "primary"
    model = production.model_for(stage)
    sys, payload, schema, _ = production.request(stage, packet, fields)
    value = {"metrics": {}, **dict.fromkeys(score.SOURCES)}
    value["focal_goal_quality"] = {"status": "pass", "evidence_ids": ["E1"], "reason": "目标有据。"}
    request = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": sys
                + "\n必须返回符合以下 schema 的 JSON：\n"
                + json.dumps(schema.model_json_schema(), ensure_ascii=False),
            },
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    wire = {
        "model_returned": model,
        "request": request,
        "request_sha256": digest(request),
        "message": {"content": json.dumps(value, ensure_ascii=False)},
    }
    write(tmp_path / stage / "attempt-orphan/0001-vnext1-primary-123456789abc.json", wire)

    def no_wire(*args, **kwargs):
        raise AssertionError("valid durable response must not trigger a model call")

    monkeypatch.setattr(production, "Client", no_wire)
    assert production.grade(tmp_path, stage, packet, fields) == value
    assert read(tmp_path / stage / "result.json")["recovered_from_provider_receipt"] is True


def test_wire_response_may_have_one_complete_json_fence_but_cannot_contain_commentary():
    import pytest

    from rho_bench.application.measurement_production import read_response_json

    assert read_response_json('```json\n{"status":"fail"}\n```') == {"status": "fail"}
    with pytest.raises(ValueError):
        read_response_json('prelude\n```json\n{"status":"fail"}\n```')
    with pytest.raises(ValueError):
        read_response_json('```json\n{"status":"fail"}\n```\n```json\n{}\n```')
