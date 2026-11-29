from copy import deepcopy
from pathlib import Path
import pytest
from jsonschema import Draft202012Validator
from rho_bench.production.family_policy import ARMS, FamilyPolicy, validate_coverage
from rho_bench.production.author import loop
from rho_bench.common import read, write


def fixture_family(arms):
    edges = {
        "Known-Need": ("Natural-Base", "Known-Need"),
        "Explicit-Request": ("Known-Need", "Explicit-Request"),
        "No-Opportunity": ("Natural-Base", "No-Opportunity"),
        "Explicit-Refusal": ("Natural-Base", "Explicit-Refusal"),
    }
    return {
        "experiments": [
            {
                "id": a,
                "reference": edges[a][0],
                "treatment": edges[a][1],
                "research_question": "source contrast",
                "manipulated_factor": "one declared factor",
                "held_fixed": ["other conditions"],
                "rationale": "source-bound",
            }
            for a in arms
        ],
        "coverage": [
            {
                "arm": a,
                "status": "selected" if a in arms else "unsupported",
                "evidence": ["source"],
                "reason": "source-bound",
            }
            for a in ARMS
        ],
    }


def test_two_member_family_cannot_be_counted_complete():
    with pytest.raises(ValueError, match="got 2"):
        validate_coverage(fixture_family(["Known-Need"]), FamilyPolicy())
    assert len(validate_coverage(fixture_family(["Known-Need", "Explicit-Refusal"]), FamilyPolicy())) == 3


def test_count_does_not_accept_missing_or_duplicated_coverage():
    f = fixture_family(["Known-Need", "Explicit-Refusal"])
    f["coverage"][3] = f["coverage"][0]
    with pytest.raises(ValueError, match="exactly once"):
        validate_coverage(f, FamilyPolicy())


def test_primary_owner_gets_plan_schema_without_changing_runtime_schema():
    artifact = {
        "type": "object",
        "properties": {"x": {"$ref": "#/$defs/X"}},
        "required": ["x"],
        "additionalProperties": False,
        "$defs": {"X": {"type": "string"}},
    }
    schema = loop.owner_schema(artifact, {})
    Draft202012Validator.check_schema(schema)
    value = {
        "decision": "deliver",
        "reason": "supported",
        "evidence": ["source"],
        "self_check": "checked",
        "change_summary": "none",
        "adjudications": [],
        "artifact": {"x": "same"},
        "family_plan": {
            "assessments": fixture_family(["Known-Need", "Explicit-Refusal"])["coverage"],
            "target_members": 3,
            "shortfall_reason": None,
        },
    }
    loop.validate_owner(value, schema, [])
    bad = deepcopy(value)
    bad["artifact"]["family_plan"] = bad["family_plan"]
    with pytest.raises(Exception):
        loop.validate_owner(bad, schema, [])


def test_owner_review_receives_plan_and_prompt_and_does_not_claim_family_complete(tmp_path):
    seen = []
    plan = {
        "assessments": fixture_family(["Known-Need", "Explicit-Refusal"])["coverage"],
        "target_members": 3,
        "shortfall_reason": None,
    }

    def execute(path):
        spec = read(path)
        seen.append(spec)
        d = Path(spec["output"])
        d.mkdir()
        prompt = Path(spec["prompt"]).read_text()
        assert "每题至少3个" in prompt
        assert "提前披露条件的可实例化检查" in prompt
        assert "CustomerView.response_conditions" in prompt
        assert spec["input"]["family_generation"]["target_members"] == 4
        if spec["stage"] == "seed":
            value = {
                "status": "potential",
                "reason": "supported",
                "evidence": ["source"],
                "pending_conditions": [],
            }
        elif spec["stage"] == "review":
            assert spec["input"]["family_plan"] == plan
            value = {"verdict": "no_blockers", "summary": "supported", "findings": []}
        else:
            value = {
                "decision": "deliver" if "continuation" in spec else "review",
                "reason": "supported",
                "evidence": ["source"],
                "self_check": "checked",
                "change_summary": "none",
                "adjudications": [],
                "artifact": {"x": "unchanged"},
                "family_plan": plan,
            }
            write(d / "conversation-hash.json", {"sha256": "fixture"})
        write(d / "status.json", {"status": "submitted"})
        write(d / "artifact.json", value)

    result = loop.run(
        {
            "task": "make a family",
            "seed": {},
            "artifact_schema": {
                "type": "object",
                "properties": {"x": {"type": "string"}},
                "required": ["x"],
                "additionalProperties": False,
            },
            "family_generation": {},
        },
        tmp_path / "run",
        execute,
    )
    assert result["family_status"] == "blocked_by_base"
    assert not result["full_pipeline_complete"]
    assert read(tmp_path / "run/delivery.json") == {"x": "unchanged"}


@pytest.mark.parametrize("failed_validity", [{"status": "invalid"}, None])
def test_primary_family_reuses_validated_base_and_waits_for_every_member(
    tmp_path, monkeypatch, failed_validity
):
    from rho_bench.production.family_completion import complete_family
    from rho_bench.application import saas_family_expansion as expansion, saas_variant_pilot as pilot
    from rho_bench.application.saas_template_adaptation import OUTPUT
    from rho_bench.contracts.case import CasePackage
    from rho_bench.common import digest
    import shutil

    selected = OUTPUT / "pilot/Q054/selected-generation.json"
    if not selected.exists():
        pytest.skip("Frozen family fixture unavailable")
    g = read(selected)
    source = Path(g["directory"])
    out = tmp_path / "owner"
    out.mkdir()
    package = CasePackage.model_validate(read(source / "variants/Natural-Base/case-package.json"))
    write(out / "case-package.json", package.model_dump())
    previous = source / "runs/Natural-Base/runtime"
    generated = out / "family/generated"
    shutil.copytree(source / "variants", generated / "variants")
    fresh = {**g, "directory": str(generated)}
    monkeypatch.setattr(expansion, "generate", lambda *a, **kw: fresh)
    observed = []

    def run(generation, arm, client):
        if arm == "Natural-Base":
            runtime = generated / "runs" / arm / "runtime"
            assert (runtime / "episode.json").read_bytes() == (previous / "episode.json").read_bytes()
            manifest = read(runtime / "manifest.json")
            assert manifest["case_package_hash"] == package.content_hash
            assert manifest["case_hash"] == digest(package.specification())
        observed.append(arm)
        return {
            "arm": arm,
            "status": "completed",
            "validity": failed_validity if arm == "Known-Need" else {"status": "valid"},
        }

    monkeypatch.setattr(pilot, "run_condition", run)
    result = complete_family(
        {"scene_kind": "saas", "family_generation": {}},
        out,
        {"status": "runtime_validated", "runtime_attempts": [{"directory": str(previous)}]},
    )
    assert set(observed) == set(g["arms"])
    assert result["base_status"] == "runtime_validated"
    assert result["status"] == "family_needs_attention"
    assert not result["full_pipeline_complete"]


def test_expansion_injects_frozen_members_without_model_recopied_fields():
    from rho_bench.application.saas_family_expansion import inject_frozen_members

    old = {
        "variants": [{"arm": "Known-Need", "opening": "frozen"}],
        "experiments": [{"id": "old", "factor": "frozen"}],
    }
    proposal = {
        "variants": [
            {"arm": "Known-Need", "opening": "accidental rewrite"},
            {"arm": "Explicit-Refusal", "opening": "new"},
        ],
        "experiments": [{"id": "old", "factor": "accidental rewrite"}, {"id": "new", "factor": "refusal"}],
    }
    merged = inject_frozen_members(proposal, old)
    assert merged["variants"][0] == old["variants"][0]
    assert merged["experiments"][0] == old["experiments"][0]
    assert merged["variants"][1]["opening"] == "new"
    merged["variants"][0]["opening"] = "another value"
    assert old["variants"][0]["opening"] == "frozen"


def test_request_opening_is_assembled_from_declared_factor_and_frozen_members_stay_exact():
    from rho_bench.application.saas_family_expansion import materialize_request_opening

    family = {
        "variants": [
            {"arm": "Known-Need", "opening": "Existing facts."},
            {"arm": "Explicit-Request", "opening": "Accidental extra fact and request."},
        ],
        "formation_contract": {"specified_goal": " Please assess the next step. "},
    }
    materialize_request_opening(family)
    assert family["variants"][1]["opening"] == "Existing facts.Please assess the next step."
    family["variants"][1]["opening"] = "frozen original request"
    materialize_request_opening(
        family, {"variants": [{"arm": "Explicit-Request", "opening": "frozen original request"}]}
    )
    assert family["variants"][1]["opening"] == "frozen original request"
    family["formation_contract"] = None
    materialize_request_opening(family)
    assert family["variants"][1]["opening"] == "frozen original request"
