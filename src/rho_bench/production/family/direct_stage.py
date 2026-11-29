"""Bounded structured generation with explicit evidence and auditable Pi escalation."""

from datetime import datetime, timezone
import hashlib
import json
import time
import os
from pathlib import Path
from rho_bench.common import read, write
from rho_bench.infrastructure.models.client import Client

DIRECT_STAGES = {"measurement", "blueprint", "patch"}


def now():
    return datetime.now(timezone.utc).isoformat()


def cited_document_ids(value):
    ids = set()
    if isinstance(value, dict):
        if isinstance(value.get("document_id"), str):
            ids.add(value["document_id"])
        for child in value.values():
            ids.update(cited_document_ids(child))
    elif isinstance(value, list):
        for child in value:
            ids.update(cited_document_ids(child))
    return ids


def evidence_packet(spec):
    """Exact declared-source selection, no keyword relevance or semantic guessing."""
    documents = {name: read(path) for name, path in spec["files"].items()}
    ids = cited_document_ids(spec["input"])
    for name in ("family-seed", "seed-review-context", "reference-design", "base-case"):
        if name in documents:
            ids.update(cited_document_ids(documents[name]))
    # Structured v2 mapping references are retrieval pointers, not semantic judgments.
    # Match only exact allowed document-name prefixes so evidence sources accompany proposals.
    for ref_name in ("seed-review-context",):
        reference = documents.get(ref_name)
        if isinstance(reference, dict):
            candidate = reference.get("seed_v2_candidate", {})
            for row in candidate.get("business_element_mappings", []) + candidate.get(
                "motivation_applications", []
            ):
                for ref in row.get("source_refs", []):
                    if isinstance(ref, str):
                        for allowed in documents:
                            if "-DOC-" in allowed and (ref.startswith(allowed + "#") or ref == allowed):
                                ids.add(allowed)
    profile_names = set()
    profile_identity = None
    profile_root = os.environ.get("RHO_BENCH_SOURCE_PROFILES")
    if profile_root:
        scene = (
            (spec.get("validator") or {})
            .get("context", {})
            .get("case_validator", {})
            .get("context", {})
            .get("scene_kind")
        )
        scene = scene or spec["input"].get("scene")
        if scene:
            profile_path = Path(profile_root) / scene / "profile.json"
            if profile_path.exists():
                from rho_bench.common import digest

                profile = read(profile_path)
                profile_identity = profile["identity"]
                for row in profile["profile"]["selections"]:
                    if row["stage"] == spec["stage"]:
                        profile_names.update(row["document_names"])
                for name in profile_names:
                    if name not in documents or digest(documents[name]) != profile["source_hashes"][name]:
                        raise ValueError("Scene evidence profile source changed: " + name)
    selected, omitted = {}, {}
    for name, body in documents.items():
        path = Path(spec["files"][name])
        if "-DOC-" in name:
            include = name in ids or body.get("id") in ids or name in profile_names
        else:
            include = name in {
                "family-seed",
                "seed-review-context",
                "reference-design",
                "base-case",
                "state-shape",
                "evaluation-runtime-contract",
            }
        if include:
            selected[name] = body
        else:
            omitted[name] = {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "bytes": path.stat().st_size,
                "name": body.get("name", name) if isinstance(body, dict) else name,
            }
    # Exact runtime tool/schema/master projection; omit duplicated document bodies
    # and repeated rule text. Missing material can be retrieved by the Pi fallback.
    if spec["stage"] in ("blueprint", "patch") and "runtime-assets" in documents:
        assets = documents["runtime-assets"]
        selected["runtime-assets"] = {
            k: v
            for k, v in assets.items()
            if k in ("tools", "schema", "master", "tool_contract", "initialization", "version")
        }
    seed = documents.get("family-seed", {})
    pointer_index = {
        f"/family_design/conditions/{i}": condition.get("arm")
        for i, condition in enumerate(seed.get("family_design", {}).get("conditions", []))
    }
    return {
        "input": spec["input"],
        "documents": selected,
        "other_available_documents": omitted,
        "seed_pointer_index": pointer_index,
        "scene_profile_identity": profile_identity,
        "pointer_instruction": "These exact condition pointers resolve inside documents[family-seed]. "
        "The full Seed is already included when this index is nonempty. "
        "Source pointers start at /family_design, not /documents or /effective_context.",
        "optional_context": {
            "prior_draft_present": "own-prior-draft" in documents,
            "review_feedback_present": bool(
                spec["input"].get("review_feedback") or spec["input"].get("prior_family_review")
            ),
            "authority": "input is taken directly from the validated frozen Seed, not a summary; optional prior drafts/reviews are required ONLY when present",
        },
        "evidence_scope": "Exact declared source documents and runtime projection. Omitted documents still exist. "
        "If needed to resolve meaning, request Pi retrieval; never infer absence.",
    }


def generate_direct(spec, client_factory=Client):
    """Return artifact or None for one agentic escalation. Never erase attempts."""
    from rho_bench.production.submission import check, validation_feedback

    output = Path(spec["output"])
    audit = output.parent / (output.name + "-direct")
    audit.mkdir(parents=True, exist_ok=False)
    started = now()
    began = time.monotonic()
    schema = read(spec["schema"])
    prompt = Path(spec["prompt"]).read_text()
    packet = evidence_packet(spec)
    write(audit / "packet.json", packet)
    # Bound the inline context mechanically, never silently truncate source text.
    if len(json.dumps(packet, ensure_ascii=False)) > 350000:
        write(
            audit / "route.json",
            {
                "executor": "pi",
                "reason": "inline evidence budget exceeded",
                "started": started,
                "finished": now(),
            },
        )
        return None
    model = spec["model"]
    client = client_factory(audit / "calls", max_calls=2, timeout=min(spec["request_timeout_seconds"], 600))
    instruction = (
        prompt + "\n这是有界结构化生成，不提供检索工具。返回一个JSON对象："
        '{"decision":"deliver","artifact":符合输出schema的完整产物,"missing_evidence":[]}；'
        '若缺少必要事实或需查阅未内联材料，返回{"decision":"needs_evidence","artifact":null,'
        '"missing_evidence":[明确文档与问题]}。禁止为交付猜测规则。'
        "仅使用现有证据。修正时保留已正确的内容，不缩短成残缺草稿。\n输出artifact schema："
        + json.dumps(schema, ensure_ascii=False)
    )
    messages = [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(packet, ensure_ascii=False)},
    ]
    feedback = None
    try:
        for attempt in range(2):
            response = client.call(spec["stage"], model, messages, json_mode=True, max_tokens=24000)
            write(audit / f"response-{attempt + 1}.json", response)
            try:
                envelope = json.loads(response.get("content") or "")
                if envelope.get("decision") == "needs_evidence":
                    if not envelope.get("missing_evidence"):
                        raise ValueError("needs_evidence must name the missing documents or facts")
                    write(
                        audit / "route.json",
                        {
                            "executor": "pi",
                            "reason": "model requested evidence",
                            "missing_evidence": envelope["missing_evidence"],
                            "started": started,
                            "finished": now(),
                        },
                    )
                    return None
                if envelope.get("decision") != "deliver" or envelope.get("missing_evidence", []) != []:
                    raise ValueError("Expected deliver with no missing evidence, or explicit needs_evidence")
                if "missing_evidence" not in envelope:
                    write(
                        audit / f"envelope-normalization-{attempt + 1}.json",
                        {
                            "action": "deliver with absent optional missing_evidence treated as no retrieval request",
                            "artifact_changed": False,
                            "full_validation_required": True,
                        },
                    )
                candidate = envelope["artifact"]
                write(audit / f"candidate-{attempt + 1}.json", candidate)
                value = check({**spec, "output": str(audit / "validation")}, candidate)
            except (ValueError, KeyError, TypeError) as exc:
                feedback = validation_feedback(exc)
                write(audit / f"validation-{attempt + 1}.json", feedback)
                messages += [
                    {"role": "assistant", "content": response.get("content") or "{}"},
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "repair": feedback,
                                "instruction": "修正具体错误；保留其他完整内容。需要查材料则明确needs_evidence。",
                            },
                            ensure_ascii=False,
                        ),
                    },
                ]
                continue
            output.mkdir(parents=True, exist_ok=False)
            if (audit / "validation/reference-replays").exists():
                (output / "reference-replays").symlink_to(
                    (audit / "validation/reference-replays").resolve(), target_is_directory=True
                )
            write(output / "artifact.json", value)
            write(output / "spec.json", spec)
            (output / "system.md").write_text(prompt)
            write(
                output / "inputs.json",
                {
                    "payload": spec["input"],
                    "documents": {
                        name: {
                            "content": Path(path).read_text(),
                            "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                        }
                        for name, path in spec["files"].items()
                    },
                },
            )
            write(
                output / "status.json",
                {
                    "status": "submitted",
                    "executor": "direct-structured-1",
                    "started": started,
                    "finished": now(),
                    "elapsed_seconds": time.monotonic() - began,
                    "artifact_file_hash": hashlib.sha256((output / "artifact.json").read_bytes()).hexdigest(),
                },
            )
            write(
                audit / "route.json",
                {"executor": "direct", "attempts": attempt + 1, "started": started, "finished": now()},
            )
            return value
    except Exception as exc:
        write(audit / "failure.json", {"error_type": type(exc).__name__, "error": str(exc), "at": now()})
        raise
    write(
        audit / "route.json",
        {
            "executor": "pi",
            "reason": "bounded structured repairs exhausted",
            "feedback": feedback,
            "started": started,
            "finished": now(),
        },
    )
    return None
