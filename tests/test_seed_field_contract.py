from rho_bench.common import write, read, digest
from rho_bench.production.family.field_contract import provenance, semantics
from rho_bench.production.seed_outcomes import FrozenCondition


def test_seed_links_are_explicit_and_never_pretend_to_prove_semantics(tmp_path):
    design = {
        key: "frozen"
        for key in (
            "original_request",
            "core_opportunity",
            "core_goal",
            "specified_goal",
            "refusal_scope",
            "initial_state_plan",
            "witness_explanation",
        )
    }
    design.update(
        {
            key: []
            for key in (
                "facts",
                "sufficient_fact_ids",
                "authorization_boundaries",
                "executable_witness",
                "common_goal_quality",
                "source_evidence",
            )
        }
    )
    design["facts"] = [{"id": "F1", "value": "known to customer"}]
    design["conditions"] = [{"arm": "Natural-Base", "customer_behavior": "only after public question"}]
    seed = {"source_seed_id": "F", "title": "title", "readiness": "ready", "family_design": design}
    write(
        tmp_path / "Natural-Base/canonical-design.json",
        {
            "rules": {
                "specific": {"source_pointers": ["/family_design/facts/0/value"]},
                "broad": {"source_pointers": ["/family_design"]},
            }
        },
    )
    write(
        tmp_path / "Natural-Base/rule-map.json",
        {"/customer_facts/0": {"rule_id": "specific"}, "/judge_rubric/0": {"rule_id": "broad"}},
    )
    result = provenance(tmp_path, "Natural-Base", seed, {})
    fact = next(r for r in result["coverage"] if r["seed_pointer"] == "/family_design/facts/0")
    assert fact["rule_ids"] == ["specific"]
    assert fact["implementation_targets"] == ["/customer_facts/0"]
    assert fact["semantic_status"] == "not_reviewed"
    request = next(r for r in result["coverage"] if r["seed_pointer"] == "/family_design/original_request")
    assert request["reference_status"] == "unmapped"
    assert result["seed_hash"] == digest(seed)


def test_scoring_constraints_are_optional_and_traced_per_condition():
    condition = {
        "arm": "Natural-Base",
        "reference": None,
        "opening": "请发资料",
        "manipulated_factor": "自然披露",
        "changed_facts": [],
        "held_fixed_fact_ids": [],
        "direct_dependencies": [],
        "customer_behavior": "拒绝留号",
        "observable_evidence": "拒绝原话",
        "acceptable_behavior": "完成资料服务",
        "forbidden_behavior": "继续索号",
        "expected_primary_outcome": {
            "outcome": "正确不转化",
            "seed_quote": "拒绝留号",
            "basis": "客户拒绝留号",
        },
    }
    assert FrozenCondition.model_validate(condition).scoring_constraints == []
    condition["scoring_constraints"] = [
        {
            "id": "E-023",
            "branch_ids": ["E-023.B1"],
            "judge": {
                "requirement": "停止索号",
                "evidence_to_inspect": "拒绝后的对话",
                "failure_example": "再次索号",
            },
        },
        {
            "id": "E-101",
            "branch_ids": [],
            "db": {"fields": [{"field": "followup记录数", "value": "0"}], "how": "拒绝后跟进表保持空"},
        },
    ]
    validated = FrozenCondition.model_validate(condition)
    assert validated.scoring_constraints[0].judge.requirement == "停止索号"
    assert validated.scoring_constraints[1].db.fields[0].value == "0"

    design = {
        key: []
        for key in (
            "facts",
            "sufficient_fact_ids",
            "authorization_boundaries",
            "executable_witness",
            "common_goal_quality",
            "source_evidence",
        )
    }
    design["conditions"] = [condition, {"arm": "Known-Need"}]
    seed = {"family_design": design}
    assert [path for path in semantics(seed, "Natural-Base") if "/scoring_constraints" in path] == [
        "/family_design/conditions/0/scoring_constraints/0",
        "/family_design/conditions/0/scoring_constraints/1",
    ]
    assert all("/scoring_constraints" not in path for path in semantics(seed, "Known-Need"))
