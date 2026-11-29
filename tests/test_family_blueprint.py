from copy import deepcopy
import pytest
from rho_bench.common import read, write
from rho_bench.production.family.design import ASPECTS, materialize
from rho_bench.production.family.blueprint import assemble_blueprint, blueprint_schema


@pytest.fixture
def inputs():
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "seed_id": {"type": "string"},
            "opening_query": {"type": "string"},
            "customer_facts": {"type": "array", "minItems": 1, "items": {"type": "string"}},
            "judge_rubric": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["seed_id", "opening_query", "customer_facts", "judge_rubric"],
    }
    seed = {"facts": ["consent after explanation"]}
    fixed = {"seed_id": "A", "opening_query": "hello"}
    value = {
        "skeleton": {},
        "rules": [
            {
                "id": "consent",
                **{a: "from seed" for a in ASPECTS},
                "source_pointers": ["/facts/0"],
                "bindings": [
                    {"field": "customer_facts", "index": 0, "value": "consent after explanation"},
                    {"field": "judge_rubric", "index": 0, "value": "check actual consent"},
                ],
            }
        ],
    }
    return value, seed, schema, fixed


def test_blueprint_is_single_source_and_assembled_case_is_valid(inputs):
    value, seed, schema, fixed = inputs
    before = deepcopy(value)
    canonical, case, mapping = assemble_blueprint(*inputs)
    assert case == {
        **fixed,
        "customer_facts": ["consent after explanation"],
        "judge_rubric": ["check actual consent"],
    }
    assert materialize(canonical) == (case, mapping)
    assert mapping["/customer_facts/0"]["rule_id"] == mapping["/judge_rubric/0"]["rule_id"]
    assert value == before
    assert "seed_id" not in blueprint_schema(schema, fixed)["properties"]["skeleton"]["properties"]


@pytest.mark.parametrize("failure", ["duplicate", "gap", "source", "frozen", "missing", "wrong_type"])
def test_blueprint_rejects_unowned_or_invalid_content(inputs, failure):
    value, seed, schema, fixed = inputs
    if failure == "duplicate":
        value["rules"][0]["bindings"].append(deepcopy(value["rules"][0]["bindings"][0]))
    if failure == "gap":
        value["rules"][0]["bindings"][0]["index"] = 2
    if failure == "source":
        value["rules"][0]["source_pointers"] = ["/nonexistent"]
    if failure == "frozen":
        value["skeleton"]["opening_query"] = "changed"
    if failure == "missing":
        value["rules"][0]["bindings"].pop(0)
    if failure == "wrong_type":
        value["rules"][0]["bindings"][0]["value"] = 42
    with pytest.raises(Exception):
        assemble_blueprint(*inputs)


def test_blueprint_submission_runs_actual_assembly_and_primary_validator(inputs, tmp_path, monkeypatch):
    from rho_bench.production import submission

    value, seed, schema, fixed = inputs
    write(tmp_path / "seed.json", seed)
    write(tmp_path / "schema.json", blueprint_schema(schema, fixed))
    seen = []
    monkeypatch.setattr(submission, "validate_primary_case", lambda spec, case, context: seen.append(case))
    submission.check(
        {
            "schema": str(tmp_path / "schema.json"),
            "files": {"family-seed": str(tmp_path / "seed.json")},
            "validator": {
                "kind": "family_blueprint",
                "context": {"fixed": fixed, "case_schema": schema, "case_validator": {"context": {}}},
            },
        },
        value,
    )
    assert seen[0]["opening_query"] == fixed["opening_query"]


def test_missing_projection_feedback_points_to_rule_bindings(inputs):
    value, seed, schema, fixed = inputs
    value["rules"][0]["bindings"].pop(0)
    with pytest.raises(ValueError, match="submission_target.*owning-rule-index.*customer_facts"):
        assemble_blueprint(value, seed, schema, fixed)


def test_discriminated_binding_feedback_omits_unrelated_alternatives(inputs):
    from rho_bench.production.submission import SubmissionStructureErrors, validation_feedback
    from jsonschema import Draft202012Validator

    value, _, schema, fixed = inputs
    value["rules"][0]["bindings"][0]["value"] = 42
    output_schema = blueprint_schema(schema, fixed)
    errors = list(Draft202012Validator(output_schema).iter_errors(value))
    feedback = validation_feedback(SubmissionStructureErrors(errors, output_schema, value))
    assert len(feedback["validation_issues"]) == 1
    assert feedback["validation_issues"][0]["path"] == "/rules/0/bindings/0/value"
    assert feedback["validation_issues"][0]["validator"] == "type"


def test_rules_first_derives_all_arms_without_ownership_model_call(inputs, tmp_path, monkeypatch):
    from rho_bench.application.canonical_family import derive_cases
    from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
    from rho_bench.production import submission
    from jsonschema import Draft202012Validator

    value, seed, schema, fixed = inputs
    seed["family_design"] = {
        "conditions": [{"arm": arm, "reference": PAIRS.get(arm, "Natural-Base")} for arm in ALL_ARMS]
    }
    canonical, base, _ = assemble_blueprint(value, seed, schema, fixed)
    calls = []

    def runner(folder, name, wire, files, payload, validator):
        assert name == "patch", "rules-first must not call separate ownership design"
        assert validator["context"]["native_values"] is True
        assert payload["binding_value_format"].startswith("native JSON")
        patch = {"arm": payload["arm"], "reference_hash": payload["reference_hash"], "changes": []}
        Draft202012Validator(wire).validate(patch)
        write(folder / "patch.schema.json", wire)
        submission.check(
            {"schema": str(folder / "patch.schema.json"), "files": files, "validator": validator}, patch
        )
        write(folder / "patch/artifact.json", patch)
        calls.append(payload["arm"])
        return patch

    monkeypatch.setattr(submission, "validate_primary_case", lambda *args: None)
    fixed_by_arm = {arm: {**fixed, "seed_id": arm} for arm in ALL_ARMS}
    cases = derive_cases(
        tmp_path,
        seed,
        base,
        schema,
        fixed_by_arm,
        {},
        {"kind": "v41_primary_case", "context": {}},
        runner,
        canonical=canonical,
    )
    assert len(calls) == 4 and set(cases) == set(ALL_ARMS)
    assert not (tmp_path / "design").exists()
    for arm in ALL_ARMS:
        assert read(tmp_path / arm / "canonical-design.json")["rules"] == canonical["rules"]
        assert read(tmp_path / arm / "rule-map.json")["/judge_rubric/0"]["rule_id"] == "consent"


def test_duplicate_binding_feedback_names_both_paths(inputs):
    value, seed, schema, fixed = inputs
    value["rules"][0]["bindings"].append(deepcopy(value["rules"][0]["bindings"][0]))
    with pytest.raises(ValueError) as caught:
        assemble_blueprint(value, seed, schema, fixed)
    assert "/rules/0/bindings/0" in str(caught.value)
    assert "/rules/0/bindings/2" in str(caught.value)
