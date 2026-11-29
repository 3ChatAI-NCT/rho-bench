"""The CLI, runtime, business state and grading run normally. Only model replies are scripted."""

import json
import os
import subprocess
import sys
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_modular_pipeline import ScriptedTransport

from rho_bench.common import read, write
from rho_bench.contracts.episode import RunConfig
from rho_bench.infrastructure.models.cooldown import retry_after
from rho_bench.orchestration.recovery.evaluation import evaluate

pytest_plugins = ["test_modular_pipeline"]


def test_cli_recovers_after_order_and_missing_grades(package, tmp_path):
    calls = Counter()
    provider_errors = Counter()

    def reply(body):
        model = body["model"]
        calls[model] += 1
        if model == "agent":
            if calls[model] == 1:
                name, args = (
                    "create_order_record",
                    {
                        "items": [{"sku_id": "SKU-RS-50", "quantity": 1}],
                        "new_address": {
                            "recipient_name": "测试",
                            "recipient_mobile": "13800138000",
                            "city": "云川市",
                            "district": "青岚区",
                            "detail": "测试地址 2 号",
                        },
                        "address_confirmed": True,
                    },
                )
            elif calls[model] == 2:
                return 503, {}
            else:
                name, args = "respond", {"messages": ["已办理。"]}
            return 200, {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "type": "function",
                        "id": f"call-{calls[model]}",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ],
            }
        payload = json.loads(body["messages"][1]["content"])
        if model in ("judge", "audit") and provider_errors[model] < 3:
            provider_errors[model] += 1
            return 503, {}
        if model == "judge":
            data = {
                "checks": [
                    {"id": r["id"], "status": "pass", "reason": "recorded", "evidence_ids": ["final_state"]}
                    for r in payload["rubric"]
                ],
                "summary": "Checked recorded order",
                "outcome": {
                    "id": "outcome",
                    "status": "fail",
                    "reason": "Recorded task miss",
                    "evidence_ids": ["final_state"],
                },
            }
        elif model == "audit" or "candidate_reply" in payload:
            data = {
                "status": "valid",
                "evidence_ids": [payload["dialogue"][0]["id"]],
                "reason": "Permitted close",
            }
        else:
            data = {"messages": [], "done": True, "reason": "Finished"}
        return 200, {"role": "assistant", "content": json.dumps(data)}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            status, message = reply(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {"choices": [{"message": message, "finish_reason": "stop"}], "usage": {}}
                    if status == 200
                    else {"error": {"code": "service_unavailable"}}
                ).encode()
            )

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    out = tmp_path / "evaluation"
    write(tmp_path / "case.json", package.model_dump())
    cfg = RunConfig().model_dump()
    cfg["models"] = {role: role for role in cfg["models"]}
    write(tmp_path / "config.json", cfg)
    command = [
        sys.executable,
        "-m",
        "rho_bench.application.cli",
        "--store",
        str(tmp_path / "store"),
        "case-evaluate",
        "--case",
        str(tmp_path / "case.json"),
        "--config",
        str(tmp_path / "config.json"),
        "--output",
        str(out),
    ]
    env = {
        **os.environ,
        "RHO_BENCH_API_KEY": "local-test",
        "RHO_BENCH_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
    }
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=100, check=True)
        receipt = json.loads(result.stdout[result.stdout.index("{") :])
        assert (
            receipt["status"] == "scored"
            and receipt["verdict"] == "fail"
            and receipt["dialogue_attempts"] == 1
        ), receipt
        assert calls["agent"] == 3 and calls["judge"] == 4 and calls["audit"] == 4, calls
        work = out / "attempt-01"
        ep = read(work / "dialogue/episode.json")
        assert (
            len(ep["final_state"]["records"]["orders"]) == len(ep["initial_state"]["records"]["orders"]) + 1
        )
        assert (work / "grade-1/failure.json").exists() and (work / "grade-2/judge-checkpoint.json").exists()
        assert read(work / "grade-2/judge.json") == read(work / "grade-3/judge.json")
        counts = calls.copy()
        subprocess.run(command, env=env, capture_output=True, check=True, timeout=10)
        assert calls == counts and read(out / "receipt.json") == receipt
    finally:
        server.shutdown()
        server.server_close()


def test_recovery_rejects_input_rebinding(package, tmp_path):
    out = tmp_path / "eval"
    result = evaluate(package, out, client_factory=ScriptedTransport)
    assert result["status"] == "scored"
    with pytest.raises(ValueError, match="different evaluation"):
        evaluate(package, out, {"dialogue_turns": 3}, client_factory=ScriptedTransport)


def test_import_and_grading_preserve_source(package, tmp_path):
    from rho_bench.runtime.session.runner import run_once

    source = tmp_path / "original"
    run_once(package, source, RunConfig(), ScriptedTransport, assess_after_run=False)
    original = {p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()}
    ScriptedTransport.calls = []
    receipt = evaluate(package, tmp_path / "imported", source=source, client_factory=ScriptedTransport)
    assert receipt["status"] == "scored" and receipt["dialogue_attempts"] == 0
    assert [r for r, _, _ in ScriptedTransport.calls] == ["judge", "simulation-audit"]
    assert {p.relative_to(source): p.read_bytes() for p in source.rglob("*") if p.is_file()} == original
    ep = read(source / "episode.json")
    ep["events"] = []
    write(source / "episode.json", ep)
    with pytest.raises(ValueError, match="episode hash mismatch"):
        evaluate(package, tmp_path / "invalid", source=source, client_factory=ScriptedTransport)


def test_retry_after_duration_and_http_date():
    assert retry_after("12", 0) == 12
    assert retry_after("Thu, 01 Jan 1970 00:01:00 GMT", 45) == 15
    assert retry_after("invalid", 0) == 0


@pytest.mark.parametrize("statuses,expected", [(["unknown", "valid"], 2), (["valid"], 1)])
def test_unsent_customer_stop_is_reviewed_in_place(statuses, expected):
    from rho_bench.runtime.simulator.customer import CustomerSimulator

    class Client:
        count = 0

        def structured(self, role, model, prompt, payload, schema, **kwargs):
            if role == "customer":
                self.count += 1
                data = {
                    "messages": [] if self.count == 1 else ["不需要提醒，谢谢。"],
                    "done": True,
                    "reason": "结束",
                    "trigger_basis": [],
                    "withheld_controlled_content": [],
                }
            else:
                data = {
                    "status": statuses[self.count - 1],
                    "reason": "核对公开对话",
                    "evidence_ids": ["candidate_reply"],
                }
            kwargs["extra_validator"](data)
            return data

    client = Client()
    simulator = CustomerSimulator(
        {}, {}, client, "customer", reconcile_reviews=True, resolve_uncertain_reply=True
    )
    reply = simulator.respond([{"id": "E1", "role": "assistant", "content": "需要提醒吗？"}])
    assert reply["done"] and client.count == expected
    assert bool(reply["messages"]) == (expected == 2)


def test_invalid_package_creates_persistent_repair_request(tmp_path):
    out = tmp_path / "invalid"
    ticket = evaluate({}, out)
    assert ticket["stage"] == "package" and ticket == read(out / "repair-request.json")
    assert evaluate({}, out) == ticket
    assert not list(out.glob("attempt-*"))


def test_reimport_imported_score_without_provider_calls(package, tmp_path):
    original = tmp_path / "original"
    initial = evaluate(package, original, client_factory=ScriptedTransport)
    ScriptedTransport.calls = []
    for n in range(2):
        out = tmp_path / f"import-{n}"
        result = evaluate(package, out, source=original, client_factory=ScriptedTransport)
        assert result["verdict"] == initial["verdict"] and result["dialogue_attempts"] == 0
        original = out
    assert not ScriptedTransport.calls


def test_fixed_cohort_counts_failures_and_missing_runs(tmp_path):
    from rho_bench.orchestration.recovery.cohort import summarize

    plan = []
    for variant in range(5):
        case_id = f"family1-{variant}"
        for model in ["a", "b"]:
            out = f"{model}-{variant}"
            plan.append(
                {
                    "scene": "beauty",
                    "family": "family1",
                    "variant": str(variant),
                    "case_id": case_id,
                    "model": model,
                    "output": out,
                }
            )
            if variant == 4 and model == "b":
                continue
            write(
                tmp_path / out / "receipt.json",
                {
                    "case_id": case_id,
                    "model": model,
                    "status": "scored",
                    "verdict": "fail",
                    "dialogue_attempts": 1,
                    "grading_attempts": 1,
                    "package_hash": case_id,
                },
            )
    path = tmp_path / "plan.json"
    write(path, plan)
    summary = summarize(path)
    assert summary["observations"]["planned"] == 10 and summary["observations"]["fail"] == 9
    assert summary["scenes"]["beauty"]["comparable_families"] == 0
    write(
        tmp_path / "b-4/receipt.json",
        {
            "case_id": "family1-4",
            "model": "b",
            "status": "scored",
            "verdict": "fail",
            "dialogue_attempts": 1,
            "grading_attempts": 2,
            "package_hash": "family1-4",
        },
    )
    assert summarize(path)["scenes"]["beauty"]["comparable_families"] == 1


def test_package_repair_binds_evidence_protects_other_variants_and_reviews_once(
    package, tmp_path, monkeypatch
):
    from rho_bench.orchestration.recovery import package as workflow

    family = tmp_path / "family"
    arm = workflow.ALL_ARMS[0]
    write(family / arm / "case-package.json", package.model_dump())
    write(family / "generation-complete.json", {"version": 1})
    template = tmp_path / "template.json"
    write(template, {})
    ticket = tmp_path / "ticket.json"
    evidence = tmp_path / "audit.json"
    write(evidence, {"reason": "sample independent evidence"})
    write(
        ticket,
        {
            "case_id": package.case_id,
            "package_hash": package.content_hash,
            "status": "needs_attention",
            "action": "review_scoring_evidence",
            "evidence": str(evidence),
        },
    )
    calls = []

    def revise(source, target, template, *, protected_arms, qa_findings):
        calls.append("author")
        assert set(protected_arms) == set(workflow.ALL_ARMS) - {arm}
        assert read(qa_findings[arm])["evidence"] == read(evidence)
        write(target / "generation-complete.json", {})
        write(target / arm / "case-package.json", package.model_dump())

    def review(target):
        calls.append("review")
        return False

    monkeypatch.setattr(workflow, "execute_revision", revise)
    monkeypatch.setattr(workflow, "review_generated", review)
    for _ in range(2):
        result = workflow.repair_variant(family, arm, template, ticket, tmp_path / "repair")
        assert result["status"] == "review_required" and result["package"] is None
    assert calls == ["author", "review"]


def test_audit_quota_then_read_only_resume_reuses_completed_judge(package, tmp_path):
    from rho_bench.infrastructure.models.client import ModelQuotaError

    class Interrupted(ScriptedTransport):
        def structured(self, role, *args, **kwargs):
            if role == "simulation-audit":
                raise ModelQuotaError("quota")
            return super().structured(role, *args, **kwargs)

    stopped = tmp_path / "first"
    prior = evaluate(package, stopped, client_factory=Interrupted)
    assert prior["action"] == "restore_quota_then_resume_assessment"
    ScriptedTransport.calls = []
    resumed = evaluate(package, tmp_path / "restored", source=stopped, client_factory=ScriptedTransport)
    assert resumed["status"] == "scored" and resumed["dialogue_attempts"] == 0
    assert [role for role, _, _ in ScriptedTransport.calls] == ["simulation-audit"]
    assert read(stopped / "receipt.json") == prior


def test_batch_evaluation_resume_keeps_all_five_results(package, tmp_path):
    from rho_bench.contracts.case import seal_package
    from rho_bench.orchestration.recovery.cohort import run_cohort

    plan = []
    write(tmp_path / "cfg", RunConfig().model_dump())
    for i in range(5):
        body = package.model_dump()
        body["case_id"] = f"case-{i}"
        write(tmp_path / body["case_id"], seal_package(body).model_dump())
        plan.append(
            {
                "scene": "beauty",
                "model": RunConfig().models.agent,
                "family": "f1",
                "variant": str(i),
                "case": body["case_id"],
                "case_id": body["case_id"],
                "config": "cfg",
                "output": f"out-{i}",
            }
        )
    write(tmp_path / "plan", plan)
    for n in range(2):
        ScriptedTransport.calls = []
        result = run_cohort(tmp_path / "plan", tmp_path / "store", 2, 3, ScriptedTransport)
        assert not result["errors"] and result["scenes"]["beauty"]["comparable_families"] == 1
        assert bool(ScriptedTransport.calls) == (n == 0)


@pytest.mark.parametrize("material,action", [(False, "usable"), (True, "retry_simulator")])
def test_customer_termination_evidence_is_public_and_bounded(package, tmp_path, material, action):
    from rho_bench.orchestration.recovery.simulation import review_simulation

    class Reviewer:
        def __init__(self, *args, **kwargs):
            pass

        def structured(self, role, model, prompt, payload, schema, **kwargs):
            assert payload["runtime_termination"]["customer_decision_events"] == [
                {"id": "d", "turn": 1, "done": True}
            ]
            assert "private explanation" not in str(payload)
            return {
                "action": action,
                "material": material,
                "responsibility": "simulator" if material else "audit",
                "reason": "Reviewed public response and stop condition",
                "evidence_ids": ["m", "d"],
            }

    episode = {
        "termination": "CUSTOMER_DONE",
        "events": [
            {"kind": "message", "turn": 1, "role": "assistant", "content": "需要提醒吗？", "id": "m"},
            {
                "kind": "simulation_decision",
                "turn": 1,
                "done": True,
                "reason": "private explanation",
                "id": "d",
            },
        ],
    }
    result = review_simulation(
        package.specification(),
        package.compiled_views["customer"],
        episode,
        {},
        tmp_path / "review",
        "audit",
        Reviewer,
        include_customer_decisions=True,
    )
    assert result["action"] == action and result["material"] == material
