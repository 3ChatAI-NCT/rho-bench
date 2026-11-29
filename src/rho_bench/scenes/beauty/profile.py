"""T02 value validation only. Consent and semantic correctness remain Judge's job."""

from copy import deepcopy
from datetime import datetime


def phone(value):
    if not isinstance(value, str):
        raise TypeError("mobile must be text")
    value = value.translate(str.maketrans("", "", " -()"))
    digits = value.removeprefix("+")
    if not (digits.isascii() and digits.isdigit() and 7 <= len(digits) <= 15):
        raise ValueError("mobile 清洗后须为 7 至 15 位数字；不接受脱敏、补位或截断号码")
    return value


def validate_value(field, value, fields, now, catalog, previous=None):
    if field not in fields:
        raise ValueError("Unknown or read-only customer field")
    enum = fields[field]["enum_values"]
    if field == "member_phone_c":
        return phone(value)
    if field in {"marketing_optout_c", "refuse_c"}:
        if type(value) is not bool:
            raise ValueError("Value must be boolean")
        if field == "refuse_c" and previous is True and value is False:
            raise ValueError("refuse_c 同一会话不能由 true 改回 false")
    elif field in {"phase_c", "skin_type_c"}:
        if not isinstance(value, str) or value not in enum:
            raise ValueError("Value is outside T02 enum")
    elif field == "followup_time_c":
        if not isinstance(value, str):
            raise ValueError("Reminder must be YYYY-MM-DD HH:mm")
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M")
        if parsed.strftime("%Y-%m-%d %H:%M") != value or parsed <= now or not 9 <= parsed.hour < 21:
            raise ValueError("Reminder must be in the future, 09:00–20:59")
    elif field == "skin_concern_c":
        if (
            not isinstance(value, list)
            or len(value) > 3
            or any(not isinstance(v, str) or v not in enum for v in value)
        ):
            raise ValueError("At most three T02 concern enum values")
    elif field == "recipient_c":
        if not isinstance(value, dict) or set(value) != {"relation", "age_range", "skin_type"}:
            raise ValueError("recipient_c requires relation, age_range, skin_type; no shipping information")
        for key, prefix in [("relation", "关系"), ("age_range", "年龄段"), ("skin_type", "肤质")]:
            if value[key] is not None and f"{prefix}:{value[key]}" not in enum:
                raise ValueError(f"Invalid recipient {key}")
    elif field == "target_sku_c":
        if not isinstance(value, list):
            raise ValueError("target_sku_c must be a list")
        for item in value:
            if not isinstance(item, dict) or set(item) != {"sku_id", "商品名称", "规格", "数量"}:
                raise ValueError("Target item requires sku_id, 商品名称, 规格, 数量")
            if item["sku_id"] not in catalog:
                raise ValueError("Unknown target SKU")
            product = catalog[item["sku_id"]]
            if item["商品名称"] != product["product_name"] or item["规格"] not in (None, product["spec"]):
                raise ValueError("Target product identity mismatch")
            if item["数量"] is not None and (type(item["数量"]) is not int or not 1 <= item["数量"] <= 5):
                raise ValueError("Target quantity must be 1–5 or null while unconfirmed")
    return deepcopy(value)
