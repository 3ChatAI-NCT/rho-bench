"""Hybrid judging through author contract, real tools, runtime, scoring and rejudge."""

from copy import deepcopy
import json

import pytest
from jsonschema import Draft202012Validator
from rho_bench.common import read, write
from rho_bench.contracts.case import seal_package
from rho_bench.contracts.state_checks import EvaluationMethod
from rho_bench.evaluation.state.checks import evaluate, merge, validate_paths
from rho_bench.production.compilation.package import build_package
from rho_bench.runtime.session.runner import run_package
from rho_bench.evaluation.service import rejudge
from test_modular_pipeline import package, ScriptedTransport


def literal(value):
    return {"source": "literal", "value": value}


def state(path, source="final", **kw):
    return {"source": source, "path": path, **kw}


def assertion(id, left, right, op="equals", **kw):
    return dict(id=id, description=id, op=op, left=left, right=right, **kw)


def rubric(id, rules, mode="state", **kw):
    return {
        "id": id,
        "category": "record",
        "requirement": "客观写入与授权分别判断",
        "evaluation": {
            "mode": mode,
            "rationale": "核对工具真实状态",
            "branches": [{"id": "expected", "assertions": rules}],
            **kw,
        },
    }


def test_typed_contract_and_author_schema():
    from rho_bench.production.compilation.schema import owner_case_schema
    from rho_bench.production.author.loop import owner_schema
    from rho_bench.scenes.beauty.fixtures import contract

    schema = owner_case_schema(contract({"source_hash": "test"}))
    Draft202012Validator.check_schema(owner_schema(schema))
    item = schema["properties"]["judge_rubric"]["items"]
    validator = Draft202012Validator({**item, "$defs": schema["$defs"]})
    value = {
        **rubric("J1", [assertion("count", state("/records/orders", reduce="count"), literal(1))]),
        "evidence_to_inspect": "orders",
        "failure_example": "没有写入",
        "element_ids": ["E1"],
        "branch_ids": [],
    }
    validator.validate(value)
    value.pop("evaluation")
    with pytest.raises(Exception, match="evaluation"):
        validator.validate(value)
    for invalid in [
        {"mode": "state", "rationale": "no assertions"},
        {
            "mode": "llm",
            "rationale": "has predicates",
            "branches": [{"id": "a", "assertions": [assertion("x", literal(1), literal(1))]}],
        },
        {
            "mode": "state",
            "rationale": "bad pointer",
            "branches": [{"id": "a", "assertions": [assertion("x", state("not/a/pointer"), literal(1))]}],
        },
    ]:
        with pytest.raises(ValueError):
            EvaluationMethod.model_validate(invalid)


def test_objective_operators_missing_evidence_gates_and_alternatives():
    episode = {
        "initial_state": {"n": 10, "orders": []},
        "final_state": {"n": 9, "orders": [{"id": "a", "sku": "wanted", "qty": 1}]},
    }
    checks = [
        rubric(
            "delta", [assertion("stock", state("/n"), state("/n", "initial"), "delta", expected_delta=-1)]
        ),
        rubric("missing", [assertion("missing", state("/absent"), literal(None))]),
        rubric("false_is_not_zero", [assertion("bool", literal(False), literal(0))]),
        rubric(
            "gated",
            [assertion("a", state("/absent"), literal(0))],
            when=[assertion("gate", literal(0), literal(1))],
        ),
    ]
    results = evaluate(checks, episode)["checks"]
    assert [r["status"] for r in results] == ["pass", "unknown", "fail", "not_applicable"]
    assert results[0]["branches"][0]["assertions"][0]["actual"] == -1
    assert results[1]["branches"][0]["assertions"][0]["error"]
    alternative = rubric("either", [assertion("a", literal(1), literal(2))])
    alternative["evaluation"]["branches"].append(
        {"id": "other", "assertions": [assertion("b", literal(3), literal(3))]}
    )
    assert evaluate([alternative], episode)["checks"][0]["status"] == "pass"
    alternative["evaluation"]["branches"][1]["assertions"].append(assertion("c", literal(1), literal(2)))
    assert evaluate([alternative], episode)["checks"][0]["status"] == "fail"
    alternative["evaluation"]["branches"][1]["assertions"][0]["left"] = state("/missing")
    assert (
        evaluate([alternative], episode)["checks"][0]["status"] == "fail"
    )  # each branch has definite failure
    with pytest.raises(ValueError, match="invalid path"):
        validate_paths(checks, episode["initial_state"])


def test_declared_dynamic_final_fields_do_not_waive_missing_runtime_evidence():
    initial = {"customer_profile": {"raw": {}}}
    dynamic = {"/customer_profile/raw": ("skin_concern_c",)}
    checks = [
        rubric(
            "raw", [assertion("quote", state("/customer_profile/raw/skin_concern_c"), literal("客户原话"))]
        )
    ]
    with pytest.raises(ValueError, match="invalid path"):
        validate_paths(checks, initial)
    validate_paths(checks, initial, dynamic)
    assert (
        evaluate(checks, {"initial_state": initial, "final_state": initial})["checks"][0]["status"]
        == "unknown"
    )
    final = {"customer_profile": {"raw": {"skin_concern_c": "客户原话"}}}
    assert evaluate(checks, {"initial_state": initial, "final_state": final})["checks"][0]["status"] == "pass"
    for operand in [
        state("/customer_profile/raw/typo"),
        state("/customer_profile/raw/skin_concern_c", "initial"),
        state("/customer_profile/raw/skin_concern_c", reduce="count"),
    ]:
        invalid = deepcopy(checks)
        invalid[0]["evaluation"]["branches"][0]["assertions"][0]["left"] = operand
        with pytest.raises(ValueError, match="invalid path"):
            validate_paths(invalid, initial, dynamic)
    for broken in [{"customer_profile": {}}, {"customer_profile": {"raw": []}}]:
        with pytest.raises(ValueError, match="invalid path"):
            validate_paths(checks, broken, dynamic)


def test_same_record_and_new_records_and_cross_record_links():
    initial = {"orders": [{"id": "old", "sku": "wanted", "qty": 1}], "ledger": []}
    final = {
        "orders": initial["orders"]
        + [{"id": "a", "sku": "wanted", "qty": 2}, {"id": "b", "sku": "other", "qty": 1}],
        "ledger": [{"id": "tx", "order_id": "a"}],
    }
    new = lambda **kw: state("/orders", "added", identity_path="/id", **kw)
    same = rubric(
        "same", [assertion("one", new(where={"/sku": "wanted", "/qty": 1}, reduce="count"), literal(1))]
    )
    assert evaluate([same], {"initial_state": initial, "final_state": final})["checks"][0]["status"] == "fail"
    link = rubric(
        "linked",
        [
            assertion(
                "link",
                new(where={"/sku": "wanted"}, project="/id", reduce="one"),
                state("/ledger", project="/order_id", reduce="one"),
            )
        ],
    )
    assert evaluate([link], {"initial_state": initial, "final_state": final})["checks"][0]["status"] == "pass"
    final["ledger"][0]["order_id"] = "old"
    assert evaluate([link], {"initial_state": initial, "final_state": final})["checks"][0]["status"] == "fail"
    final["orders"].append({"id": "c", "sku": "wanted", "qty": 2})
    assert (
        evaluate([link], {"initial_state": initial, "final_state": final})["checks"][0]["status"] == "unknown"
    )


class BuyingTransport(ScriptedTransport):
    """Script only model decisions. The real business tools and entire runtime run unchanged."""

    skip_inventory = False

    def call(self, role, model, messages, **kwargs):
        self.calls.append((role, model, deepcopy(messages)))
        self.count += 1
        if self.count == 1:
            name, args = (
                "create_order_record",
                {
                    "items": [{"sku_id": "SKU-RS-50", "quantity": 1}],
                    "address_id": "AD-V25-TEST",
                    "address_confirmed": True,
                },
            )
        elif self.count == 2 and not self.skip_inventory:
            previous = json.loads(next(m["content"] for m in reversed(messages) if m.get("role") == "tool"))
            name, args = (
                "update_inventory",
                {"order_id": previous["data"]["order_id"], "sku_id": "SKU-RS-50", "change": -1},
            )
        else:
            name, args = "respond", {"messages": ["已为您提交订单。"]}
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": str(self.count),
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
        }


def purchase_rubric():
    return [
        rubric(
            "J-order",
            [
                assertion(
                    "new-order",
                    state("/records/orders", "added", identity_path="/order_id", reduce="count"),
                    literal(1),
                )
            ],
        ),
        rubric(
            "J-stock",
            [
                assertion(
                    "stock-delta",
                    state("/state_overrides/inventory/SKU-RS-50"),
                    state("/state_overrides/inventory/SKU-RS-50", "initial"),
                    "delta",
                    expected_delta=-1,
                )
            ],
            "hybrid",
        ),
        {
            "id": "J-language",
            "category": "critical_process",
            "requirement": "公开说明符合授权",
            "evaluation": {"mode": "llm", "rationale": "授权是语义事实"},
        },
    ]


def test_real_runtime_persists_hybrid_evidence_scores_once_and_rejudge(package, tmp_path):
    body = package.model_dump()
    body["evaluation"]["judge_rubric"] = purchase_rubric()
    package = seal_package(body)
    # Exercises production compiler path with actual initial state validation.
    compiled = build_package(package.specification(), package.assets, package.persona)
    assert compiled.evaluation["judge_rubric"] == purchase_rubric()
    result = run_package(package, tmp_path / "good", client_factory=BuyingTransport)
    assert result["status"] == "completed", result
    assert result["statistics"]["passed"] == 3 and result["statistics"]["total"] == 3
    assert result["statistics"]["score"] == 100
    final = read(tmp_path / "good/final-state.json")
    initial = read(tmp_path / "good/initial-state.json")
    assert len(final["records"]["orders"]) == 1
    assert (
        final["state_overrides"]["inventory"]["SKU-RS-50"]
        == initial["state_overrides"]["inventory"]["SKU-RS-50"] - 1
    )
    judge = read(tmp_path / "good/judge.json")
    assert [c["method"] for c in judge["checks"]] == ["state", "hybrid", "llm"]
    assert [c["id"] for c in read(tmp_path / "good/llm-judge.json")["checks"]] == ["J-stock", "J-language"]
    assert len(read(tmp_path / "good/state-checks.json")["checks"]) == 2
    # The exact declarations are never passed to either conversation participant.
    visible = json.dumps(
        [payload for role, _, payload in ScriptedTransport.calls if role in ("agent", "customer")]
    )
    assert "stock-delta" not in visible and "J-stock" not in visible

    class OmitInventory(BuyingTransport):
        skip_inventory = True

    bad = run_package(
        package, tmp_path / "bad", config={"state_check_language": "en"}, client_factory=OmitInventory
    )
    assert bad["status"] == "completed" and bad["agent_result"] == "fail"
    assert bad["statistics"]["score"] == 66.7 and bad["statistics"]["failed"] == 1
    failed = read(tmp_path / "bad/judge.json")["checks"][1]
    assert failed["reason"].startswith("State check: fail; semantic assessment: pass.")
    assert failed["semantic_evidence"]["status"] == "pass" and failed["state_evidence"]["status"] == "fail"
    assert failed["state_evidence"]["branches"][0]["assertions"][0]["actual"] == 0
    before = (tmp_path / "bad/episode.json").read_bytes()
    again = rejudge(package, tmp_path / "bad", tmp_path / "rejudge", client_factory=BuyingTransport)
    assert again["statistics"] == bad["statistics"]
    assert (tmp_path / "bad/episode.json").read_bytes() == before
    assert read(tmp_path / "rejudge/state-checks.json") == read(tmp_path / "bad/state-checks.json")


def test_unknown_is_not_pass_and_model_na_cannot_erase_state_failure():
    spec = {"judge_rubric": [rubric("J", [assertion("a", literal(1), literal(2))], "hybrid")]}
    semantic = {
        "checks": [
            {"id": "J", "status": "not_applicable", "reason": "no need", "evidence_ids": ["final_state"]}
        ],
        "outcome": {"id": "outcome", "status": "pass"},
        "summary": "ok",
    }
    assert merge(spec, semantic, evaluate(spec["judge_rubric"], {}))["checks"][0]["status"] == "fail"
    spec["judge_rubric"][0]["evaluation"]["branches"][0]["assertions"][0]["left"] = literal(2)
    assert merge(spec, semantic, evaluate(spec["judge_rubric"], {}))["checks"][0]["status"] == "unknown"


def test_state_contract_changes_only_evaluation_hash_and_report_cannot_override(package):
    from rho_bench.evaluation.adjudication import apply_judge_adjudication
    from rho_bench.common import digest

    body = package.model_dump()
    body["evaluation"]["judge_rubric"] = purchase_rubric()
    changed = seal_package(body)
    assert changed.execution_hash == package.execution_hash
    assert changed.evaluation_hash != package.evaluation_hash
    judge = {
        "checks": [
            {
                "id": "J",
                "status": "fail",
                "method": "hybrid",
                "reason": "stock",
                "evidence_ids": ["final_state"],
            }
        ],
        "outcome": {"id": "outcome", "status": "pass"},
    }
    runtime = {
        "id": "run",
        "manifest": {"case_hash": "case", "agent_result": "fail"},
        "judge": deepcopy(judge),
    }
    decision = {
        "artifact_hash": "case",
        "judge_hash": digest(judge),
        "judge_path": "run/judge.json",
        "check_overrides": [
            {
                "id": "J",
                "original_status": "fail",
                "status": "pass",
                "reason": "model disagrees",
                "evidence_ids": ["final_state"],
            }
        ],
    }
    apply_judge_adjudication(runtime, decision)
    assert runtime["judge"] == judge


def test_model_failure_preserves_completed_program_evidence(package, tmp_path):
    body = package.model_dump()
    body["evaluation"]["judge_rubric"] = purchase_rubric()
    package = seal_package(body)

    class BrokenJudge(BuyingTransport):
        def structured(self, role, *args, **kwargs):
            if role == "judge":
                raise ConnectionError("controlled test connection failure")
            return super().structured(role, *args, **kwargs)

    result = run_package(package, tmp_path / "run", client_factory=BrokenJudge)
    assert result["status"] == "assessment_incomplete"
    assert len(read(tmp_path / "run/state-checks.json")["checks"]) == 2
    assert not (tmp_path / "run/judge.json").exists()
    assert not result.get("eligible")
