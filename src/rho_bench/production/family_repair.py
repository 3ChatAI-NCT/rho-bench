"""Evidence-bound family field repair with immutable condition identities."""

import json
from copy import deepcopy
from typing import Any
from pydantic import Field
from rho_bench.contracts.base import Model
from rho_bench.production.research import change_at


class Edit(Model):
    path: str = Field(pattern=r"^/")
    value_json: str = Field(description="JSON-encoded replacement value at an existing path")
    reason: str


class Repair(Model):
    diagnosis: str
    edits: list[Edit] = Field(min_length=1, max_length=12)


class NativeEdit(Model):
    path: str = Field(pattern=r"^/")
    value: Any = Field(description="The replacement JSON value itself; do not JSON-encode it into a string")
    reason: str


class NativeRepair(Model):
    diagnosis: str
    edits: list[NativeEdit] = Field(min_length=1, max_length=12)


PROMPT = """本调用仅返回Repair：诊断及现有JSON Pointer字段替换列表，不重写完整题族。围绕实际失败证据做最小充分语义修复，保留此前正确的修改。修正参考调用/见证与实际条件不一致时不能放宽DB或业务判据以迎合错误参考路径。Seed、开场、共同目标不变。完整替换evaluation_edits列表时必须保留其中无关但正确的旧项。JSON路径相对candidate；value_json为替换值的完整JSON编码。单独替换/variants/实际索引/customer/response_conditions/实际索引时，目标是字符串：可以提供完整JSON字符串编码，或在value_json中编码恰好包含非空字符串condition与response的对象，程序只在该已有字段将对象无损序列化为字符串；其他字段不做类型转换。最终仍须实际回放和独立审核。"""

NATIVE_PROMPT = """本调用仅返回NativeRepair：诊断及现有JSON Pointer字段替换列表，不重写完整题族。围绕实际失败证据做最小充分语义修复，保留此前正确的修改。修正参考调用/见证与实际条件不一致时不能放宽DB或业务判据以迎合错误参考路径。Seed、开场、共同目标不变。完整替换evaluation_edits列表时必须保留其中无关但正确的旧项。JSON路径相对candidate。每项用value直接给出替换JSON值：数组就是数组，对象就是对象，普通文本就是字符串；不要再次JSON编码或转义。既有字段名evaluation_edits.value_json仍可保存直接对象/数组，它不要求模型转义。单独替换/variants/实际索引/customer/response_conditions/实际索引时，可直接提供恰好包含非空字符串condition与response的对象，程序只在该已有字符串字段将对象无损序列化为字符串；其他字段不做类型转换。Natural-Base不在variants中；不得把它的字段写到其他变体。最终仍须实际回放和独立审核。"""


def evaluation_path_index(candidate):
    """Actual existing member slots, without selecting a semantic repair."""
    return {
        v["arm"]: [
            {
                "field": e.get("field"),
                "value_pointer": f"/variants/{i}/evaluation_edits/{j}/value_json",
                "value_type": type(e["value_json"]).__name__,
            }
            for j, e in enumerate(v.get("evaluation_edits", []))
            if isinstance(e, dict) and "value_json" in e
        ]
        for i, v in enumerate(candidate["variants"])
    }


def apply_repair(candidate, repair, schema=None):
    if schema is None:
        from rho_bench.application.saas_family_expansion import ExpandedFamily

        schema = ExpandedFamily
    updated = deepcopy(candidate)
    for edit in repair["edits"]:
        try:
            if ("value" in edit) == ("value_json" in edit):
                raise ValueError("Exactly one replacement representation is required: value or value_json")
            replacement = deepcopy(edit["value"]) if "value" in edit else json.loads(edit["value_json"])
            parts = edit["path"].split("/")[1:]
            # CustomerView declares list[str], whose explicit response pairs
            # are JSON-encoded strings. Accept the same literal pair object at
            # this exact existing member field without changing its meaning.
            if (
                len(parts) == 5
                and parts[0] == "variants"
                and parts[1].isdigit()
                and parts[2:4] == ["customer", "response_conditions"]
                and parts[4].isdigit()
                and isinstance(replacement, dict)
                and set(replacement) == {"condition", "response"}
                and all(isinstance(v, str) and v.strip() for v in replacement.values())
            ):
                current = updated["variants"][int(parts[1])]["customer"]["response_conditions"][int(parts[4])]
                if isinstance(current, str):
                    replacement = json.dumps(replacement, ensure_ascii=False)
            change_at(updated, edit["path"], replacement)
        except (IndexError, KeyError, TypeError, ValueError) as error:
            arms = {v["arm"]: f"/variants/{i}" for i, v in enumerate(updated["variants"])}
            raise ValueError(
                f"Invalid existing repair target {edit['path']}: {error}. "
                f"Variant pointers: {arms}. Natural-Base is not in variants. "
                f"Existing evaluation slots: {evaluation_path_index(updated)}. "
                "A JSON-encoded string has no child paths; replace that whole field instead."
            ) from error
    updated = schema.model_validate(updated).model_dump()
    if {v["arm"]: v["opening"] for v in updated["variants"]} != {
        v["arm"]: v["opening"] for v in candidate["variants"]
    }:
        raise ValueError("Frozen condition identities and openings cannot change")
    if updated["formation_contract"]["specified_goal"] != candidate["formation_contract"]["specified_goal"]:
        raise ValueError("Frozen requested goal cannot change")
    return updated
