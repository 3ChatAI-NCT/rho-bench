"""Run the published task set end to end: select tasks, freeze the run, evaluate, and report.

A run directory is frozen by ``run.json`` (dataset version, task selection, models, trials, evaluator,
per-model request parameters and rollout limits). Re-running the same command resumes it; any change to the frozen identity is refused.
"""

import hashlib
import os
import re
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from collections import defaultdict
from pathlib import Path

from rho_bench.common import ROOT, read, write
from rho_bench.contracts.episode import EVALUATOR_ROLES, RunConfig, compose
from rho_bench.infrastructure.models.client import model_settings

from .model_access import check_access

SCHEMA = "rho-bench-run-1"
DEFAULT_DATA = ROOT / "data/rho-bench/v1.0.0"
DEFAULT_EVALUATOR = ROOT / "configs/evaluation/evaluator.json"
ROLLOUT = (
    "dialogue_turns",
    "internal_tool_steps",
    "protocol_retries",
    "simulation_retries",
    "reconcile_customer_reviews",
    "review_customer_disclosure_and_closure",
)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def checksums(data):
    rows = (line.split(None, 1) for line in (data / "SHA256SUMS").read_text().splitlines() if line.strip())
    return {path.strip(): value for value, path in rows}


def verified(data, relative, sums):
    path = data / relative
    if sums.get(relative) != sha256(path):
        raise ValueError(f"{relative} does not match SHA256SUMS; re-download the dataset")
    return path


def select(data, domains=("all",), variants=None, families=None, num_families=None):
    """Tasks in a stable order. Variants accept the short arm codes in manifest.json or full names."""
    sums = checksums(data)
    manifest = read(verified(data, "manifest.json", sums))
    arms = manifest["arms"]
    names = {**arms, **{v: v for v in arms.values()}}
    wanted = None if not variants else {names[v] if v in names else _unknown("variant", v) for v in variants}
    scenes = sorted(manifest["scene_counts"]) if "all" in domains else list(domains)
    chosen = []
    for scene in scenes:
        if scene not in manifest["scene_counts"]:
            _unknown("domain", scene)
        tasks = read(verified(data, f"domains/{scene}/tasks.json", sums))
        family_ids = sorted({t["family_id"] for t in tasks})
        if families:
            family_ids = [f for f in family_ids if f in set(families)]
        if num_families is not None:
            family_ids = family_ids[:num_families]
        keep = set(family_ids)
        chosen += [t for t in tasks if t["family_id"] in keep and (wanted is None or t["variant"] in wanted)]
    if not chosen:
        raise ValueError("The selection matched no tasks")
    short = {v: k for k, v in arms.items()}
    return (
        manifest,
        sums,
        sorted(
            (
                {
                    "id": t["id"],
                    "domain": t["domain"],
                    "family": t["family_id"],
                    "variant": short[t["variant"]],
                    "source": t["source"],
                }
                for t in chosen
            ),
            key=lambda t: (t["domain"], t["family"], t["variant"]),
        ),
    )


def _unknown(kind, value):
    raise ValueError(f"Unknown {kind}: {value}")


def package_file(data, task, sums, checked):
    """Extract one frozen CasePackage beside its archive once and verify its bytes."""
    source = task["source"]
    target = data / "packages" / task["domain"] / source["member"]
    if not target.exists():
        archive = source["package_archive"]
        if archive not in checked:
            verified(data, archive, sums)
            checked.add(archive)
        with zipfile.ZipFile(data / archive) as bundle:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bundle.read(source["member"]))
    if sha256(target) != source["sha256"]:
        raise ValueError(f"{target} does not match its published checksum")
    return target


def safe(name):
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


def prepare(
    output,
    models,
    data=DEFAULT_DATA,
    domains=("all",),
    variants=None,
    families=None,
    num_families=None,
    trials=1,
    evaluator=DEFAULT_EVALUATOR,
):
    """Freeze the run and write the cohort plan plus one RunConfig per tested model."""
    if trials < 1 or not models or len(set(models)) != len(models):
        raise ValueError("Give at least one distinct tested model and one trial")
    data, output, evaluator = Path(data).resolve(), Path(output).resolve(), Path(evaluator)
    manifest, sums, tasks = select(data, domains, variants, families, num_families)
    english = manifest.get("language") == "en"
    roles = read(evaluator)
    if english and len({roles[r] for r in EVALUATOR_ROLES}) != 1:
        raise ValueError(
            "The English release runs every evaluator role on one model; "
            "give all roles the same model in the evaluator file"
        )
    rollout = {k: v for k, v in manifest.get("rollout_defaults", {}).items() if k in ROLLOUT}
    # 评测侧模型 = 评测配置中的各角色 + 数据集冻结的核心判分模型；它们一旦改了请求参数就不再是标准口径。
    judges = {m for r, m in roles.items() if r != "version" and isinstance(m, str)}
    if "core_judge" in manifest:
        judges.add(manifest["core_judge"]["model"])
    params = {m: model_settings(m).params for m in sorted(judges | set(models))}
    params = {m: p for m, p in params.items() if p}
    identity = {
        "schema": SCHEMA,
        "dataset": {"version": manifest["version"], "manifest_sha256": sums["manifest.json"]},
        "tasks": [t["id"] for t in tasks],
        "models": list(models),
        "trials": trials,
        "evaluator": roles,
        "model_params": params,
        "evaluator_standard": roles == read(DEFAULT_EVALUATOR) and not judges & set(params),
        "rollout": rollout,
        "all_variants": variants is None,
        **({"language": "en"} if english else {}),
    }
    frozen = output / "run.json"
    if frozen.exists() and read(frozen)["identity"] != identity:
        raise ValueError(f"{output} holds a different run; use a new --output")
    checked, plan = set(), []
    for model in [] if english else models:
        config = RunConfig.model_validate(compose(rollout, {"name": model, "agent": model}, roles))
        write(output / "configs" / f"{safe(model)}.json", config.model_dump())
    for task in tasks:
        # 英文题由英文运行层按题号从发布包中读取并校验，不在这里解包。
        if english:
            case = case_id = task["id"]
        else:
            path = package_file(data, task, sums, checked)
            case, case_id = str(path), read(path)["case_id"]
        for model in models:
            for trial in range(1, trials + 1):
                plan.append(
                    {
                        "scene": task["domain"],
                        "family": task["family"],
                        "variant": task["variant"],
                        "model": model,
                        "trial": trial,
                        "task_id": task["id"],
                        "case_id": case_id,
                        "case": case,
                        **({} if english else {"config": f"configs/{safe(model)}.json"}),
                        "output": f"trials/{trial}/{safe(model)}/{task['id']}",
                    }
                )
    write(output / "plan.json", plan)
    write(frozen, {"identity": identity, "data": str(data)})
    return output / "plan.json"


def run(
    output, models, store, max_concurrency=20, client_factory=None, launch=None, access=None, **selection
):
    plan = prepare(output, models, **selection)
    frozen = read(Path(output).resolve() / "run.json")
    if frozen["identity"].get("language") == "en":
        # 开跑前先确认被测模型和评测模型都能调通，并冻结被测模型的请求形态，避免每道题都撞同一个配置错误。
        models_file = (access or check_access)(plan.parent, models, frozen["identity"]["evaluator"]["judge"])
        launch = launch or partial(english_case, models=models_file)
        errors = run_english(plan, frozen, max_concurrency * len(models), launch)
    else:
        from rho_bench.orchestration.recovery.cohort import run_cohort

        errors = run_cohort(
            plan,
            store,
            max_concurrency,
            max_concurrency * len(models),
            client_factory,
            all_variants=selection.get("variants") is None,
        )["errors"]
    return {"errors": errors, "summary": report(output)}


def english_case(data, case, dest, agent, helper, resume=None, models=None):
    """One case through rho-english-eval in its own process, so the English runtime stays the single code path."""
    command = [
        sys.executable,
        "-m",
        "rho_bench.english.cli",
        "--dataset",
        str(data),
        "--case",
        case,
        "--output",
        str(dest),
        "--agent-model",
        agent,
        "--helper-model",
        helper,
    ]
    if resume is not None:
        command += ["--resume-from", str(resume)]
    env = {**os.environ, "RHO_BENCH_MODELS": str(models)} if models else None
    done = subprocess.run(command, capture_output=True, text=True, env=env)
    return done.returncode == 0, done.stdout + done.stderr


def resumable(attempt):
    manifest = attempt / "run/manifest.json"
    return (
        not (attempt / "result.json").exists() and manifest.exists() and read(manifest)["status"] != "running"
    )


AGENT_LIMIT_ERRORS = ("Agent internal tool-step safety limit exhausted", "Tool protocol failed after ")


def agent_limit(attempt):
    """The tested agent exhausted its tool-step or protocol limit; scored as a failure, as in the Chinese cohort."""
    manifest = attempt / "run/manifest.json"
    if not manifest.exists():
        return None
    manifest = read(manifest)
    error = manifest.get("error") or ""
    if manifest.get("status") == "runtime_error" and error.startswith(AGENT_LIMIT_ERRORS):
        return error
    return None


def limit_receipt(attempt, error):
    return {
        "status": "scored",
        "verdict": "fail",
        "core_business_final": "fail",
        "full_task_success_final": "fail",
        "release_core": "fail",
        "agent_limit": error,
        "selected_attempt": str(attempt / "run"),
    }


def english_receipt(attempt):
    """Same verdict fields as the Chinese cohort, plus the release core judge decision."""
    manifest, result = read(attempt / "run/manifest.json"), read(attempt / "result.json")
    return {
        "status": "scored",
        "verdict": manifest["full_task_success_final"],
        "core_business_final": manifest["core_business_final"],
        "full_task_success_final": manifest["full_task_success_final"],
        "release_core": result["core"]["status"],
        "selected_attempt": str(attempt / "run"),
        "result": str(attempt / "result.json"),
    }


def run_english(plan_path, frozen, workers, launch):
    output, data = Path(plan_path).parent, Path(frozen["data"])
    helper = frozen["identity"]["evaluator"]["judge"]

    def one(item):
        folder = output / item["output"]
        if (folder / "receipt.json").exists():
            return None
        attempts = sorted(
            (p for p in folder.glob("attempt-*") if p.is_dir()), key=lambda p: int(p.name.split("-")[1])
        )
        done = next((a for a in attempts if (a / "result.json").exists()), None)
        limited = next((a for a in attempts if agent_limit(a)), None)
        if done is None and limited:
            write(folder / "receipt.json", limit_receipt(limited, agent_limit(limited)))
            (folder / "repair-request.json").unlink(missing_ok=True)
            return None
        if done is None:
            # 新尝试写到新目录；上一次已终止但未完成时，复用其中已完成且哈希一致的模型调用。
            dest = folder / f"attempt-{len(attempts) + 1}"
            previous = attempts[-1] if attempts and resumable(attempts[-1]) else None
            folder.mkdir(parents=True, exist_ok=True)
            ok, log = launch(data, item["case_id"], dest, item["model"], helper, previous)
            (folder / f"{dest.name}.log").write_text(log)
            if not ok and agent_limit(dest):
                write(folder / "receipt.json", limit_receipt(dest, agent_limit(dest)))
                return None
            if not ok:
                lines = log.strip().splitlines()
                error = {
                    "case_id": item["case_id"],
                    "model": item["model"],
                    "error": lines[-1] if lines else "failed",
                }
                write(
                    folder / "repair-request.json",
                    {**error, "attempt": str(dest), "log": str(folder / f"{dest.name}.log")},
                )
                return error
            done = dest
        write(folder / "receipt.json", english_receipt(done))
        return None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return [error for error in pool.map(one, read(plan_path)) if error]


def observe(base, item):
    directory = base / item["output"]
    if not (directory / "receipt.json").exists():
        status = "needs_attention" if (directory / "repair-request.json").exists() else "pending"
        return status, False, False, False, False
    receipt = read(directory / "receipt.json")
    if receipt["status"] != "scored":
        return "needs_attention", False, False, False, False
    # 模拟审计判定客户没有按设定演（invalid）的轨迹不计分，与论文的 valid(τ) 口径一致。
    manifest = Path(receipt["selected_attempt"]) / "manifest.json"
    if manifest.exists() and read(manifest).get("simulation") == "invalid":
        return "simulation_invalid", False, False, False, False
    episode = Path(receipt["selected_attempt"]) / "episode.json"
    max_turns = episode.exists() and read(episode).get("termination") == "MAX_TURNS"
    full = receipt.get("full_task_success_final", receipt["verdict"])
    return (
        "scored",
        full == "pass",
        max_turns,
        receipt.get("core_business_final") == "pass",
        receipt.get("release_core") == "pass",
    )


def rate(part, whole):
    return round(100 * part / whole, 1) if whole else None


def report(output):
    """Read-only metrics over valid runs: a run whose simulated customer broke its script (simulation audit
    invalid) is not scored and is counted apart. Unfinished and turn-limit runs are failures; business pass
    rate also leaves turn-limit runs out of the denominator."""
    output = Path(output).resolve()
    frozen, plan = read(output / "run.json")["identity"], read(output / "plan.json")
    english = frozen.get("language") == "en"
    groups = defaultdict(
        lambda: {
            "runs": 0,
            "passed": 0,
            "core_passed": 0,
            "max_turns": 0,
            "pending": 0,
            "needs_attention": 0,
            "simulation_invalid": 0,
            **({"release_core_passed": 0} if english else {}),
        }
    )
    by_family = defaultdict(list)
    for item in plan:
        status, passed, max_turns, core, release = observe(output, item)
        for key in [
            (item["model"], item["scene"], item["variant"]),
            (item["model"], item["scene"], "all"),
            (item["model"], "all", "all"),
        ]:
            row = groups[key]
            row["runs"] += 1
            row["passed"] += passed
            row["core_passed"] += core
            row["max_turns"] += max_turns
            if english:
                row["release_core_passed"] += release
            if status in ("pending", "needs_attention", "simulation_invalid"):
                row[status] += 1
        if status != "simulation_invalid":
            by_family[(item["model"], item["scene"], item["variant"], item["family"])].append(passed)
    rows = []
    for (model, scene, variant), row in sorted(groups.items()):
        valid = row["runs"] - row["simulation_invalid"]
        line = {
            "model": model,
            "domain": scene,
            "variant": variant,
            **row,
            "pass_rate": rate(row["passed"], valid),
            "business_pass_rate": rate(row["passed"], valid - row["max_turns"]),
            "core_pass_rate": rate(row["core_passed"], valid),
        }
        if english:
            line["release_core_pass_rate"] = rate(row["release_core_passed"], valid)
        k = frozen["trials"]
        if k > 1 and variant != "all":
            outcomes = [v for key, v in by_family.items() if key[:3] == (model, scene, variant)]
            line[f"pass@{k}"] = rate(sum(any(v) for v in outcomes), len(outcomes))
            line[f"pass^{k}"] = rate(sum(all(v) for v in outcomes), len(outcomes))
        rows.append(line)
    index = {(r["model"], r["domain"], r["variant"]): r for r in rows}
    paired = [
        {
            "model": m,
            "domain": d,
            "contrast": f"{arm}-NB",
            "delta_pp": round(index[(m, d, arm)]["pass_rate"] - index[(m, d, "NB")]["pass_rate"], 1),
        }
        for (m, d, v) in index
        if v == "NB"
        for arm in ("KN", "ER")
        if (m, d, arm) in index
        and None not in (index[(m, d, arm)]["pass_rate"], index[(m, d, "NB")]["pass_rate"])
    ]
    summary = {
        "schema": "rho-bench-report-1",
        "dataset": frozen["dataset"],
        "trials": frozen["trials"],
        **({"language": "en"} if english else {}),
        "evaluator": frozen["evaluator"],
        "model_params": frozen["model_params"],
        "evaluator_standard": frozen["evaluator_standard"],
        **(
            {"model_access": read(output / "model-access.json")}
            if (output / "model-access.json").exists()
            else {}
        ),
        "complete": all(r["pending"] == 0 and r["needs_attention"] == 0 for r in rows),
        "rows": rows,
        "paired_contrasts": paired,
    }
    write(output / "summary.json", summary)
    return summary


def table(summary):
    head = [
        "model",
        "domain",
        "variant",
        "runs",
        "pass_rate",
        "business_pass_rate",
        "core_pass_rate",
        *(["release_core_pass_rate"] if any("release_core_pass_rate" in r for r in summary["rows"]) else []),
        "max_turns",
        "pending",
        "needs_attention",
        "simulation_invalid",
    ]
    extra = sorted({k for r in summary["rows"] for k in r if k.startswith("pass@") or k.startswith("pass^")})
    lines = [head + extra] + [[str(r.get(k, "")) for k in head + extra] for r in summary["rows"]]
    widths = [max(len(line[i]) for line in lines) for i in range(len(lines[0]))]
    text = "\n".join("  ".join(cell.ljust(w) for cell, w in zip(line, widths)) for line in lines)
    notes = (
        []
        if summary["evaluator_standard"]
        else ["note: non-standard evaluator; not comparable to published results"]
    )
    for side, shapes in summary.get("model_access", {}).items():
        for model, shape in shapes.items():
            dropped = shape["dropped"]
            notes.append(
                f"{side} access: {model} via {shape['api']}"
                + (f", without {', '.join(dropped)}" if dropped else "")
            )
    invalid = sum(r["simulation_invalid"] for r in summary["rows"] if r["domain"] == "all")
    if invalid:
        notes.append(
            f"note: {invalid} runs not scored: the simulated customer broke its script (simulation audit "
            "invalid); rates are over the remaining runs"
        )
    if not summary["complete"]:
        notes.append("note: run incomplete; pending and needs-attention runs count as failures")
    return "\n".join([text, *notes])
