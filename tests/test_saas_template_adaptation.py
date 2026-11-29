from pathlib import Path
import json
import pytest
import yaml
from rho_bench.application.saas_template_adaptation import SOURCE, project
from rho_bench.common import read
from rho_bench.contracts.case import CasePackage
from rho_bench.scenes.saas.fixtures import build_initial


@pytest.mark.parametrize("identity", ["Q013", "Q054", "Q055", "Q064", "Q068"])
def test_projection_preserves_actual_runtime_and_reconstructs_db(tmp_path, identity):
    source = SOURCE / "cases" / identity
    if not source.exists():
        pytest.skip("Frozen SaaS delivery not available")
    proof = project(source, tmp_path)
    out = tmp_path / "cases" / identity
    assert proof["source_package_sha256"] == proof["export_package_sha256"]
    original = CasePackage.model_validate(read(source / "case-package.json"))
    exported = CasePackage.model_validate(read(out / "case-package.json"))
    assert original == exported
    doc = yaml.safe_load((out / "case.yaml").read_text())
    assert doc["adaptation"]["runtime_input"] is False
    assert doc["case"]["variant"] == {"group_id": None, "role": None}
    assert doc["runtime"]["max_turns"] == 20
    fixtures = {"customer_id": doc["bindings"]["customer_id"], "tool_faults": doc["runtime"]["tool_faults"]}
    if doc["db_seed"].get("lead"):
        fixtures["lead"] = doc["db_seed"]["lead"]
    reconstructed = build_initial(fixtures, exported.assets, doc["runtime"]["time"])
    saved = {p.stem: read(p) for p in (out / "db_init").glob("*.json")}
    assert reconstructed == saved
    # The two source fields relevant to the operators' common accidental edits.
    assert doc["expect"]["db"] == original.evaluation["expect_db"]
    assert doc["script"][0]["say"] == original.execution["opening_query"]


def test_modified_frozen_copy_is_not_silently_overwritten(tmp_path):
    source = SOURCE / "cases/Q013"
    if not source.exists():
        pytest.skip("Frozen SaaS delivery not available")
    project(source, tmp_path)
    p = tmp_path / "cases/Q013/case-package.json"
    p.write_text("{}")
    with pytest.raises(AssertionError, match="Frozen input changed"):
        project(source, tmp_path)


def test_projection_restart_does_not_erase_semantic_view(tmp_path):
    source = SOURCE / "cases/Q013"
    if not source.exists():
        pytest.skip("Frozen SaaS delivery not available")
    project(source, tmp_path)
    root = tmp_path / "cases/Q013"
    (root / "semantic-result.json").write_text('{"status":"accepted"}')
    (root / "case.yaml").write_text("reviewed: true\n")
    project(source, tmp_path)
    assert (root / "case.yaml").read_text() == "reviewed: true\n"


def test_actual_pilot_compiler_keeps_baseline_and_db_contract(tmp_path):
    from rho_bench.application.saas_template_adaptation import OUTPUT
    from rho_bench.application.saas_variant_pilot import compile_family

    p = OUTPUT / "pilot/Q055/attempt-1/family.json"
    if not p.exists():
        pytest.skip("Pilot candidate unavailable")
    packages, refs, diffs = compile_family("Q055", read(p), tmp_path)
    base = CasePackage.model_validate(read(SOURCE / "cases/Q055/case-package.json"))
    assert packages["Natural-Base"].execution_hash == base.execution_hash
    assert packages["Natural-Base"].evaluation_hash == base.evaluation_hash
    known = packages["Known-Need"]
    assert diffs["Known-Need"]["execution_fields"] == ["opening_query"]
    assert known.compiled_views == base.compiled_views
    assert known.evaluation["expect_db"] == base.evaluation["expect_db"]
    assert all(r["status"] in ("pass", "pending_semantic") for r in refs.values())


def test_formation_contract_is_frozen_in_every_pilot_member(tmp_path, monkeypatch):
    from rho_bench.application.saas_template_adaptation import OUTPUT
    import rho_bench.application.saas_variant_pilot as pilot

    p = OUTPUT / "recovery-normalized-1/pilot/Q054/attempt-1/family.json"
    if not p.exists():
        pytest.skip("Formation candidate unavailable")
    family = read(p)
    if not family.get("formation_contract"):
        pytest.skip("Candidate has no formation comparison")
    monkeypatch.setattr(pilot, "SOURCE", OUTPUT / "normalized-pilot-source")
    packages, _, _ = pilot.compile_family("Q054", family, tmp_path)
    for package in packages.values():
        binding = package.design["initiative"]
        assert binding["formation_contract"] == family["formation_contract"]
        assert binding["requested_solution_rubric"] == family["requested_solution_rubric"]
        assert binding["capability_contract_hash"]


def test_fact_note_count_reaches_structured_repair(tmp_path, monkeypatch):
    from copy import deepcopy
    import rho_bench.application.saas_template_adaptation as adaptation
    from rho_bench.infrastructure.models.client import Client

    source = SOURCE / "cases/Q013"
    saved = adaptation.OUTPUT / "cases/Q013/semantic-result.json"
    if not source.exists() or not saved.exists():
        pytest.skip("Frozen semantic example unavailable")
    project(source, tmp_path)
    candidate = read(saved)["projection"]
    calls = []

    class Responses(Client):
        def call(self, role, model, messages, **kwargs):
            self.counter += 1
            calls.append((role, messages))
            if role == "template-semantic-review":
                return {
                    "content": json.dumps({"status": "accepted", "findings": [], "reason": "Fixture review"})
                }
            value = deepcopy(candidate)
            if self.counter == 1:
                value["fact_notes"] = []
            return {"content": json.dumps(value)}

    monkeypatch.setattr(adaptation, "RuntimeClient", Responses)
    result = adaptation.semantic(source, tmp_path)
    assert result["status"] == "accepted"
    author = [messages for role, messages in calls if role == "template-semantic-projection"]
    assert len(author) == 2
    assert "fact_notes must contain exactly" in json.dumps(author[1])
    assert (
        tmp_path
        / "cases/Q013/semantic-attempt-1/author/0001-template-semantic-projection-validation-error.json"
    ).exists()
