"""Frozen-cohort efficiency run with concurrent assessment DAG and durable queue."""

import argparse, ast, fcntl, hashlib, json, os, time, traceback, shutil
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path
from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.contracts.episode import RunConfig
from rho_bench.evaluation import business_stages
from rho_bench.evaluation.measurement.service import (
    assess_recovering,
    review_observation,
    pair_recovering,
    freeze_runtime_measurement,
)
from rho_bench.orchestration.durable_queue import DurableQueue
from rho_bench.orchestration.request_budget import RequestBudget
from rho_bench.production.five_condition_seed import PAIRS
from rho_bench.runtime.session.runner import run_once


class StageRepairReady(RuntimeError):
    """A deterministic malformed-envelope diagnosis has a bounded repair plan."""


def malformed_json_cause(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, json.JSONDecodeError):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def strict_factory(factory):
    def client(directory, **kwargs):
        c = factory(directory, **kwargs)
        # Preserve the exact schema/protocol/candidate evidence; change transport
        # response formatting only. No semantic validation is relaxed.
        original = c.structured

        def structured(role, *args, **kw):
            c.strict_json_roles = tuple(set(getattr(c, "strict_json_roles", ())) | {role})
            return original(role, *args, **kw)

        c.structured = structured
        return c

    return client


def plan(source):
    entries = read(source / "inventory.json")
    models = read(source / "models.json")["models"]
    rows = []
    # Deterministic sample of families; no old results/scores/timing consulted.
    for si, scene in enumerate(("beauty", "coding")):
        families = sorted(
            {e["family_id"] for e in entries if e["scene"] == scene},
            key=lambda f: digest(["efficiency-100-v1", f]),
        )[:10]
        for i, family in enumerate(families):
            m = {**models[(i + si) % 3], "concurrency": 200}
            for e in entries:
                if e["family_id"] == family:
                    rows.append({"entry": e, "model": m})
    assert (
        len(rows) == 100
        and len({(r["model"]["model"], r["entry"]["family_id"], r["entry"]["arm"]) for r in rows}) == 100
    )
    return {
        "selection": "20 hash-ordered families, 10/scene, all five arms, round-robin model allocation; no score selection",
        "planned_runs": 100,
        "planned_pairs": 80,
        "rows": rows,
        "models": models,
        "source": str(source),
        "shared_helper_cap": 200,
        "per_model_cap": 200,
        "service_cooldown_seconds": 60,
        "transport_attempts": 3,
        "runtime_restarts": 0,
        "assessment": "initial business judge, simulation audit, measurement concurrently; business review follows initial judge; observation follows audit only",
        "baseline": "historical matched runs, descriptive comparison only; not a randomized controlled throughput experiment",
    }


def make_clients(output, models):
    shared = RequestBudget(200, output / "budgets/helper/status.json", adaptive=True).client()
    result = {}
    for model in models:
        agent = RequestBudget(
            200, output / "budgets" / model["model"] / "status.json", adaptive=True
        ).client()

        def factory(directory, _agent=agent, _model=model, **kwargs):
            is_agent = Path(directory).name == "agent-calls"
            kwargs["timeout"] = 180 if is_agent else min(kwargs.get("timeout", 360), 360)
            c = (_agent if is_agent else shared)(directory, **kwargs)
            c.transport_attempts = 3
            c.recovery_cooldown_seconds = 60
            c.repair_evidence_limit = 6000
            c.strict_json_roles = ("customer", "customer-response-review")
            if is_agent:
                c.tool_choice = _model.get("tool_choice", "required")
            return c

        result[model["model"]] = factory
    return result


class Pipeline:
    def __init__(self, source, output, cohort):
        self.source = source
        self.output = output
        self.clients = make_clients(output, cohort["models"])
        self.queue = DurableQueue(output)
        quality = (
            read(source / "production-quality.json") if (source / "production-quality.json").exists() else []
        )
        if cohort.get("production_quality_hash") and digest(quality) != cohort["production_quality_hash"]:
            raise ValueError("Production quality evidence changed")
        self.production_quality = {(r["family"], r["arm"]): r for r in quality}
        for row in cohort["rows"]:
            key = self.key(row)
            self.queue.add(key + "/dialogue", "dialogue", row)
            for stage in ("business-initial", "simulation-audit", "measurement"):
                self.queue.add(key + "/" + stage, stage, row, [key + "/dialogue"])
            self.queue.add(key + "/business-review", "business-review", row, [key + "/business-initial"])
            self.queue.add(key + "/observation", "observation", row, [key + "/simulation-audit"])
            self.queue.add(
                key + "/final",
                "final",
                row,
                [
                    key + "/" + s
                    for s in ("dialogue", "business-review", "simulation-audit", "measurement", "observation")
                ],
            )
        families = {(r["model"]["model"], r["entry"]["family_id"]): r for r in cohort["rows"]}
        for (model, family), row in families.items():
            for treatment, reference in PAIRS.items():
                prefix = model + "/" + family
                if not all(
                    any(self.key(r) == prefix + "/" + a for r in cohort["rows"])
                    for a in (reference, treatment)
                ):
                    continue
                self.queue.add(
                    prefix + "/pair/" + treatment,
                    "pair",
                    {**row, "treatment": treatment, "reference": reference},
                    [prefix + "/" + arm + "/final" for arm in (reference, treatment)],
                )

    @staticmethod
    def key(row):
        return "/".join((row["model"]["model"], row["entry"]["family_id"], row["entry"]["arm"]))

    def root(self, row):
        return (
            self.output
            / row["model"]["model"]
            / "families"
            / row["entry"]["family_id"]
            / "runs"
            / row["entry"]["arm"]
        )

    def selected(self, row, stage):
        p = self.root(row) / stage / "selected.json"
        if not p.exists():
            raise ValueError("Missing terminal stage: " + stage)
        receipt = read(p)
        value = read(receipt["path"])
        if digest(value) != receipt["hash"]:
            raise ValueError("Selected stage hash changed")
        return value

    def execute(self, ident, kind, row):
        root = self.root(row)
        entry = row["entry"]
        model = row["model"]["model"]
        client = self.clients[model]
        package = CasePackage.model_validate(read(self.source / entry["path"]))
        if package.content_hash != entry["content_hash"]:
            raise ValueError("Frozen case changed")
        root.mkdir(parents=True, exist_ok=True)
        binding = {
            "model": model,
            "family_id": entry["family_id"],
            "arm": entry["arm"],
            "content_hash": entry["content_hash"],
        }
        if (root / "binding.json").exists() and read(root / "binding.json") != binding:
            raise ValueError("Run binding changed")
        write(root / "binding.json", binding)
        prior_quality = getattr(self, "production_quality", {}).get((entry["family_id"], entry["arm"]), {})
        if kind == "dialogue":
            runtime = root / "runtime"
            if (runtime / "manifest.json").exists():
                m = read(runtime / "manifest.json")
                if m["status"] == "running":
                    raise ValueError(
                        "Interrupted dialogue requires checkpoint diagnosis; never repeat Agent or writes"
                    )
                if m.get("episode_hash") and digest(read(runtime / "episode.json")) != m["episode_hash"]:
                    raise ValueError("Episode changed")
                return m
            return run_once(
                package,
                runtime,
                RunConfig(models={"agent": model}, reconcile_customer_reviews=True, simulation_retries=0),
                client,
                assess_after_run=False,
            )
        if kind == "pair":
            return self.pair(row, client)
        if kind == "final":
            result = {
                **binding,
                "runtime": str(root / "runtime"),
                "stages": {},
                "production_case_contract_status": prior_quality.get("case_contract_status"),
                "production_review_hash": prior_quality.get("review_hash"),
            }
            for stage in ("measurement", "observation"):
                try:
                    result[stage] = self.selected(row, stage)
                    result["stages"][stage] = "completed"
                except ValueError as exc:
                    result["stages"][stage] = str(exc)
            try:
                result["business"] = business_stages.assemble(
                    package,
                    read(root / "runtime/episode.json"),
                    self.selected(row, "business-review"),
                    self.selected(row, "simulation-audit"),
                )
                result["stages"]["business"] = "completed"
            except (ValueError, FileNotFoundError) as exc:
                result["stages"]["business"] = str(exc)
            m = read(root / "runtime/manifest.json") if (root / "runtime/manifest.json").exists() else {}
            result.update(
                original_runtime_status=m.get("status", "missing"),
                episode_hash=m.get("episode_hash"),
                termination_error=m.get("error"),
            )
            result["status"] = (
                "completed"
                if all(result["stages"][s] == "completed" for s in result["stages"])
                else "incomplete"
            )
            write(root / "result.json", result)
            return result
        if (root / kind / "selected.json").exists():
            return self.selected(row, kind)
        # A failed stage is retained. Its in-call service recovery already exhausted;
        # do not hide it behind a fresh whole-stage resampling.
        repair_plan = root / kind / "recovery-plan.json"
        recovering = repair_plan.exists()
        if (root / kind / "failure.json").exists() and not recovering:
            raise ValueError("Stage terminal; inspect original bounded recovery evidence")
        runtime = root / "runtime"
        manifest = read(runtime / "manifest.json")
        episode = read(runtime / "episode.json")
        if digest(episode) != manifest["episode_hash"]:
            raise ValueError("Episode binding changed")
        # Partial Agent failures can be scored; material simulation failures remain
        # explicit and independently judged by the original observation protocol.
        directory = root / kind / ("attempt-2-strict-schema" if recovering else "attempt-1")
        if (directory / "failure.json").exists():
            raise ValueError("Diagnosed stage repair exhausted; original evidence retained")
        if recovering:
            recovery = read(repair_plan)
            if recovery["episode_hash"] != manifest["episode_hash"]:
                raise ValueError("Recovery episode changed")
            client = strict_factory(client)
            if kind == "measurement":
                initial = root / kind / "attempt-1"
                for name in ("assessment.json", "input.json", "contract.json"):
                    source = initial / name
                    target = directory / name
                    if source.exists() and not target.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, target)
        try:
            if kind == "business-initial":
                value = business_stages.initial(package, episode, directory, client)
            elif kind == "business-review":
                value = business_stages.review(
                    package, episode, self.selected(row, "business-initial"), directory, client
                )
            elif kind == "simulation-audit":
                value = business_stages.audit(package, episode, directory, client)
            elif kind == "measurement":
                value = assess_recovering(
                    package,
                    read(self.source / "families" / entry["family_id"] / "family.json"),
                    episode,
                    directory,
                    client,
                )
            elif kind == "observation":
                value = review_observation(
                    package,
                    episode,
                    {
                        "production_case_contract_status": prior_quality.get("case_contract_status"),
                        "case_contract_findings": prior_quality.get("contract_findings", []),
                        "evidence_scope": "Prior findings concern the same frozen case on a different trajectory. Historical E IDs are not IDs in this episode. Independently verify applicability; do not inherit prior Agent or Judge scores.",
                    }
                    if prior_quality
                    else {},
                    self.selected(row, "simulation-audit"),
                    directory,
                    client,
                )
            else:
                raise ValueError(kind)
            write(directory / "stage-result.json", value)
            write(
                root / kind / "selected.json",
                {
                    "path": str(directory / "stage-result.json"),
                    "hash": digest(value),
                    "episode_hash": manifest["episode_hash"],
                },
            )
            return value
        except Exception as exc:
            failure = {
                "error": repr(exc),
                "traceback": traceback.format_exc(),
                "bounded_request_recovery": "3 physical attempts maximum, 60 second cooldown, no Agent restart",
            }
            write(directory / "failure.json", failure)
            if not recovering and malformed_json_cause(exc):
                write(
                    repair_plan,
                    {
                        "episode_hash": manifest["episode_hash"],
                        "diagnosis": "JSONDecodeError in completed provider response",
                        "repair": "strict json_schema, same semantic protocol, reuse completed initial components",
                        "attempt_limit": 1,
                    },
                )
                raise StageRepairReady("Malformed JSON; strict-schema recovery queued") from exc
            if not recovering:
                write(root / kind / "failure.json", failure)
            raise

    def pair(self, row, client):
        root = self.output / row["model"]["model"] / "families" / row["entry"]["family_id"]
        t = row["treatment"]
        ref = row["reference"]
        out = root / "pairs" / t
        if (out / "result.json").exists():
            return read(out / "result.json")
        rs = {arm: read(root / "runs" / arm / "result.json") for arm in (ref, t)}
        validity = {
            arm: r.get("observation", {}).get("assessment", {}).get("status", "unknown")
            for arm, r in rs.items()
        }
        if any(
            rs[a]["status"] != "completed"
            or validity[a] != "valid"
            or rs[a]["measurement"]["review_disposition"] == "uncertain"
            for a in (ref, t)
        ):
            value = {
                "status": "withheld",
                "reason": "Incomplete or invalid/unknown observation or uncertain measurement",
                "validity": validity,
            }
        else:
            value = {
                "status": "completed",
                "result": pair_recovering(
                    read(self.source / "families" / row["entry"]["family_id"] / "family.json"),
                    ref,
                    t,
                    {a: read(root / "runs" / a / "runtime/episode.json") for a in (ref, t)},
                    {a: rs[a]["measurement"]["assessment"] for a in (ref, t)},
                    validity,
                    out / "review",
                    client,
                ),
            }
        write(out / "result.json", value)
        return value


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument(
        "--plan",
        type=Path,
        help="Frozen explicit cohort for reusable scheduling; default is the 100-run efficiency sample",
    )
    p.add_argument("--endpoint", help="Model gateway base URL; defaults to RHO_BENCH_BASE_URL / LLM_BASE_URL")
    p.add_argument("--env", type=Path)
    p.add_argument("--preflight", action="store_true")
    p.add_argument("--workers", type=int, default=300)
    a = p.parse_args()
    a.source = a.source.resolve()
    a.output = a.output.resolve()
    a.output.mkdir(parents=True, exist_ok=True)
    with (a.output / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cohort = read(a.plan) if a.plan else plan(a.source)
        keys = [Pipeline.key(row) for row in cohort["rows"]]
        if len(keys) != len(set(keys)):
            raise ValueError("Duplicate model/family/arm in cohort")
        if any(row["model"]["model"] not in {m["model"] for m in cohort["models"]} for row in cohort["rows"]):
            raise ValueError("Unregistered cohort model")
        for row in cohort["rows"]:
            pkg = CasePackage.model_validate(read(a.source / row["entry"]["path"]))
            assert pkg.content_hash == row["entry"]["content_hash"]
        release = {
            "endpoint": a.endpoint,
            "stage_workers": a.workers,
            "cohort_hash": digest(cohort),
            "code": {
                str(p.relative_to(Path(__file__).parents[1])): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in Path(__file__).parents[1].rglob("*.py")
            },
            "measurement": freeze_runtime_measurement(a.output),
        }
        for name, value in [("plan.json", cohort), ("release.json", release)]:
            if (a.output / name).exists() and read(a.output / name) != value:
                raise ValueError("Frozen release changed: " + name)
            write(a.output / name, value)
        if a.preflight:
            print(
                json.dumps(
                    {
                        "runs": len(cohort["rows"]),
                        "models": dict(Counter(r["model"]["model"] for r in cohort["rows"])),
                        "scenes": dict(Counter(r["entry"]["scene"] for r in cohort["rows"])),
                    }
                )
            )
            return
        if a.env:
            for line in a.env.read_text().splitlines():
                if line.strip() and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    os.environ[k] = ast.literal_eval(v)
        if a.endpoint:
            os.environ["RHO_BENCH_BASE_URL"] = a.endpoint
        started = time.time()
        write(a.output / "controller.json", dict(pid=os.getpid(), status="running", started_at=started))
        pipeline = Pipeline(a.source, a.output, cohort)
        with ThreadPoolExecutor(max_workers=a.workers) as pool:
            active = {}
            while True:
                # Drain completed futures every 32 dispatches; an initial large
                # fan-out must not delay completed dialogues' assessment stages.
                batch = pipeline.queue.claim_many(min(32, a.workers - len(active)))
                for ident, kind, row in batch:
                    receipt = pipeline.queue.receipt(ident)
                    if receipt.exists():
                        pipeline.queue.finish(ident, read(receipt))
                        continue
                    active[pool.submit(pipeline.execute, ident, kind, row)] = ident
                snapshot = pipeline.queue.snapshot()
                counts = Counter(r["state"] for r in snapshot)
                write(
                    a.output / "progress.json",
                    {
                        "time": time.time(),
                        "elapsed_seconds": time.time() - started,
                        "stages": dict(counts),
                        "kinds": {
                            k: dict(Counter(r["state"] for r in snapshot if r["kind"] == k))
                            for k in {r["kind"] for r in snapshot}
                        },
                    },
                )
                if not active:
                    if counts["pending"] and batch:
                        continue
                    if counts["pending"]:
                        raise RuntimeError("Unresolved dependency cycle")
                    break
                done, _ = wait(active, timeout=0 if batch else 2, return_when=FIRST_COMPLETED)
                for future in done:
                    ident = active.pop(future)
                    try:
                        pipeline.queue.finish(ident, future.result())
                    except StageRepairReady as exc:
                        pipeline.queue.retry(
                            ident,
                            repr(exc),
                            {"mechanism": "malformed JSON", "repair": "strict schema", "attempt_limit": 1},
                        )
                    except Exception as exc:
                        pipeline.queue.finish(ident, error=repr(exc))
        write(a.output / "stage-timings.json", pipeline.queue.snapshot())
        write(
            a.output / "controller.json",
            dict(
                pid=os.getpid(), status="terminal_needs_analysis", started_at=started, finished_at=time.time()
            ),
        )


if __name__ == "__main__":
    main()
