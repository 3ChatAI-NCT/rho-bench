"""Current workspace locations and identifier validation."""

from rho_bench.common import ROOT

BATCHES = ROOT / "artifacts/batches"
SOURCES = ROOT / "materials/sources"
WEB = ROOT / "web"


def safe_id(value):
    if (
        not value
        or len(value) > 160
        or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_." for c in value)
        or value in {".", ".."}
    ):
        raise ValueError("Invalid object ID")
    return value
