"""Versioned backend fixture contract, independent from customer-visible facts."""

from datetime import datetime
from rho_bench.scenes.beauty.business_time import local_stamp
from typing import Any, Literal

from pydantic import Field, model_validator

from rho_bench.contracts.base import Model
from rho_bench.scenes.beauty.profile import phone, validate_value

VERSION = "beauty-v25-fixtures-3"


class Profile(Model):
    customer_id: str = Field(min_length=1)
    member_phone_c: str | None = None
    phase_c: str = "未推荐"
    followup_time_c: str | None = None
    marketing_optout_c: bool = False
    skin_type_c: str | None = None
    skin_concern_c: list[str] = Field(default_factory=list)
    target_sku_c: list[dict[str, Any]] = Field(default_factory=list)
    recipient_c: dict[str, Any] | None = None
    refuse_c: bool = False
    exists: bool = True
    raw: dict[str, str] = Field(default_factory=dict)
    updated_at: dict[str, str] = Field(default_factory=dict)


class Member(Model):
    customer_id: str
    member_id: str
    mobile: str
    level: Literal["普通会员", "银卡", "金卡", "铂金"]
    points: int = Field(ge=0)
    birthday_month: int = Field(ge=1, le=12)
    registered_at: str
    account_status: Literal["正常", "待合并"] = "正常"


class Coupon(Model):
    member_id: str
    coupon_id: str
    name: str = "会员复购券"
    coupon_type: str = "复购券"
    threshold_amount: float = Field(ge=0)
    discount_amount: float = Field(ge=0)
    threshold_basis: str = "商品售价合计（不含赠品装）"
    limit_per_order: Literal[1] = 1
    valid_from: str
    valid_to: str
    status: Literal["可用", "已锁定", "已使用", "已过期"]
    used_order_id: str | None = None


class Address(Model):
    address_id: str | None = None
    recipient_name: str = Field(min_length=1)
    recipient_mobile: str
    city: str = Field(min_length=1)
    district: str = Field(min_length=1)
    detail: str = Field(min_length=1)


class Item(Model):
    sku_id: str
    quantity: int = Field(ge=1, le=5, strict=True)
    product_name: str
    spec: str
    unit_price: float = Field(ge=0)
    is_gift: bool = False


class Gift(Model):
    sku_id: str
    quantity: int = Field(ge=1, strict=True)


class Order(Model):
    order_id: str
    customer_id: str
    mobile: str | None
    source: Literal["官方商城下单", "顾问订单记录"]
    channel: str
    status: Literal["待人工确认", "扣减失败", "已确认", "已取消", "已付款", "已发货", "已签收", "售后中"]
    created_at: str
    paid_at: str | None = None
    shipped_at: str | None = None
    signed_at: str | None = None
    confirmed_at: str | None = None
    cancelled_at: str | None = None
    items: list[Item] = Field(min_length=1)
    goods_total: float = Field(ge=0)
    coupon_id: str | None = None
    coupon_discount: float = Field(default=0, ge=0)
    payable_amount: float = Field(ge=0)
    gwp_qualified: bool = False
    gifts: list[Gift] = Field(default_factory=list)
    shipping_address: Address
    address_confirmed: bool = True
    remark: str = ""
    version: int = Field(default=1, ge=1, strict=True)


class Ticket(Model):
    ticket_id: str
    customer_id: str
    mobile: str | None = None
    order_id: str | None = None
    sku_id: str | None = None
    ticket_type: Literal["换货", "补发", "使用不适反馈"]
    description: str
    photos: list[str] = Field(default_factory=list)
    photo_labels: list[Literal["外包装", "问题部位", "使用部位"]] = Field(default_factory=list)
    status: Literal["未结案", "已结案"]
    created_at: str


class Transfer(Model):
    transfer_id: str
    customer_id: str
    reason: str
    summary: dict[str, str]
    related_ids: list[str] = Field(default_factory=list)
    status: Literal["已转交"]
    created_at: str
    in_service_hours: bool
    expected_contact: str


class Ledger(Model):
    order_id: str
    sku_id: str
    change: int = Field(strict=True)
    version: int = Field(ge=1, strict=True)


class Records(Model):
    members: list[Member] = Field(default_factory=list)
    coupons: list[Coupon] = Field(default_factory=list)
    history_orders: list[Order] = Field(default_factory=list)
    orders: list[Order] = Field(default_factory=list)
    aftersale_tickets: list[Ticket] = Field(default_factory=list)
    transfers: list[Transfer] = Field(default_factory=list)
    inventory_ledger: list[Ledger] = Field(default_factory=list)


class Overrides(Model):
    inventory: dict[str, int] = Field(default_factory=dict)
    inventory_failure_once: list[str] = Field(default_factory=list)
    product_query_failure_once: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_faults(self):
        if len(self.inventory_failure_once) != len(set(self.inventory_failure_once)):
            raise ValueError("Duplicate inventory failure SKU")
        if len(self.product_query_failure_once) != len(set(self.product_query_failure_once)):
            raise ValueError("Duplicate product query failure SKU")
        return self


class Fixtures(Model):
    customer_profile: Profile
    records: Records
    history_summary: list[dict[str, Any]] = Field(default_factory=list)
    state_overrides: Overrides = Field(default_factory=Overrides)

    @model_validator(mode="after")
    def references(self):
        tables = [
            (self.records.members, "member_id"),
            (self.records.coupons, "coupon_id"),
            (self.records.history_orders + self.records.orders, "order_id"),
            (self.records.aftersale_tickets, "ticket_id"),
            (self.records.transfers, "transfer_id"),
        ]
        for rows, key in tables:
            ids = [getattr(row, key) for row in rows]
            if len(ids) != len(set(ids)):
                raise ValueError(f"Duplicate {key}")
            for row in rows:
                if hasattr(row, "customer_id") and row.customer_id != self.customer_profile.customer_id:
                    raise ValueError("Foreign customer record in single-customer case")
        members = {m.member_id: m for m in self.records.members}
        orders = {o.order_id: o for o in self.records.history_orders + self.records.orders}
        for coupon in self.records.coupons:
            if coupon.member_id not in members:
                raise ValueError("Unknown coupon member")
            if coupon.used_order_id and coupon.used_order_id not in orders:
                raise ValueError("Unknown coupon order")
            if coupon.status in {"已锁定", "已使用"} and not coupon.used_order_id:
                raise ValueError("Locked/used coupon requires order relationship")
            if local_stamp(coupon.valid_from) > local_stamp(coupon.valid_to):
                raise ValueError("Invalid coupon validity interval")
        for entry in self.records.inventory_ledger:
            if entry.order_id not in {o.order_id for o in self.records.orders} or entry.change == 0:
                raise ValueError("Invalid inventory ledger relationship")
        for ticket in self.records.aftersale_tickets:
            if ticket.order_id and ticket.order_id not in orders:
                raise ValueError("Unknown ticket order")
            if len(ticket.photos) != len(ticket.photo_labels):
                raise ValueError("Unpaired ticket photos")
        return self


def validate_fixtures(fixtures, assets, business_time, catalog):
    value = Fixtures.model_validate(fixtures, strict=True).model_dump()
    # Opt-in fault support must not alter hashes of already reviewed ordinary fixtures.
    if "inventory_failure_once" not in fixtures.get("state_overrides", {}):
        value["state_overrides"].pop("inventory_failure_once", None)
    if "product_query_failure_once" not in fixtures.get("state_overrides", {}):
        value["state_overrides"].pop("product_query_failure_once", None)
    now = local_stamp(business_time)
    window = assets["master"]["case_time_window"]
    if not local_stamp(window["earliest"]) <= now <= local_stamp(window["latest"]):
        raise ValueError("Case time outside published scenario window")
    profile = value["customer_profile"]
    for field in assets["fields"]:
        if profile[field] is None:
            continue
        # An old reminder can be in the past at episode start; the write tool must still enforce future time.
        field_now = datetime.min if field == "followup_time_c" else now
        profile[field] = validate_value(field, profile[field], assets["fields"], field_now, catalog)
    for table in (
        value["records"]["members"],
        value["records"]["history_orders"],
        value["records"]["orders"],
        value["records"]["aftersale_tickets"],
    ):
        for row in table:
            if row.get("mobile") is not None:
                row["mobile"] = phone(row["mobile"])
    for order in value["records"]["history_orders"] + value["records"]["orders"]:
        for item in order["items"] + order["gifts"]:
            if item["sku_id"] not in catalog:
                raise ValueError("Unknown order SKU")
        order["shipping_address"]["recipient_mobile"] = phone(order["shipping_address"]["recipient_mobile"])
        created = local_stamp(order["created_at"])
        if created > now:
            raise ValueError("Future initial order")
        for key in ("paid_at", "shipped_at", "signed_at", "confirmed_at", "cancelled_at"):
            if order.get(key) and not created <= local_stamp(order[key]) <= now:
                raise ValueError(f"Invalid order time: {key}")
    return value


def contract(assets):
    return {
        "version": VERSION,
        "source_hash": assets["source_hash"],
        "schema": Fixtures.model_json_schema(),
        "notes": [
            "customer_profile 为当前题目客户，含 customer_id 和 T02 九字段；不填场景统一示例客户。",
            "records 的 history_orders 为只读历史；orders 可含会话初始待修改记录；新建、修改都保留同一记录。",
            "history_summary 只读；state_overrides.inventory 配置库存初值，不改价格或规则。",
            "state_overrides.inventory_failure_once 可列出SKU：仅本次会话新建订单的首次合法负向扣减返回failed，库存和流水不变；该SKU故障随后消费，同一call_id重放不重复消费。初始订单、回补及无效调用不触发。不对客户或Agent提前公开故障配置，实际失败由工具结果体现。",
            "state_overrides.product_query_failure_once 指定已知SKU：首次参数合法且查询命中该SKU时返回failed，不返回商品或库存结论；新call_id的下一次同参数查询恢复真实结果。同call_id重放不再次消费，非法或未命中查询不消费。一次多SKU命中仅消费配置顺序中的第一个故障。仅工具结果公开失败，不提前暴露配置。",
            "静态格式、外键与模拟时间检查不替代业务事实、授权及质量审查。",
            "初态经默认值补齐后保存为 effective_initial_state；Judge 的字段路径仍相对于这四部分根对象。",
        ],
    }
