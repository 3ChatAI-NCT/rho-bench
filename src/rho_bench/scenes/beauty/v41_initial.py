"""Deterministic V4.1 db_seed expansion, preserving explicit empty tables."""

import calendar
from copy import deepcopy
from datetime import timedelta
import re

from .v41_calc import Calculations, moment, stamp


def substitute(value, bindings):
    if isinstance(value, str) and value.startswith("$"):
        if value[1:] not in bindings:
            raise ValueError(f"Unbound fixture reference: {value}")
        return deepcopy(bindings[value[1:]])
    if isinstance(value, dict):
        return {k: substitute(v, bindings) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, bindings) for v in value]
    return deepcopy(value)


def build_initial(execution, assets):
    fixture = execution["initial_environment"]
    bindings = fixture["bindings"]
    seed = substitute(fixture.get("db_seed", {}), bindings)
    now = moment(
        execution["business_time"]["datetime"]
        if isinstance(execution["business_time"], dict)
        else execution["business_time"]
    )
    if now.tzinfo is not None:
        from zoneinfo import ZoneInfo

        now = now.astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
    customer, mobile = bindings["customer_id"], bindings["mobile"]
    schema = assets["schema"]["tables"]
    if set(seed) - set(schema):
        raise ValueError("Unknown db_seed table")
    if {"product", "activity"} & set(seed):
        raise ValueError("Product and activity tables are fixed by source")
    db = {table: [] for table in schema}
    for table in ("product", "activity"):
        db[table] = [
            {k: deepcopy(v) for k, v in row.items() if k in schema[table]["fields"]}
            for row in assets["master_tables"][table]
        ]
    db["inventory"] = deepcopy(assets["master_tables"]["inventory"])
    stocks = {r["sku_id"]: r for r in db["inventory"]}
    for row in seed.get("inventory", []):
        if row["sku_id"] not in stocks:
            raise ValueError("Unknown inventory SKU")
        stocks[row["sku_id"]].update(row)
    calc = Calculations(assets["master"], db["product"])
    # Product master data describes catalog defaults; release-window products
    # must expose the sale status that is true at this case's business time.
    for row in db["product"]:
        if row.get("release"):
            row["sale_status"] = calc.sale_status_at(row["sku_id"], now)
    for row in seed.get("customer_profile", []):
        db["customer_profile"].append(
            dict(
                customer_id=customer,
                member_phone_c=mobile,
                phase_c="未推荐",
                followup_time_c=None,
                marketing_optout_c=False,
                skin_type_c=None,
                skin_concern_c=[],
                target_sku_c=[],
                recipient_c=None,
                refuse_c=False,
                history_summary=[],
                updated_at=None,
            )
            | row
        )
    for row in seed.get("member", []):
        mid = row["member_id"]
        db["member"].append(
            dict(
                customer_id=customer,
                mobile=mobile,
                level="普通会员",
                points=0,
                birthday_month=1,
                registered_at=f"{mid[1:5]}-01-01 10:00",
                account_status="正常",
            )
            | row
        )
    month = ((now.month - 1) // 3) * 3 + 1
    quarter_end = f"{now.year}-{month + 2:02d}-{calendar.monthrange(now.year, month + 2)[1]:02d} 23:59"
    members = {m["member_id"]: m for m in db["member"]}
    coupons = seed.get(
        "coupon", [{"member_id": m["member_id"]} for m in db["member"] if calc.coupon_discount(m["level"])]
    )
    for row in coupons:
        member = members[row["member_id"]]
        db["coupon"].append(
            dict(
                coupon_id=f"CP-{now.year}{month:02d}-{member['customer_id'][-4:]}",
                member_id=member["member_id"],
                name=f"第{('一', '二', '三', '四')[(month - 1) // 3]}季度会员复购券",
                coupon_type="复购券",
                threshold_amount=assets["master"]["membership"]["repurchase_coupon"]["threshold"],
                discount_amount=calc.coupon_discount(member["level"]),
                threshold_basis="商品售价合计（不含赠品装）",
                limit_per_order=assets["master"]["membership"]["repurchase_coupon"]["limit_per_order"],
                valid_from=f"{now.year}-{month:02d}-01 00:00",
                valid_to=quarter_end,
                status="可用",
                used_order_id=None,
            )
            | row
        )
    for row in seed.get("order", []):
        order = deepcopy(row)
        signed = order.get("signed_at")
        if signed:
            signed = str(signed)
            if len(signed) == 10:
                signed += " 11:20"
            order["signed_at"] = signed
            date = moment(signed).date()
            created = order.get("created_at", f"{date - timedelta(days=2)} 20:30")
            defaults = dict(
                customer_id=customer,
                mobile=mobile,
                source="客户自助下单",
                channel="官方小程序商城",
                status="已签收",
                created_at=created,
                paid_at=stamp(moment(created) + timedelta(minutes=1)),
                shipped_at=f"{date - timedelta(days=1)} 16:20",
                cancelled_at=None,
                pay_expire_at=None,
                payment_link=None,
                coupon_id=None,
                address_confirmed=True,
                remark="",
            )
            order = defaults | order
        else:
            required = {
                "order_id",
                "status",
                "created_at",
                "items",
                "coupon_id",
                "pay_expire_at",
                "payment_link",
            }
            if required - order.keys():
                raise ValueError(
                    f"Non-signed preset order requires explicit fields: {sorted(required - order.keys())}"
                )
            order = (
                dict(
                    customer_id=customer,
                    mobile=mobile,
                    source="顾问创建",
                    channel="官方小程序商城",
                    paid_at=None,
                    shipped_at=None,
                    signed_at=None,
                    cancelled_at=None,
                    address_confirmed=True,
                    remark="",
                )
                | order
            )
        items = []
        for item in order["items"]:
            p = calc.products[item["sku_id"]]
            enriched = (
                dict(product_name=p["name"], spec=p.get("spec", ""), unit_price=p["price"], is_gift=False)
                | item
            )
            if enriched["unit_price"] != p["price"]:
                raise ValueError("Preset item price conflicts with source")
            items.append(enriched)
        order["items"] = items
        total = calc.goods_total(items)
        coupon = next((c for c in db["coupon"] if c["coupon_id"] == order.get("coupon_id")), None)
        if order.get("coupon_id") and coupon is None:
            raise ValueError("Preset order refers to missing coupon")
        discount = coupon["discount_amount"] if coupon else 0
        after = total - discount
        promo = calc.promo_discount(order["created_at"], after)
        gwp = calc.gwp_qualified(order["created_at"], after)
        derived = dict(
            goods_total=total,
            coupon_discount=discount,
            promo_discount=promo,
            payable_amount=after - promo,
            gwp_qualified=gwp,
            gifts=[{"sku_id": g["sku"], "quantity": g["qty"]} for g in calc.activities["ACT-GWP"]["gifts"]]
            if gwp
            else [],
        )
        for key, value in derived.items():
            if key in order and order[key] != value:
                raise ValueError(f"Preset order {key} disagrees with calculation")
            order[key] = value
        address = order["shipping_address"]
        if not isinstance(address, dict):
            raise ValueError(
                "Preset order shipping_address must be an object with source-defined fictional province, city, district and address fields; null cannot represent a complete historical order"
            )
        order["shipping_address"] = dict(address_id="AD1" + customer[-4:], recipient_mobile=mobile) | address
        db["order"].append(order)
    for row, original in zip(db["member"], seed.get("member", [])):
        if "points" not in original:
            row["points"] = sum(
                o["payable_amount"]
                for o in db["order"]
                if o["customer_id"] == row["customer_id"] and o.get("paid_at")
            )
    for table in ("ticket", "transfer"):
        db[table] = deepcopy(seed.get(table, []))
    validate_initial(db, stamp(now), assets)
    return {table: sorted(rows, key=lambda r: r[schema[table]["key"]]) for table, rows in db.items()}


def validate_initial(db, now, assets):
    """Integrity checks only. Source/intent correspondence remains author review."""
    now_dt = moment(now)
    tables = assets["schema"]["tables"]
    for name, records in db.items():
        definition = tables[name]
        key = definition["key"]
        if len({r[key] for r in records}) != len(records):
            raise ValueError(f"Duplicate primary key: {name}")
        for row in records:
            if not definition.get("open_fields") and set(row) - definition["fields"].keys():
                raise ValueError(f"Unknown columns in {name}")
            for field, value in row.items():
                shape = definition["fields"].get(field, {})
                if value is None:
                    continue
                if shape.get("type") == "enum" and value not in shape["values"]:
                    raise ValueError(f"Invalid enum: {name}.{field}")
                if shape.get("type") == "datetime":
                    dt = moment(value)
                    # Expiry and release windows are future-valued by definition.
                    if (
                        field
                        in {
                            "created_at",
                            "paid_at",
                            "shipped_at",
                            "signed_at",
                            "cancelled_at",
                            "registered_at",
                            "updated_at",
                        }
                        and dt > now_dt
                    ):
                        raise ValueError(f"Future historical timestamp: {name}.{field}")
    for inventory in db["inventory"]:
        if type(inventory["stock"]) is not int or inventory["stock"] < 0:
            raise ValueError("Stock must be a nonnegative integer")
    for member in db["member"]:
        if not re.fullmatch(r"M\d{9}", member["member_id"]):
            raise ValueError("Invalid member ID")
    for p in db["customer_profile"]:
        if not re.fullmatch(r"CU-\d{7}", p["customer_id"]):
            raise ValueError("Invalid customer ID")
    for order in db["order"]:
        if not re.fullmatch(r"SO\d{12}", order["order_id"]) or order["order_id"][2:10] != moment(
            order["created_at"]
        ).strftime("%Y%m%d"):
            raise ValueError("Order ID does not match creation date")
        address = order["shipping_address"]
        allowed = assets["master"]["address"]["fictional"]
        if address["district"] not in allowed.get(address["province"], {}).get(address["city"], []):
            raise ValueError("Address must use source-defined fictional geography")
        if order["status"] == "待支付" and (
            not order.get("pay_expire_at") or moment(order["pay_expire_at"]) <= now_dt
        ):
            raise ValueError("Expired pending orders must be preset as cancelled")
        if order.get("coupon_id"):
            coupon = next((c for c in db["coupon"] if c["coupon_id"] == order["coupon_id"]), None)
            if coupon is None:
                raise ValueError("Missing coupon reference")
            if order["status"] == "待支付" and (
                coupon["status"] != "已锁定" or coupon["used_order_id"] != order["order_id"]
            ):
                raise ValueError("Pending order coupon must already be locked")
    return {"status": "pass", "semantic_consistency": "requires_author_review"}
