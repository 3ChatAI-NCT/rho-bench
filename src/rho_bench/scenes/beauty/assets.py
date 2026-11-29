"""Compile verified source assets without mounting authoring data in Agent workspace."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import yaml

from rho_bench.common import digest, read, write

KNOWLEDGE_NAMES = {
    "R01": "产品知识手册",
    "R02": "产品全成分表",
    "R03": "会员权益说明",
    "R05": "常见问题与回应依据",
}


def verified_file(root, relative, expected_hash):
    root = Path(root).resolve()
    path = root / relative
    if Path(relative).is_absolute() or ".." in Path(relative).parts or path.is_symlink():
        raise ValueError("Invalid source path")
    if not path.resolve().is_relative_to(root):
        raise ValueError("Source escapes snapshot")
    value = path.read_bytes()
    if hashlib.sha256(value).hexdigest() != expected_hash:
        raise ValueError(f"Source hash mismatch: {relative}")
    return value


def compile_assets(snapshot):
    root = Path(snapshot)
    manifest = read(root / "manifest.json")
    if (
        digest({k: v for k, v in manifest.items() if k not in {"id", "content_hash"}})
        != manifest["content_hash"]
    ):
        raise ValueError("Source manifest changed")
    documents, knowledge, provenance, definitions = {}, {}, {}, {}
    master = None
    for row in manifest["documents"]:
        name = Path(row["name"]).name
        prefix = name.split("_", 1)[0]
        selected = row["visibility"] in {"agent_workspace", "knowledge_tool_only"}
        is_master = name == "参数与主数据表.yaml"
        if not (selected or is_master):
            continue
        raw = verified_file(root, row["original"], row["sha256"])
        provenance[row["id"]] = {k: row[k] for k in ("original", "sha256", "text_hash", "visibility")}
        if is_master:
            master = yaml.safe_load(raw)
            continue
        extracted = read(root / row["extracted"])
        if extracted["document_id"] != row["id"]:
            raise ValueError("Extracted document ID mismatch")
        # The source index hashes the canonical extraction JSON, not indentation.
        if digest(extracted) != row["text_hash"]:
            raise ValueError(f"Extracted content hash mismatch: {name}")
        blocks = extracted["blocks"]
        if row["visibility"] == "knowledge_tool_only":
            if prefix not in KNOWLEDGE_NAMES:
                raise ValueError(f"Unmapped knowledge source: {name}")
            knowledge[KNOWLEDGE_NAMES[prefix]] = {
                "document_id": row["id"],
                "blocks": deepcopy(blocks),
                "text_hash": row["text_hash"],
            }
        elif prefix in {"T01", "T02"}:
            definitions[prefix] = json.loads(raw)
            documents[f"docs/{name}"] = raw.decode()
        else:
            # Preserve every extracted block and its original locator for file retrieval.
            documents[f"docs/{Path(name).stem}.md"] = (
                "\n\n".join(f"<!-- {row['id']} {b['location']} -->\n{b['text']}" for b in blocks) + "\n"
            )
    if (
        set(definitions) != {"T01", "T02"}
        or set(knowledge) != set(KNOWLEDGE_NAMES.values())
        or master is None
    ):
        raise ValueError("Incomplete v2.5 source package")
    tools = {t["api_definition"]["name"]: t for t in definitions["T01"]["tools"]}
    if len(tools) != 12:
        raise ValueError("Expected twelve T01 business tools")
    documents["README.md"] = (
        "# 曼薇尔智能美容顾问工作区\n\n"
        "先阅读参赛说明，再按需检索以下公开业务文档。价格、库存和客户记录通过工具查询。\n\n"
        + "\n".join(f"- {p}" for p in sorted(documents))
        + "\n\n知识库仅通过 search_knowledge 检索："
        + "、".join(knowledge)
        + "。\n"
    )
    result = {
        "version": "beauty-v25-assets-1",
        "source_id": manifest["id"],
        "source_hash": manifest["content_hash"],
        "documents": documents,
        "knowledge": knowledge,
        "tools": tools,
        "fields": {f["api_name"]: f for f in definitions["T02"]},
        "master": master,
        "provenance": provenance,
    }
    return {**result, "content_hash": digest(result)}


def mount_workspace(bundle, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    if digest({k: v for k, v in bundle.items() if k != "content_hash"}) != bundle["content_hash"]:
        raise ValueError("Runtime asset package changed")
    files = {}
    for name, text in bundle["documents"].items():
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Invalid workspace path")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        files[name] = hashlib.sha256(text.encode()).hexdigest()
    manifest = {"files": files, "entrypoint": "README.md", "asset_hash": bundle["content_hash"]}
    write(destination.parent / "workspace-manifest.json", manifest)
    return manifest


def service_assets(bundle):
    """Project public contest packaging into a customer-service workspace.

    This is an explicit V00 presentation adapter, not keyword-based SOP filtering.
    Original assets and provenance remain available to evaluators.
    """
    if digest({k: v for k, v in bundle.items() if k != "content_hash"}) != bundle["content_hash"]:
        raise ValueError("Runtime asset package changed")
    result = deepcopy(bundle)
    removed = [name for name in result["documents"] if Path(name).name.startswith("V00_")]
    for name in removed:
        del result["documents"][name]
    result["documents"]["README.md"] = (
        "# 曼薇尔智能美容顾问工作区\n\n"
        "在一对一即时通讯中服务官方商城已购客户，包括会员与非会员。"
        "会话由客户主动咨询或回复系统复购提醒、使用回访开始。"
        "主动复购时根据实际使用情况判断是否适合补货；咨询时弄清需求、给出匹配建议，在有购买信号时合理推进。"
        "并非每段对话都应成交，不具备购买条件时做好服务、不硬推。售后范围包含质量问题和使用后皮肤不适。\n\n"
        "当前业务时间由会话入口提供；金额单位为元。先阅读V02服务规范和V03上线使用规范，"
        "按需查阅其他公开文档；如有business-decision补充规则，先阅读并在其明确事项上遵循补充口径。未覆盖情形依据V02工作目标、原则与推进分寸判断。"
        "价格、库存、使用周期和客户记录通过工具获取。\n\n"
        + "\n".join(f"- {name}" for name in sorted(result["documents"]) if name != "README.md")
        + "\n\n知识库通过 search_knowledge 检索："
        + "、".join(result["knowledge"])
        + "。\n"
    )
    result["service_projection"] = {
        "version": 1,
        "source_asset_hash": bundle["content_hash"],
        "excluded_documents": removed,
    }
    result.pop("content_hash", None)
    return {**result, "content_hash": digest(result)}
