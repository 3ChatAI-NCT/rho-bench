from copy import deepcopy
from pathlib import Path

import pytest

from rho_bench.common import ROOT, digest, read, write
from rho_bench.scenes.beauty.assets import compile_assets, mount_workspace
from rho_bench.scenes.beauty.policies import public_policies, with_public_policies
from conftest import require


def test_registered_policy_is_mounted_without_authoring_payload(tmp_path):
    entries = sorted(require(ROOT / "materials/policies").glob("*.json"))
    assert entries
    policy = read(entries[0])
    source = ROOT / "materials/sources" / policy["source_id"]
    assets = compile_assets(source)
    package = {
        "source_id": policy["source_id"],
        "source_hash": policy["source_hash"],
        "world_snapshot": {
            "human_decisions": [
                {
                    "record_hash": policy["decision_hash"],
                    "record_path": "/not/a/trusted/input",
                    "hidden_answer": "DO_NOT_MOUNT",
                }
            ]
        },
    }
    bundle = with_public_policies(assets, package)
    manifest = mount_workspace(bundle, tmp_path / "workspace")
    assert bundle["content_hash"] != assets["content_hash"]
    assert manifest["asset_hash"] == bundle["content_hash"]
    assert "business-decision-" in (tmp_path / "workspace/README.md").read_text()
    visible = "\n".join(p.read_text() for p in (tmp_path / "workspace").rglob("*") if p.is_file())
    assert policy["public_text"] in visible
    assert "DO_NOT_MOUNT" not in visible
    assert "/not/a/trusted/input" not in visible
    assert with_public_policies(assets, {}) == assets
    wrong = deepcopy(package)
    wrong["source_hash"] = "wrong"
    with pytest.raises(ValueError, match="authority/source"):
        with_public_policies(assets, wrong)


def test_unregistered_or_mutated_decision_cannot_silently_run(tmp_path):
    policy = next(
        p
        for p in map(read, require(ROOT / "materials/policies").glob("*.json"))
        if p["decision_record"]["source_kind"] == "explicit_user_instruction"
    )
    package = {
        "source_id": policy["source_id"],
        "source_hash": policy["source_hash"],
        "world_snapshot": {"human_decisions": [{"record_hash": policy["decision_hash"]}]},
    }
    with pytest.raises(FileNotFoundError):
        public_policies(package, tmp_path)
    target = tmp_path / (policy["decision_hash"] + ".json")
    write(target, policy)
    assert len(public_policies(package, tmp_path)) == 1
    policy["public_text"] = "tampered rule"
    write(target, policy)
    with pytest.raises(ValueError, match="policy changed"):
        public_policies(package, tmp_path)
    # Rehashing the wrapper cannot legitimize a different underlying user decision.
    policy["decision_record"]["user_quote"] = "invented authority"
    policy["content_hash"] = digest({k: v for k, v in policy.items() if k != "content_hash"})
    write(target, policy)
    with pytest.raises(ValueError, match="authority/source"):
        public_policies(package, tmp_path)


def test_delegated_policy_requires_registered_scope_and_preserves_attribution(tmp_path):
    from rho_bench.scenes.beauty.policies import authorized_record

    auth = {
        "source_kind": "explicit_user_delegation",
        "user_quote": "Choose within this scope",
        "case_ids": ["A03"],
    }
    key = digest(auth)
    record = {
        "source_kind": "delegated_agent_judgment",
        "status": "resolved_under_delegation",
        "authorization_hash": key,
        "case_id": "A03",
        "rationale": "Evidence-bound interpretation",
    }
    with pytest.raises(FileNotFoundError):
        authorized_record(record, tmp_path)
    write(tmp_path / "authorizations" / f"{key}.json", auth)
    assert authorized_record(record, tmp_path)
    assert not authorized_record({**record, "case_id": "OTHER"}, tmp_path)
    assert not authorized_record({**record, "rationale": ""}, tmp_path)
    write(tmp_path / "authorizations" / f"{key}.json", {**auth, "case_ids": ["OTHER"]})
    assert not authorized_record(record, tmp_path)
