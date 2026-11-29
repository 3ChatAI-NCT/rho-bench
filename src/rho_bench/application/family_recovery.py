"""Resume incomplete families in fresh attempts; never reroll semantic verdicts."""

from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path

from rho_bench.common import digest, read, write


class RecoveryBlocked(ValueError):
    pass


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def now():
    return datetime.now(timezone.utc).isoformat()


def transient_http_failure(directory):
    events_file = Path(directory) / "events.jsonl"
    if not events_file.exists():
        return None
    request_id, status, transport = None, None, None
    for line in events_file.read_text().splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return None
        if event.get("type") == "http_request_start":
            request_id, status, transport = event.get("request_id"), None, None
        elif event.get("type") == "http_response_headers" and event.get("request_id") == request_id:
            status = event.get("status")
        elif event.get("type") == "http_request_failed" and event.get("request_id") == request_id:
            if event.get("cause_code") in {
                "UND_ERR_CONNECT_TIMEOUT",
                "UND_ERR_HEADERS_TIMEOUT",
                "UND_ERR_BODY_TIMEOUT",
                "ECONNRESET",
                "ECONNREFUSED",
                "ETIMEDOUT",
                "EAI_AGAIN",
                "ENETUNREACH",
                "UND_ERR_SOCKET",
            }:
                transport = {
                    "mechanism": "connection_failure",
                    "cause_code": event["cause_code"],
                    "request_id": request_id,
                }
        elif event.get("type") == "provider_stream_terminal_failure" and event.get("retryable"):
            transport = {
                "mechanism": "provider_stream_failure",
                "request_id": request_id,
                "response_delivered": event.get("response_delivered"),
            }
    if transport is not None:
        return transport
    if request_id is not None and status in (408, 429, 502, 503, 504):
        return {"mechanism": "upstream_unavailable", "request_id": request_id, "http_status": status}
    return None


def diagnose(directory):
    """Classify observable execution failures, not business/semantic correctness."""
    directory = Path(directory)
    if (directory / "result.json").exists():
        raise RecoveryBlocked("Completed design verdict is immutable; use a reviewed repair, not a retry")
    failure_file = directory / "generation-failure.json"
    if failure_file.exists() and read(failure_file).get("error_type") not in (
        "CalledProcessError",
        "ModelTransportError",
    ):
        raise RecoveryBlocked("Non-transport generation failure requires diagnosis")
    for isolation in directory.glob("*/views/input-isolation.json"):
        if read(isolation).get("unresolved"):
            raise RecoveryBlocked(f"Unresolved customer semantics: {isolation}")
    if (directory / "execution-budget.json").exists():
        from rho_bench.application.family_budget import remaining

        remaining(read(directory / "execution-budget.json"))
    evidence = []
    for terminal in directory.rglob("terminal-transport-failure.json"):
        failure = read(terminal)
        source = Path(failure["evidence"]).resolve()
        if not source.is_relative_to(directory.resolve()) or not failure.get("retryable"):
            raise RecoveryBlocked("Untrusted transport failure evidence")
        record = read(source)
        if record.get("request_sha256") != failure.get("request_sha256"):
            raise RecoveryBlocked("Transport failure request hash mismatch")
        evidence.append(
            {
                "path": str(terminal),
                "mechanism": failure["mechanism"],
                "repair": "new client in fresh attempt; preserve completed stages and views",
            }
        )
    for path in directory.rglob("status.json"):
        status = read(path)
        state = status.get("status")
        if state == "running":
            if alive(status.get("pid")):
                raise RecoveryBlocked(f"Stage still running: {path}")
            if not isinstance(status.get("pid"), int):
                raise RecoveryBlocked(f"Cannot establish abandoned stage ownership: {path}")
            evidence.append(
                {
                    "path": str(path),
                    "mechanism": "abandoned_process",
                    "repair": "new process and fresh stage directory; preserve existing partial output",
                }
            )
        elif state == "failed":
            kind = status.get("failure_kind")
            transient = transient_http_failure(path.parent)
            if kind not in ("stage_timeout", "supervisor_lost") and transient is None:
                raise RecoveryBlocked(f"Failure needs diagnosis before retry: {path}: {status.get('error')}")
            evidence.append(
                {
                    "path": str(path),
                    **(transient or {"mechanism": kind}),
                    "repair": "fresh client/process with unchanged inputs; reuse submitted dependencies",
                }
            )
    if not evidence:
        # Continuation after a worker died between completed stages is also safe.
        if not any(directory.rglob("artifact.json")):
            raise RecoveryBlocked("No durable stage or diagnosed failure to resume")
        evidence.append(
            {
                "path": str(directory),
                "mechanism": "incomplete_family",
                "repair": "continue missing stages; validate successful stages before reuse",
            }
        )
    return evidence


class ReuseContext:
    def __init__(self, source, target, *, stage_max_seconds=None):
        self.source, self.target = Path(source).resolve(), Path(target).resolve()
        self.stage_max_seconds = stage_max_seconds

    def previous(self, path):
        relative = Path(path).resolve().relative_to(self.target)
        source, seen = self.source, set()
        while True:
            if source in seen:
                raise RecoveryBlocked("Cyclic family recovery lineage")
            seen.add(source)
            candidate = source / relative
            if candidate.exists() or not (source / "recovery-source.json").exists():
                return candidate
            source = Path(read(source / "recovery-source.json")["source"])

    @staticmethod
    def original_stage(directory):
        directory = Path(directory)
        seen = set()
        while (directory / "reused-from.json").exists():
            if directory in seen:
                raise RecoveryBlocked("Cyclic recovery provenance")
            seen.add(directory)
            provenance = read(directory / "reused-from.json")
            if file_hash(directory / "artifact.json") != provenance["artifact_sha256"]:
                raise RecoveryBlocked(f"Reused artifact changed: {directory}")
            directory = Path(provenance["stage"])
        return directory

    def stage(self, directory, name, schema, files, payload, validator=None):
        from rho_bench.application.independent_seed_batch import MODEL, stage_prompt, stage
        from rho_bench.production.submission import check

        if self.stage_max_seconds is not None:
            from functools import partial

            stage = partial(stage, max_seconds=self.stage_max_seconds)
        output = Path(directory) / name
        prior = self.original_stage(self.previous(output))
        status_path = prior / "status.json"
        if not status_path.exists():
            return stage(directory, name, schema, files, payload, validator)
        status = read(status_path)
        if status.get("status") not in ("submitted", "failed") or not (prior / "inputs.json").exists():
            return stage(directory, name, schema, files, payload, validator)
        if status.get("status") == "submitted" and (
            not status.get("artifact_file_hash")
            or file_hash(prior / "artifact.json") != status["artifact_file_hash"]
        ):
            raise RecoveryBlocked(f"Submitted artifact hash mismatch: {prior}")
        spec = read(prior / "spec.json")
        saved = read(prior / "inputs.json")
        prompt = stage_prompt(name, validator)
        if (
            spec["model"] != MODEL
            or saved["payload"] != payload
            or read(spec["schema"]) != schema
            or spec.get("validator") != validator
            or (prior / "system.md").read_bytes() != prompt.read_bytes()
        ):
            raise RecoveryBlocked(f"Submitted stage inputs changed: {prior}")
        documents = saved["documents"]
        if documents.keys() != files.keys():
            raise RecoveryBlocked(f"Submitted document set changed: {prior}")
        for key, path in files.items():
            previous_hash = hashlib.sha256(documents[key]["content"].encode()).hexdigest()
            if previous_hash != documents[key]["sha256"] or file_hash(path) != previous_hash:
                raise RecoveryBlocked(f"Submitted document changed: {key} at {prior}")
        if status.get("status") == "failed":
            # Probe completed message/tool boundaries before creating a new stage.
            # A cancelled incomplete tool cannot be resumed; preserve the reason.
            import subprocess
            from rho_bench.common import ROOT

            probe = subprocess.run(
                ["node", str(ROOT / "agents/pi/check-failed-response.mjs"), str(prior)],
                capture_output=True,
                text=True,
                timeout=15,
                cwd=ROOT,
            )
            write(
                Path(directory) / (name + ".recovery-decision.json"),
                {
                    "source": str(prior),
                    "resume_completed_prefix": probe.returncode == 0,
                    "diagnosis": probe.stdout.strip() if probe.returncode == 0 else probe.stderr.strip(),
                    "inputs_verified": True,
                },
            )
            if probe.returncode == 0:
                return stage(directory, name, schema, files, payload, validator, resume_failed_response=prior)
            return stage(directory, name, schema, files, payload, validator)
        # Revalidate structure/source/fixture without re-executing an old reference.
        current = deepcopy(spec)
        current["files"] = files
        if validator and validator["kind"] == "v41_primary_case":
            current["validator"]["context"]["reference_replay"] = False
        if validator and validator["kind"] in ("family_rule_patch", "family_blueprint"):
            current["validator"]["context"]["case_validator"]["context"]["reference_replay"] = False
        value = check(current, read(prior / "artifact.json"))
        output.mkdir(parents=True, exist_ok=False)
        (output / "artifact.json").write_bytes((prior / "artifact.json").read_bytes())
        write(
            output / "reused-from.json",
            {
                "stage": str(prior),
                "artifact_sha256": status["artifact_file_hash"],
                "inputs_verified": True,
                "at": now(),
            },
        )
        write(
            output / "status.json",
            {
                "status": "submitted",
                "executor": "verified-checkpoint-reuse",
                "artifact_file_hash": status["artifact_file_hash"],
                "finished": now(),
            },
        )
        print(f"REUSE {output.relative_to(self.target)}", flush=True)
        return value

    def reference(self, case, assets, folder, scene, model):
        from rho_bench.scenes.v41_replay import reference_identity

        identity = reference_identity(case, assets, scene, model)
        stage_name = next(
            (
                name
                for name in ("patch", "blueprint", "author")
                if self.previous(Path(folder) / name / "artifact.json").exists()
            ),
            "author",
        )
        source_author = self.original_stage(self.previous(Path(folder) / stage_name))
        cache = source_author / "reference-replays" / identity
        if not (cache / "validation.json").exists():
            return None
        report = read(cache / "validation.json")
        if report["status"] != "pass":
            return None
        if (
            digest(read(cache / "initial.json")) != report["initial_hash"]
            or digest(read(cache / "final.json")) != report["final_hash"]
            or read(cache / "calls.json") != case["reference_calls"]
        ):
            raise RecoveryBlocked(f"Reference cache integrity mismatch: {cache}")
        results = read(cache / "results.json")
        if len(results) != len(case["reference_calls"]) or any(
            result.get("status") != call["expected_status"]
            for result, call in zip(results, case["reference_calls"])
        ):
            raise RecoveryBlocked(f"Reference result mismatch: {cache}")
        if report["tool_calls_executed"] != len(case["reference_calls"]):
            raise RecoveryBlocked(f"Incomplete successful reference: {cache}")
        return {**report, "identity": identity, "evidence_directory": str(cache)}

    def view(self, folder, inputs):
        from rho_bench.contracts.case import CasePackage

        marker = self.previous(Path(folder) / "view-checkpoint.json")
        previous = marker.parent
        if not marker.exists():
            legacy = self.previous(Path(folder) / "views/case-package.json")
            if legacy.exists():
                raise RecoveryBlocked(
                    f"Preserve completed legacy view; input checkpoint migration required: {legacy}"
                )
            return None
        record = read(marker)
        if record["inputs_hash"] != digest(inputs) and not self.same_compiler_inputs(
            inputs, record["inputs_hash"]
        ):
            raise RecoveryBlocked(f"Compiled view inputs changed: {previous}")
        source = previous / "views/case-package.json"
        if file_hash(source) != record["artifact_sha256"]:
            raise RecoveryBlocked(f"Compiled view changed: {source}")
        result = CasePackage.model_validate(read(source))
        target = Path(folder) / "views"
        target.mkdir(parents=True, exist_ok=False)
        (target / "case-package.json").write_bytes(source.read_bytes())
        write(target / "reused-from.json", {"package": str(source), **record})
        return result

    def same_compiler_inputs(self, inputs, expected):
        from rho_bench.common import ROOT

        if not inputs.get("compiler_hashes"):
            return False
        manifest = next(
            (
                parent / "runtime-manifest.json"
                for parent in self.source.parents
                if (parent / "runtime-manifest.json").is_file()
            ),
            None,
        )
        if manifest is None:
            return False
        previous = read(manifest)
        prior_root = Path(previous["root"])
        if prior_root.parent != manifest.parent:
            return False
        prior_hashes = {}
        for path, current_hash in inputs["compiler_hashes"].items():
            candidate = Path(path)
            if not candidate.is_relative_to(ROOT):
                return False
            relative = candidate.relative_to(ROOT)
            prior_path = prior_root / relative
            if (
                previous["files"].get(str(relative)) != current_hash
                or not prior_path.is_file()
                or file_hash(prior_path) != current_hash
            ):
                return False
            prior_hashes[str(prior_path)] = current_hash
        return digest({**inputs, "compiler_hashes": prior_hashes}) == expected


def recover_family(seed, template, origin, max_attempts=2, design_mode=None, defer_review=None):
    """Own the batch lock before calling; a family lock prevents duplicate recovery."""
    from rho_bench.application.independent_seed_batch import generate

    origin = Path(origin).resolve()
    mode = read(origin / "generation-mode.json") if (origin / "generation-mode.json").exists() else {}
    if design_mode is not None and mode and design_mode != mode["design_mode"]:
        raise RecoveryBlocked("Recovery cannot change the family generation mode")
    generation_options = {}
    if mode or design_mode is not None or defer_review is not None:
        generation_options = {
            "design_mode": design_mode or mode.get("design_mode", "independent"),
            "defer_review": mode.get("defer_review", False) if defer_review is None else defer_review,
        }
    if not 1 <= max_attempts <= 2:
        raise ValueError("At most two recovery attempts are allowed")
    with (origin / "recovery.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        index_file = origin / "recovery-index.json"
        index = read(index_file) if index_file.exists() else {"attempts": []}
        selection = {"seed_hash": digest(read(seed)), "template_hash": digest(read(template))}
        if index.get("inputs", selection) != selection:
            raise RecoveryBlocked("Recovery Seed/template changed")
        index["inputs"] = selection
        while True:
            previous = index["attempts"][-1] if index["attempts"] else None
            if previous and previous["status"] == "running" and alive(previous.get("pid")):
                raise RecoveryBlocked("Recovery worker still running")
            source = Path(previous["directory"]) if previous else origin
            result_file = source / (
                "generation-complete.json" if generation_options.get("defer_review") else "result.json"
            )
            if previous and previous["status"] == "completed":
                if not result_file.exists() or file_hash(result_file) != previous.get("result_sha256"):
                    raise RecoveryBlocked("Completed recovery result changed or missing")
            if result_file.exists():
                return True if generation_options.get("defer_review") else read(result_file)["accepted"]
            if previous and previous["status"] == "needs_diagnosis":
                raise RecoveryBlocked("Previous repair requires diagnosis; no blind retry")
            if len(index["attempts"]) >= max_attempts:
                raise RecoveryBlocked("Recovery budget exhausted; preserve evidence for diagnosis")
            diagnosis = diagnose(source)
            attempt_root = origin.parent.parent / "recovery-attempts" / origin.parent.name / origin.name
            number = len(index["attempts"]) + 1
            target = attempt_root / f"attempt-{number:02}"
            if target.exists():
                raise RecoveryBlocked(f"Unregistered attempt already exists: {target}")
            entry = {
                "directory": str(target),
                "source": str(source),
                "pid": os.getpid(),
                "status": "running",
                "started": now(),
                "diagnosis": diagnosis,
            }
            index["attempts"].append(entry)
            write(index_file, index)
            try:
                accepted = generate(
                    seed, template, target, recovery=ReuseContext(source, target), **generation_options
                )
            except Exception as exc:
                entry.update(status="failed", finished=now(), error=str(exc), error_type=type(exc).__name__)
                # Only a structured transient failure or abandoned process justifies another attempt.
                try:
                    import subprocess
                    from rho_bench.infrastructure.models.client import ModelTransportError

                    if not isinstance(exc, (subprocess.CalledProcessError, ModelTransportError)):
                        raise exc
                    diagnose(target)
                except Exception:
                    entry["status"] = "needs_diagnosis"
                write(index_file, index)
                if entry["status"] == "needs_diagnosis":
                    raise
            else:
                entry.update(
                    status="completed",
                    accepted=accepted,
                    finished=now(),
                    result_sha256=file_hash(
                        target
                        / (
                            "generation-complete.json"
                            if generation_options.get("defer_review")
                            else "result.json"
                        )
                    ),
                )
                write(index_file, index)
                return accepted
