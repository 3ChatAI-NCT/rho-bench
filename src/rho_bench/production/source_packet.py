"""Lossless source serialization, with exact duplicate-library proof."""

from copy import deepcopy
import yaml
from rho_bench.common import digest


def compact_documents(documents):
    result = {}
    for identity, document in documents.items():
        blocks = document["blocks"]
        locations = [b["location"] for b in blocks]
        if len(locations) != len(set(locations)):
            raise ValueError("Cannot compact duplicate document locations")
        if any(set(b) != {"location", "text"} for b in blocks):
            # Keep richer extraction data verbatim rather than dropping annotations.
            result[identity] = deepcopy(document)
            continue
        result[identity] = {**deepcopy(document), "blocks": {b["location"]: b["text"] for b in blocks}}
    return result


def primary_payload(payload, context):
    value = deepcopy(payload)
    value["materials"] = compact_documents(context["documents"])
    matches = []
    for identity, document in context["documents"].items():
        if not document["name"].endswith("业务要素库.yaml"):
            continue
        decoded = yaml.safe_load("\n".join(b["text"] for b in document["blocks"]))
        if decoded == context["inputs"]["cards"]:
            matches.append(identity)
    if len(matches) == 1:
        cards = context["inputs"]["cards"]["elements"]
        value["business_cards"] = {
            "exact_source_document_id": matches[0],
            "exact_parsed_content_hash": digest(context["inputs"]["cards"]),
            "elements": [
                {"id": c["element_id"], "branches": [b["branch_id"] for b in c.get("branches", [])]}
                for c in cards
            ],
            "note": "完整业务卡片已逐字包含在materials上述文档；其YAML解析结果与结构化卡片完全相等，此处仅列合法ID，不重复传整库。",
        }
    # Rendered runtime files are kept: unlike the card library, a byte-identical
    # source rendering is not yet proven for every file. No guessed deduplication.
    value["material_format"] = "blocks若为字典则key是原location，value是完整原文；所有位置和字符保留。"
    return value
