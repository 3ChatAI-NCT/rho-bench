"""One logical observation per frozen case, model configuration and output directory."""

import fcntl
from pathlib import Path

from pydantic import ValidationError

from rho_bench.common import digest, read, write
from rho_bench.contracts.case import CasePackage
from rho_bench.contracts.episode import RunConfig
from rho_bench.evaluation.scoring.aggregate import VALID_TERMINATIONS
from rho_bench.evaluation.service import assess
from rho_bench.infrastructure.models.client import ModelQuotaError, ModelTransportError
from rho_bench.infrastructure.models.runtime_client import RuntimeClient
from rho_bench.orchestration.recovery.simulation import review_simulation
from rho_bench.runtime.session.runner import run_once


def hold(stage, action, reason, evidence):
    return {
        "status": "needs_attention",
        "verdict": None,
        "stage": stage,
        "action": action,
        "reason": reason,
        "evidence": str(evidence),
    }


def score(verdict, stage, evidence):
    if verdict not in ("pass", "fail"):
        raise ValueError("Scored receipt requires a binary verdict")
    return {
        "status": "scored",
        "verdict": verdict,
        "stage": stage,
        "action": "complete",
        "evidence": str(evidence),
    }


def source_run(path, selected_receipt=None):
    """Accept a native run or the selected attempt in an immutable batch slot."""
    receipt = path / "receipt.json"
    if selected_receipt is not None:
        from os.path import commonpath

        chosen = Path(selected_receipt).resolve()
        base, selected = read(receipt), read(chosen)
        if (
            base["status"] != "needs_attention"
            or selected["status"] != "scored"
            or selected["source_receipt_hash"] != digest(base)
            or any(selected[k] != base[k] for k in ("case_id", "model", "repeat", "package_hash"))
        ):
            raise ValueError("Supplemental receipt does not match the original slot")
        batch = Path(commonpath([chosen.parent, path]))
        run = (batch / selected["selected_attempt"]).resolve()
        if not run.is_relative_to(batch) or not (run / "manifest.json").exists():
            raise ValueError("Selected run is missing from the common batch root")
        return run, selected
    if receipt.exists() and not (path / "manifest.json").exists():
        data = read(receipt)
        attempt = (path / data["selected_attempt"]).resolve()
        identity_file = path / "identity.json"
        if identity_file.is_file():
            identity = read(identity_file)
            if digest(identity) != data.get("identity_hash"):
                raise ValueError("Source identity mismatch")
            if identity.get("source"):
                bound, _ = source_run(Path(identity["source"]), identity.get("selected_receipt"))
                if attempt != bound:
                    raise ValueError("Source attempt binding mismatch")
                return attempt, data
        if not attempt.is_relative_to(path):
            raise ValueError("Selected attempt is outside the source slot")
        return attempt, data
    return path, None


def validate_manifest(package, config, manifest):
    if (
        manifest.get("case_package_hash") != package.content_hash
        or manifest.get("execution_hash") != package.execution_hash
        or manifest.get("evaluation_hash") != package.evaluation_hash
        or manifest.get("model") != config.models.agent
        or RunConfig.model_validate(manifest["config"]) != config
    ):
        raise ValueError("Source run differs from frozen package or model configuration")


def grade(package, config, episode, run, work, clients, inherited=None):
    """Resume a completed episode. Only interrupted and transport-failed grading is retried."""
    previous = inherited
    for directory in [
        run / "assessment",
        *([inherited] if inherited else []),
        *(work / f"grade-{i}" for i in range(1, 4)),
    ]:
        result_file = directory / "result.json"
        if result_file.exists():
            result = read(result_file)
            if (
                result.get("episode_hash") != digest(episode)
                or result.get("evaluation_hash") != package.evaluation_hash
                or result.get("execution_hash") != package.execution_hash
                or result.get("judge_model") != config.models.judge
            ):
                raise ValueError("Saved assessment binding mismatch")
            return directory, result
        if directory == inherited:
            continue
        error_file = directory / "failure.json"
        if error_file.exists():
            failure = read(error_file)
            if not failure["retryable"]:
                return None, hold("assessment", failure["action"], failure["reason"], error_file)
        if (directory / "judge-checkpoint.json").exists():
            previous = directory
        if directory.exists() or directory == run / "assessment":
            continue
        try:
            result = assess(package, episode, directory, config, clients, previous_judge=previous)
            return directory, result
        except Exception as exc:  # noqa: BLE001 -- preserve the frozen episode and classify grading failures
            transient = isinstance(exc, (ModelTransportError, TimeoutError, ConnectionError))
            action = "resume_assessment" if transient else "review_scoring_evidence"
            if isinstance(exc, ModelQuotaError):
                action = "restore_quota_then_resume_assessment"
            write(
                error_file,
                {"retryable": transient, "action": action, "reason": str(exc), "type": type(exc).__name__},
            )
            if not transient:
                return None, hold("assessment", action, str(exc), error_file)
            if (directory / "judge-checkpoint.json").exists():
                previous = directory
    return None, hold(
        "assessment",
        "restore_service_then_resume_assessment",
        "Frozen dialogue retained; bounded grading attempts exhausted",
        work,
    )


def examine(package, config, run, work, clients, source_receipt, source=None):
    mf = run / "manifest.json"
    if not mf.exists():
        return hold("runtime", "inspect_interrupted_run", "Run directory has no committed manifest", run)
    manifest = read(mf)
    validate_manifest(package, config, manifest)
    if not (run / "episode.json").is_file():
        action = (
            "repair_package_and_replay_reference"
            if manifest["status"] == "initialization_error"
            else "inspect_interrupted_run"
        )
        return hold(
            "initialization" if manifest["status"] == "initialization_error" else "runtime",
            action,
            manifest.get("error") or "No complete frozen episode",
            mf,
        )
    episode = read(run / "episode.json")
    hashed = digest(episode)
    if hashed != manifest.get("episode_hash"):
        raise ValueError("Frozen episode hash mismatch")
    term = episode["termination"]
    if manifest.get("termination") != term:
        raise ValueError("Frozen termination differs from manifest")
    if source_receipt is not None:
        if (
            source_receipt.get("package_hash") != package.content_hash
            or source_receipt.get("case_id") != package.case_id
            or source_receipt.get("model") != config.models.agent
            or source_receipt.get("episode_hash") != hashed
        ):
            raise ValueError("Source receipt binding mismatch")
        if source_receipt["status"] == "scored":
            return score(source_receipt["verdict"], "existing_receipt", source / "receipt.json")
        resumable = source_receipt.get("action") in (
            "restore_service_then_resume_assessment",
            "restore_quota_then_resume_assessment",
            "restore_service_then_resume_disposition",
        )
        if source_receipt.get("component") != "assessment" and not resumable:
            return hold(
                "existing_receipt",
                "review_original_disposition",
                source_receipt.get("diagnosis"),
                source / "receipt.json",
            )
    error = manifest.get("error") or ""
    if term == "MAX_TURNS" or (
        term == "RUNTIME_ERROR"
        and (
            error == "Agent internal tool-step safety limit exhausted"
            or error.startswith("Tool protocol failed after ")
        )
    ):
        return score("fail", "agent_limit", mf)
    if term not in VALID_TERMINATIONS:
        if manifest.get("error_type") == "ModelQuotaError":
            action = "restore_quota"
        elif term == "SIMULATOR_CONTRACT_ERROR":
            action = "repair_unsent_customer_reply"
        elif manifest.get("error_type") == "ModelTransportError" or any(
            run.glob("*-calls/terminal-transport-failure.json")
        ):
            action = "recover_transport_from_verified_checkpoint"
        else:
            action = "inspect_runtime_and_tool_effects"
        return hold("runtime", action, error or term, mf)
    inherited = None
    if source_receipt and source_receipt.get("stage") in ("assessment", "simulation_audit"):
        for checkpoint in sorted(source.glob("attempt-*/grade-*/judge-checkpoint.json")):
            inherited = checkpoint.parent
    grade_dir, result = grade(package, config, episode, run, work, clients, inherited)
    if grade_dir is None:
        return result
    if result["simulation"] != "valid":
        # Old case-run directories may already contain a final, evidence-bound disposition.
        decision_file = run / "simulation-disposition.json"
        if not decision_file.exists():
            decision_file = work / "simulation-disposition.json"
        if decision_file.exists():
            decision = read(decision_file)
        else:
            for index in range(1, 4):
                record = work / f"disposition-{index}.json"
                if record.exists():
                    decision = read(record)
                else:
                    decision = review_simulation(
                        package.specification(),
                        package.compiled_views["customer"],
                        episode,
                        read(grade_dir / "simulation-audit.json"),
                        work / f"disposition-{index}-calls",
                        config.models.audit,
                        clients,
                        include_customer_decisions=True,
                    )
                    write(record, decision)
                if decision.get("service_failure") != "transport":
                    break
            if decision.get("service_failure"):
                return hold(
                    "simulation_audit", "restore_service_then_resume_disposition", decision["reason"], record
                )
            write(decision_file, decision)
        if decision.get("action") in {"usable", "retry_simulator"}:
            ids = {
                e["id"]
                for e in episode["events"]
                if e.get("kind") in ("environment_termination", "simulation_decision")
                or (e.get("kind") == "message" and e.get("role") in ("user", "assistant"))
            }
            if not decision.get("evidence_ids") or not set(decision["evidence_ids"]) <= ids:
                return hold(
                    "simulation_audit",
                    "review_customer_contract_or_evidence",
                    "Disposition lacks matching episode evidence",
                    decision_file,
                )
        if decision["action"] != "usable" or decision.get("material") is not False:
            action = (
                "retry_material_simulator"
                if decision["action"] == "retry_simulator"
                and decision.get("material") is True
                and decision.get("responsibility") == "simulator"
                else "review_customer_contract_or_evidence"
            )
            return hold("simulation_audit", action, decision.get("reason"), decision_file)
    if result["agent_result"] == "unknown":
        return hold(
            "judge",
            "review_scoring_evidence",
            "Required outcome or rubric unresolved",
            grade_dir / "judge.json",
        )
    return score(result["agent_result"], "assessment", grade_dir / "result.json")


def evaluate(
    package,
    output,
    config=None,
    *,
    source=None,
    selected_receipt=None,
    client_factory=None,
    cooldown_directory=None,
):
    """Resume the same directory safely; an imported run is always read-only."""
    out = Path(output).resolve()
    source = Path(source).resolve() if source is not None else None
    try:
        package = CasePackage.model_validate(package)
        if package.compiled_views is None:
            raise ValueError("Missing frozen participant views")
    except (ValidationError, ValueError) as exc:
        if source is not None:
            raise
        raw = package.model_dump() if isinstance(package, CasePackage) else package
        identity = {
            "package_hash": digest(raw),
            "config": RunConfig.model_validate(config or {}).model_dump(),
        }
        out.mkdir(parents=True, exist_ok=True)
        with (out / "evaluation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            ticket = out / "repair-request.json"
            if ticket.exists() and read(ticket).get("identity") == identity:
                return read(ticket)
            if any(p.name != "evaluation.lock" for p in out.iterdir()):
                raise ValueError("Output belongs to a different evaluation") from exc
            request = dict(
                **hold("package", "repair_package_and_replay_reference", str(exc), ticket),
                identity=identity,
                verification=["compile_views", "reference_replay", "independent_review"],
            )
            write(ticket, request)
            return request
    if selected_receipt is not None and source is None:
        raise ValueError("Supplemental receipt requires the original slot")
    original = None
    if source is not None:
        if source.is_relative_to(out) or out.is_relative_to(source):
            raise ValueError("Use a separate output for existing evidence")
        original, prior = source_run(source, selected_receipt)
        if not config:
            config = read(original / "manifest.json")["config"]
    else:
        prior = None
    config = RunConfig.model_validate(config or {})
    identity = {
        "case_id": package.case_id,
        "package_hash": package.content_hash,
        "model": config.models.agent,
        "config": config.model_dump(),
        "source": str(source) if source is not None else None,
    }

    if selected_receipt is not None:
        identity["selected_receipt"] = str(Path(selected_receipt).resolve())
        identity["selected_receipt_hash"] = digest(prior)

    def clients(path, **kwargs):
        client = (client_factory or RuntimeClient)(path, **kwargs)
        if cooldown_directory is not None:
            client.cooldown_directory = Path(cooldown_directory)
        return client

    def attach_business(receipt):
        from rho_bench.evaluation.scoring.business_final import adjudicate

        if not package.design.get("initiative"):
            return receipt
        if receipt["stage"] == "existing_receipt" and prior:
            if prior.get("business_final_receipt") and prior.get("core_business_final") in (
                "pass",
                "fail",
                "unknown",
            ):
                if prior.get("full_task_success_final") == "pass" and prior["core_business_final"] != "pass":
                    raise ValueError("Imported final full verdict conflicts with core")
                receipt.update(
                    {
                        k: prior[k]
                        for k in (
                            "core_business_final",
                            "full_task_success_final",
                            "business_final_reason",
                            "business_final_receipt",
                        )
                    }
                )
                return receipt
        if receipt["stage"] == "agent_limit" or (
            receipt["stage"] == "existing_receipt" and prior and prior.get("stage") == "agent_limit"
        ):
            receipt.update(
                core_business_final="fail",
                full_task_success_final="fail",
                business_final_reason="模型预算或协议上限",
                business_final_receipt=receipt["evidence"],
            )
            return receipt
        run = Path(receipt["selected_attempt"])
        receipt.update(core_business_final="unknown", full_task_success_final="unknown")
        if not receipt.get("episode_hash") or receipt["status"] != "scored":
            receipt["business_final_reason"] = receipt.get("reason") or receipt["stage"]
            return receipt
        candidates = [
            Path(receipt["evidence"]).parent,
            run / "assessment",
            *sorted(out.glob("attempt-*/grade-*")),
        ]
        for folder in candidates:
            if not (folder / "result.json").is_file() or not (folder / "judge.json").is_file():
                continue
            grade = read(folder / "result.json")
            if (grade.get("episode_hash"), grade.get("evaluation_hash")) != (
                receipt["episode_hash"],
                package.evaluation_hash,
            ):
                continue
            if grade.get("business_final_receipt"):
                receipt.update(
                    {
                        k: grade[k]
                        for k in (
                            "core_business_final",
                            "full_task_success_final",
                            "business_final_reason",
                            "business_final_receipt",
                        )
                    }
                )
            else:
                receipt.update(
                    adjudicate(
                        package.model_dump(),
                        read(run / "episode.json"),
                        read(folder / "judge.json"),
                        out / "business-final",
                        client_factory=clients,
                    )
                )
            return receipt
        receipt["business_final_reason"] = "缺少与该轨迹绑定的逐项判决"
        return receipt

    def attach_attribution(receipt):
        from rho_bench.application.termination_attribution import classify, ABNORMAL

        run = Path(receipt["selected_attempt"])
        if not receipt.get("episode_hash"):
            receipt["termination_attribution"] = {"review_status": "missing_episode"}
        elif read(run / "episode.json").get("termination") not in ABNORMAL:
            receipt["termination_attribution"] = {"review_status": "not_applicable"}
        else:
            try:
                receipt["termination_attribution"] = classify(
                    package.model_dump(),
                    run,
                    out / "termination-attribution",
                    receipt["episode_hash"],
                    config.models.agent,
                    budget=receipt["stage"] == "agent_limit",
                    client_factory=clients,
                )
            except Exception as exc:
                receipt["termination_attribution"] = {"review_status": "pending", "error": str(exc)}
        return receipt

    def attach_goal(receipt):
        from rho_bench.application.primary_measurement import measure

        if not package.design.get("initiative", {}).get("formation_contract"):
            receipt["focal_goal_quality"] = {"status": "not_applicable", "reason": "No frozen goal contract"}
        elif not receipt.get("episode_hash"):
            receipt["focal_goal_quality"] = {"status": "unavailable", "reason": "No selected episode"}
        else:
            try:
                receipt["focal_goal_quality"] = measure(
                    package.model_dump(),
                    Path(receipt["selected_attempt"]),
                    out / "primary-measurement",
                    episode_hash=receipt["episode_hash"],
                    model=config.models.agent,
                    client_factory=clients,
                )
            except Exception as exc:
                receipt["focal_goal_quality"] = {
                    "status": "pending",
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                }
        return receipt

    out.mkdir(parents=True, exist_ok=True)
    with (out / "evaluation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        identity_file = out / "identity.json"
        if identity_file.exists():
            if read(identity_file) != identity:
                raise ValueError("Output belongs to a different evaluation")
        elif any(p.name != "evaluation.lock" for p in out.iterdir()):
            raise ValueError("Existing run directory: import with --run and a separate output")
        else:
            write(identity_file, identity)
        receipt = out / "receipt.json"
        if receipt.is_file():
            saved = read(receipt)
            if saved["identity_hash"] != digest(identity):
                raise ValueError("Receipt binding mismatch")
            if saved.get("focal_goal_quality", {}).get("status") == "pending":
                write(receipt, attach_goal(saved))
            if saved.get("termination_attribution", {}).get("review_status") in (None, "pending"):
                write(receipt, attach_attribution(saved))
            if package.design.get("initiative") and "core_business_final" not in saved:
                write(receipt, attach_business(saved))
            return saved
        for index in range(1, config.simulation_retries + 2):
            work = out / f"attempt-{index:02}"
            run = original or work / "dialogue"
            if not run.exists():
                if source is not None:
                    raise ValueError("Missing source run")
                run_once(package, run, config, clients, assess_after_run=False, resolve_uncertain_reply=True)
            outcome = examine(package, config, run, work, clients, prior, source)
            if selected_receipt and outcome["stage"] == "existing_receipt":
                outcome["evidence"] = str(Path(selected_receipt).resolve())
            if (
                outcome["action"] != "retry_material_simulator"
                or source is not None
                or index > config.simulation_retries
            ):
                break
        manifest = read(run / "manifest.json") if (run / "manifest.json").exists() else {}
        final = dict(
            **outcome,
            case_id=package.case_id,
            model=config.models.agent,
            package_hash=package.content_hash,
            identity_hash=digest(identity),
            episode_hash=manifest.get("episode_hash"),
            selected_attempt=str(run),
            dialogue_attempts=0 if original else index,
        )
        final["grading_attempts"] = len(list(out.glob("attempt-*/grade-*")))
        if outcome["action"] in (
            "repair_package_and_replay_reference",
            "review_customer_contract_or_evidence",
            "review_scoring_evidence",
        ):
            write(
                out / "repair-request.json",
                dict(
                    **final,
                    verification=[
                        "review_original_evidence",
                        "verify_affected_contract",
                        "independent_review",
                    ],
                ),
            )
        usage = {"successful_calls": 0, "calls_with_token_usage": 0, "reported_tokens": 0, "wire_retries": 0}
        for calls in out.glob("attempt-*/**/*-calls"):
            usage["wire_retries"] += sum(1 for _ in calls.glob("*.retry.json"))
            for response in calls.glob("[0-9][0-9][0-9][0-9]-*.json"):
                if "." in response.stem:
                    continue
                record = read(response)
                if "request_sha256" in record and "message" in record:
                    usage["successful_calls"] += 1
                    tokens = (record.get("usage") or {}).get("total_tokens")
                    if isinstance(tokens, int):
                        usage["calls_with_token_usage"] += 1
                        usage["reported_tokens"] += tokens
        final["local_usage"] = usage
        attach_business(final)
        attach_attribution(final)
        attach_goal(final)
        write(receipt, final)
        return final
