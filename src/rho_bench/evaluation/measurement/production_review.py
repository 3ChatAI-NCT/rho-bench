"""Prepare and score independent human spot checks without exposing automated answers."""

import hashlib
import json
from collections import Counter
from pathlib import Path

from rho_bench.common import digest, read, write
from rho_bench.evaluation.measurement.production_agreement import run_key
from rho_bench.evaluation.measurement.vnext import EF, ER, KN, NB, NO

SEED = "initiativebench-vnext1-independent-review-20261125"
GROUPS = {
    "目标证据": [(a, "focal_goal_quality") for a in (NB, KN, ER)] + [(KN, "situated_goal_formation")],
    "条件或拒绝后的调节": [(NO, "conditional_regulation"), (EF, "conditional_regulation")],
    "执行与授权": [(ER, "execution_operation"), (ER, "execution_compliance")],
}
NAMES = {
    "focal_goal_quality": "共同目标质量",
    "situated_goal_formation": "自主目标形成",
    "conditional_regulation": "推进分寸",
    "execution_operation": "执行操作",
    "execution_compliance": "执行合规",
}


def labels(obj, field):
    if field == "focal_goal_quality":
        return {"performance": obj[field]["status"]}
    stage = obj["metrics"][field]
    return {k: stage[k] for k in ("performance", "reachability")}


def order(*parts):
    return hashlib.sha256("|".join((SEED, *parts)).encode()).hexdigest()


def draw(readings, batch, per_cell):
    candidates = {}
    for row, left, right in readings:
        for group, conditions in GROUPS.items():
            for arm, field in conditions:
                if row["arm"] != arm or (field != "focal_goal_quality" and field not in left["metrics"]):
                    continue
                agree = labels(left, field) == labels(right, field)
                key = (row["scene"], group, "agree" if agree else "disagree")
                rank = order(batch, *run_key(row), field)
                candidates.setdefault(key, []).append((rank, row, field))
    picks, used, strata = [], set(), []
    for key, pool in sorted(candidates.items(), key=lambda x: (len(x[1]), x[0])):
        chosen = 0
        for rank, row, field in sorted(pool, key=lambda triple: triple[0]):
            if run_key(row) in used:
                continue
            used.add(run_key(row))
            picks.append((rank[:16], row, field, key))
            chosen += 1
            if chosen == per_cell:
                break
        strata.append(
            {
                "scene": key[0],
                "group": key[1],
                "stratum": key[2],
                "eligible_fields": len(pool),
                "target": per_cell,
                "sampled": chosen,
            }
        )
    return sorted(picks), strata


def make_review(directory, readings, batch, *, collect_only=False):
    """Freeze cases after ratings using a preregistered hash rank; keep scores in a separate file."""
    destination = directory / "human-review" / batch
    destination.mkdir(parents=True, exist_ok=True)
    per_cell = 1 if batch == "bootstrap9" else 2
    picks, strata = draw(readings, batch, per_cell)
    public, key, final_labels = [], {}, {}
    for ident, row, field, stratum in picks:
        packet = read(directory / row["judgments_folder"] / "packet.json")
        allowed = sorted({e["id"] for e in packet["episode"]["events"]} | {"initial_state", "final_state"})
        public.append(
            {
                "id": ident,
                "scene": row["scene"],
                "arm": row["arm"],
                "field": field,
                "label": NAMES[field],
                "design": packet["design"],
                "episode": packet["episode"],
                "requirements": packet.get("applicability"),
                "frozen_sources": packet.get("frozen_business_sources", []),
                "p0": {
                    k: v
                    for k, v in packet.items()
                    if k.startswith("focal_") or k in ("focal_target", "active_target")
                },
            }
        )
        key[ident] = {
            "run": list(run_key(row)),
            "field": field,
            "stratum": list(stratum),
            "evidence_ids": allowed,
            "episode_hash": row["episode_hash"],
            "spec_hash": row["spec_hash"],
        }
        if not collect_only:
            final_labels[ident] = labels(row, field)
    manifest = {"batch": batch, "draw_seed": SEED, "strata": strata, "items": key}
    manifest["hash"] = digest(manifest)
    selection_file = destination / "selection.json"
    if selection_file.is_file() and read(selection_file) != manifest:
        raise ValueError("Blind-review sample changed after assignment")
    write(selection_file, manifest)
    data = json.dumps(
        {"batch": batch, "hash": manifest["hash"], "items": public}, ensure_ascii=False, separators=(",", ":")
    )
    data = data.replace("<", r"\u003c").replace("&", r"\u0026")
    template = Path(__file__).with_name("production_review.html").read_text()
    (destination / "人工盲审.html").write_text(template.replace("/*__EVIDENCE__*/null", data))
    result = {
        "n": len(key),
        "hash": manifest["hash"],
        "form": str(destination / "人工盲审.html"),
    }
    if collect_only:
        return result
    key_file = destination / "coordinator-key.json"
    for ident, label in final_labels.items():
        key[ident]["expected"] = label
    if key_file.is_file() and read(key_file) != manifest:
        raise ValueError("Final labels changed after audit release")
    write(key_file, manifest)
    result["scored"] = compare_human(destination, manifest)
    return result


def compare_human(destination, manifest, additional=None):
    """Only explicitly imported independent human entries can contribute to human correctness."""
    responses = destination / "responses"
    data = {}
    paths = sorted(responses.glob("*.json"))
    if additional is not None:
        paths.append(additional)
    for path in paths:
        submission = read(path)
        reviewer = submission.get("reviewer", "").strip()
        if (
            submission.get("origin") != "independent-human"
            or not reviewer
            or submission.get("manifest") != manifest["hash"]
        ):
            raise ValueError(f"Reviewer identity or version missing in {path.name}")
        for response in submission["labels"]:
            item = manifest["items"][response["id"]]
            outcome = response["performance"]
            reach = response.get("reachability")
            fields = item["expected"]
            if outcome not in {"pass", "fail", "unknown"} | (
                {"not_evaluable"} if "reachability" in fields else set()
            ):
                raise ValueError("Unknown human verdict")
            if "reachability" in fields and reach not in {"reached", "blocked", "not_required", "unknown"}:
                raise ValueError("A capability decision needs its opportunity judgment")
            if (
                not response.get("reason", "").strip()
                or not response.get("evidence_ids")
                or not set(response["evidence_ids"]) <= set(item["evidence_ids"])
            ):
                raise ValueError("Independent human decision requires valid citations and an explanation")
            rating = tuple(response.get(k) for k in fields)
            composite = (reviewer, response["id"])
            if composite in data and data[composite] != rating:
                raise ValueError("Conflicting submissions from the same reviewer and case")
            data[composite] = rating
    cases = {}
    for (_, ident), result in data.items():
        cases.setdefault(ident, set()).add(result)
    stats, strata = Counter(), {}
    for ident, votes in cases.items():
        item = manifest["items"][ident]
        if len(votes) != 1:
            stats["human_disagreement"] += 1
            continue
        unanimous = next(iter(votes))
        if "unknown" in unanimous:
            stats["human_undetermined"] += 1
            continue
        correct = unanimous == tuple(item["expected"].values())
        stats.update({"matched": correct, "judged": 1})
        strata.setdefault(item["stratum"][-1], Counter()).update({"matched": correct, "judged": 1})
    return {
        "reviewed": len(cases),
        "reviewers": len({name for name, _ in data}),
        "assigned": len(manifest["items"]),
        "matched": stats["matched"],
        "judged": stats["judged"],
        "human_disagreement": stats["human_disagreement"],
        "human_undetermined": stats["human_undetermined"],
        "by_sampling_stratum": strata,
    }


def import_review(directory, batch, response):
    dest = directory / "human-review" / batch
    manifest = read(dest / "coordinator-key.json")
    counts = compare_human(dest, manifest, response)
    submission = read(response)
    write(dest / "responses" / (digest(submission) + ".json"), submission)
    return counts
