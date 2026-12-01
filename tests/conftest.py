from pathlib import Path

import pytest

from rho_bench.common import ROOT


def require(path):
    """Skip when scene data is absent. Scene materials ship separately from the code (see README, "Data")."""
    path = Path(path)
    full = path if path.is_absolute() else ROOT / path
    if not full.exists():
        pytest.skip(f'needs scene data at {full.relative_to(ROOT)}; download it first (README, "Data")')
    return path


@pytest.fixture(autouse=True)
def no_local_models_file(tmp_path, monkeypatch):
    """Tests never read a developer's ./models.json or ./.env, so local gateways and keys stay out of tests."""
    import rho_bench.infrastructure.models.client as transport

    monkeypatch.setenv("RHO_BENCH_MODELS", str(tmp_path / "no-models.json"))
    monkeypatch.setattr(transport, "ROOT", tmp_path)
