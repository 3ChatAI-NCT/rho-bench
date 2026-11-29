"""Integrity and recovery checks; model quality is exercised by the separate live Demo."""

import zipfile
from types import SimpleNamespace

import pytest

from rho_bench.common import read, write
from rho_bench.planning.materials.sources import (
    citation_text,
    document,
    import_sources,
    load_sources,
    validate_citations,
)


def source_fixture(tmp_path):
    raw = tmp_path / "business.md"
    raw.write_text("# 订单确认\n需要客户确认商品和地址后才能建单。\n")
    return import_sources(
        {
            "scene_id": "DEMO",
            "title": "test",
            "revision": "1",
            "inputs": [{"id": "business", "path": str(raw), "kind": "business"}],
        },
        tmp_path / "sources",
    )


def test_sources_immutable_and_located(tmp_path):
    source = source_fixture(tmp_path)
    root = tmp_path / "sources"
    row = document(source["id"], source["documents"][0]["id"], root)
    evidence = {"document_id": row["id"], "location": "line:2", "quote": "客户确认商品和地址"}
    validate_citations(evidence, [row])
    validate_citations(
        {
            "document_id": row["id"],
            "location": "line:1-2",
            "quote": "# 订单确认\n需要客户确认商品和地址后才能建单。",
        },
        [row],
    )
    with pytest.raises(ValueError, match="Evidence not found"):
        validate_citations({**evidence, "location": "line:1-300000000"}, [row])
    with pytest.raises(ValueError, match="Evidence not found"):
        validate_citations({**evidence, "location": "line:1"}, [row])
    original = root / source["id"] / row["original"]
    original.write_text("changed")
    with pytest.raises(ValueError, match="Original source changed"):
        load_sources(source["id"], root, verify=True)


def test_archive_path_rejected(tmp_path):
    source = tmp_path / "bad.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("../outside.md", "bad")
    with pytest.raises(ValueError, match="Unsafe archive path"):
        import_sources(
            {
                "scene_id": "DEMO",
                "title": "test",
                "revision": "1",
                "inputs": [{"id": "a", "path": str(source), "kind": "business"}],
            },
            tmp_path / "sources",
        )
    assert not (tmp_path / "outside.md").exists()


def test_table_ranges_require_every_original_row_and_one_table():
    docs = [
        {
            "id": "d",
            "blocks": [
                {"location": "block:11/row:2", "text": "确认商品"},
                {"location": "block:11/row:3", "text": "确认地址"},
                {"location": "block:11/row:5", "text": "创建订单"},
            ],
        }
    ]
    assert citation_text({"document_id": "d", "location": "block:11/row:2-3"}, docs) == "确认商品\n确认地址"
    for location in ("block:11/row:2-5", "block:11-12/row:2-3", "block:11/row:2-30000000"):
        assert citation_text({"document_id": "d", "location": location}, docs) == ""
