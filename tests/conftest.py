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
