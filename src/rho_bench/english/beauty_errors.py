"""Render the business tools' parameterized errors with their pretranslated English templates."""

import re
from string import Formatter

TEMPLATES = (
    "{field} 字段类型不正确",
    "{field} 不在允许的枚举中",
    "{sku} 会员抢先购期间仅限会员",
    "商品 {sku} 当前不可下单",
    "复购券 {coupon_id} 不可用或未达到用券门槛",
    "订单 {order_id} 的状态为“{status}”，不能在对话中修改或取消",
    "订单 {order_id} 不是本客户的官方小程序商城订单",
    "订单 {order_id} 签收已超过 48 小时，不能创建换货或补发工单，请转人工核验",
    "订单 {order_id} 已有未结案的{ticket_type}工单，不重复创建",
)


def pattern(template):
    chunks = []
    for literal, slot, _, _ in Formatter().parse(template):
        chunks.append(re.escape(literal))
        if slot is not None:
            chunks.append(f"(?P<{slot}>[^\n]+?)")
    return re.compile("".join(chunks))


PATTERNS = [(template, pattern(template)) for template in TEMPLATES]


def render(text, translate):
    if text in TEMPLATES:
        return None
    for template, regex in PATTERNS:
        match = regex.fullmatch(text)
        if match is None:
            continue
        raw = match.groupdict()
        wording = translate(template)
        slots = []
        for _, name, spec, conversion in Formatter().parse(wording):
            if name is None:
                continue
            if spec or conversion:
                raise ValueError("Unexpected formatting in translated tool error")
            slots.append(name)
        if sorted(slots) != sorted(raw):
            raise ValueError("Translated tool error changed its placeholders")
        return wording.format_map({key: translate(value) for key, value in raw.items()})
    return None
