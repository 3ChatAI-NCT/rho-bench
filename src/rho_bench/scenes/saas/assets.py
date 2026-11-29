"""Compile public SaaS workspace and private initialization contracts separately."""

import json
from pathlib import Path
import yaml
from rho_bench.common import digest, read
from rho_bench.scenes.beauty.assets import verified_file, mount_workspace


def compile_assets(snapshot):
    root = Path(snapshot)
    manifest = read(root / "manifest.json")
    if (
        digest({k: v for k, v in manifest.items() if k not in {"id", "content_hash"}})
        != manifest["content_hash"]
    ):
        raise ValueError("Source manifest changed")
    documents, definitions, private, provenance = {}, {}, {}, {}
    private_names = {
        "表登记.yaml": "tables",
        "预置数据约束.yaml": "constraints",
        "data_recipes.yaml": "recipes",
    }
    for row in manifest["documents"]:
        name = Path(row["name"]).name
        selected = row["visibility"] == "agent_workspace"
        if not selected and name not in private_names:
            continue
        raw = verified_file(root, row["original"], row["sha256"])
        extracted = read(root / row["extracted"])
        if extracted["document_id"] != row["id"] or digest(extracted) != row["text_hash"]:
            raise ValueError("Extraction changed: " + name)
        provenance[row["id"]] = {k: row[k] for k in ("original", "sha256", "text_hash", "visibility")}
        if name in private_names:
            private[private_names[name]] = yaml.safe_load(raw)
            continue
        if name in {"T01_系统接口说明.json", "T02_客户档案字段说明.json"}:
            definitions[name[:3]] = json.loads(raw)
        folder = "knowledge" if "/02_运行时材料_知识库/" in row["name"] else "docs"
        # Keep distinct source formats distinct; no silent overwrite of a text mirror.
        target = f"{folder}/{name}.md"
        if target in documents:
            raise ValueError("Duplicate workspace source: " + target)
        documents[target] = (
            "\n\n".join(f"<!-- {row['id']} {b['location']} -->\n{b['text']}" for b in extracted["blocks"])
            + "\n"
        )
    if set(definitions) != {"T01", "T02"} or set(private) != set(private_names.values()):
        raise ValueError("Incomplete SaaS source contracts")
    tools = {t["api_definition"]["name"]: t for t in definitions["T01"]["tools"]}
    if set(tools) != {
        "submit_lead",
        "create_followup",
        "transfer_to_human",
        "get_customer_field",
        "update_customer_field",
    }:
        raise ValueError("Unexpected SaaS tool contract")
    # V4 explicitly requires this field in T02, table registry and DB outcome contract.
    # Preserve original T01 evidence and record the adapter amendment visibly.
    amendments = []
    for tool, prop in [("get_customer_field", "fields"), ("update_customer_field", "field")]:
        shape = tools[tool]["api_definition"]["input_schema"]["properties"][prop]
        enum = shape["items"]["enum"] if prop == "fields" else shape["enum"]
        if "no_lead_reason_c" not in enum:
            enum.append("no_lead_reason_c")
            amendments.append(
                {
                    "tool": tool,
                    "field": "no_lead_reason_c",
                    "basis": "V4 表登记、T02、5-出题时怎样描述 DB 结果；补齐 T01 遗漏的枚举",
                }
            )
    documents["docs/runtime-contract-amendments.md"] = (
        "# V4 接口补充\n\nget_customer_field 与 update_customer_field 支持 no_lead_reason_c。取值及写入条件遵循 T02；此补充修正旧 T01 枚举遗漏，不改变业务条件。\n"
    )
    documents["README.md"] = (
        "# 启衡 CRM 智能售前顾问工作区\n\n根据公开规范答疑、了解需求并争取合适的销售机会。先阅读服务及线索资格规则；客户由咨询入口接入。知识库在 knowledge/ 中，使用 read/grep 查阅。\n\n"
        + "\n".join("- " + n for n in sorted(documents))
        + "\n"
    )
    value = dict(
        version="saas-v4-assets-1",
        source_id=manifest["id"],
        source_hash=manifest["content_hash"],
        documents=documents,
        knowledge={},
        tools=tools,
        fields={f["api_name"]: f for f in definitions["T02"]["fields"]},
        initialization=private,
        provenance=provenance,
        contract_amendments=amendments,
    )
    return {**value, "content_hash": digest(value)}
