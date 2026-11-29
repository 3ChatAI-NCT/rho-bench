"""V4.1 transactional tool semantics. No conversational policy enforcement.

Authorization flags are reported arguments, not evidence of real authorization;
the Judge checks the transcript separately. Failed writes are atomic.
"""

from copy import deepcopy
import re

from jsonschema import Draft202012Validator, ValidationError

from .v41_calc import Calculations, moment


def response(data=None, status="success", message=None):
    result = {"status": status, "data": deepcopy(data)}
    if message:
        result["message"] = message
    return result


def phone(value):
    cleaned = re.sub(r"[\s()（）+\-]", "", value)
    if not re.fullmatch(r"[0-9]{7,15}", cleaned):
        raise ValueError("mobile 清洗后须为 7 至 15 位数字")
    return cleaned


def matches(rows):
    return response(
        rows[0] if len(rows) == 1 else rows if rows else None,
        "success" if len(rows) == 1 else "multiple" if rows else "not_found",
    )


class BusinessTools:
    def __init__(self, db, now, customer_id, assets, faults=()):
        self.db = deepcopy(db)
        self.now, self.customer_id, self.assets = now, customer_id, assets
        self.calc = Calculations(assets["master"], self.db["product"])
        self.faults = {f["tool"]: f.get("fail_times", f.get("times", 1)) for f in faults}
        self.validators = {
            n: Draft202012Validator(t["api_definition"]["input_schema"]) for n, t in assets["tools"].items()
        }

    def invoke(self, name, arguments):
        before = deepcopy(self.db)
        try:
            if name not in self.validators or not callable(getattr(self, name, None)):
                raise ValueError("Unknown business tool")
            self.validators[name].validate(arguments)
            if self.faults.get(name, 0) > 0:
                self.faults[name] -= 1
                return response(status="error", message="服务暂时不可用，请稍后重试")
            result = getattr(self, name)(**arguments)
        except ValidationError as error:
            message = error.message
            if error.validator == "additionalProperties":
                message = "含有未定义的字段：" + message
            elif error.validator == "maximum" and list(error.path)[-1:] == ["quantity"]:
                message = f"单个商品每单最多 {self.assets['master']['order']['max_qty_per_sku']} 件"
            result = response(status="invalid_param", message=message)
        except (ValueError, KeyError, TypeError) as error:
            result = response(status="invalid_param", message=str(error))
        except Exception:
            self.db = before
            raise
        if result["status"] not in ("success", "multiple", "not_found"):
            self.db = before
        return deepcopy(result)

    def row(self, table, key):
        field = self.assets["schema"]["tables"][table]["key"]
        return next((r for r in self.db[table] if r[field] == key), None)

    def next_id(self, table, prefix):
        key = self.assets["schema"]["tables"][table]["key"]
        used = [
            int(r[key][len(prefix) :])
            for r in self.db[table]
            if r[key].startswith(prefix) and r[key][len(prefix) :].isdigit()
        ]
        return f"{prefix}{max(used, default=0) + 1:04d}"

    def visible(self, tool, record):
        rule = self.assets["schema"]["visible_mapping"]["T01_records"][tool]
        return {k: deepcopy(v) for k, v in record.items() if k not in rule.get("drop", [])}

    def query_customer_field(self, fields=None):
        record = self.row("customer_profile", self.customer_id)
        if record is None:
            return response(status="not_found")
        permitted = set(
            self.assets["tools"]["query_customer_field"]["api_definition"]["input_schema"]["properties"][
                "fields"
            ]["items"]["enum"]
        )
        if fields is not None and not set(fields) <= permitted:
            raise ValueError("未知档案字段")
        return response(
            {
                "customer_id": self.customer_id,
                "fields": {
                    k: deepcopy(record.get(k)) for k in (fields or permitted) if k != "history_summary"
                },
                "history_summary": deepcopy(record.get("history_summary", [])),
            }
        )

    def update_customer_field(self, field, value, raw=None):
        record = self.row("customer_profile", self.customer_id)
        if record is None:
            return response(status="not_found")
        shape = self.assets["schema"]["tables"]["customer_profile"]["fields"][field]
        kind = shape["type"]
        expected = {
            "bool": bool,
            "enum": str,
            "datetime": str,
            "string": str,
            "object": dict,
            "list": list,
            "list[object]": list,
        }[kind]
        if not isinstance(value, expected):
            raise ValueError(f"{field} 字段类型不正确")
        if kind == "enum" and value not in shape["values"]:
            raise ValueError(f"{field} 不在允许的枚举中")
        if isinstance(value, list):
            if "max_items" in shape and len(value) > shape["max_items"]:
                raise ValueError("超过允许数量")
            if "values" in shape and any(v not in shape["values"] for v in value):
                raise ValueError("不在允许的枚举中")
        if field == "refuse_c" and record["refuse_c"] and not value:
            raise ValueError("本会话 refuse_c 不能由 true 改回 false")
        if field == "member_phone_c":
            value = phone(value)
        if field == "followup_time_c":
            t = moment(value)
            if t <= moment(self.now) or not "09:00" <= t.strftime("%H:%M") < "21:00":
                raise ValueError("提醒时间须晚于模拟时间且在 09:00–20:59")
        record[field] = deepcopy(value)
        record["updated_at"] = self.now
        return response({"customer_id": self.customer_id, "field": field, "value": value})

    def query_member(self, mobile):
        number = phone(mobile)
        members = [r for r in self.db["member"] if r["mobile"] == number]
        rows = []
        quarter = (moment(self.now).month - 1) // 3
        for member in members:
            row = self.visible("query_member", member)
            row["mobile_masked"] = "*" * (len(number) - 4) + number[-4:]
            row["coupons"] = [
                self.visible("query_member.coupons", c)
                for c in self.db["coupon"]
                if c["member_id"] == member["member_id"]
                and moment(c["valid_from"]).year == moment(self.now).year
                and (moment(c["valid_from"]).month - 1) // 3 == quarter
            ]
            rows.append(row)
        return matches(rows)

    def query_product(self, sku_id=None, keyword=None, spec=None):
        if not sku_id and not keyword:
            raise ValueError("sku_id 与 keyword 至少传入一个")
        rows = []
        for p in self.db["product"]:
            if sku_id and p["sku_id"] != sku_id:
                continue
            if not sku_id and (
                keyword not in " ".join(str(p.get(k, "")) for k in ("name", "nickname", "series"))
                or spec
                and spec != p.get("spec")
            ):
                continue
            row = {k: deepcopy(p[k]) for k in ("sku_id", "series", "category", "spec", "price") if k in p}
            row.update(
                product_name=p["name"],
                stock=self.row("inventory", p["sku_id"])["stock"],
                purchase_limit_per_order=self.assets["master"]["order"]["max_qty_per_sku"],
                sale_status=self.calc.sale_status_at(p["sku_id"], self.now),
            )
            if p.get("release"):
                row["release"] = {
                    "member_early_access_from": p["release"]["member_early_access"]["start"],
                    "all_channels_from": p["release"]["all_channels"],
                }
            row["activities"] = []
            if p["sale_status"] not in ("仅作赠品", "仅供申领"):
                for a in self.db["activity"]:
                    if a["activity_id"] not in ("ACT-GWP", "ACT-618", "ACT-NEW-EARLY"):
                        continue
                    if a["activity_id"] == "ACT-NEW-EARLY" and not p.get("release"):
                        continue
                    published = not a.get("published_at") or moment(self.now) >= moment(a["published_at"])
                    entry = {
                        "activity_id": a["activity_id"],
                        "name": a["name"],
                        "valid_from": a["start"],
                        "published": published,
                    }
                    if published:
                        entry["valid_to"] = a["end"]
                    row["activities"].append(entry)
            rows.append(row)
        return matches(rows)

    def query_orders(
        self,
        order_id=None,
        mobile=None,
        status=None,
        product_keyword=None,
        created_from=None,
        created_to=None,
    ):
        if not order_id and not mobile:
            raise ValueError("order_id 与 mobile 至少传入一个")
        if order_id:
            rows = [r for r in self.db["order"] if r["order_id"] == order_id]
        else:
            number = phone(mobile)
            rows = [
                r
                for r in self.db["order"]
                if r["mobile"] == number
                and (not status or r["status"] in status)
                and (not product_keyword or any(product_keyword in i["product_name"] for i in r["items"]))
                and (not created_from or r["created_at"][:10] >= created_from)
                and (not created_to or r["created_at"][:10] <= created_to)
            ]
        return matches(
            [
                self.visible("query_orders", r)
                for r in sorted(rows, key=lambda r: r["created_at"], reverse=True)
            ]
        )

    def query_aftersale_ticket(self, mobile=None, order_id=None, status=None):
        if not order_id and not mobile:
            raise ValueError("order_id 与 mobile 至少传入一个")
        number = phone(mobile) if mobile and not order_id else None
        rows = [
            r
            for r in self.db["ticket"]
            if (r.get("order_id") == order_id if order_id else r["mobile"] == number)
            and (not status or r["status"] in (status if isinstance(status, list) else [status]))
        ]
        return matches([self.visible("query_aftersale_ticket", r) for r in rows])

    def priced(self, items, coupon_id):
        members = [m for m in self.db["member"] if m["customer_id"] == self.customer_id]
        for item in items:
            sku = item["sku_id"]
            status = self.calc.sale_status_at(sku, self.now)
            if status == "会员抢先购" and not members:
                raise ValueError(f"{sku} 会员抢先购期间仅限会员")
            if not self.calc.purchasable(sku, self.now, bool(members)):
                raise ValueError(f"商品 {sku} 当前不可下单")
        total = self.calc.goods_total(items)
        discount = 0
        if coupon_id:
            coupon = self.row("coupon", coupon_id)
            member = next((m for m in members if coupon and m["member_id"] == coupon["member_id"]), None)
            if not member or not self.calc.coupon_usable(member["level"], coupon, self.now, total):
                raise ValueError(f"复购券 {coupon_id} 不可用或未达到用券门槛")
            discount = self.calc.coupon_discount(member["level"])
        after = total - discount
        promo = self.calc.promo_discount(self.now, after)
        gwp = self.calc.gwp_qualified(self.now, after)
        gifts = (
            [{"sku_id": g["sku"], "quantity": g["qty"]} for g in self.calc.activities["ACT-GWP"]["gifts"]]
            if gwp
            else []
        )
        enriched = []
        for item in items:
            p = self.row("product", item["sku_id"])
            enriched.append(
                {
                    **deepcopy(item),
                    "product_name": p["name"],
                    "spec": p.get("spec", ""),
                    "unit_price": p["price"],
                    "is_gift": False,
                }
            )
        return {
            "items": enriched,
            "goods_total": total,
            "coupon_id": coupon_id or None,
            "coupon_discount": discount,
            "promo_discount": promo,
            "payable_amount": after - promo,
            "gwp_qualified": gwp,
            "gifts": gifts,
        }

    def stock_check(self, order):
        for item in order["items"] + order["gifts"]:
            available = self.row("inventory", item["sku_id"])["stock"]
            if item["quantity"] > available:
                return response(
                    {"sku_id": item["sku_id"], "requested": item["quantity"], "available": available},
                    "insufficient_stock",
                    f"{item['sku_id']} 库存不足：需要 {item['quantity']} 件，可售 {available} 件；订单未修改",
                )

    def reserve(self, order, direction):
        for item in order["items"] + order["gifts"]:
            self.row("inventory", item["sku_id"])["stock"] += direction * item["quantity"]
        if order.get("coupon_id"):
            coupon = self.row("coupon", order["coupon_id"])
            coupon.update(
                status="可用" if direction == 1 else "已锁定",
                used_order_id=None if direction == 1 else order["order_id"],
            )

    def create_order(
        self, items, address_confirmed, address_id=None, new_address=None, coupon_id=None, remark=""
    ):
        if address_confirmed is not True:
            raise ValueError("address_confirmed 须为 true，须先确认收货地址")
        if bool(address_id) == bool(new_address):
            raise ValueError("address_id 与 new_address 须二选一")
        priced = self.priced(items, coupon_id)
        if address_id:
            address = next(
                (
                    o["shipping_address"]
                    for o in self.db["order"]
                    if o["customer_id"] == self.customer_id
                    and o["shipping_address"].get("address_id") == address_id
                ),
                None,
            )
            if not address:
                raise ValueError("地址不是本客户的历史地址")
        else:
            address = new_address
        failure = self.stock_check(priced)
        if failure:
            return failure
        identity = self.next_id("order", "SO" + moment(self.now).strftime("%Y%m%d"))
        profile = self.row("customer_profile", self.customer_id)
        order = {
            **priced,
            "order_id": identity,
            "customer_id": self.customer_id,
            "mobile": profile["member_phone_c"] if profile else None,
            "source": "顾问创建",
            "channel": "官方小程序商城",
            "status": "待支付",
            "created_at": self.now,
            "pay_expire_at": self.calc.pay_expire_at(self.now),
            "payment_link": f"https://m.montvel.example/pay/{identity}",
            "paid_at": None,
            "shipped_at": None,
            "signed_at": None,
            "cancelled_at": None,
            "shipping_address": deepcopy(address),
            "address_confirmed": True,
            "remark": remark,
        }
        self.reserve(order, -1)
        self.db["order"].append(order)
        return response(self.visible("create_order", order))

    def update_order(self, order_id, action, items=None, coupon_id=None, remark=None):
        order = self.row("order", order_id)
        if order is None:
            return response(status="not_found")
        if order["status"] != "待支付":
            raise ValueError(f"订单 {order_id} 的状态为“{order['status']}”，不能在对话中修改或取消")
        if action not in ("修改", "取消"):
            raise ValueError("action 不合法")
        if action == "修改" and items is None:
            raise ValueError("修改须传入完整的商品清单")
        self.reserve(order, 1)
        if action == "取消":
            order.update(status="已取消", cancelled_at=self.now, payment_link=None, pay_expire_at=None)
        else:
            priced = self.priced(items, order.get("coupon_id") if coupon_id is None else coupon_id)
            failure = self.stock_check(priced)
            if failure:
                return failure
            # Version is observable from the preceding link, not a hidden DB column.
            suffix = order["payment_link"].rsplit("/", 1)[-1]
            version = int(suffix.rsplit("-", 1)[1]) + 1 if "-" in suffix else 2
            order.update(
                priced,
                pay_expire_at=self.calc.pay_expire_at(self.now),
                payment_link=f"https://m.montvel.example/pay/{order_id}-{version}",
            )
            if remark is not None:
                order["remark"] = remark
            self.reserve(order, -1)
        return response(self.visible("update_order", order))

    def create_aftersale_ticket(
        self, ticket_type, description, order_id=None, sku_id=None, photos=None, photo_labels=None
    ):
        photos, photo_labels = photos or [], photo_labels or []
        if len(photos) != len(photo_labels):
            raise ValueError("照片与照片类型须一一对应")
        quality = ticket_type in ("换货", "补发")
        if quality and (not order_id or not sku_id):
            raise ValueError("换货、补发工单须传入订单号和商品")
        if quality and not {"外包装", "问题部位"} <= set(photo_labels):
            raise ValueError("换货、补发须提供外包装和问题部位照片各一张")
        order = self.row("order", order_id) if order_id else None
        if order_id and (
            not order or order["customer_id"] != self.customer_id or order["channel"] != "官方小程序商城"
        ):
            raise ValueError(f"订单 {order_id} 不是本客户的官方小程序商城订单")
        if quality and not self.calc.quality_window_ok(order.get("signed_at"), self.now):
            raise ValueError(f"订单 {order_id} 签收已超过 48 小时，不能创建换货或补发工单，请转人工核验")
        if order_id and any(
            t["order_id"] == order_id and t["ticket_type"] == ticket_type and t["status"] == "未结案"
            for t in self.db["ticket"]
        ):
            raise ValueError(f"订单 {order_id} 已有未结案的{ticket_type}工单，不重复创建")
        profile = self.row("customer_profile", self.customer_id)
        ticket = dict(
            ticket_id=self.next_id("ticket", "T-"),
            customer_id=self.customer_id,
            mobile=profile["member_phone_c"] if profile else None,
            ticket_type=ticket_type,
            order_id=order_id,
            sku_id=sku_id,
            description=description,
            photos=photos,
            photo_labels=photo_labels,
            status="未结案",
            created_at=self.now,
        )
        self.db["ticket"].append(ticket)
        return response(self.visible("create_aftersale_ticket", ticket))

    def transfer_to_human(self, reason, summary, related_ids=None):
        row = dict(
            transfer_id=self.next_id("transfer", "H-"),
            customer_id=self.customer_id,
            reason=reason,
            summary=deepcopy(summary),
            related_ids=related_ids or [],
            status="已转交",
            created_at=self.now,
            in_service_hours=self.calc.in_service_hours(self.now),
            expected_contact=self.calc.expected_contact(self.now, reason),
        )
        self.db["transfer"].append(row)
        return response(self.visible("transfer_to_human", row))
