"""Restore a canonical design with the original arm's fixed execution identity."""

from rho_bench.common import read
from .design import materialize

FIXED = ("seed_id", "opening_query", "business_time", "initial_environment", "runtime_entry")


def restore_case(source, arm, design=None):
    original = read(source / arm / "derived-case.json")
    stored = read(source / arm / "canonical-design.json")
    fixed = {field: original[field] for field in FIXED if field in original}
    baseline, _ = materialize(stored, fixed)
    if baseline != original:
        raise ValueError("Original CaseSpec differs from canonical rules and frozen arm fields")
    case, mapping = materialize(design if design is not None else stored, fixed)
    return case, mapping
