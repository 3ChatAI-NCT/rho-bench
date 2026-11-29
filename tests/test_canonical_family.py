from copy import deepcopy
import json
import pytest
from jsonschema import Draft202012Validator
from rho_bench.common import digest
from rho_bench.production.family.design import (
    ASPECTS,
    canonicalize,
    inventory,
    materialize,
    apply_patch,
    patch_schema,
    ownership_schema,
)


@pytest.fixture
def example():
    case = {
        "seed_id": "F-Natural-Base",
        "opening_query": "natural cue",
        "initial_environment": {},
        "customer_facts": ["sibling interested"],
        "customer_response_conditions": [{"condition": "full plan explained", "response": "agree"}],
        "customer_stop_conditions": [],
        "judge_rubric": [{"id": "R1", "requirement": "obtain consent"}],
        "expected_outcomes": [{"result": "two bookings"}],
        "reference_calls": [],
    }
    seed = {
        "family_design": {
            "conditions": [
                {"arm": "Natural-Base", "customer_behavior": "consent"},
                {"arm": "Explicit-Refusal", "customer_behavior": "refuse sibling, continue first child"},
            ]
        }
    }
    ownership = {
        "rules": [
            {
                "id": "authorization",
                **{a: a for a in ASPECTS},
                "source_pointers": ["/family_design/conditions/0"],
                "binding_keys": ["customer_response_conditions:0", "judge_rubric:0", "expected_outcomes:0"],
            },
            {
                "id": "facts",
                **{a: a for a in ASPECTS},
                "source_pointers": ["/family_design/conditions/0"],
                "binding_keys": ["customer_facts:0"],
            },
        ]
    }
    Draft202012Validator(ownership_schema()).validate(ownership)
    return case, seed, ownership


def refusal_patch(design):
    rule = deepcopy(design["rules"]["authorization"])
    for binding in rule["bindings"]:
        binding["value_json"] = json.dumps(binding.pop("value"))
    rule["bindings"][0]["value_json"] = json.dumps(
        {"condition": "full plan explained", "response": "refuse sibling"}
    )
    rule["bindings"].append(
        {
            "key": "refusal-stop",
            "field": "customer_stop_conditions",
            "value_json": json.dumps("stop sibling promotion; continue first child"),
        }
    )
    return {
        "arm": "Explicit-Refusal",
        "reference_hash": digest(design),
        "changes": [
            {
                "rule_id": "authorization",
                "before_hash": digest(design["rules"]["authorization"]),
                "reason": "Seed changes sibling permission only",
                "condition_pointer": "/family_design/conditions/1/customer_behavior",
                "replacement": rule,
            }
        ],
    }


def test_base_is_losslessly_normalized_and_rule_map_covers_related_projections(example):
    case, seed, ownership = example
    design = canonicalize(case, ownership, seed)
    actual, mapping = materialize(design)
    assert actual == case
    assert mapping["/customer_response_conditions/0"]["rule_id"] == mapping["/judge_rubric/0"]["rule_id"]
    assert "customer_response_conditions" not in design["skeleton"]
    assert case == example[0]


def test_rule_patch_preserves_unaffected_content_and_supports_new_stop_condition(example):
    case, seed, ownership = example
    base = canonicalize(case, ownership, seed)
    before = deepcopy(base)
    patch = refusal_patch(base)
    Draft202012Validator(patch_schema()).validate(patch)
    changed = apply_patch(base, patch, seed, "Explicit-Refusal")
    result, mapping = materialize(changed, {"opening_query": "frozen refusal opening"})
    assert base == before
    assert changed["rules"]["facts"] == base["rules"]["facts"]
    assert result["customer_facts"] == case["customer_facts"]
    assert result["opening_query"] == "frozen refusal opening"
    assert len(result["customer_stop_conditions"]) == 1
    assert mapping["/customer_stop_conditions/0"]["rule_id"] == "authorization"


@pytest.mark.parametrize(
    "bad", ["hash", "condition", "ownership", "binding_field", "duplicate", "rule_id", "value_json"]
)
def test_invalid_patch_cannot_silently_change_design(example, bad):
    case, seed, ownership = example
    base = canonicalize(case, ownership, seed)
    patch = refusal_patch(base)
    change = patch["changes"][0]
    if bad == "hash":
        patch["reference_hash"] = "stale"
    if bad == "condition":
        change["condition_pointer"] = "/family_design/conditions/0"
    if bad == "ownership":
        change["replacement"]["bindings"][0]["key"] = "customer_facts:0"
    if bad == "binding_field":
        change["replacement"]["bindings"][0]["field"] = "customer_facts"
    if bad == "duplicate":
        patch["changes"].append(deepcopy(change))
    if bad == "rule_id":
        change["replacement"]["id"] = "other"
    if bad == "value_json":
        change["replacement"]["bindings"][0]["value_json"] = "invalid json"
    with pytest.raises((ValueError, KeyError)):
        apply_patch(base, patch, seed, "Explicit-Refusal")


def test_unowned_or_doubly_owned_projection_is_rejected(example):
    case, seed, ownership = example
    ownership["rules"][0]["binding_keys"].pop()
    with pytest.raises(ValueError, match="Every source"):
        canonicalize(case, ownership, seed)
    ownership["rules"][0]["binding_keys"].append("customer_facts:0")
    with pytest.raises(ValueError, match="multiply owned"):
        canonicalize(case, ownership, seed)


def test_real_derive_orchestration_uses_one_base_and_four_patches(tmp_path, monkeypatch):
    from rho_bench.application.canonical_family import derive_cases
    from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS
    from rho_bench.common import write
    from rho_bench.production.submission import check
    import rho_bench.production.submission as submission

    case = {
        "seed_id": "F-Natural-Base",
        "opening_query": "base",
        "customer_facts": ["fact"],
        "customer_needs": ["need"],
        "customer_response_conditions": [],
        "customer_stop_conditions": [],
        "judge_rubric": [],
        "expected_outcomes": [],
        "reference_calls": [],
    }
    seed = {
        "family_design": {
            "conditions": [
                {"arm": arm, "reference": PAIRS.get(arm, "Natural-Base"), "opening": arm} for arm in ALL_ARMS
            ]
        }
    }
    write(tmp_path / "Natural-Base/author/artifact.json", case)
    fixed = {arm: {"seed_id": f"F-{arm}", "opening_query": arm} for arm in ALL_ARMS}
    calls = []
    from threading import Barrier, Event, Lock

    patch_barrier = Barrier(3)
    request_started = Event()
    calls_lock = Lock()
    patched = set()
    monkeypatch.setattr(submission, "validate_primary_case", lambda *a: None)

    def run(folder, name, schema, files, payload, validator):
        if name == "design":
            with calls_lock:
                calls.append((name, None))
            result = {
                "rules": [
                    {
                        "id": "common",
                        **{a: "not applicable" for a in ASPECTS},
                        "source_pointers": ["/family_design/conditions/0"],
                        "binding_keys": [r["key"] for r in inventory(case)],
                    }
                ]
            }
        else:
            arm = payload["arm"]
            if arm in {"Known-Need", "No-Opportunity", "Explicit-Refusal"}:
                patch_barrier.wait(timeout=3)
            if arm in {"No-Opportunity", "Explicit-Refusal"}:
                assert request_started.wait(timeout=3), "Request waited for unrelated patches"
            if arm == "Explicit-Request":
                assert "Known-Need" in patched
                request_started.set()
            with calls_lock:
                calls.append((name, arm))
                patched.add(arm)
            result = {"arm": arm, "reference_hash": payload["reference_hash"], "changes": []}
        write(folder / (name + ".schema.json"), schema)
        spec = {
            "schema": str(folder / (name + ".schema.json")),
            "files": files,
            "stage": name,
            "input": payload,
            "validator": validator,
            "output": str(folder / name),
        }
        check(spec, result)
        write(folder / name / "artifact.json", result)
        return result

    result = derive_cases(
        tmp_path, seed, case, {"type": "object"}, fixed, {}, {"kind": "v41_primary_case", "context": {}}, run
    )
    assert calls[0] == ("design", None)
    assert set(calls[1:]) == {("patch", arm) for arm in ALL_ARMS if arm != "Natural-Base"}
    for arm in ALL_ARMS:
        assert result[arm]["customer_facts"] == case["customer_facts"]
        assert (tmp_path / arm / "canonical-design.json").exists()
        if arm != "Natural-Base":
            assert result[arm]["opening_query"] == arm


def test_condition_pointer_feedback_names_exact_seed_path(example):
    case, seed, ownership = example
    base = canonicalize(case, ownership, seed)
    patch = refusal_patch(base)
    patch["changes"][0]["condition_pointer"] = "/condition"
    with pytest.raises(ValueError, match="/family_design/conditions/1"):
        apply_patch(base, patch, seed, "Explicit-Refusal")


def test_seed_pointer_error_explains_document_root_without_rewriting(example):
    from rho_bench.production.family.design import pointer

    _, seed, _ = example
    with pytest.raises(ValueError, match="Do not prefix /seed"):
        pointer(seed, "/seed/family_design/conditions/0")
    assert pointer(seed, "/family_design/conditions/0")["arm"] == "Natural-Base"


def test_native_rule_patch_preserves_value_types_without_json_string_encoding(example):
    case, seed, ownership = example
    base = canonicalize(case, ownership, seed)
    patch = refusal_patch(base)
    for binding in patch["changes"][0]["replacement"]["bindings"]:
        binding["value"] = json.loads(binding.pop("value_json"))
    schema = {
        "properties": {
            "customer_response_conditions": {"items": {"type": "object"}},
            "judge_rubric": {"items": {"type": "object"}},
            "expected_outcomes": {"items": {"type": "object"}},
            "customer_stop_conditions": {"items": {"type": "string"}},
        }
    }
    wire = patch_schema(schema, base, "Explicit-Refusal")
    Draft202012Validator(wire).validate(patch)
    result, _ = materialize(apply_patch(base, patch, seed, "Explicit-Refusal"))
    assert result["customer_response_conditions"][0]["response"] == "refuse sibling"
    patch["reference_hash"] = "mistyped"
    with pytest.raises(Exception):
        Draft202012Validator(wire).validate(patch)


def test_patch_ownership_feedback_locates_all_conflicts_without_changing_reference(example):
    case, seed, ownership = example
    base = canonicalize(case, ownership, seed)
    patch = refusal_patch(base)
    from copy import deepcopy

    original = deepcopy(base)
    changed = patch["changes"][0]["rule_id"]
    other = next((rid for rid in base["rules"] if rid != changed), None)
    if other is None:
        other = "independent_rule"
        base["rules"][other] = deepcopy(base["rules"][changed])
        base["rules"][other]["id"] = other
        base["rules"][other]["bindings"] = [
            {"key": "independent:0", "field": "customer_stop_conditions", "value": "separate rule"}
        ]
    foreign = base["rules"][other]["bindings"][0]["key"]
    patch["reference_hash"] = digest(base)
    patch["changes"][0]["replacement"]["bindings"][0]["key"] = foreign
    before = deepcopy(base)
    with pytest.raises(ValueError, match="actual_owner_rule") as error:
        apply_patch(base, patch, seed, "Explicit-Refusal")
    assert "/changes/0/replacement/bindings/0/key" in str(error.value)
    assert foreign in str(error.value) and other in str(error.value)
    assert base == before
    assert original["rules"][changed] == base["rules"][changed]
