"""Copy explicitly referenced evidence into author inputs without semantic selection."""

from copy import deepcopy
import hashlib
from pathlib import Path

from rho_bench.common import read


class SeedMaterials:
    def __init__(self, cards, document_paths):
        self.cards = cards
        self.units = {}
        for index, card in enumerate(cards):
            self.units[card["element_id"]] = index
            for branch in card.get("branches", []):
                self.units[branch["branch_id"]] = index
        self.documents = {}
        for path in document_paths:
            path = Path(path)
            document = read(path)
            identifier = document["id"]
            if identifier in self.documents:
                raise ValueError("Duplicate evidence document: " + identifier)
            self.documents[identifier] = {
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "blocks": {block["location"]: block["text"] for block in document["blocks"]},
            }

    def for_seed(self, seed):
        cards = []
        selected = set()
        for unit in seed["measurement"]["primary_units"]:
            index = self.units[unit]
            if index not in selected:
                cards.append(
                    {
                        "document_alias": "cards",
                        "json_pointer": f"/elements/{index}",
                        "record": deepcopy(self.cards[index]),
                    }
                )
                selected.add(index)
        blocks = []
        seen = set()
        for citation in seed["evidence"]:
            identifier, location = citation["document_id"], citation["location"]
            document = self.documents[identifier]
            text = document["blocks"][location]
            if not citation["quote"] or citation["quote"] not in text:
                raise ValueError(
                    "Seed citation is not contiguous original text: " + identifier + "/" + location
                )
            if (identifier, location) not in seen:
                blocks.append(
                    {
                        "document_id": identifier,
                        "location": location,
                        "text": text,
                        "snapshot_file_sha256": document["sha256"],
                    }
                )
                seen.add((identifier, location))
        return {
            "primary_cards": cards,
            "cited_source_blocks": blocks,
            "instruction": "这些是本Seed已显式引用的原文完整段落和主测卡片，不是完整适用规则清单或语义审批。引用使用document_id、location及原文连续片段；卡片别名不是来源文档编号。仍须查阅必要上下文、背景职责和例外，全部原件可read_document。",
        }
