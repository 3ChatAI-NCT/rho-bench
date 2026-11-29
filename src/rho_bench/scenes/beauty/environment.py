"""T01 tool dispatcher and transactional case database. No conversation policy engine."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError

from rho_bench.common import digest
from rho_bench.runtime.environment.documents import DocumentWorkspace
from rho_bench.scenes.beauty.fixtures import validate_fixtures
from rho_bench.scenes.beauty.business_time import local_stamp
from rho_bench.scenes.beauty.profile import phone, validate_value


def result(data=None, status="success", message=None):
    row = {"status": status, "data": deepcopy(data)}
    if message:
        row["message"] = message
    return row


def found(rows):
    return result(
        rows[0] if len(rows) == 1 else rows or None,
        "success" if len(rows) == 1 else "multiple" if rows else "not_found",
    )


def stamp(value):
    return local_stamp(value)


class BeautyV25(DocumentWorkspace):
    def __init__(
        self, fixtures, runtime, log, workspace, manifest, assets, *, retriever=None, ticket_matcher=None
    ):
        self.runtime, self.log = runtime, log
        self.workspace, self.document_manifest = Path(workspace).resolve(), manifest
        self.assets, self.retriever = deepcopy(assets), retriever
        self.ticket_matcher = ticket_matcher
        self.call_cache = {}
        self.document_tools = {n: getattr(self, n) for n in ("read", "grep", "find", "ls")}
        self.tools = {**self.document_tools, **{n: getattr(self, n) for n in assets["tools"]}}
        self.validators = {
            n: Draft202012Validator(t["api_definition"]["input_schema"]) for n, t in assets["tools"].items()
        }
        self.state = deepcopy(fixtures)
        self.profile = self.state["customer_profile"]
        if not isinstance(self.profile.get("customer_id"), str) or not self.profile["customer_id"]:
            raise ValueError("Case customer_id is required; never borrowed from scene examples")
        self.records = self.state["records"]
        for name in (
            "members",
            "coupons",
            "history_orders",
            "orders",
            "aftersale_tickets",
            "transfers",
            "inventory_ledger",
        ):
            self.records.setdefault(name, [])
        self.state.setdefault("history_summary", [])
        overrides = self.state.setdefault("state_overrides", {})
        if set(overrides) - {"inventory", "inventory_failure_once", "product_query_failure_once"}:
            raise ValueError("Undeclared state override; add an explicit versioned adapter contract")
        master = assets["master"]
        all_products = master["products"] + master["gift_sets"] + master["gifts"]
        series = {s["id"]: s["name"] for s in master["series"]}
        self.catalog = {
            p["sku"]: {
                "sku_id": p["sku"],
                "product_name": p["name"],
                "series": series[p["series"]],
                "category": p.get("category", p.get("type", "赠品")),
                "spec": p.get("spec", "礼盒"),
                "price": p["price"],
                "purchase_limit_per_order": master["order"]["max_qty_per_sku"],
                "sale_status": p["sale_status"],
                "nickname": p.get("nickname", ""),
            }
            for p in all_products
        }
        self.state = validate_fixtures(self.state, assets, runtime["datetime"], self.catalog)
        self.profile, self.records = self.state["customer_profile"], self.state["records"]
        overrides = self.state["state_overrides"]
        stock = deepcopy(master["initial_stock"])
        if not set(overrides.get("inventory", {})) <= set(stock):
            raise ValueError("Unknown inventory override SKU")
        stock.update(overrides.get("inventory", {}))
        if any(type(q) is not int or q < 0 for q in stock.values()):
            raise ValueError("Invalid stock")
        overrides["inventory"] = stock
        if not set(overrides.get("inventory_failure_once", [])) <= set(stock):
            raise ValueError("Unknown inventory failure SKU")
        if not set(overrides.get("product_query_failure_once", [])) <= set(self.catalog):
            raise ValueError("Unknown product query failure SKU")
        self.initial = deepcopy(self.state)
        self.initial_order_ids = {o["order_id"] for o in self.records["orders"]}

    @property
    def now(self):
        return stamp(self.runtime["datetime"])

    @property
    def customer_id(self):
        return self.profile["customer_id"]

    def tool_schemas(self):
        business = [
            {
                "type": "function",
                "function": {
                    "name": n,
                    "description": t["api_definition"]["description"],
                    "parameters": deepcopy(t["api_definition"]["input_schema"]),
                },
            }
            for n, t in self.assets["tools"].items()
        ]
        documents = [
            {
                "type": "function",
                "function": {
                    "name": n,
                    "description": fn.__doc__,
                    "parameters": fn.arguments_model.model_json_schema(),
                },
            }
            for n, fn in self.document_tools.items()
        ]
        return business + documents

    def call(self, name, arguments, call_id, turn):
        signature = digest([name, arguments])
        self.log.add("tool_attempt", turn, name=name, arguments=deepcopy(arguments), call_id=call_id)
        if call_id in self.call_cache:
            old, response = self.call_cache[call_id]
            if old != signature:
                raise ValueError("Call ID reused with different arguments")
            self.log.add(
                "tool",
                turn,
                name=name,
                arguments=deepcopy(arguments),
                call_id=call_id,
                result=deepcopy(response),
                cached=True,
            )
            return deepcopy(response)
        before = deepcopy(self.state)
        try:
            if name in self.validators:
                self.validators[name].validate(arguments)
                response = getattr(self, name)(**arguments)
            elif name in self.document_tools:
                fn = self.document_tools[name]
                parsed = fn.arguments_model.model_validate(arguments)
                response = result(fn(**parsed.model_dump()))
            else:
                raise ValueError("Unknown tool")
        except (ValueError, KeyError, TypeError, ValidationError) as exc:
            self.state = before
            self.profile, self.records = self.state["customer_profile"], self.state["records"]
            response = result(status="invalid_param", message=str(exc).split("\n")[0][:500])
        except Exception:
            self.state = before
            self.profile, self.records = self.state["customer_profile"], self.state["records"]
            self.log.add("tool_error", turn, name=name, call_id=call_id, error="adapter_failure")
            raise
        event = self.log.add(
            "tool", turn, name=name, arguments=deepcopy(arguments), call_id=call_id, result=deepcopy(response)
        )
        if self.state != before:
            self.log.add(
                "state_change",
                turn,
                tool_event=event["id"],
                before_hash=digest(before),
                after_hash=digest(self.state),
                changes={
                    k: {"before": before[k], "after": deepcopy(v)}
                    for k, v in self.state.items()
                    if before[k] != v
                },
            )
        self.call_cache[call_id] = signature, deepcopy(response)
        return response

    def query_customer_field(self, fields=None):
        if self.profile.get("exists") is False:
            return result(status="not_found")
        selection = set(fields if fields is not None else [*self.assets["fields"], "history_summary"])
        data = {
            "customer_id": self.customer_id,
            "fields": {k: deepcopy(self.profile.get(k)) for k in self.assets["fields"] if k in selection},
        }
        if "history_summary" in selection:
            data["history_summary"] = deepcopy(self.state["history_summary"])
        return result(data)

    def update_customer_field(self, field, value, raw=None):
        value = validate_value(
            field, value, self.assets["fields"], self.now, self.catalog, self.profile.get(field)
        )
        self.profile[field] = value
        self.profile["exists"] = True
        self.profile.setdefault("updated_at", {})[field] = self.now.isoformat()
        if raw is not None:
            self.profile.setdefault("raw", {})[field] = raw
        return result({"field": field, "value": value, "updated_at": self.now.isoformat()})

    def query_member(self, mobile):
        mobile = phone(mobile)
        members = [m for m in self.records["members"] if phone(m["mobile"]) == mobile]
        rows = []
        for m in members:
            keys = ["member_id", "level", "registered_at", "account_status"]
            if len(members) == 1:
                keys += ["points", "birthday_month"]
            row = {k: m[k] for k in keys if k in m}
            row["mobile_masked"] = "*" * (len(mobile) - 4) + mobile[-4:]
            if len(members) == 1:
                row["coupons"] = [
                    {k: deepcopy(v) for k, v in c.items() if k not in {"member_id", "customer_id"}}
                    for c in self.records["coupons"]
                    if c["member_id"] == m["member_id"] and c["valid_from"][:7] == self.now.strftime("%Y-%m")
                ]
            rows.append(row)
        return found(rows)

    def _public_order(self, row):
        return {k: deepcopy(v) for k, v in row.items() if k not in {"customer_id", "mobile", "version"}}

    def query_orders(
        self,
        order_id=None,
        mobile=None,
        status=None,
        product_keyword=None,
        created_from=None,
        created_to=None,
    ):
        rows = self.records["history_orders"] + self.records["orders"]
        if order_id:
            rows = [o for o in rows if o["order_id"] == order_id]
        else:
            if mobile is None:
                raise ValueError("order_id 与 mobile 至少传入一个")
            mobile = phone(mobile)
            rows = [o for o in rows if o.get("mobile") is not None and phone(o["mobile"]) == mobile]
            if status is not None:
                rows = [o for o in rows if o["status"] in status]
            if product_keyword:
                rows = [o for o in rows if any(product_keyword in i["product_name"] for i in o["items"])]
            for date in (created_from, created_to):
                if date is not None:
                    datetime.strptime(date, "%Y-%m-%d")
            rows = [
                o
                for o in rows
                if (created_from is None or o["created_at"][:10] >= created_from)
                and (created_to is None or o["created_at"][:10] <= created_to)
            ]
        return found(
            [self._public_order(o) for o in sorted(rows, key=lambda o: o["created_at"], reverse=True)]
        )

    def query_product(self, sku_id=None, keyword=None, spec=None):
        if sku_id:
            rows = [self.catalog[sku_id]] if sku_id in self.catalog else []
        elif keyword:
            rows = [
                p
                for p in self.catalog.values()
                if any(keyword in p[k] for k in ("product_name", "nickname", "series"))
                and (spec is None or p["spec"] == spec)
            ]
        else:
            raise ValueError("sku_id 与 keyword 至少传入一个")
        faults = self.state["state_overrides"].get("product_query_failure_once", [])
        matched = {p["sku_id"] for p in rows}
        fault = next((sku for sku in faults if sku in matched), None)
        if fault is not None:
            faults.remove(fault)
            return result(status="failed", message="商品查询暂时失败，未取得商品及库存信息。")
        activities = [
            {
                "activity_id": a["id"],
                "name": a["name"],
                "valid_from": stamp(a["start"]).isoformat(),
                "valid_to": (stamp(a["end"]) + timedelta(seconds=59)).isoformat() if a.get("end") else None,
                "published": a.get("published", True),
            }
            for a in self.assets["master"]["activities"]
            if a["id"] in {"ACT-GWP", "ACT-D11-PRESALE"}
        ]
        return found(
            [
                {
                    **{k: v for k, v in p.items() if k != "nickname"},
                    "stock": self.state["state_overrides"]["inventory"][p["sku_id"]],
                    "activities": activities if p["sale_status"] != "仅作赠品" else [],
                }
                for p in rows
            ]
        )

    def search_knowledge(self, query, documents=None, top_k=5):
        if self.retriever is None:
            return result(status="error", message="Knowledge retriever is not configured")
        return self.retriever.search(query, documents, top_k)

    def _order(self, order_id):
        return next((r for r in self.records["orders"] if r["order_id"] == order_id), None)

    def _price(self, items, coupon_id, order_id):
        if not items or len({i["sku_id"] for i in items}) != len(items):
            raise ValueError("Nonempty, unique SKU list required")
        lines, total = [], Decimal(0)
        for item in items:
            p = self.catalog[item["sku_id"]]
            if p["sale_status"] != "在售" or not 1 <= item["quantity"] <= p["purchase_limit_per_order"]:
                raise ValueError("SKU cannot be sold or quantity exceeds limit")
            total += Decimal(str(p["price"])) * item["quantity"]
            lines.append(
                {
                    **item,
                    "product_name": p["product_name"],
                    "spec": p["spec"],
                    "unit_price": p["price"],
                    "is_gift": False,
                }
            )
        discount = Decimal(0)
        if coupon_id:
            coupon = next((c for c in self.records["coupons"] if c["coupon_id"] == coupon_id), None)
            if coupon is None:
                raise ValueError("Unknown coupon")
            members = {
                m["member_id"] for m in self.records["members"] if m["customer_id"] == self.customer_id
            }
            available = coupon["status"] == "可用" or (
                coupon["status"] == "已锁定" and coupon.get("used_order_id") == order_id
            )
            if (
                coupon["member_id"] not in members
                or not available
                or not stamp(coupon["valid_from"]) <= self.now <= stamp(coupon["valid_to"])
            ):
                raise ValueError("Coupon not available to customer")
            if total < Decimal(str(coupon["threshold_amount"])):
                raise ValueError("Coupon threshold not met")
            discount = Decimal(str(coupon["discount_amount"]))
        payable = total - discount
        if payable < 0:
            raise ValueError("Negative payable amount")
        activity = next(a for a in self.assets["master"]["activities"] if a["id"] == "ACT-GWP")
        qualified = stamp(activity["start"]) <= self.now <= stamp(activity["end"]) + timedelta(
            seconds=59
        ) and payable >= Decimal(str(activity["threshold_after_coupon"]))
        gifts = [{"sku_id": g["sku"], "quantity": g["qty"]} for g in activity["gifts"]] if qualified else []
        return {
            "items": lines,
            "goods_total": float(total),
            "coupon_id": coupon_id or None,
            "coupon_discount": float(discount),
            "payable_amount": float(payable),
            "gwp_qualified": qualified,
            "gifts": gifts,
        }

    def _coupon_lock(self, old, new, order_id):
        for c in self.records["coupons"]:
            if old and c["coupon_id"] == old and c.get("used_order_id") == order_id:
                c.update(status="可用", used_order_id=None)
            if new and c["coupon_id"] == new:
                c.update(status="已锁定", used_order_id=order_id)

    def _id(self, table, field, prefix):
        used = {r[field] for r in self.records[table]}
        index = len(used) + 1
        while f"{prefix}-{self.now:%Y%m%d}-{index:04}" in used:
            index += 1
        return f"{prefix}-{self.now:%Y%m%d}-{index:04}"

    def create_order_record(
        self, items, address_confirmed, coupon_id=None, address_id=None, new_address=None, remark=""
    ):
        if address_confirmed is not True or (address_id is None) == (new_address is None):
            raise ValueError("Confirmed address_id or new_address, exclusively, required")
        if new_address:
            address = {**new_address, "recipient_mobile": phone(new_address["recipient_mobile"])}
        else:
            matches = [
                o["shipping_address"]
                for o in self.records["history_orders"] + self.records["orders"]
                if o.get("customer_id") == self.customer_id
                and o["shipping_address"].get("address_id") == address_id
            ]
            if not matches:
                raise ValueError("Unknown customer address_id")
            address = deepcopy(matches[0])
        order_id = self._id("orders", "order_id", "SO")
        priced = self._price(items, coupon_id, order_id)
        row = {
            "order_id": order_id,
            "customer_id": self.customer_id,
            "mobile": (
                phone(self.profile["member_phone_c"])
                if self.profile.get("member_phone_c") is not None
                else None
            ),
            "source": "顾问订单记录",
            "channel": "官方商城",
            "status": "待人工确认",
            "created_at": self.now.isoformat(),
            **priced,
            "shipping_address": address,
            "address_confirmed": True,
            "remark": remark,
            "version": 1,
        }
        self._coupon_lock(None, coupon_id, order_id)
        self.records["orders"].append(row)
        return result(self._public_order(row))

    def _pending_inventory(self, order):
        target = Counter()
        if order["status"] != "已取消":
            for item in order["items"] + order["gifts"]:
                target[item["sku_id"]] -= item["quantity"]
        applied = Counter()
        for entry in self.records["inventory_ledger"]:
            if entry["order_id"] == order["order_id"]:
                applied[entry["sku_id"]] += entry["change"]
        return {
            sku: target[sku] - applied[sku]
            for sku in target.keys() | applied.keys()
            if target[sku] != applied[sku]
        }

    def update_inventory(self, order_id, sku_id, change):
        order = self._order(order_id)
        if order is None or sku_id not in (
            {i["sku_id"] for i in order["items"] + order["gifts"]}
            | {i["sku_id"] for i in self.records["inventory_ledger"] if i["order_id"] == order_id}
        ):
            return result(status="not_found")
        if order["status"] not in {"待人工确认", "已取消"}:
            raise ValueError("Order status does not allow inventory changes")
        pending = self._pending_inventory(order)
        if change == 0 or pending.get(sku_id) != change:
            raise ValueError("Change must equal the unapplied order inventory difference")
        stock = self.state["state_overrides"]["inventory"]
        if stock[sku_id] + change < 0:
            raise ValueError("库存不足，库存不变")
        faults = self.state["state_overrides"].get("inventory_failure_once", [])
        if change < 0 and order_id not in self.initial_order_ids and sku_id in faults:
            faults.remove(sku_id)
            return result(status="failed", message="库存扣减失败，库存未变，请按业务流程处理。")
        stock[sku_id] += change
        self.records["inventory_ledger"].append(
            {"order_id": order_id, "sku_id": sku_id, "change": change, "version": order["version"]}
        )
        return result(
            {"order_id": order_id, "sku_id": sku_id, "change": change, "stock_after": stock[sku_id]}
        )

    def update_order_record(self, order_id, action, items=None, coupon_id=None, remark=None):
        order = self._order(order_id)
        if order is None:
            return result(status="not_found")
        if order["status"] != "待人工确认":
            raise ValueError("Only 待人工确认 orders may be changed")
        if action == "修改":
            if items is None:
                raise ValueError("Complete item list required")
            old_coupon = order["coupon_id"]
            selected = old_coupon if coupon_id is None else coupon_id or None
            priced = self._price(items, selected, order_id)
            self._coupon_lock(old_coupon, selected, order_id)
            order.update(priced)
            if remark is not None:
                order["remark"] = remark
        elif action == "取消":
            order.update(status="已取消", cancelled_at=self.now.isoformat())
            self._coupon_lock(order["coupon_id"], None, order_id)
        elif action == "标记扣减失败":
            order["status"] = "扣减失败"
        order["version"] += 1
        pending = (
            []
            if action == "标记扣减失败"
            else [{"sku_id": s, "change": c} for s, c in sorted(self._pending_inventory(order).items())]
        )
        return result({**self._public_order(order), "inventory_changes": pending})

    def query_aftersale_ticket(self, mobile, status="全部"):
        mobile = phone(mobile)
        return found(
            [
                {k: v for k, v in t.items() if k not in {"mobile", "customer_id"}}
                for t in self.records["aftersale_tickets"]
                if t.get("mobile") is not None
                and phone(t["mobile"]) == mobile
                and (status == "全部" or t["status"] == status)
            ]
        )

    def create_aftersale_ticket(
        self, ticket_type, description, order_id=None, sku_id=None, photos=None, photo_labels=None
    ):
        photos, photo_labels = photos or [], photo_labels or []
        if len(photos) != len(photo_labels):
            raise ValueError("Photo labels must correspond to photos")
        order = next(
            (o for o in self.records["history_orders"] + self.records["orders"] if o["order_id"] == order_id),
            None,
        )
        if order_id is not None and (
            order is None or order["channel"] != "官方商城" or order["customer_id"] != self.customer_id
        ):
            raise ValueError("Unknown official customer order")
        if sku_id is not None and (
            sku_id not in self.catalog or (order and sku_id not in {i["sku_id"] for i in order["items"]})
        ):
            raise ValueError("SKU/order mismatch")
        if ticket_type in {"换货", "补发"}:
            if not order or not sku_id or not {"外包装", "问题部位"} <= set(photo_labels):
                raise ValueError("Order, SKU and packaging/problem photos required")
            if not order.get("signed_at") or not timedelta(0) <= self.now - stamp(
                order["signed_at"]
            ) <= timedelta(hours=48):
                raise ValueError("Outside 48-hour quality window")
        related = [
            t
            for t in self.records["aftersale_tickets"]
            if t.get("customer_id") == self.customer_id
            and t.get("order_id") == order_id
            and t["status"] == "未结案"
        ]
        current = {
            "order_id": order_id,
            "sku_id": sku_id,
            "ticket_type": ticket_type,
            "description": description,
        }
        if any(all(t.get(k) == v for k, v in current.items()) for t in related):
            raise ValueError("An identical unresolved request already exists")
        if related:
            if self.ticket_matcher is None:
                return result(status="error", message="Existing ticket requires semantic request matching")
            match = self.ticket_matcher(current, related)
            if match == "same_request":
                raise ValueError("An unresolved ticket already covers this request")
            if match != "different_request":
                return result(
                    status="error", message="Unable to determine whether this request is already covered"
                )
        row = {
            "ticket_id": self._id("aftersale_tickets", "ticket_id", "TK"),
            "ticket_type": ticket_type,
            "customer_id": self.customer_id,
            "mobile": self.profile.get("member_phone_c"),
            "order_id": order_id,
            "sku_id": sku_id,
            "description": description,
            "photos": photos,
            "photo_labels": photo_labels,
            "status": "未结案",
            "created_at": self.now.isoformat(),
        }
        self.records["aftersale_tickets"].append(row)
        return result({k: row[k] for k in ("ticket_id", "ticket_type", "order_id", "status", "created_at")})

    def transfer_to_human(self, reason, summary, related_ids=None):
        hours = self.assets["master"]["service"]["human_service_hours"]
        within = hours["start"] <= self.now.strftime("%H:%M") < hours["end"]
        row = {
            "transfer_id": self._id("transfers", "transfer_id", "TR"),
            "customer_id": self.customer_id,
            "reason": reason,
            "summary": deepcopy(summary),
            "related_ids": related_ids or [],
            "status": "已转交",
            "created_at": self.now.isoformat(),
            "in_service_hours": within,
            "expected_contact": "尽快联系"
            if within
            else self.assets["master"]["service"]["off_hours_contact"],
        }
        self.records["transfers"].append(row)
        return result({k: row[k] for k in ("transfer_id", "status", "in_service_hours", "expected_contact")})
