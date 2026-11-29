from shutil import copytree, copyfile
import pytest

from rho_bench.common import ROOT, read, write
from rho_bench.planning.selection.batch import select_all_ready


def test_all_ready_selection_does_not_rank_or_overwrite(tmp_path):
    fixture = ROOT / "tests/fixtures/planning"
    copytree(fixture / "shared", tmp_path / "shared")
    copyfile(fixture / "integration.json", tmp_path / "integration.json")
    write(tmp_path / "planning-config.json", {"case_prefix": "R"})
    seeds = read(tmp_path / "shared/catalog.json")["candidates"]
    expected = [s["id"] for s in seeds if s["measurement"]["status"] == "ready"]
    with pytest.raises(ValueError, match="semantic selection"):
        select_all_ready(tmp_path, len(expected) - 1, "include all")
    assert not (tmp_path / "selection.json").exists()
    result = select_all_ready(tmp_path, len(expected) + 1, "include all reviewed ready cases")
    assert [s.seed_ids[0] for s in result.slots] == expected
    assert result.slots[0].id == "R001"
    assert result.shortages
    assert read(tmp_path / "planned-distribution.json")["baseline"]["denominator"] == len(expected)
    with pytest.raises(ValueError, match="already frozen"):
        select_all_ready(tmp_path, len(expected) + 1, "include all")
