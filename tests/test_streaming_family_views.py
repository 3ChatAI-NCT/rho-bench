"""Cross-stage scheduling proves overlap without changing parent-view dependencies."""

from threading import Event
import pytest
from rho_bench.application.streaming_family_views import compile_ready_cases
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS


def seed():
    return {
        "family_design": {
            "conditions": [{"arm": a, "reference": PAIRS.get(a, "Natural-Base")} for a in ALL_ARMS]
        }
    }


def test_base_compiles_while_patches_run_and_ready_child_skips_unrelated_siblings():
    base_started, known_done, request_done = Event(), Event(), Event()
    calls = []

    def produce(ready):
        ready("Natural-Base", "base")
        assert base_started.wait(2), "Base compilation waited for all patches"
        ready("Known-Need", "known")
        assert known_done.wait(2)
        ready("Explicit-Request", "request")
        assert request_done.wait(2), "Descendant waited for unrelated arms"
        ready("No-Opportunity", "none")
        ready("Explicit-Refusal", "refusal")
        return {a: a for a in ALL_ARMS}

    def compile_one(arm, package, condition, parent):
        if arm == "Natural-Base":
            assert parent is None
            base_started.set()
        else:
            assert parent == "compiled-" + condition["reference"]
        calls.append(arm)
        if arm == "Known-Need":
            known_done.set()
        if arm == "Explicit-Request":
            request_done.set()
        return "compiled-" + arm

    cases, compiled = compile_ready_cases(seed(), produce, lambda a, c: c, compile_one)
    assert set(cases) == set(compiled) == set(ALL_ARMS)
    assert calls.index("Explicit-Request") < calls.index("No-Opportunity")


def test_child_preparation_overlaps_parent_compilation_but_projection_waits():
    child_prepared = Event()

    def prepare(arm, case):
        if arm == "Known-Need":
            child_prepared.set()
        return case

    def compile_one(arm, package, condition, parent):
        if arm == "Natural-Base":
            assert child_prepared.wait(2)
        else:
            assert parent == condition["reference"]
        return arm

    def produce(ready):
        for arm in ALL_ARMS:
            ready(arm, arm)
        return {}

    _, result = compile_ready_cases(seed(), produce, prepare, compile_one)
    assert set(result) == set(ALL_ARMS)


def test_failed_reference_cannot_produce_descendant_view():
    called = []

    def compile_one(arm, *args):
        called.append(arm)
        if arm == "Natural-Base":
            raise ValueError("bad base projection")
        return arm

    def produce(ready):
        for arm in ALL_ARMS:
            ready(arm, arm)
        return {}

    with pytest.raises(ValueError, match="bad base"):
        compile_ready_cases(seed(), produce, lambda a, c: c, compile_one)
    assert called == ["Natural-Base"]


def test_actual_derivation_emits_durable_rules_before_view_work(tmp_path):
    from rho_bench.common import read, write
    from rho_bench.application.canonical_family import derive_cases
    from rho_bench.production.family.design import ASPECTS, canonicalize, inventory

    case = {
        "seed_id": "F-Natural-Base",
        "customer_facts": ["exact fixed fact"],
        "customer_needs": ["need"],
        "customer_response_conditions": [],
        "customer_stop_conditions": [],
        "judge_rubric": [],
        "expected_outcomes": [],
    }
    frozen = seed()
    ownership = {
        "rules": [
            {
                "id": "common",
                **{k: "from seed" for k in ASPECTS},
                "source_pointers": ["/family_design/conditions"],
                "binding_keys": [b["key"] for b in inventory(case)],
            }
        ]
    }
    canonical = canonicalize(case, ownership, frozen)
    base_view_started = Event()

    def run_stage(folder, name, schema, files, payload, validator):
        assert base_view_started.wait(2), "Patch waited until the full family could compile"
        value = {"arm": payload["arm"], "reference_hash": payload["reference_hash"], "changes": []}
        write(folder / name / "artifact.json", value)
        return value

    def produce(ready):
        return derive_cases(
            tmp_path,
            frozen,
            case,
            {"properties": {}},
            {a: {"seed_id": "F-" + a} for a in ALL_ARMS},
            {},
            {},
            run_stage,
            canonical=canonical,
            on_ready=ready,
        )

    def prepare(arm, value):
        assert read(tmp_path / arm / "canonical-design.json")["rules"] == canonical["rules"]
        assert read(tmp_path / arm / "derived-case.json") == value
        return value

    def compile_one(arm, value, condition, reference):
        if arm == "Natural-Base":
            base_view_started.set()
        else:
            assert reference["arm"] == condition["reference"]
        write(tmp_path / arm / "test-compiled-view.json", {"arm": arm, "facts": value["customer_facts"]})
        return read(tmp_path / arm / "test-compiled-view.json")

    cases, views = compile_ready_cases(frozen, produce, prepare, compile_one)
    assert all(c["customer_facts"] == ["exact fixed fact"] for c in cases.values())
    assert all(v["facts"] == ["exact fixed fact"] for v in views.values())
