"""Persistent Pi case owner + independent advisory review. Never launches old batch jobs."""

import argparse
import fcntl
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from rho_bench.production.review.contract import validate_owner_contract

from rho_bench.common import ROOT

PROMPTS = Path(__file__).parents[1] / "prompts"


def read(p):
    return json.loads(Path(p).read_text())


def write(p, value):
    Path(p).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def obj(properties, required=None):
    return {
        "type": "object",
        "properties": properties,
        "required": required or list(properties),
        "additionalProperties": False,
    }


def strings():
    return {"type": "array", "items": {"type": "string"}}


TEXT = {"type": "string", "minLength": 1}
FEASIBILITY = obj(
    {
        "status": {"enum": ["potential", "conditional", "infeasible"]},
        "reason": TEXT,
        "evidence": strings(),
        "pending_conditions": strings(),
    }
)
REVIEW = obj(
    {
        "verdict": {"enum": ["no_blockers", "issues"]},
        "summary": TEXT,
        "findings": {
            "type": "array",
            "items": obj(
                {
                    "id": TEXT,
                    "severity": {"enum": ["blocking", "suggestion"]},
                    "paths": strings(),
                    "reason": TEXT,
                    "evidence": strings(),
                    "suggestion": TEXT,
                }
            ),
        },
    }
)


def owner_schema(artifact_schema, family_generation=None):
    # Keep nested local $refs intact under a named definition.
    def refs(value):
        if isinstance(value, dict):
            return {
                k: (
                    "#/$defs/Artifact" + v[1:]
                    if k == "$ref" and isinstance(v, str) and v.startswith("#")
                    else refs(v)
                )
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [refs(v) for v in value]
        return value

    result = obj(
        {
            "decision": {"enum": ["review", "deliver", "reject"]},
            "reason": TEXT,
            "evidence": strings(),
            "self_check": TEXT,
            "change_summary": TEXT,
            "adjudications": {
                "type": "array",
                "items": obj(
                    {
                        "finding_id": TEXT,
                        "decision": {"enum": ["accept", "partial", "reject"]},
                        "reason": TEXT,
                        "evidence": strings(),
                    }
                ),
            },
            "artifact": {"anyOf": [{"$ref": "#/$defs/Artifact"}, {"type": "null"}]},
        }
    )
    result["$defs"] = {"Artifact": refs(artifact_schema)}
    if family_generation is not None:
        from rho_bench.production.family_policy import owner_plan_schema

        plan, definitions = owner_plan_schema()
        result["$defs"].update(definitions)
        result["properties"]["family_plan"] = {"anyOf": [plan, {"type": "null"}]}
        result["required"].append("family_plan")
    return result


def validate_owner(value, schema, findings, historical_findings=()):
    Draft202012Validator(schema).validate(value)
    validate_owner_contract(value, findings, [f["id"] for f in historical_findings])
    if "family_plan" in schema["properties"]:
        from rho_bench.production.family_policy import validate_owner_plan

        validate_owner_plan(value)
    if value.get("artifact") and "judge_rubric" in value["artifact"]:
        from rho_bench.contracts.state_checks import validate_methods

        validate_methods(value["artifact"]["judge_rubric"])


def outcome(author, review, reviewed_hash):
    if author["decision"] == "reject":
        return "seed_rejected"
    if author["decision"] != "deliver":
        return None
    if sha(author["artifact"]) != reviewed_hash:
        return "author_delivered_revision_unreviewed"
    disputed = review["verdict"] == "issues" or any(
        a["decision"] != "accept" for a in author["adjudications"]
    )
    return "author_delivered_with_disagreement" if disputed else "author_delivered_review_agreed"


def run(job, output, execute=None, runtime_execute=None):
    job = dict(job)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)  # Never overlap or overwrite an attempt.
    with (output / ".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = _run(job, output, execute, runtime_execute)
        if job.get("family_generation") is not None:
            from rho_bench.production.family_completion import complete_family

            result = complete_family(job, output, result)
        return result


def _run(job, output, execute, runtime_execute=None):
    schemas = {
        "seed": FEASIBILITY,
        "owner": owner_schema(job["artifact_schema"], job.get("family_generation")),
        "review": REVIEW,
        "runtime-review": REVIEW,
    }
    for name, schema in schemas.items():
        Draft202012Validator.check_schema(schema)
        write(output / (name + ".schema.json"), schema)
    write(output / "job.json", job)
    model = job.get("model", "gpt-6-sol")
    max_reviews = 1
    prompt_snapshot = output / "prompts"
    prompt_snapshot.mkdir()
    for name in ("seed-feasibility", "case-owner", "case-reviewer", "runtime-reviewer"):
        text = (PROMPTS / (name + ".md")).read_text()
        if job.get("family_generation") is not None and name in (
            "case-owner",
            "seed-feasibility",
            "case-reviewer",
        ):
            from rho_bench.production.family_policy import PROMPT

            text += (
                "\n\n"
                + PROMPT
                + "\n启用题族模式：主作者在外层family_plan给四类条件评估与计划数；不可把这些实验标签写入artifact的运行可见字段。审核者必须同时检查family_plan与基准题是否相容。基准交付后由同一流程构造完整变体并独立回放审核。当前阶段只产出/审核基准artifact及family_plan；完整变体题包、各条件Run和运行后复核由后续题族阶段产生，不能要求这些尚未发生的证据来阻塞当前规划或基准设计准入。全流程完成仍必须经过后续全部门禁。"
            )
        (prompt_snapshot / (name + ".md")).write_text(text)
    files = {k: str(Path(v).resolve()) for k, v in job.get("files", {}).items()}
    # Pin sources for this run. Author continuations restore the same snapshot.
    snapshot = output / "sources"
    snapshot.mkdir()
    for index, (alias, filename) in enumerate(files.items()):
        target = snapshot / f"{index}.txt"
        target.write_bytes(Path(filename).read_bytes())
        files[alias] = str(target)

    def stage(name, role, payload, continuation=None):
        prompt = {
            "seed": "seed-feasibility",
            "owner": "case-owner",
            "review": "case-reviewer",
            "runtime-review": "runtime-reviewer",
        }[role]
        active_schema = schemas[role]
        spec = {
            "root": str(ROOT),
            "stage": "case-owner" if role == "owner" else role,
            "output": str(output / name),
            "prompt": str(prompt_snapshot / (prompt + ".md")),
            "schema": str(output / (role + ".schema.json")),
            "files": files,
            "input": payload,
            "model": job.get("review_model", model) if role in ("review", "runtime-review") else model,
            "timeout_seconds": job.get("timeout_seconds", 1800),
        }
        if role == "owner" and "author_request_delivery" in job:
            delivery = job["author_request_delivery"]
            if delivery not in ("stream", "nonstream"):
                raise ValueError("author_request_delivery must be stream or nonstream")
            spec["request_delivery"] = delivery
        if role == "review" and payload.get("reference_replay"):
            from rho_bench.production.review.reference import review_schema

            active_schema = review_schema(active_schema, payload["reference_replay"])
            spec["schema"] = str(output / (name + ".schema.json"))
            write(spec["schema"], active_schema)
        if role == "owner" and job.get("measurement_source_id"):
            spec["validator"] = {
                "kind": "owner_measurement",
                "context": {
                    "source_id": job["measurement_source_id"],
                    **({k: job[k] for k in ("scene_kind", "scene_version")} if "scene_kind" in job else {}),
                },
            }
        if continuation:
            spec["continuation"] = continuation
            # Resume the settled author's original instructions, not today's prompt.
            checkpoint = Path(continuation["directory"])
            prior_spec = checkpoint.parent / (checkpoint.name + ".spec.json")
            if role == "owner" and prior_spec.exists() and not continuation.get("migration"):
                previous = read(prior_spec)
                identical_contract = all(
                    spec.get(k) == previous.get(k) for k in ("stage", "model", "input", "validator")
                )
                identical_contract = identical_contract and (
                    Path(spec["schema"]).read_bytes() == Path(previous["schema"]).read_bytes()
                    and spec["files"].keys() == previous["files"].keys()
                    and all(
                        Path(v).read_bytes() == Path(previous["files"][k]).read_bytes()
                        for k, v in spec["files"].items()
                    )
                )
                if identical_contract:
                    Path(spec["prompt"]).write_bytes(Path(previous["prompt"]).read_bytes())
        sp = output / (name + ".spec.json")
        write(sp, spec)
        if execute:
            execute(sp)
        else:
            from rho_bench.infrastructure.agent_executor.pi import execute as execute_stage

            execute_stage(sp, output / (name + ".log"), spec["timeout_seconds"])
        status = read(output / name / "status.json")
        if status["status"] != "submitted":
            raise ValueError("Stage did not submit: " + name)
        value = read(output / name / "artifact.json")
        Draft202012Validator(active_schema).validate(value)
        if role == "review" and payload.get("reference_replay"):
            from rho_bench.production.review.reference import validate_review

            write(
                output / (name + "-reference-semantics.json"),
                validate_review(value, payload["reference_replay"]),
            )
        return value

    def finish(status, **extra):
        result = {
            "status": status,
            "full_pipeline_complete": False,
            "runtime_performed": False,
            "human_approval": "not_performed",
            **extra,
        }
        write(output / "result.json", result)
        return result

    def validate_runtime(author, author_input, previous_dir, reviews, feasibility):
        config = job["runtime_validation"]
        max_attempts = config.get("max_attempts", 2)
        if type(max_attempts) is not int or max_attempts not in (1, 2):
            raise ValueError("Runtime validation max_attempts must be 1 or 2")
        attempts = []
        for index in range(1, max_attempts + 1):
            candidate = author["artifact"]
            tested_hash = sha(candidate)
            directory = output / f"runtime-{index}"
            write(output / f"runtime-{index}-candidate.json", candidate)
            try:
                if runtime_execute:
                    manifest = runtime_execute(candidate, job, directory)
                else:
                    from rho_bench.production.acceptance.trial import trial

                    manifest = trial(candidate, {**job, "files": files}, directory)
            except Exception as error:
                return finish(
                    "runtime_validation_incomplete",
                    runtime_performed=True,
                    author=author,
                    error=str(error),
                    runtime_attempts=attempts,
                )
            evidence = {"manifest": manifest}
            if job.get("scene_kind") == "saas":
                from rho_bench.scenes.saas.replay import validate_reference

                evidence["reference_replay"] = validate_reference(
                    candidate, read(files["runtime_assets"]), previous_dir / "reference-replays"
                )
                from rho_bench.production.review.runtime import reference_execution_evidence

                evidence["reference_execution"] = reference_execution_evidence(
                    evidence["reference_replay"], candidate
                )
                evidence["reference_review_instruction"] = (
                    "这是当前题包版本实际执行的参考回放，不是被测模型轨迹。"
                    "semantic_checks 保留 actual 和 points，请据此判断是否满足；"
                    "pending_semantic 仅表示程序不裁判语义，不代表回放缺失或需要额外审批。"
                )
            for name in (
                "episode",
                "judge",
                "state-checks",
                "llm-judge",
                "simulation-audit",
                "simulation-disposition",
                "customer-visible",
            ):
                path = directory / (name + ".json")
                if path.exists():
                    evidence[name] = read(path)
            write(output / f"runtime-{index}-evidence.json", evidence)
            from rho_bench.production.review.runtime import runtime_review_view

            review = stage(
                f"runtime-review-{index}",
                "runtime-review",
                {
                    "task": job["task"],
                    "seed": job["seed"],
                    "candidate": candidate,
                    "runtime_evidence": evidence,
                    "observed_run": runtime_review_view(evidence),
                    "candidate_hash": tested_hash,
                },
            )
            ids = [f["id"] for f in review["findings"]]
            if len(ids) != len(set(ids)) or (
                review["verdict"] == "no_blockers"
                and any(f["severity"] == "blocking" for f in review["findings"])
            ):
                raise ValueError("Invalid runtime review findings/verdict")
            feedback = {
                "review": review,
                "runtime_evidence": evidence,
                "reviewed_artifact_hash": tested_hash,
                "final_decision_required": True,
                "remaining_runtime_revisions": max_attempts - index,
                "instruction": "这是运行后复核。逐条裁决；被测模型失败不等于题目无效。仅修题目实质问题。"
                + (
                    "剩余一次修订重跑，修改后必须重新运行，不新增审核循环。"
                    if index < max_attempts
                    else "本次已是最后验证，没有剩余修订重跑额度。非关键建议只记诊断；若仍需实质修改，交付将标记为修订后待验证，不能声称已验证。"
                ),
            }
            author = stage(
                f"owner-runtime-{index}",
                "owner",
                author_input,
                {
                    "directory": str(previous_dir),
                    "checkpoint_hash": read(previous_dir / "conversation-hash.json")["sha256"],
                    "feedback": feedback,
                },
            )
            history = [f for r in reviews for f in r["review"]["findings"]]
            validate_owner(author, schemas["owner"], review["findings"], history)
            previous_dir = output / f"owner-runtime-{index}"
            reviews.append({"review": review, "artifact_hash": tested_hash, "kind": "runtime"})
            attempts.append(
                {
                    "directory": str(directory),
                    "artifact_hash": tested_hash,
                    "manifest": manifest,
                    "review": review,
                    "adjudications": author["adjudications"],
                }
            )
            common = dict(
                author=author,
                reviews=reviews,
                feasibility=feasibility,
                runtime_performed=True,
                runtime_attempts=attempts,
                final_artifact_hash=sha(author["artifact"]),
            )
            if author["decision"] == "reject":
                return finish("runtime_case_rejected", **common)
            if author["decision"] != "deliver":
                return finish("runtime_validation_incomplete", **common)
            write(output / "delivery.json", author["artifact"])
            if sha(author["artifact"]) != tested_hash:
                continue
            decisions = {a["finding_id"]: a for a in author["adjudications"]}
            unresolved = [
                f
                for f in review["findings"]
                if f["severity"] == "blocking"
                and (decisions[f["id"]]["decision"] != "reject" or not decisions[f["id"]]["evidence"])
            ]
            # Model pass/fail is intentionally NOT a case-quality gate.
            if manifest.get("status") == "completed" and manifest.get("eligible") and not unresolved:
                write(output / "validated-delivery.json", author["artifact"])
                return finish(
                    "runtime_validated",
                    full_pipeline_complete=True,
                    final_revision_reviewed=True,
                    validation_scope="one_observed_run",
                    **common,
                )
            return finish("runtime_validation_needs_attention", **common)
        return finish("runtime_revision_unvalidated", **common)

    original = {"task": job["task"], "seed": job["seed"]}
    if job.get("family_generation") is not None:
        from rho_bench.production.family_policy import FamilyPolicy

        original["family_generation"] = FamilyPolicy.model_validate(job["family_generation"]).model_dump()
    if job.get("runtime_authoring_context") is not None:
        original["runtime_authoring_context"] = job["runtime_authoring_context"]
    try:
        if job.get("resume_author_from"):
            prior = Path(job["resume_author_from"]).resolve()
            with (prior / ".lock").open("a") as guard:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                prior_result = read(prior / "result.json")
            if prior_result["status"] != "execution_incomplete":
                raise ValueError("Author recovery requires a settled incomplete execution")
            original_job = read(prior / "job.json")
            for key in ("task", "seed", "artifact_schema"):
                if original_job[key] != job[key]:
                    raise ValueError("Recovery changed original task: " + key)
            # Resume the already-submitted author response. The review is not rerun.
            checkpoint = prior / "owner-1"
            if read(checkpoint / "status.json")["status"] != "submitted":
                raise ValueError("Diagnose an unfinished author checkpoint separately")
            review = read(prior / "review-1/artifact.json")
            reviewed_hash = sha(read(prior / "owner-0/artifact.json")["artifact"])
            author_input = read(prior / "owner-0.spec.json")["input"]
            write(
                output / "recovery.json",
                {
                    "from": str(prior),
                    "reason": prior_result["error"],
                    "author_checkpoint": str(checkpoint),
                    "scope": "complete submission decisions; preserve original Seed, material, author context and independent review",
                },
            )
            feedback = {
                "review": review,
                "reviewed_artifact_hash": reviewed_hash,
                "remaining_review_rounds": 0,
                "final_decision_required": True,
                "integrity_error": prior_result["error"],
                "instruction": "上一提交的题包已经保存，但最终决定和逐条审核裁决不完整。这是同一轮提交补正，不重新审核或重做正确题包。逐条记录accept/partial/reject及依据，最后deliver或有证据reject；完整性检查会在提交工具中反馈。",
            }
            author = stage(
                "owner-recovery",
                "owner",
                author_input,
                {
                    "directory": str(checkpoint),
                    "checkpoint_hash": read(checkpoint / "conversation-hash.json")["sha256"],
                    "feedback": feedback,
                },
            )
            validate_owner(author, schemas["owner"], review["findings"])
            validate_owner_contract(author, review["findings"], final_required=True)
            reviews = [{"review": review, "artifact_hash": reviewed_hash}]
            state = outcome(author, review, reviewed_hash)
            if state.startswith("author_delivered_"):
                write(output / "delivery.json", author["artifact"])
                if job.get("runtime_validation"):
                    return validate_runtime(
                        author, author_input, output / "owner-recovery", reviews, author_input["feasibility"]
                    )
            return finish(
                state,
                author=author,
                reviews=reviews,
                feasibility=author_input["feasibility"],
                final_artifact_hash=sha(author["artifact"]),
                final_revision_reviewed=sha(author["artifact"]) == reviewed_hash,
            )
        if job.get("resume_runtime_from"):
            prior = Path(job["resume_runtime_from"]).resolve()
            result = read(prior / "result.json")  # Only settled attempts may resume.
            if not job.get("runtime_validation"):
                raise ValueError("Runtime recovery needs runtime_validation")
            candidates = [
                p
                for p in prior.glob("owner-*/artifact.json")
                if (p.parent / "conversation-hash.json").exists()
            ]
            checkpoint = max(candidates, key=lambda p: p.stat().st_mtime)
            author = read(checkpoint)
            if author["decision"] != "deliver":
                raise ValueError("Runtime recovery requires an author delivery")
            original_job = read(prior / "job.json")
            for key in ("task", "seed", "artifact_schema"):
                if original_job[key] != job[key]:
                    raise ValueError("Recovery changed original task: " + key)
            # Runtime-only recoveries have no owner-0; continue from the latest
            # submitted author's actual input and conversation checkpoint.
            checkpoint_spec = checkpoint.parent.with_name(checkpoint.parent.name + ".spec.json")
            author_input = read(checkpoint_spec)["input"]
            if any(author_input.get(key) != job[key] for key in ("task", "seed")):
                raise ValueError("Recovery author checkpoint input differs from frozen task")
            write(
                output / "recovery.json",
                {
                    "from": str(prior),
                    "reason": "Fresh runtime after diagnosed infrastructure repair",
                    "author_checkpoint": str(checkpoint.parent),
                    "artifact_hash": sha(author["artifact"]),
                },
            )
            return validate_runtime(
                author,
                author_input,
                checkpoint.parent,
                result.get("reviews", []),
                author_input["feasibility"],
            )
        feasibility = stage("seed-check", "seed", original)
        if feasibility["status"] == "infeasible":
            if not feasibility["evidence"]:
                raise ValueError("Infeasible Seed needs explicit conflict evidence")
            return finish("seed_rejected", feasibility=feasibility)
        author_input = {
            **original,
            "feasibility": feasibility,
            "initial_artifact": job.get("initial_artifact"),
        }
        author = stage("owner-0", "owner", author_input)
        validate_owner(author, schemas["owner"], [])
        if author["decision"] == "reject":
            return finish("seed_rejected", author=author)
        previous_dir = output / "owner-0"
        reviews = []
        for i in range(1, max_reviews + 1):
            reference_evidence = {}
            if job.get("scene_kind") == "saas":
                from rho_bench.scenes.saas.replay import validate_reference

                reference_evidence = {
                    "reference_replay": validate_reference(
                        author["artifact"], read(files["runtime_assets"]), previous_dir / "reference-replays"
                    ),
                    "reference_review_instruction": "你就是本轮参考回放语义审核者。逐项判断 comparison.semantic_checks 的 actual 是否满足 points，并在 reference_semantics 对每个原始 path 恰好返回一次 pass/fail/unknown 及理由。程序 pending_semantic 表示等待你的判断，不是还需另一个审批；已满足时明确pass，不因尚未记录你的结果而阻塞。不满足或无法确认时另记录有路径和证据的 blocking finding。仍需核对参考调用对应的真实客户授权与业务条件。",
                }
            review = stage(
                f"review-{i}",
                "review",
                {
                    **original,
                    "candidate": author["artifact"],
                    **({"family_plan": author["family_plan"]} if "family_plan" in author else {}),
                    **reference_evidence,
                    "prior_reviews": reviews,
                    "author_adjudications": author["adjudications"],
                },
            )
            ids = [f["id"] for f in review["findings"]]
            if len(ids) != len(set(ids)):
                raise ValueError("Duplicate review finding IDs")
            if review["verdict"] == "no_blockers" and any(
                f["severity"] == "blocking" for f in review["findings"]
            ):
                raise ValueError("Review verdict contradicts blocking findings")
            reviewed_hash = sha(author["artifact"])
            reviews.append({"review": review, "artifact_hash": reviewed_hash})
            feedback = {
                "review": review,
                "reviewed_artifact_hash": reviewed_hash,
                "remaining_review_rounds": 0,
                "final_decision_required": True,
                "instruction": "本次反馈后由你最终裁决deliver或reject；一般建议只记录，不再发起审核循环。",
            }
            continuation = {
                "directory": str(previous_dir),
                "checkpoint_hash": read(previous_dir / "conversation-hash.json")["sha256"],
                "feedback": feedback,
            }
            author = stage(f"owner-{i}", "owner", author_input, continuation)
            validate_owner(
                author,
                schemas["owner"],
                review["findings"],
                [f for previous in reviews[:-1] for f in previous["review"]["findings"]],
            )
            state = outcome(author, review, reviewed_hash)
            if state:
                if state.startswith("author_delivered_"):
                    write(output / "delivery.json", author["artifact"])
                if state.startswith("author_delivered_") and job.get("runtime_validation"):
                    return validate_runtime(author, author_input, output / f"owner-{i}", reviews, feasibility)
                return finish(
                    state,
                    author=author,
                    reviews=reviews,
                    feasibility=feasibility,
                    final_artifact_hash=sha(author["artifact"]),
                    final_revision_reviewed=sha(author["artifact"]) == reviewed_hash,
                )
            previous_dir = output / f"owner-{i}"
        return finish(
            "incomplete_review_limit",
            author=author,
            reviews=reviews,
            reason="Author did not make a final deliver/reject decision after the single review; no extra loop",
        )
    except Exception as error:
        finish("execution_incomplete", error=str(error))
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--jobs", required=True, type=Path, help="JSON list of case-owner jobs")
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--workers", type=int, default=50)
    p.add_argument(
        "--with-families",
        action="store_true",
        help="Plan and produce 3–5 member SaaS families in the primary owner workflow",
    )
    p.add_argument("--runtime-source", type=Path, help="Verified source snapshot for post-generation trial")
    p.add_argument("--runtime-persona", type=Path, help="Customer Persona JSON for post-generation trial")
    p.add_argument("--runtime-model", default="gpt-6-sol")
    a = p.parse_args()
    jobs = read(a.jobs)
    if not 1 <= a.workers <= 50 or not jobs:
        p.error("Use 1..50 workers and nonempty jobs")
    if bool(a.runtime_source) != bool(a.runtime_persona):
        p.error("--runtime-source and --runtime-persona must be supplied together")
    if a.runtime_source:
        jobs = [
            {
                **job,
                "runtime_validation": {
                    "source_snapshot": str(a.runtime_source.resolve()),
                    "persona": str(a.runtime_persona.resolve()),
                    "model": a.runtime_model,
                },
            }
            for job in jobs
        ]
    if a.with_families:
        from rho_bench.production.family_policy import FamilyPolicy

        if any(j.get("scene_kind") != "saas" or not j.get("runtime_validation") for j in jobs):
            p.error("--with-families currently requires SaaS jobs with runtime_validation")
        jobs = [{**j, "family_generation": FamilyPolicy().model_dump()} for j in jobs]
    a.output.mkdir(parents=True, exist_ok=False)

    def one(pair):
        index, job = pair
        try:
            return run(job, a.output / f"case-{index:03}")
        except Exception as error:
            return {"status": "execution_incomplete", "error": str(error)}

    from rho_bench.orchestration.scheduler import Scheduler

    result = Scheduler(root=a.output / "scheduler", limit=a.workers).map(
        one, enumerate(jobs, 1), workers=a.workers
    )
    write(a.output / "summary.json", result)
    print(json.dumps([{"status": r["status"]} for r in result]))


if __name__ == "__main__":
    main()
