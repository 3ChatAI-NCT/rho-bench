from copy import deepcopy
import pytest
from rho_bench.planning.blueprint.measurement import (
    validate_bindings,
    assemble_world,
    validate_annotations,
    distribution,
    validate_primary_checks,
)

CARDS = [
    {"element_id": "E-P1", "type": "原则"},
    {"element_id": "E-1", "type": "规则", "branches": [{"branch_id": "E-1.B1"}]},
]
WORLD = {"transitions": [{"id": "T1"}], "constraints": [{"id": "C1"}], "relations": []}


def bindings():
    return [
        {
            "unit_id": u,
            "card_id": c,
            "targets": [{"kind": "transition", "id": "T1"}],
            "condition": "客户主动咨询",
            "responsibility": "回应问题",
            "scope": "本会话",
            "explanation": "来源规定该职责",
            "disposition": "existing",
            "extension": None,
        }
        for u, c in [("E-P1", "E-P1"), ("E-1.B1", "E-1")]
    ]


def annotation():
    return {
        "seed_id": "S1",
        "primary_units": ["E-1.B1"],
        "background_units": ["E-P1"],
        "ongoing_units": [],
        "primary_type": "规则执行",
        "user_type_id": "knowledge",
        "expected_result_label": "正确不转化",
        "expected_result_description": "只咨询用法，无购买需求；应准确回应后结束。",
        "status": "ready",
    }


def test_mapping_inventory_and_type_are_checked():
    rows = bindings()
    assert validate_bindings(rows, CARDS, WORLD)["inventory"] == 2
    with pytest.raises(ValueError, match="inventory"):
        validate_bindings(rows[:1], CARDS, WORLD)
    rows[0]["targets"][0]["kind"] = "constraint"
    with pytest.raises(ValueError, match="Unknown graph"):
        validate_bindings(rows, CARDS, WORLD)


def test_missing_expression_becomes_explicit_extension_not_existing_claim():
    rows = bindings()
    rows[0]["extension"] = {"kind": "obligation", "scope": "本会话"}
    with pytest.raises(ValueError, match="Extension"):
        validate_bindings(rows, CARDS, WORLD)
    rows[0]["disposition"] = "extended"
    validate_bindings(rows, CARDS, WORLD)
    new = assemble_world(WORLD, rows, "frozen-source")
    assert new["semantic_extensions"][0]["unit_id"] == "E-P1"
    assert "measurement_bindings" not in WORLD


def test_ready_seed_cannot_use_unknown_or_unresolved_business():
    s = [{"id": "S1", "kind": "conditional_seed"}]
    a = annotation()
    b = bindings()
    validate_annotations([a], s, CARDS, b, [{"id": "knowledge"}])
    b[1]["disposition"] = "unresolved"
    with pytest.raises(ValueError, match="unresolved"):
        validate_annotations([a], s, CARDS, b, [{"id": "knowledge"}])
    a["status"] = "pending"
    validate_annotations([a], s, CARDS, b, [{"id": "knowledge"}])
    with pytest.raises(ValueError, match="pending"):
        distribution(["S1"], [a], s)


def test_result_description_survives_selection_and_does_not_double_count():
    a = annotation()
    before = deepcopy(a)
    d = distribution(["S1"], [a], [{"id": "S1", "kind": "conditional_seed"}])
    assert d["denominator"] == 1 and d["counts"]["expected_result"] == {"正确不转化": 1}
    assert a == before
    with pytest.raises(ValueError, match="Duplicate"):
        distribution(["S1", "S1"], [a], [{"id": "S1"}])


def test_principle_primary_has_no_fabricated_branch_but_rule_must_match():
    business = {
        "elements": [{"id": "E-P1"}, {"id": "E-1"}],
        "branches": [{"id": "E-1.B1", "element_ids": ["E-1"]}],
    }
    rubric = [
        {"id": "R1", "element_ids": ["E-P1"], "branch_ids": []},
        {"id": "R2", "element_ids": ["E-1"], "branch_ids": ["E-1.B1"]},
    ]
    validate_primary_checks(
        rubric,
        [{"element_id": "E-P1", "branch_id": None}, {"element_id": "E-1", "branch_id": "E-1.B1"}],
        business,
    )
    rubric[1]["element_ids"] = ["E-P1"]
    with pytest.raises(ValueError, match="owned"):
        validate_primary_checks(rubric, [], business)


def test_card_level_and_world_constraint_references_do_not_invent_branch_coverage():
    a = annotation()
    a["primary_units"] = ["E-1"]
    a["ongoing_units"] = ["C1"]
    b = bindings()
    b[0]["targets"].append({"kind": "constraint", "id": "C1"})
    result = validate_annotations([a], [{"id": "S1"}], CARDS, b, [{"id": "knowledge"}])
    assert result["ready"] == 1 and a["primary_units"] == ["E-1"]
    a["primary_units"] = ["C1"]
    a["background_units"] = ["absent"]
    with pytest.raises(ValueError) as error:
        validate_annotations([a], [{"id": "S1"}], CARDS, b, [{"id": "knowledge"}])
    assert "primary_units" in str(error.value) and "background_units" in str(error.value)
