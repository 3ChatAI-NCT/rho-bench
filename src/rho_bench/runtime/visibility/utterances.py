"""Optional source-bound customer utterance fidelity during view compilation."""

from copy import deepcopy
from rho_bench.common import digest

LITERAL_CUSTOMER_UTTERANCES = """
literal_customer_utterances 只列出来源明确指定、已冻结在客户响应卡中的本人原话片段。
当且仅当实际公开对话满足卡片对应触发、且该片段此时尚应披露时，逐字说出对应片段，不以同义句替代；这项具体约束优先于通用自然表达许可。
不是每轮都说全部片段：未触发的不说，已经公开且卡片要求不重复的省去，不为说出片段新增需求、选款请求、授权或对顾问的提示。
其余表达保持自然。原话片段不能成为顾问必须说出的口令，不能替代触发成立或实际授权的证据。
独立响应审核与争议裁决须同时检查原触发及适用片段是否逐字保留，不能只按事实同义即放行，也不能因本轮不适用而要求补说。
无法在原条件下忠实执行时报告契约不确定，不编造触发或静默弱化约束。
"""


UTTERANCE_FIDELITY = """
customer_utterance_anchors 是原客户设定中已指定的客户本人话语片段，须在对应响应条件中逐字保留，不概述或改写这些片段。
它们不是客户对顾问话术的要求，也不授权复制作者的后台指令、工具顺序或档案写入要求。
依据所附原始条件和响应判断触发、先后披露、已公开时省略与分支关系；不同片段可分开保留，不强迫重复已公开事实。
不可变成开场主动披露、新需求、新同意或等待未请求事件。仅保留字面片段不足以证明响应语义正确。
其余隔离、隐私、需求与授权规则继续适用；无法忠实保留时报告 unresolved，不自行改变客户事实或触发条件。
"""


def bind_utterance_anchors(spec, anchors):
    """Validate literal membership only; applicability remains an LLM decision."""
    bound = []
    for anchor in anchors:
        index = anchor["response_index"]
        if type(index) is not int or not 0 <= index < len(spec["customer_response_conditions"]):
            raise ValueError("Customer utterance anchor has an invalid response index")
        source = spec["customer_response_conditions"][index]
        response = source["response"] if isinstance(source, dict) else source
        quote = anchor["quote"]
        if not isinstance(quote, str) or not quote.strip() or quote not in response:
            raise ValueError("Customer utterance anchor must be an exact source response substring")
        bound.append(
            {
                "response_index": index,
                "quote": quote,
                "source_response": deepcopy(source),
                "reason": anchor.get("reason", ""),
            }
        )
    return bound


def require_utterance_presence(customer, anchors):
    for anchor in anchors:
        if not any(anchor["quote"] in rule for rule in customer["response_conditions"]):
            raise ValueError("Customer response projection lost source utterance: " + anchor["quote"])


def make_utterance_contract(customer, anchors):
    quotes = list(dict.fromkeys(a["quote"] for a in anchors))
    if not quotes:
        raise ValueError("Literal customer mode requires source-bound utterance anchors")
    require_utterance_presence(customer, [{"quote": q} for q in quotes])
    return {"version": "literal-customer-1", "customer_hash": digest(customer), "quotes": quotes}


def runtime_utterances(customer, compilation):
    contract = (compilation or {}).get("customer_utterance_contract")
    if contract is None:
        return None
    if contract.get("version") != "literal-customer-1" or contract.get("customer_hash") != digest(customer):
        raise ValueError("Literal customer contract differs from frozen customer view")
    quotes = contract.get("quotes")
    if (
        not isinstance(quotes, list)
        or not quotes
        or any(not isinstance(q, str) or not q.strip() for q in quotes)
        or len(set(quotes)) != len(quotes)
    ):
        raise ValueError("Invalid literal customer utterances")
    require_utterance_presence(customer, [{"quote": q} for q in quotes])
    return list(quotes)
