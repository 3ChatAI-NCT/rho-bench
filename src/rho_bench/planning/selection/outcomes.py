"""Select whole V4.1 Seed families from a hash-bound freeze, before case production."""

from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.production.seed_outcomes import FrozenOutcomeSeed, LABELS


def closest_families(profiles, count, target):
    """Exact integer allocation over distinct five-arm profiles. Minimize worst gap, then total gap."""
    if count < 1:
        raise ValueError("Family count must be positive")
    groups = defaultdict(list)
    for identity, profile in sorted(profiles.items()):
        groups[profile].append(identity)
    size = min(count, len(profiles))
    if size == len(profiles):
        return sorted(profiles)
    groups = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    remaining = [0] * (len(groups) + 1)
    for i in reversed(range(len(groups))):
        remaining[i] = remaining[i + 1] + len(groups[i][1])
    expected = [size * 5 * target[k] / 100 for k in LABELS]

    @lru_cache(None)
    def solve(i, needed, totals):
        if not needed:
            gaps = [abs(n - t) for n, t in zip(totals, expected)]
            return (max(gaps), sum(gaps)), ()
        profile, members = groups[i]
        best = None
        for take in range(max(0, needed - remaining[i + 1]), min(needed, len(members)) + 1):
            after = tuple(n + take * c for n, c in zip(totals, profile))
            score, tail = solve(i + 1, needed - take, after)
            if best is None or score < best[0]:
                best = score, (take, *tail)
        return best

    _, amounts = solve(0, size, (0,) * len(LABELS))
    return sorted(s for (_, members), take in zip(groups, amounts) for s in members[:take])


def select_frozen(batch, count, tolerance_pp=None):
    if count < 1 or (tolerance_pp is not None and not 0 <= tolerance_pp <= 100):
        raise ValueError("Expected positive family count and tolerance in [0,100]")
    catalog = read(batch / "seed-freeze.json")
    result = {}
    for scene, entry in catalog["scenes"].items():
        target = entry["targets"]
        if set(target) != set(LABELS) or min(target.values()) < 0 or sum(target.values()) != 100:
            raise ValueError("Invalid outcome mix for " + scene)
        profiles = {}
        for identity, ref in entry["families"].items():
            raw = read(batch / ref["path"])
            if digest(raw) != ref["hash"]:
                raise ValueError("Frozen Seed changed: " + identity)
            seed = FrozenOutcomeSeed.model_validate(raw)
            if seed.source_seed_id != identity or seed.outcome_review["policy_hash"] != entry["policy_hash"]:
                raise ValueError("Frozen Seed identity or scene policy mismatch: " + identity)
            counts = Counter(c.expected_primary_outcome.outcome for c in seed.family_design.conditions)
            profiles[identity] = tuple(counts[k] for k in LABELS)
        selected = closest_families(profiles, count, target)
        total = len(selected) * 5
        mix = {}
        for i, k in enumerate(LABELS):
            n = sum(profiles[s][i] for s in selected)
            gap = round(n * 100 / total - target[k], 5) if total else None
            mix[k] = dict(
                count=n,
                target_percent=target[k],
                delta_pp=gap,
                requested_target_count=count * 5 * target[k] / 100,
            )
        filled = len(selected) == count
        matched = bool(total) and all(abs(r["delta_pp"]) <= (tolerance_pp or 0) for r in mix.values())
        status = (
            "insufficient_families" if not filled else ("within_target" if matched else "distribution_gap")
        )
        result[scene] = dict(
            status=status,
            eligible=len(profiles),
            requested=count,
            missing_families=count - len(selected),
            selected_families=selected,
            selected_arms=total,
            distribution=mix,
        )
    plan = dict(freeze_hash=digest(catalog), tolerance_pp=tolerance_pp, scenes=result)
    write(batch / "seed-plans" / f"{digest(plan)}.json", plan)
    write(batch / "seed-selection.json", plan)
    return plan
