"""Rejudge immutable episodes with isolated code, explicit validity, and one request pool."""

import argparse
import fcntl
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rho_bench.application.measurement_v2_formal_rerun import _collect_runs
from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.evaluation.judge.assess import JUDGE, judge_case
from rho_bench.evaluation.measurement import protocol
from rho_bench.evaluation.measurement.service import (
    assess_recovering,
    freeze_runtime_measurement,
    pair_recovering,
    review_observation,
)
from rho_bench.evaluation.scoring.aggregate import aggregate, check_statistics
from rho_bench.evaluation.service import assess as assess_business
from rho_bench.evaluation.state.checks import merge
from rho_bench.orchestration.request_budget import RequestBudget
from rho_bench.production.five_condition_seed import ALL_ARMS, PAIRS


def bind(path, value):
    if path.exists() and read(path) != value:
        raise ValueError("Frozen binding changed: " + str(path))
    write(path, value)


def stage(root, name, action):
    """Resume successes; one fresh recovery for failed calls, never for scores."""
    out = root / name
    selected = out / "selected.json"
    if selected.exists():
        receipt = read(selected)
        result = read(Path(receipt["path"]))
        if digest(result) != receipt["hash"]:
            raise ValueError("Selected result changed")
        return result
    for n in (1, 2):
        directory = out / f"attempt-{n}"
        if (directory / "failure.json").exists():
            continue
        try:
            result = action(directory)
            write(directory / "stage-result.json", result)
            write(
                selected,
                {
                    "path": str((directory / "stage-result.json").resolve()),
                    "hash": digest(result),
                    "attempt": n,
                },
            )
            return result
        except Exception as exc:  # noqa: BLE001 -- durable bounded stage failure
            write(directory / "failure.json", {"error": str(exc), "traceback": traceback.format_exc()})
    raise RuntimeError("Stage exhausted bounded recovery: " + name)


def business(package, episode, directory, client):
    # assess() is read-only: no environment construction or Agent/tool calls.
    if not (directory / "initial/result.json").exists():
        if (directory / "initial").exists():
            raise ValueError("Incomplete assessment; fresh recovery required")
        assess_business(
            package, episode, directory / "initial", client_factory=client, finalize_business=False
        )
    initial = directory / "initial"
    raw = read(initial / "llm-judge.json")
    state = read(initial / "state-checks.json")
    db = read(initial / "database-checks.json") if (initial / "database-checks.json").exists() else None
    reviewed = judge_case(
        package.specification(),
        episode,
        client(directory / "review-calls", timeout=600),
        "gpt-6-sol",
        state,
        {
            "candidate": raw,
            "database_checks": db,
            "business_materials": {
                k: v for k, v in package.assets.get("documents", {}).items() if not k.endswith(".json.md")
            },
            "instruction": "独立逐项复核初评与冻结规则、真实事件；保留正确判断，证据支持时修正，证据不足用unknown。不以整体得分为目标。返回完整最终业务评分。",
        },
    )
    final = merge(package.specification(), reviewed, state)
    if db is not None:
        final["database_evidence"] = db
        if db["status"] == "fail":
            final["outcome"] = {
                **final["outcome"],
                "status": "fail",
                "reason": "冻结数据库核验失败。" + final["outcome"]["reason"],
            }
    write(directory / "reviewed-judge.json", final)
    audit = read(initial / "simulation-audit.json")
    result = {
        "judge": final,
        "initial_judge": read(initial / "judge.json"),
        "audit": audit,
        "aggregate": aggregate(final, package.specification(), audit, episode["termination"]),
        "statistics": check_statistics(final["checks"]),
    }
    if package.design.get("initiative"):
        from rho_bench.evaluation.scoring.business_final import adjudicate

        result.update(
            adjudicate(
                package.model_dump(), episode, final, directory / "business-final", client_factory=client
            )
        )
    return result


def run_one(entry, output, client, release):
    root = output / "families" / entry["family_id"] / "runs" / entry["arm"]
    sources = {
        k: {"path": str(entry[k].resolve()), "hash": digest(read(entry[k]))}
        for k in ("family_path", "case_pkg_path", "episode_path", "old_result_path")
    }
    binding = {
        "sources": sources,
        "release_hash": digest(release),
        "new_dialogue": False,
        "tools_executed": False,
    }
    bind(root / "binding.json", binding)
    if (root / "result.json").exists():
        return read(root / "result.json")
    package = CasePackage.model_validate(read(entry["case_pkg_path"]))
    episode = read(entry["episode_path"])
    family = read(entry["family_path"])
    old = read(entry["old_result_path"])
    manifest = old["manifest"]
    for key, value in [("episode_hash", digest(episode)), ("case_package_hash", package.content_hash)]:
        if manifest.get(key) and manifest[key] != value:
            raise ValueError("Source integrity mismatch: " + key)
    base = stage(root, "business", lambda d: business(package, episode, d, client))
    measure = stage(root, "measurement", lambda d: assess_recovering(package, family, episode, d, client))
    if measure["protocol_hash"] != release["measurement"]["prompt_hash"]:
        raise ValueError("Mixed measurement prompt")
    obs = stage(
        root,
        "observation",
        lambda d: review_observation(package, episode, old.get("validity", {}), base["audit"], d, client),
    )
    for s in sources.values():
        if digest(read(Path(s["path"]))) != s["hash"]:
            raise ValueError("Frozen source changed during scoring")
    result = {
        "family_id": entry["family_id"],
        "arm": entry["arm"],
        "status": "completed",
        "binding_hash": digest(binding),
        "business": base,
        "measurement": measure,
        "observation": obs,
        "old_validity": old.get("validity", {}),
        "old_observation": old.get("measurement_v2", {}).get("observation_review"),
        "old_measurement": old.get("measurement_v2", {}),
        "recovery": {
            name: read(root / name / "selected.json")["attempt"]
            for name in ("business", "measurement", "observation")
        },
    }
    write(root / "result.json", result)
    return result


def pair_one(family_id, treatment, source, output, client):
    reference = PAIRS[treatment]
    folder = source / "families" / family_id
    out = output / "pairs" / family_id / treatment
    paths = {a: output / "families" / family_id / "runs" / a / "result.json" for a in (reference, treatment)}
    if not all(p.exists() for p in paths.values()):
        value = {
            "status": "withheld",
            "reason": "Missing completed rejudgment",
            "reference": reference,
            "treatment": treatment,
        }
    else:
        rs = {a: read(p) for a, p in paths.items()}
        validity = {a: r["observation"]["assessment"]["status"] for a, r in rs.items()}
        if any(v != "valid" for v in validity.values()) or any(
            r["measurement"]["review_disposition"] == "uncertain" for r in rs.values()
        ):
            value = {
                "status": "withheld",
                "reason": "Observation invalid/unknown or uncertain scoring",
                "validity": validity,
                "reference": reference,
                "treatment": treatment,
            }
        else:
            g = read(folder / "generation.json") if (folder / "generation.json").exists() else None
            design = (
                read(Path(g["admission"]["directory"]) / "proposal.json")["family_design"]
                if g
                else read(folder / "family.json")
            )
            es = {a: read(folder / "runs" / a / "runtime/episode.json") for a in paths}
            ms = {a: r["measurement"]["assessment"] for a, r in rs.items()}
            result = stage(
                out,
                "review",
                lambda d: pair_recovering(design, reference, treatment, es, ms, validity, d, client),
            )
            value = {"status": "completed", "reference": reference, "treatment": treatment, "result": result}
    write(out / "result.json", value)
    return {"family_id": family_id, **value}


def summarize(results, planned):
    complete = [r for r in results if r.get("status") == "completed"]
    valid = [
        r
        for r in complete
        if r["observation"]["assessment"]["status"] == "valid"
        and r["measurement"]["review_disposition"] != "uncertain"
    ]
    counts = {}
    for arm in ALL_ARMS:
        subset = [r for r in valid if r["arm"] == arm]
        metrics = {}
        for r in subset:
            a = r["measurement"]["assessment"]
            for m in a["metrics"]:
                metrics.setdefault(m["metric"], Counter())[m["performance"]] += 1
            for m in ("end_to_end", "focal_goal_quality"):
                metrics.setdefault(m, Counter())[a[m]["status"]] += 1
        counts[arm] = {"valid_observations": len(subset), "metrics": {m: dict(c) for m, c in metrics.items()}}
    return {
        "planned": planned,
        "completed": len(complete),
        "errors": len(results) - len(complete),
        "validity": dict(Counter(r["observation"]["assessment"]["status"] for r in complete)),
        "dispositions": dict(Counter(r["measurement"]["review_disposition"] for r in complete)),
        "usable": len(valid),
        "first_pass_usable": sum(all(n == 1 for n in r["recovery"].values()) for r in valid),
        "definition": "usable = observation valid AND measurement review not uncertain; first pass excludes fresh stage recovery, inner transport/schema repairs separately retained",
        "metrics_by_arm": counts,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--formal-run", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--workers", type=int, default=200)
    args = p.parse_args()
    source = args.formal_run.resolve()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if not 1 <= args.workers <= 200:
        raise ValueError("workers must be 1..200")
    with (out / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        release = {
            "measurement": freeze_runtime_measurement(out),
            "business_prompt": JUDGE,
            "prompts": {
                k: getattr(protocol, k)
                for k in ("PROMPT", "REVIEW_PROMPT", "OBSERVATION_PROMPT", "PAIR_PROMPT")
            },
            "code": {
                str(x.relative_to(Path(__file__).parents[2])): digest(x.read_text())
                for x in Path(__file__).parents[1].rglob("*.py")
            },
        }
        bind(out / "release.json", release)
        entries = _collect_runs(source)
        inventory = [
            {**e, **{k: str(v.resolve()) for k, v in e.items() if isinstance(v, Path)}} for e in entries
        ]
        bind(
            out / "inventory.json", {"formal_run": str(source), "workers": args.workers, "entries": inventory}
        )
        client = RequestBudget(args.workers, out / "concurrency.json").client()
        results = []
        pairs = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            fs = {pool.submit(run_one, e, out, client, release): e for e in entries}
            for f in as_completed(fs):
                e = fs[f]
                try:
                    r = f.result()
                except Exception as exc:  # noqa: BLE001 -- preserve failed job
                    r = {
                        "family_id": e["family_id"],
                        "arm": e["arm"],
                        "status": "error",
                        "error": str(exc),
                        "traceback": traceback.format_exc(),
                    }
                    write(out / "errors" / e["family_id"] / (e["arm"] + ".json"), r)
                results.append(r)
                write(
                    out / "progress.json",
                    {
                        "terminal": len(results),
                        "planned": len(entries),
                        "summary": summarize(results, len(entries)),
                    },
                )
                print("RUN", len(results), e["family_id"], e["arm"], r["status"], flush=True)
            fs = {
                pool.submit(pair_one, i, t, source, out, client): (i, t)
                for i in sorted({e["family_id"] for e in entries})
                for t in PAIRS
            }
            for f in as_completed(fs):
                i, t = fs[f]
                try:
                    r = f.result()
                except Exception as exc:  # noqa: BLE001 -- preserve failed pair
                    r = {"family_id": i, "treatment": t, "status": "error", "error": str(exc)}
                pairs.append(r)
                write(out / "pair-progress.json", pairs)
        write(out / "results.json", results)
        write(out / "summary.json", summarize(results, len(entries)))
        write(out / "pairs.json", pairs)
        print("DONE", summarize(results, len(entries)), flush=True)


if __name__ == "__main__":
    main()
