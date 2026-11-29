from itertools import combinations
import pytest

from rho_bench.planning.selection.outcomes import closest_families
from rho_bench.production.seed_outcomes import LABELS


@pytest.mark.parametrize("size", [1, 2, 3, 4])
def test_whole_family_optimum_against_exhaustive_search(size):
    profiles = {"a": (5, 0, 0, 0), "b": (0, 3, 2, 0), "c": (1, 1, 1, 2), "d": (1, 1, 1, 2), "e": (2, 0, 1, 2)}
    mix = dict(zip(LABELS, (40, 15, 35, 10)))

    def score(ids):
        gaps = [
            abs(sum(profiles[i][j] for i in ids) - size * 5 * p / 100) for j, p in enumerate(mix.values())
        ]
        return max(gaps), sum(gaps)

    chosen = closest_families(profiles, size, mix)
    assert len(set(chosen)) == size
    assert score(chosen) == min(score(ids) for ids in combinations(profiles, size))


def test_short_pool_returns_only_available_families():
    assert closest_families({"a": (0, 0, 5, 0)}, 50, {}) == ["a"]
