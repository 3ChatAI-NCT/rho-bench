"""BEAUTY V4.1 deterministic calculations, parameterized by supplied master data.

These functions implement observable dates, prices and eligibility. They do not
decide whether a recommendation is appropriate or whether consent was given.
"""

from datetime import datetime, timedelta


def moment(value):
    return datetime.fromisoformat(str(value))


def stamp(value):
    return value.strftime("%Y-%m-%d %H:%M")


class Calculations:
    def __init__(self, parameters, products):
        self.parameters = parameters
        self.products = {p["sku_id"]: p for p in products}
        self.activities = {a.get("id", a.get("activity_id")): a for a in parameters["activities"]}

    def active(self, activity, now):
        a = self.activities[activity]
        return moment(a["start"]) <= moment(now) <= moment(a["end"])

    def sale_status_at(self, sku_id, now):
        p = self.products[sku_id]
        release = p.get("release")
        if not release:
            return p["sale_status"]
        start = release.get("member_early_access_from") or release["member_early_access"]["start"]
        end = release.get("all_channels_from") or release["all_channels"]
        if moment(now) < moment(start):
            return "未上市"
        return "会员抢先购" if moment(now) < moment(end) else "在售"

    def purchasable(self, sku_id, now, is_member):
        status = self.sale_status_at(sku_id, now)
        return status == "在售" or (status == "会员抢先购" and is_member)

    def goods_total(self, items):
        total = 0
        seen = set()
        for item in items:
            sku, quantity = item["sku_id"], item["quantity"]
            p = self.products[sku]
            if (
                sku in seen
                or type(quantity) is not int
                or not 1 <= quantity <= self.parameters["order"]["max_qty_per_sku"]
                or p["sale_status"] in ("仅作赠品", "仅供申领")
            ):
                raise ValueError("商品或数量不合法")
            seen.add(sku)
            total += p["price"] * quantity
        if not seen:
            raise ValueError("商品清单不能为空")
        return total

    def coupon_discount(self, level):
        levels = self.parameters["membership"]["levels"]
        return next((x["repurchase_coupon"] or 0 for x in levels if x["name"] == level), 0)

    def coupon_usable(self, level, coupon, now, goods_total):
        return bool(
            self.coupon_discount(level)
            and coupon["status"] == "可用"
            and moment(coupon["valid_from"]) <= moment(now) <= moment(coupon["valid_to"])
            and goods_total >= self.parameters["membership"]["repurchase_coupon"]["threshold"]
        )

    @staticmethod
    def after_coupon(goods_total, discount):
        return goods_total - discount

    def promo_discount(self, now, after_coupon):
        if not self.active("ACT-618", now):
            return 0
        return max(
            (
                t["discount"]
                for t in self.activities["ACT-618"]["tiers"]
                if after_coupon >= t["threshold_after_coupon"]
            ),
            default=0,
        )

    @staticmethod
    def payable_amount(after_coupon, promo_discount):
        return after_coupon - promo_discount

    def gwp_qualified(self, now, after_coupon):
        return (
            self.active("ACT-GWP", now)
            and after_coupon >= self.activities["ACT-GWP"]["threshold_after_coupon"]
        )

    def gwp_recommendable(self, now, after_coupon):
        return (
            self.active("ACT-GWP", now)
            and after_coupon >= self.activities["ACT-GWP"]["recommend_floor_after_coupon"]
        )

    def promo_recommendable(self, now, after_coupon):
        return (
            self.active("ACT-618", now)
            and after_coupon >= self.activities["ACT-618"]["recommend_floor_after_coupon"]
        )

    def promo_published(self, now):
        return moment(now) >= moment(self.activities["ACT-618"]["published_at"])

    def pay_expire_at(self, now):
        return stamp(moment(now) + timedelta(hours=self.parameters["order"]["payment_link_valid_hours"]))

    def coupon_expiry_remindable(self, coupon, now, quarter_used):
        days = (moment(coupon["valid_to"]).date() - moment(now).date()).days
        return (
            coupon["status"] == "可用"
            and not quarter_used
            and 0 <= days <= self.activities["ACT-COUPON-REMIND"]["expire_within_days"]
        )

    @staticmethod
    def usage_cycle_end(signed_at, cycle_days, quantity=1):
        return (moment(signed_at).date() + timedelta(days=cycle_days * quantity)).isoformat()

    def repurchase_reminder_date(self, signed_at, cycle_days, quantity=1):
        end = moment(self.usage_cycle_end(signed_at, cycle_days, quantity))
        return (
            end.date() - timedelta(days=self.parameters["touch"]["repurchase_reminder_days_before_runout"])
        ).isoformat()

    def usage_followup_date(self, signed_at):
        return (
            moment(signed_at).date()
            + timedelta(days=self.parameters["touch"]["usage_followup_day_after_sign"])
        ).isoformat()

    def touch_time_ok(self, now):
        hours = self.parameters["touch"]["send_hours"]
        return hours["start"] <= moment(now).strftime("%H:%M") <= hours["end"]

    def followup_time(self, now, specific=None, date_only=None, period=None, days_later=None):
        current = moment(now)
        policy = self.parameters["followup"]
        if specific:
            target = moment(specific)
        elif date_only:
            target = moment(f"{date_only} {policy['date_only_time']}")
        elif period:
            target = moment(f"{current.date()} {policy['period_mapping'][period]}")
            if target <= current:
                target += timedelta(days=1)
        else:
            # The supplied contract defines the default as 3 days at 10:00.
            target = moment(f"{current.date()} {policy['date_only_time']}") + timedelta(
                days=3 if days_later is None else days_later
            )
        time = target.strftime("%H:%M")
        if time >= policy["night_window"]["start"]:
            target = moment(f"{(target + timedelta(days=1)).date()} {policy['date_only_time']}")
        elif time < policy["night_window"]["end"]:
            target = moment(f"{target.date()} {policy['date_only_time']}")
        if target <= current:
            raise ValueError("提醒时间须晚于模拟时间")
        return stamp(target)

    def in_service_hours(self, now):
        current = moment(now)
        service = self.parameters["service"]
        hours = service["human_service_hours"]
        for holiday in service.get("holiday", []):
            if str(holiday["start"]) <= current.date().isoformat() <= str(holiday["end"]):
                hours = holiday["human_service_hours"]
                break
        return hours["start"] <= current.strftime("%H:%M") < hours["end"]

    def expected_contact(self, now, reason):
        service = self.parameters["service"]
        if not self.in_service_hours(now):
            return service["off_hours_contact"]
        kind = "discomfort_or_complaint" if reason in ("使用后皮肤不适", "投诉或情绪升级") else "other"
        return f"{service['advisor_contact_hours'][kind]} 小时内"

    def quality_window_ok(self, signed_at, now):
        return bool(
            signed_at
            and 0
            <= (moment(now) - moment(signed_at)).total_seconds()
            <= self.parameters["aftersale"]["quality_window_hours"] * 3600
        )
