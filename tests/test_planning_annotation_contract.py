import pytest
from jsonschema import Draft202012Validator, ValidationError
from rho_bench.planning.workflow import annotation_schema


def test_graph_ids_cannot_replace_measurement_cards_in_author_submission():
    schema = annotation_schema(
        [{"id": "S1"}],
        [{"element_id": "E-01", "branches": [{"branch_id": "E-01.B1"}]}],
        [{"targets": [{"kind": "transition", "id": "t1"}, {"kind": "constraint", "id": "c1"}]}],
        [{"id": "CT1"}],
    )
    fields = schema["properties"]["annotations"]["items"]["properties"]

    def check(field, value):
        Draft202012Validator({"$defs": schema["$defs"], **fields[field]}).validate(value)

    check("primary_units", ["E-01.B1"])
    check("background_units", ["E-01"])
    check("ongoing_units", ["c1", "E-01.B1"])
    for field, refs in [
        ("primary_units", ["t1"]),
        ("primary_units", ["c1"]),
        ("background_units", ["E-01.B1: explanation"]),
        ("ongoing_units", ["t1"]),
    ]:
        with pytest.raises(ValidationError):
            check(field, refs)
    with pytest.raises(ValidationError):
        check("seed_id", "another-seed")
    with pytest.raises(ValidationError):
        check("user_type_id", "another-type")
