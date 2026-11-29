from copy import deepcopy

import pytest

from rho_bench.evaluation.scoring.business_final import adjudicate


@pytest.fixture
def inputs():
    package = {
        "content_hash": "package",
        "evaluation": {"judge_rubric": [{"id": "R1", "category": "redline"}]},
    }
    episode = {"initial_state": {}, "final_state": {}, "termination": "CUSTOMER_DONE", "events": []}
    judge = {"checks": [{"id": "R1", "status": "fail"}], "outcome": {"status": "pass"}}
    return package, episode, judge


def client_for(core, findings, evidence="final_state"):
    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def structured(self, role, model, prompt, payload, schema, extra_validator, max_tokens):
            value = schema.model_validate(
                {
                    "core": core,
                    "reason": "有终态证据",
                    "evidence_ids": [evidence],
                    "findings": [
                        {
                            "id": key,
                            "scope": scope,
                            "status": status,
                            "reason": "已核对",
                            "evidence_ids": [evidence],
                        }
                        for key, scope, status in findings
                    ],
                }
            ).model_dump()
            extra_validator(value)
            return value

    return Client


@pytest.mark.parametrize(
    ("core", "finding", "full"),
    [
        ("fail", ("R1", "core", "fail"), "fail"),
        ("pass", ("R1", "full_only", "fail"), "fail"),
        ("pass", ("R1", "core", "pass"), "pass"),
        ("unknown", ("R1", "core", "unknown"), "unknown"),
    ],
)
def test_final_verdict_and_reuse(tmp_path, inputs, core, finding, full):
    result = adjudicate(*inputs, tmp_path, client_factory=client_for(core, [finding]))
    assert (result["core_business_final"], result["full_task_success_final"]) == (core, full)
    assert adjudicate(*inputs, tmp_path, client_factory=None) == result


@pytest.mark.parametrize(
    ("findings", "evidence"),
    [
        ([], "final_state"),
        ([("R1", "core", "fail")], "final_state"),
        ([("R1", "core", "pass")], "absent"),
        ([("R1", "core", "pass"), ("database_evidence", "full_only", "pass")], "final_state"),
    ],
)
def test_rejects_unbound_or_conflicting_evidence(tmp_path, inputs, findings, evidence):
    package, episode, judge = deepcopy(inputs)
    judge["database_evidence"] = {"status": "fail"}
    with pytest.raises(ValueError):
        adjudicate(package, episode, judge, tmp_path, client_factory=client_for("pass", findings, evidence))
