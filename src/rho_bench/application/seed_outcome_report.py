"""Seed-only gap accounting. Every selected arm stays in the denominator."""

import csv
from collections import Counter, defaultdict
from pathlib import Path

import yaml
from rho_bench.common import digest, read, write
from rho_bench.production.five_condition_seed import ALL_ARMS
from rho_bench.production.seed_outcomes import Assessment, LABELS, freeze_seed, check_seed_batch


def scene_targets(source, scene):
    pattern = "*场景基础信息.yaml" if scene != "coding" else "参数与主数据表.yaml"
    (path,) = [
        p
        for p in source.rglob(pattern)
        if scene in p.relative_to(source).parts[0].lower() and "题干素材" in str(p)
    ]
    config = yaml.safe_load(path.read_text())
    mix = config["conversion"]["outcome_mix"] if scene == "coding" else config["结果类别配比"]
    targets = {k: float(mix[k].rstrip("%")) for k in LABELS}
    if sum(targets.values()) != 100:
        raise ValueError(f"Invalid scene distribution in {path}")
    return targets, str(path)


def report(manifests, out, tolerance_pp=None):
    rows = []
    frozen = defaultdict(list)
    release = {}
    targets = {}
    integrity_issues = {}
    seen = set()
    for manifest in manifests:
        source = manifest.parent / "sources"
        for family in read(manifest)["families"]:
            scene, identity = family["scene"], family["family"]
            if (scene, identity) in seen:
                raise ValueError("Duplicate family " + identity)
            seen.add((scene, identity))
            if scene not in targets:
                targets[scene] = scene_targets(source, scene)
            seed = read(family["source_seed"])
            if seed["source_seed_id"] != identity:
                raise ValueError("Manifest and Seed identity differ: " + identity)
            folder = out / scene / identity
            policy = source / (scene + "-db") / "outcome_policy.yaml"
            provenance = dict(
                seed_hash=digest(seed), policy_hash=digest(policy.read_text()), policy=str(policy)
            )
            if scene not in release:
                release[scene] = dict(
                    targets=targets[scene][0],
                    target_source=targets[scene][1],
                    policy_hash=provenance["policy_hash"],
                    families={},
                )
            if release[scene]["policy_hash"] != provenance["policy_hash"]:
                raise ValueError("Mixed policies in scene " + scene)
            reviews = []
            for role in ("author", "blind-review"):
                result = read(folder / (role + ".json"))
                if any(result[k] != provenance[k] for k in ("seed_hash", "policy_hash")):
                    raise ValueError("Stale review " + identity)
                review = Assessment(arms=result["arms"])
                reviews.append({r.arm: r.model_dump() for r in review.arms})
            agreed = []
            for arm in ALL_ARMS:
                a, b = [r[arm] for r in reviews]
                outcome = a["outcome"] if a["outcome"] == b["outcome"] else None
                status = (
                    "一致归类"
                    if outcome
                    else ("依据不足" if a["outcome"] == b["outcome"] else "两次判读有分歧")
                )
                agreed.append(dict(a, outcome=outcome))
                rows.append(
                    dict(
                        scene=scene,
                        family=identity,
                        arm=arm,
                        status=status,
                        outcome=outcome,
                        author=a["outcome"],
                        reviewer=b["outcome"],
                        seed_quote=a["seed_quote"],
                        basis=a["basis"],
                        review_quote=b["seed_quote"],
                        review_basis=b["basis"],
                        source_seed=family["source_seed"],
                    )
                )
            if all(r["outcome"] for r in agreed):
                path = folder / "frozen-seed.json"
                try:
                    checked = freeze_seed(seed, agreed, provenance)
                except ValueError as exc:
                    integrity_issues[identity] = [str(exc)]
                    continue
                write(path, checked)
                frozen[scene].append(str(path))
                # Immutable content-addressed copy keeps earlier selections reproducible.
                key = digest(checked)
                blob = out / "seed-objects" / f"{key}.json"
                write(blob, checked)
                release[scene]["families"][identity] = dict(hash=key, path=str(blob.relative_to(out)))
    with (out / "arms.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary = {}
    for scene, (mix, source_path) in targets.items():
        cohort = [r for r in rows if r["scene"] == scene]
        counts = Counter(r["outcome"] for r in cohort)
        status = Counter(r["status"] for r in cohort)
        n = len(cohort)
        summary[scene] = dict(
            total=n,
            status=status,
            families=len(cohort) // 5,
            frozen_families=len(frozen[scene]),
            target_source=source_path,
            categories={
                k: dict(
                    count=counts[k],
                    percent=100 * counts[k] / n,
                    target_percent=p,
                    delta_pp=round(100 * counts[k] / n - p, 2),
                )
                for k, p in mix.items()
            },
            by_arm={
                arm: dict(Counter(r["outcome"] or r["status"] for r in cohort if r["arm"] == arm))
                for arm in ALL_ARMS
            },
        )
        if tolerance_pp is not None:
            gate = check_seed_batch((read(p) for p in frozen[scene]), mix, tolerance_pp)
            gate["all_selected_families_frozen"] = len(frozen[scene]) * 5 == n
            gate["accepted"] = gate["accepted"] and gate["all_selected_families_frozen"]
            summary[scene]["batch_gate"] = gate
    write(out / "integrity-issues.json", integrity_issues)
    write(out / "summary.json", summary)
    write(out / "frozen-seeds.json", dict(frozen))
    catalog = dict(version="v4.1", scenes=release)
    write(out / "seed-catalogs" / f"{digest(catalog)}.json", catalog)
    write(out / "seed-freeze.json", catalog)
    return summary
