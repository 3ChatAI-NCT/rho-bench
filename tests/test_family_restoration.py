from copy import deepcopy
import pytest
from rho_bench.common import write
from rho_bench.production.family.design import materialize
from rho_bench.production.family.restoration import restore_case


def test_restore_preserves_each_arms_id_opening_and_environment(tmp_path):
    design = {
        "skeleton": {"seed_id": "F-Natural-Base", "opening_query": "base", "initial_environment": {"x": 1}},
        "fields": ["customer_facts"],
        "binding_order": ["f"],
        "rules": {"r": {"id": "r", "bindings": [{"key": "f", "field": "customer_facts", "value": "fact"}]}},
    }
    for arm in ("Natural-Base", "Known-Need", "Explicit-Request", "No-Opportunity", "Explicit-Refusal"):
        fixed = {"seed_id": "F-" + arm, "opening_query": arm, "initial_environment": {"arm": arm}}
        original, _ = materialize(design, fixed)
        write(tmp_path / arm / "canonical-design.json", design)
        write(tmp_path / arm / "derived-case.json", original)
        case, _ = restore_case(tmp_path, arm)
        assert case == original
        changed = deepcopy(design)
        changed["rules"]["r"]["bindings"][0]["value"] = "fixed fact"
        repaired, _ = restore_case(tmp_path, arm, changed)
        assert repaired == {**original, "customer_facts": ["fixed fact"]}


def test_restore_rejects_source_case_drift(tmp_path):
    design = {"skeleton": {"seed_id": "base"}, "fields": [], "binding_order": [], "rules": {}}
    write(tmp_path / "A/canonical-design.json", design)
    write(tmp_path / "A/derived-case.json", {"seed_id": "A", "unexpected": "new meaning"})
    with pytest.raises(ValueError, match="differs"):
        restore_case(tmp_path, "A")
