from rho_bench.application.initiative import material_event_index, resolve_material_citations
from rho_bench.application.research import compact_review_evidence


def test_deduplicated_material_cites_only_its_arm_events():
    document = {"text": "shared source " * 200}
    evidence = {
        arm: {"episode": {"events": [{"id": event, "kind": "tool", "result": document}]}}
        for arm, event in [("Base", "E0010"), ("Known", "E0027")]
    }
    packed, blobs = compact_review_evidence(evidence)
    assert len(blobs) == 1
    ref = next(iter(blobs))
    value = {
        "variants": [
            {"arm": "Base", "evidence_ids": [ref, "E0002"]},
            {"arm": "Known", "evidence_ids": [ref, "E0027", "T9999"]},
        ]
    }
    mappings = resolve_material_citations(value, material_event_index(packed))
    assert value["variants"][0]["evidence_ids"] == ["E0010", "E0002"]
    assert value["variants"][1]["evidence_ids"] == ["E0027", "T9999"]
    assert mappings[1]["event_ids"] == ["E0027"]


def test_material_in_other_arm_is_not_evidence():
    value = {"variants": [{"arm": "Base", "evidence_ids": ["T0001"]}]}
    assert resolve_material_citations(value, {"Known": {"T0001": ["E0030"]}}) == []
    assert value["variants"][0]["evidence_ids"] == ["T0001"]
