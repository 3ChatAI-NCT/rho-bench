import hashlib
import pytest

from rho_bench.common import write
from rho_bench.production.materials import SeedMaterials


def test_packet_preserves_original_blocks_and_rejects_false_quotes(tmp_path):
    path = tmp_path / "source.json"
    write(
        path,
        {
            "id": "doc-1",
            "blocks": [{"location": "line:2", "text": "Only with consent; exceptions require review."}],
        },
    )
    cards = [{"element_id": "E-1", "branches": [{"branch_id": "E-1.B1"}, {"branch_id": "E-1.B2"}]}]
    source = SeedMaterials(cards, [path])
    citation = {"document_id": "doc-1", "location": "line:2", "quote": "with consent"}
    seed = {"measurement": {"primary_units": ["E-1.B1", "E-1.B2"]}, "evidence": [citation, citation]}
    packet = source.for_seed(seed)
    assert len(packet["primary_cards"]) == len(packet["cited_source_blocks"]) == 1
    assert packet["cited_source_blocks"][0] == {
        "document_id": "doc-1",
        "location": "line:2",
        "text": "Only with consent; exceptions require review.",
        "snapshot_file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    packet["primary_cards"][0]["record"]["branches"].clear()
    assert len(cards[0]["branches"]) == 2
    seed["evidence"] = [{**citation, "quote": "consent is optional"}]
    with pytest.raises(ValueError, match="contiguous original text"):
        source.for_seed(seed)
    seed["evidence"] = [{**citation, "location": "line:999"}]
    with pytest.raises(KeyError):
        source.for_seed(seed)
