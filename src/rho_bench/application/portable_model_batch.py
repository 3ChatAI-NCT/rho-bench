"""Portable frozen-cohort multi-model runner with per-model pilot promotion."""

import argparse
import ast
import fcntl
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rho_bench.application.frozen_judge_batch import business, stage
from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.contracts.episode import RunConfig
from rho_bench.evaluation.measurement.service import (
    assess_recovering,
    freeze_runtime_measurement,
    review_observation,
)
from rho_bench.infrastructure.models.responses_client import ResponsesRuntimeClient
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.orchestration.request_budget import RequestBudget
from rho_bench.runtime.session.runner import run_package


def pilot_ready(rows):
    return len(rows) == 5 and all(
        r.get("status") in {"completed", "assessed_agent_failure"}
        and r["observation"]["assessment"]["status"] == "valid"
        and r["measurement"]["review_disposition"] != "uncertain"
        for r in rows
    )


def assessable_agent_termination(manifest):
    return (
        manifest.get("status") == "runtime_error"
        and manifest.get("error") == "Agent internal tool-step safety limit exhausted"
    )


def transport_failure(manifest):
    error = manifest.get("error", "")
    return any(
        s in error for s in ("HTTP 503", "HTTP 502", "HTTP 500", "HTTP 429", "transport retries exhausted")
    )


class Batch:
    def __init__(self, source, output, models, previous):
        self.source, self.output, self.models, self.previous = source, output, models, previous
        self.entries = read(source / "inventory.json")
        keys = [(e["family_id"], e["arm"]) for e in self.entries]
        if len(keys) != 260 or len(set(keys)) != 260:
            raise ValueError("Expected 52 frozen families with five conditions")
        output.mkdir(parents=True, exist_ok=True)
        self.shared = RequestBudget(100, output / "helper-concurrency.json").client()
        self.clients = {}
        for model in models:
            root = output / model["display_name"]
            budget = RequestBudget(
                model["concurrency"],
                root / "agent-concurrency.json",
                adaptive=model.get("adaptive_rate_limit", False),
            )
            base = ResponsesRuntimeClient if model.get("api") == "responses" else RuntimeClient
            agent = budget.client(base)
            attempts = model.get("transport_attempts", 3)
            timeout = model.get("request_timeout_seconds", 1200)
            if not 30 <= timeout <= 1200:
                raise ValueError("request_timeout_seconds must be 30..1200")
            choice = model.get("tool_choice", "required")

            def factory(
                directory, *, _agent=agent, _choice=choice, _attempts=attempts, _timeout=timeout, **kwargs
            ):
                if Path(directory).name == "agent-calls":
                    kwargs["timeout"] = _timeout
                    c = _agent(directory, **kwargs)
                    c.tool_choice = _choice
                    c.transport_attempts = _attempts
                    return c
                return self.shared(directory, **kwargs)

            self.clients[model["model"]] = factory
        release = {
            "inventory": digest(self.entries),
            "models": models,
            "measurement": freeze_runtime_measurement(output),
            "source_code": {
                str(p.relative_to(Path(__file__).parents[1])): digest(p.read_text())
                for p in Path(__file__).parents[1].rglob("*.py")
            },
            "recovery": "one transport rerun; schema/transport retries retained; no score selection",
        }
        if (output / "release.json").exists() and read(output / "release.json") != release:
            raise ValueError("Batch release changed")
        write(output / "release.json", release)

    def previous_runtime(self, model, entry):
        # Only completed immutable dialogues are imported. Failed attempts remain at source.
        if model.get("api") == "responses" or model.get("tool_choice", "required") != "required":
            return None
        for root in self.previous:
            p = root / model["model"] / entry["family_id"] / entry["arm"] / "runtime"
            if (p / "manifest.json").exists():
                m = read(p / "manifest.json")
                if m.get("status") in {"completed", "assessment_incomplete"}:
                    if (
                        m.get("case_package_hash") != entry["content_hash"]
                        or m.get("model") != model["model"]
                    ):
                        raise ValueError("Prior episode binding mismatch")
                    if digest(read(p / "episode.json")) != m["episode_hash"]:
                        raise ValueError("Prior episode changed")
                    return p
        return None

    def one(self, model, entry):
        root = self.output / model["display_name"] / "families" / entry["family_id"] / "runs" / entry["arm"]
        root.mkdir(parents=True, exist_ok=True)
        with (root / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if (root / "result.json").exists():
                return read(root / "result.json")
            identity = {
                "model": model,
                "family_id": entry["family_id"],
                "arm": entry["arm"],
                "case_hash": entry["content_hash"],
                "prior_attempts": [],
            }
            for previous in self.previous:
                path = previous / model["model"] / entry["family_id"] / entry["arm"] / "runtime/manifest.json"
                if path.exists():
                    old = read(path)
                    identity["prior_attempts"].append(
                        {
                            "manifest": str(path),
                            "hash": digest(old),
                            "status": old.get("status"),
                            "error": old.get("error"),
                        }
                    )
            write(root / "binding.json", identity)
            client = self.clients[model["model"]]
            package = CasePackage.model_validate(read(self.source / entry["path"]))
            if package.content_hash != entry["content_hash"]:
                raise ValueError("Frozen case changed")
            family = read(self.source / "families" / entry["family_id"] / "family.json")
            try:
                runtime = self.previous_runtime(model, entry)
                if runtime:
                    write(
                        root / "imported-episode.json",
                        {
                            "path": str(runtime),
                            "episode_hash": read(runtime / "manifest.json")["episode_hash"],
                        },
                    )
                else:
                    for attempt in (1, 2):
                        runtime = root / f"dialogue-{attempt}"
                        if (runtime / "manifest.json").exists():
                            manifest = read(runtime / "manifest.json")
                        elif runtime.exists():
                            raise ValueError("Incomplete attempt preserved; explicit recovery required")
                        else:
                            if attempt == 2:
                                time.sleep(30)
                            manifest = run_package(
                                package,
                                runtime,
                                RunConfig(models={"agent": model["model"]}, reconcile_customer_reviews=True),
                                client,
                            )
                        if not transport_failure(manifest):
                            break
                manifest = read(runtime / "manifest.json")
                agent_terminated = assessable_agent_termination(manifest)
                if manifest["status"] not in {"completed", "assessment_incomplete"} and not agent_terminated:
                    result = {
                        **identity,
                        "status": manifest["status"],
                        "error": manifest.get("error"),
                        "runtime": str(runtime),
                    }
                else:
                    episode = read(runtime / "episode.json")
                    if digest(episode) != manifest["episode_hash"]:
                        raise ValueError("Episode binding changed")
                    base = stage(root, "business", lambda d: business(package, episode, d, client))
                    measurement = stage(
                        root, "measurement", lambda d: assess_recovering(package, family, episode, d, client)
                    )
                    observation = stage(
                        root,
                        "observation",
                        lambda d: review_observation(package, episode, {}, base["audit"], d, client),
                    )
                    result = {
                        **identity,
                        "status": "assessed_agent_failure" if agent_terminated else "completed",
                        "original_runtime_status": manifest["status"],
                        "termination_error": manifest.get("error"),
                        "runtime": str(runtime),
                        "episode_hash": manifest["episode_hash"],
                        "business": base,
                        "measurement": measurement,
                        "observation": observation,
                    }
                write(root / "result.json", result)
                return result
            except Exception as exc:  # noqa: BLE001 -- preserve per-task failure evidence
                result = {**identity, "status": "pipeline_error", "error": str(exc)}
                write(root / "failure.json", result)
                return result

    def model(self, model):
        root = self.output / model["display_name"]
        pilot_family = min(e["family_id"] for e in self.entries)
        pilot = [e for e in self.entries if e["family_id"] == pilot_family]
        rows = []
        with ThreadPoolExecutor(max_workers=min(5, model["concurrency"])) as pool:
            for future in as_completed([pool.submit(self.one, model, e) for e in pilot]):
                rows.append(future.result())
                write(root / "pilot-progress.json", rows)
        gate = {
            "ready": pilot_ready(rows),
            "criteria": "five completed, valid observations, determinate measurement; Agent scores do not gate",
            "pilot": pilot_family,
            "planned": len(self.entries),
            "concurrency": model["concurrency"],
        }
        write(root / "pilot-gate.json", gate)
        if not gate["ready"]:
            write(root / "status.json", {"status": "held_for_review", **gate})
            return
        write(root / "status.json", {"status": "full_batch_running", **gate})
        with ThreadPoolExecutor(max_workers=model["concurrency"]) as pool:
            futures = [
                pool.submit(self.one, model, e) for e in self.entries if e["family_id"] != pilot_family
            ]
            for future in as_completed(futures):
                rows.append(future.result())
                write(
                    root / "progress.json",
                    {
                        "finished": len(rows),
                        "planned": len(self.entries),
                        "statuses": {
                            s: sum(r["status"] == s for r in rows) for s in {r["status"] for r in rows}
                        },
                    },
                )
        write(root / "results.json", rows)
        write(root / "status.json", {"status": "batch_terminal", "finished": len(rows), **gate})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--previous", type=Path, action="append", default=[])
    p.add_argument("--env", type=Path)
    a = p.parse_args()
    if a.env:
        for line in a.env.read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ[k] = ast.literal_eval(v)
    a.output.mkdir(parents=True, exist_ok=True)
    with (a.output / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        batch = Batch(a.source.resolve(), a.output.resolve(), read(a.models)["models"], a.previous)
        with ThreadPoolExecutor(max_workers=len(batch.models)) as pool:
            futures = {pool.submit(batch.model, model): model for model in batch.models}
            for future in as_completed(futures):
                model = futures[future]
                try:
                    future.result()
                except Exception as exc:  # noqa: BLE001 -- preserve per-task failure evidence
                    write(a.output / model["display_name"] / "controller-failure.json", {"error": str(exc)})


if __name__ == "__main__":
    main()
