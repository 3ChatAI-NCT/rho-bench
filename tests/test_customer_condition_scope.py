from copy import deepcopy
import pytest
from rho_bench.common import digest
from rho_bench.runtime.visibility.condition_scope import bind_primary_scope, PRIMARY_ARMS


def inputs():
    seed = {
        "source_seed_id": "X",
        "family_design": {"conditions": [{"arm": a, "opening": a + " opening"} for a in PRIMARY_ARMS]},
    }
    spec = {"seed_id": "FIVE-X", "opening_query": "Natural-Base opening"}
    scope = {
        "seed": seed,
        "seed_hash": digest(seed),
        "source_candidate_hash": digest(spec),
        "active_arms": PRIMARY_ARMS,
    }
    return spec, scope, [a + " opening" for a in PRIMARY_ARMS]


def test_scope_cannot_guess_identity_from_same_opening():
    spec, scope, openings = inputs()
    bound = bind_primary_scope(spec, scope, openings)
    assert bound["active_arms"] == PRIMARY_ARMS
    assert "seed" not in bound  # Complete Seed/SOP is not sent to the customer compiler.
    wrong = deepcopy(scope)
    wrong["active_arms"] = ["No-Opportunity"]
    with pytest.raises(ValueError, match="shared primary"):
        bind_primary_scope(spec, wrong, openings)
    with pytest.raises(ValueError, match="opening binding"):
        bind_primary_scope(spec, scope, list(reversed(openings)))


def test_scope_rejects_changed_source_even_when_opening_matches():
    spec, scope, openings = inputs()
    wrong = deepcopy(scope)
    wrong["seed"]["source_seed_id"] = "Y"
    with pytest.raises(ValueError, match="hash mismatch"):
        bind_primary_scope(spec, wrong, openings)
    wrongspec = {**spec, "customer_facts": ["new fact"]}
    with pytest.raises(ValueError, match="hash mismatch"):
        bind_primary_scope(wrongspec, scope, openings)
