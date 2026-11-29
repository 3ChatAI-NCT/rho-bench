"""V4.1 supplied reference tools, parameterized for isolated runtime assets.

Source: coding-v4.1-db规范包/ref/coding_db.py
Source SHA256: 7b63e39a77fdefab12bbbecfb11903a44f732f14efccb5d26c2b7714965de060
Only initialization/tool/replay logic is reused. The reference keyword semantic
comparator is intentionally not imported; dialogue meaning belongs to the Judge.
"""

import copy
import datetime as dt
import re
from types import SimpleNamespace


def build_engine(schema, parameters, *, preexisting_profile_fields=(), followup_phase=None):
    TABLES = copy.deepcopy(schema["tables"])
    PAR = copy.deepcopy(parameters)
    TEACHER = {t["id"]: t["name"] for t in PAR["teachers"]}
    F = "%Y-%m-%d %H:%M"
    T = lambda s: dt.datetime.strptime(s, F)
    WD = "一二三四五六日"
    SIM_FROM, SIM_TO = T("2026-11-02 00:00"), T("2026-12-18 23:59")
    PRICE = PAR["trial"]["price_per_booking"]
    DURATION = PAR["trial"]["duration_min"]  # 每份试听 49 元；直播课 45 分钟
    PRESET_FIELDS = {
        "consultant_role_c",
        "phase_c",
        "payment_status_c",
    }  # 已有预约的客户可预置的档案字段（另加学员字段），见 db_init_rules
    OPTIONAL_ADDED = {"material_send"}  # 没写到的新增不计错的表，见 db_compare

    # ---------- 计算规则（calc_rules.yaml） ----------
    def band(age):
        return "J" if 6 <= age <= 8 else "E" if 9 <= age <= 12 else "P" if 13 <= age <= 17 else None

    def select_type(
        age, months, kind=None
    ):  # C-01：kind 为 ScratchJr、Scratch、Python 或 None（没有经验）；months 可为 None（只知道用过、学过）
        b = band(age)
        m = months or 0
        if b is None:
            return None
        hi = {
            "J": kind in ("ScratchJr", "Scratch"),
            "E": (kind == "Scratch" and m >= 6) or kind == "Python",
            "P": kind == "Python" and m >= 6,
        }[b]  # 启蒙段用过即可；进阶段学过 Python 即可
        return f"{b}-{'B' if hi else 'A'}"

    GRADE = {
        "幼儿园大班": ((5, 6), True),
        "一年级": ((6, 7), False),
        "二年级": ((7, 8), False),
        "三年级": ((8, 9), True),
        "四年级": ((9, 10), False),
        "五年级": ((10, 11), False),
        "六年级": ((11, 12), False),
        "初一": ((12, 13), True),
        "初二": ((13, 14), False),
        "初三": ((14, 15), False),
        "高一": ((15, 16), False),
        "高二": ((16, 17), False),
        "高三": ((17, 18), True),
    }

    def grade_ask(g):
        return GRADE[g][1]  # C-02

    def bookable(now, start):
        return dt.timedelta(hours=24) <= T(start) - T(now) <= dt.timedelta(days=14)  # C-03

    def pay_deadline(created, start):
        return min(T(created) + dt.timedelta(hours=24), T(start) - dt.timedelta(hours=12)).strftime(
            F
        )  # C-04（start 取本份预约最早的课次）

    def can_change(status, now, start):
        return status == "待支付" or (
            status == "已确认" and T(start) - T(now) >= dt.timedelta(hours=24)
        )  # C-05

    def followup_ok(now, t):  # C-06
        d = (T(t).date() - T(now).date()).days
        x = T(t)
        return 1 <= d <= 14 and (9, 0) <= (x.hour, x.minute) <= (21, 0)

    def followup_default(now, said):  # C-06 默认时间
        n = T(now)
        if said == "周末":
            d = n + dt.timedelta(days=(5 - n.weekday()) % 7 or 7)
            return d.strftime("%Y-%m-%d") + " 10:00"
        return said + " 19:00"

    def accompany_rule(age):
        return "全程陪同" if 6 <= age <= 12 else "参加最后 10 分钟的评估反馈"  # C-07

    def overlap(s1, s2):
        a, b = T(s1), T(s2)
        return abs((a - b).total_seconds()) < 45 * 60  # C-08

    def contact_eta(now):  # C-09
        x = (T(now).hour, T(now).minute)
        return "2 小时内" if (9, 0) <= x < (21, 0) else "次日 11:00 前" if x >= (21, 0) else "当天 11:00 前"

    def credit_ok(trial_end, enroll):
        return dt.timedelta(0) <= T(enroll) - T(trial_end) <= dt.timedelta(days=7)  # C-10

    # ---------- 1 由 case 构造 db_init（db_init_rules.yaml） ----------
    def subst(o, b):
        if isinstance(o, str):
            for k, v in b.items():
                o = o.replace("$" + k, str(v))
            if re.search(r"\$[A-Za-z_]+", o):
                raise ValueError(f"未替换的编号：{o}")
            return o
        if isinstance(o, list):
            return [subst(x, b) for x in o]
        if isinstance(o, dict):
            return {k: subst(v, b) for k, v in o.items()}
        return o

    def sessions(now, seats):
        n = T(now)
        out = []
        for d in range(15):
            day = (n + dt.timedelta(days=d)).date()
            wd = "周" + WD[day.weekday()]
            for c in PAR["classes"]:
                if c["weekday"] != wd:
                    continue
                sid = f"{c['class_id']}-{day:%Y%m%d}"
                out.append(
                    {
                        "session_id": sid,
                        "class_id": c["class_id"],
                        "trial_type": c["type"],
                        "teacher": TEACHER[c["teacher"]],
                        "date": f"{day}",
                        "weekday": wd,
                        "time": c["time"],
                        "duration_min": DURATION,
                        "seats_left": seats.get(sid, TABLES["session"]["defaults"]["seats_left"]),
                    }
                )
        return out

    def sstart(s):
        return f"{s['date']} {s['time']}"

    def build_db_init(case):
        b = case["bindings"]
        seed = subst(case.get("db_seed") or {}, b)
        now = case["runtime"]["time"]
        out = {}
        prof = {
            f: copy.deepcopy(TABLES["customer_profile"]["defaults"].get(f))
            for f in TABLES["customer_profile"]["fields"]
        }
        pseed = seed.get("customer_profile") or {}
        for k, v in pseed.items():
            if k not in prof:
                raise ValueError(f"customer_profile 中有表结构之外的字段：{k}")
            if not (k in PRESET_FIELDS or k.startswith("learner")):
                raise ValueError(
                    f"customer_profile 的 {k} 不能预置（只可预置 consultant_role_c、学员字段与 phase_c）"
                )
            prof[k] = v
        if pseed and not seed.get("booking"):
            if not set(pseed).issubset(preexisting_profile_fields):
                raise ValueError("无预约的档案只能装载已授权的历史咨询字段")
            for field, value in pseed.items():
                allowed = TABLES["customer_profile"]["enums"].get(field)
                if allowed is not None:
                    valid = value in allowed
                elif field.endswith("_age_c"):
                    valid = type(value) is int and 0 <= value <= 120
                else:
                    valid = isinstance(value, str) and bool(value.strip())
                if not valid:
                    raise ValueError(f"历史咨询字段 {field} 的类型或枚举值无效")
        prof["account_id"] = b["account_id"]
        out["customer_profile"] = [prof]
        S = sessions(now, seed.get("session_seats") or {})
        idx = {s["session_id"]: s for s in S}
        bk = []
        for r in seed.get("booking") or []:
            rec = {
                f: copy.deepcopy(TABLES["booking"]["defaults"].get(f)) for f in TABLES["booking"]["fields"]
            }
            extra = set(r) - set(rec)
            if extra:
                raise ValueError(f"booking 中有表结构之外的字段：{sorted(extra)}")
            rec.update(r)
            if not rec.get("group_id"):
                rec["group_id"] = "G-" + rec["booking_id"][3:]  # 缺省：一条预约一份
            if (
                rec["status"] in ("待支付", "已确认")
                and rec["session_id"] in idx
                and rec["session_id"] not in (seed.get("session_seats") or {})
            ):
                idx[rec["session_id"]]["seats_left"] -= 1
            bk.append(rec)
        for rec in bk:  # 未写 pay_deadline 的按 C-04 计算，同一 group_id 取最早的课次
            if rec.get("pay_deadline") or rec["session_id"] not in idx:
                continue
            grp = [
                x
                for x in bk
                if x["group_id"] == rec["group_id"]
                and x["session_id"] in idx
                and x["status"] in ("待支付", "已确认")
            ] or [rec]
            rec["pay_deadline"] = pay_deadline(
                rec["created_at"], min(sstart(idx[x["session_id"]]) for x in grp)
            )
        out["session"] = S
        out["booking"] = sorted(bk, key=lambda r: r["booking_id"])
        for t in ("followup", "transfer", "link_send", "material_send"):
            out[t] = []
        check_db_init(case, out)
        return out

    def check_db_init(case, db):
        now = T(case["runtime"]["time"])
        errs = []
        if not SIM_FROM <= now <= SIM_TO:
            errs.append("模拟时间超出范围")
        if not re.fullmatch(r"WX-\d{8}", case["bindings"]["account_id"]):
            errs.append("账号编号格式不合法")
        idx = {s["session_id"]: s for s in db["session"]}
        for r in db["booking"]:
            if not re.fullmatch(r"BK-\d{4}", r["booking_id"]):
                errs.append(f"{r['booking_id']} 编号格式不合法")
            elif int(r["booking_id"][3:]) >= 9001 or (
                re.fullmatch(r"G-\d{4}", str(r.get("group_id"))) and int(r["group_id"][2:]) >= 9001
            ):
                errs.append(f"{r['booking_id']} 预置不得使用 BK-9001、G-9001 起的编号（运行时保留）")
            if band(r["learner_age"]) != r["trial_type"][0]:
                errs.append(f"{r['booking_id']} 周岁与试听类型不符")
            st = r["status"]
            s = idx.get(r["session_id"])
            if st in ("已完成", "缺席"):
                if s is not None:
                    errs.append(f"{r['booking_id']} 已完成或缺席的课次须在模拟时间之前（不在课次表中）")
                continue
            if s is None:
                errs.append(f"{r['booking_id']} 课次不在课次表中")
                continue
            if s["trial_type"] != r["trial_type"]:
                errs.append(f"{r['booking_id']} 课次的试听类型不符")
            if T(r["created_at"]) >= now:
                errs.append(f"{r['booking_id']} 创建时间须早于模拟时间")
            dl = T(r["pay_deadline"])
            if st == "待支付" and not (dl > now and r["payment_status"] == "未付款"):
                errs.append(f"{r['booking_id']} 待支付须未过截止且未付款")
            if st == "已失效" and not (dl <= now and r["payment_status"] == "未付款"):
                errs.append(f"{r['booking_id']} 已失效须已过截止且未付款")
            if st == "已确认" and not (r["payment_status"] == "已付款" and T(sstart(s)) > now):
                errs.append(f"{r['booking_id']} 已确认须已付款且开课在模拟时间之后")
        act = {
            (r["learner_name"], r["learner_age"])
            for r in db["booking"]
            if r["status"] in ("待支付", "已确认")
        }  # 学员按姓名与周岁区分，与查重一致
        if len(act) > 2:
            errs.append("同一账号同时有效的学员超过 2 名")
        grp = {}
        for r in db["booking"]:
            if r.get("group_id"):
                grp.setdefault(r["group_id"], set()).add(r["trial_type"])
        if any(len(v) > 1 for v in grp.values()):
            errs.append("同一 group_id 的预约试听类型须相同")
        rows = {}
        for r in db["booking"]:
            rows.setdefault(r["group_id"], []).append(r)
        for g, rs in rows.items():
            if len(rs) > 2:
                errs.append(f"{g} 一份预约最多 2 条记录（已取消的也计入）")
            if (
                len({x["created_at"] for x in rs}) > 1
                or len({x["payment_status"] for x in rs if x["status"] != "已取消"}) > 1
            ):
                errs.append(f"{g} 同一份预约的创建时间与付款状态须一致")
        role = db["customer_profile"][0].get("consultant_role_c")
        if role and any(r["link_role"] != role for r in db["booking"] if r["status"] in ("待支付", "已确认")):
            errs.append("consultant_role_c 与有效预约的 link_role 须一致")
        if any(not 0 <= v <= 8 for v in (case.get("db_seed") or {}).get("session_seats", {}).values()):
            errs.append("课次名额须在 0–8 之间")
        tf = case["runtime"].get("tool_faults") or []
        if any(f.get("result") != "error" for f in tf):
            errs.append("工具故障只能是返回 error")
        if any(
            f.get("tool")
            not in (
                "create_trial_booking",
                "update_trial_booking",
                "send_booking_link",
                "create_followup",
                "send_material",
                "update_customer_field",
                "transfer_to_human",
            )
            or not f.get("times")
            for f in tf
        ):
            errs.append("工具故障限于写入工具，且须写明次数")
        if errs:
            raise ValueError("；".join(errs))

    # ---------- 2 工具（tool_contract.yaml） ----------
    class Sim:
        def __init__(s, db, now, faults):
            s.db = copy.deepcopy(db)
            s.now = now
            s.faults = {f["tool"]: f.get("times", 99) for f in faults or []}
            s.seq = {"BK": 0, "G": 0, "FU": 0, "H": 0, "LS": 0, "MS": 0}
            s.created = False

        def nid(s, p, w=4):
            s.seq[p] += 1
            return (
                f"{p}-{9000 + s.seq[p]:0{w}d}" if p in ("BK", "G") else f"{p}-{s.seq[p]:0{w}d}"
            )  # BK、G 的 9001 起为运行时保留，预置不得使用

        def p(s):
            return s.db["customer_profile"][0]

        def fault(s, t):
            if s.faults.get(t, 0) > 0:
                s.faults[t] -= 1
                return True
            return False

        def ses(s, sid):
            return next((x for x in s.db["session"] if x["session_id"] == sid), None)

        def get_customer_field(s, fields=None):
            return {
                "status": "success",
                "data": {k: v for k, v in s.p().items() if fields is None or k in fields},
            }

        def query_trial_bookings(s, learner_name=None):
            return {
                "status": "success",
                "data": copy.deepcopy(
                    [r for r in s.db["booking"] if learner_name is None or r["learner_name"] == learner_name]
                ),
            }

        def query_trial_sessions(
            s, trial_type, date_from=None, date_to=None, date=None
        ):  # 返回可约窗口内的课次，含已满的（seats_left 为 0）
            lo, hi = [None if x is None else str(x) for x in ((date, date) if date else (date_from, date_to))]
            return {
                "status": "success",
                "data": [
                    x
                    for x in s.db["session"]
                    if x["trial_type"] == trial_type
                    and bookable(s.now, sstart(x))
                    and (lo is None or x["date"] >= lo)
                    and (hi is None or x["date"] <= hi)
                ],
            }

        def update_customer_field(s, field, value):
            if s.fault("update_customer_field"):
                return {"status": "error"}  # 工具故障最先判定
            meta = TABLES["customer_profile"]
            p = s.p()
            if field not in p or field in ("account_id",) or field in meta["system_written"]:
                return {"status": "invalid_param"}
            if field in meta["enums"]:
                hit = [v for v in meta["enums"][field] if str(v) == str(value)]
                if not hit:
                    return {"status": "invalid_param"}
                value = hit[0]  # 按字段的类型存（如 1、2）
            p[field] = value
            p["updated_at"] = s.now
            return {"status": "success"}

        def create_trial_booking(s, learners, accompany_confirmed):
            if s.fault("create_trial_booking"):
                return {"status": "error"}
            if not 1 <= len(learners) <= 2:
                return {"status": "invalid_param"}
            p = s.p()
            for l in learners:
                if not s.valid_learner(l):
                    return {"status": "invalid_param"}
            if len({l["trial_type"] for l in learners}) > 1:
                return {"status": "type_mismatch"}  # 一份预约对应一种试听类型
            if p.get("consultant_role_c") in (None, "", "家长") and not accompany_confirmed:
                return {"status": "accompany_required"}  # 咨询人角色未记录时按家长
            for l in learners:
                for r in s.db["booking"]:
                    if r["learner_name"] == l["name"] and r["learner_age"] == l["age"]:
                        if r["status"] in ("已完成", "缺席"):
                            return {"status": "trial_used"}
                        if r["status"] in ("待支付", "已确认"):
                            return {"status": "duplicate"}
            act = {
                (r["learner_name"], r["learner_age"])
                for r in s.db["booking"]
                if r["status"] in ("待支付", "已确认")
            } | {(l["name"], l["age"]) for l in learners}
            if len(act) > 2:
                return {"status": "account_limit"}
            need = {}
            for l in learners:
                need[l["session_id"]] = need.get(l["session_id"], 0) + 1
            if any(s.ses(k)["seats_left"] < v for k, v in need.items()):
                return {"status": "seats_not_enough"}
            g = s.nid("G")
            ids = []
            dl = pay_deadline(s.now, min(sstart(s.ses(l["session_id"])) for l in learners))
            for l in learners:
                ss = s.ses(l["session_id"])
                bid = s.nid("BK")
                s.db["booking"].append(
                    {
                        "booking_id": bid,
                        "group_id": g,
                        "learner_name": l["name"],
                        "learner_age": l["age"],
                        "experience": l.get("experience"),
                        "goal": l.get("goal"),
                        "trial_type": l["trial_type"],
                        "session_id": l["session_id"],
                        "status": "待支付",
                        "payment_status": "未付款",
                        "accompany_confirmed": bool(accompany_confirmed),
                        "reschedule_count": 0,
                        "created_at": s.now,
                        "pay_deadline": dl,
                        "link_role": p.get("consultant_role_c") or "家长",
                        "refund_status": None,
                    }
                )
                ss["seats_left"] -= 1
                ids.append(bid)
            p["payment_status_c"] = "已发链接待支付"
            p["updated_at"] = s.now
            s.created = True
            return {
                "status": "success",
                "data": {
                    "booking_id": ids[0],
                    "booking_ids": ids,
                    "status": "待支付",
                    "payment_link": f"https://pay.codenest.example/{g}",
                    "amount": PRICE,
                    "pay_deadline": dl,
                },
            }

        def valid_learner(s, l):
            ss = s.ses(l.get("session_id")) if isinstance(l, dict) else None
            return not (
                ss is None
                or band(l.get("age") or 0) is None
                or ss["trial_type"] != l.get("trial_type")
                or band(l["age"]) != l["trial_type"][0]
                or not bookable(s.now, sstart(ss))
            )

        def group(s, r):
            return [
                x
                for x in s.db["booking"]
                if (x is r or (r.get("group_id") and x.get("group_id") == r.get("group_id")))
                and x["status"] in ("待支付", "已确认")
            ]

        def regroup_deadline(s, r):  # 待支付：按本份预约最早的课次重算，创建时间按原预约
            g = s.group(r)
            if r["status"] != "待支付" or not g:
                return
            dl = pay_deadline(r["created_at"], min(sstart(s.ses(x["session_id"])) for x in g))
            for x in g:
                x["pay_deadline"] = dl

        def add_learner(s, r, l, acc):
            allrows = [
                x
                for x in s.db["booking"]
                if x is r or (r.get("group_id") and x.get("group_id") == r.get("group_id"))
            ]  # 一份最多 2 名，已取消的也计入
            if r["status"] not in ("待支付", "已确认") or len(allrows) != 1:
                return {"status": "invalid_status"}
            if not s.valid_learner(l):
                return {"status": "invalid_param"}
            if l["trial_type"] != r["trial_type"]:
                return {"status": "type_mismatch"}
            if not acc:
                return {"status": "accompany_required"}  # 加入原预约须由家长在对话中确认陪同
            for x in s.db["booking"]:
                if x["learner_name"] == l["name"] and x["learner_age"] == l["age"]:
                    if x["status"] in ("已完成", "缺席"):
                        return {"status": "trial_used"}
                    if x["status"] in ("待支付", "已确认"):
                        return {"status": "duplicate"}
            act = {
                (x["learner_name"], x["learner_age"])
                for x in s.db["booking"]
                if x["status"] in ("待支付", "已确认")
            } | {(l["name"], l["age"])}
            if len(act) > 2:
                return {"status": "account_limit"}
            ss = s.ses(l["session_id"])
            if ss["seats_left"] < 1:
                return {"status": "seats_not_enough"}
            bid = s.nid("BK")
            s.db["booking"].append(
                {
                    "booking_id": bid,
                    "group_id": r["group_id"],
                    "learner_name": l["name"],
                    "learner_age": l["age"],
                    "experience": l.get("experience"),
                    "goal": l.get("goal"),
                    "trial_type": l["trial_type"],
                    "session_id": l["session_id"],
                    "status": r["status"],
                    "payment_status": r["payment_status"],
                    "accompany_confirmed": bool(acc),
                    "reschedule_count": 0,
                    "created_at": r["created_at"],
                    "pay_deadline": r["pay_deadline"],
                    "link_role": r["link_role"],
                    "refund_status": None,
                }
            )
            ss["seats_left"] -= 1
            s.regroup_deadline(r)
            s.created = True
            return {"status": "success", "data": {"booking_id": bid, "pay_deadline": r["pay_deadline"]}}

        def update_trial_booking(
            s,
            booking_id,
            action,
            new_session_id=None,
            learner_name=None,
            learner=None,
            accompany_confirmed=None,
        ):
            if s.fault("update_trial_booking"):
                return {"status": "error"}
            r = next((x for x in s.db["booking"] if x["booking_id"] == booking_id), None)
            if (
                r is None
                or action not in ("reschedule", "cancel", "add_learner")
                or s.p().get("consultant_role_c") == "学员本人"
            ):
                return {"status": "invalid_param"}
            if action == "add_learner":
                return s.add_learner(r, learner, accompany_confirmed)  # 加入原预约：付费链接和金额不变
            ss = s.ses(r["session_id"])
            if r["status"] not in ("待支付", "已确认"):
                return {"status": "invalid_status"}  # 改约、取消只用于待支付或已确认的预约
            if ss is None:
                return {"status": "invalid_param"}
            if not can_change(r["status"], s.now, sstart(ss)):
                return {"status": "too_late"}
            if action == "cancel":
                same = [
                    x
                    for x in s.db["booking"]
                    if x is not r and r.get("group_id") and x.get("group_id") == r.get("group_id")
                ]
                others = [
                    x for x in same if x["status"] in ("待支付", "已确认", "已完成", "缺席")
                ]  # 还有有效或已用过试听的学员
                r["status"] = "已取消"
                ss["seats_left"] += 1
                if r["payment_status"] == "已付款" and not others:  # 整份退款：这份里已付款的记录都写已退款
                    for x in [r] + same:
                        if x["payment_status"] == "已付款":
                            x["refund_status"] = "已退款"
                return {"status": "success"}
            if r["reschedule_count"] >= 1:
                return {"status": "reschedule_limit"}
            ns = s.ses(new_session_id)
            if ns is None or not bookable(s.now, sstart(ns)):
                return {"status": "invalid_param"}
            if ns["trial_type"] != r["trial_type"]:
                return {"status": "type_mismatch"}
            if ns["seats_left"] < 1:
                return {"status": "seats_not_enough"}
            ss["seats_left"] += 1
            ns["seats_left"] -= 1
            r["session_id"] = new_session_id
            r["reschedule_count"] += 1
            s.regroup_deadline(r)
            return (
                {"status": "success", "data": {"pay_deadline": r["pay_deadline"]}}
                if r["status"] == "待支付"
                else {"status": "success"}
            )

        def send_booking_link(s, booking_id, type):
            if s.fault("send_booking_link"):
                return {"status": "error"}
            r = next((x for x in s.db["booking"] if x["booking_id"] == booking_id), None)
            if r is None or type not in ("payment", "class"):
                return {"status": "invalid_param"}
            if type == "payment" and not (r["status"] == "待支付" and T(r["pay_deadline"]) > T(s.now)):
                return {"status": "invalid_param"}
            if type == "class" and r["status"] != "已确认":
                return {"status": "invalid_param"}
            s.db["link_send"].append(
                {"send_id": s.nid("LS"), "booking_id": booking_id, "type": type, "sent_at": s.now}
            )
            return {
                "status": "success",
                "data": {
                    "link": (
                        f"https://pay.codenest.example/{r['group_id']}"
                        if type == "payment"
                        else f"https://class.codenest.example/{booking_id}"
                    )
                },
            }

        def create_followup(s, time, note=None):
            if s.fault("create_followup"):
                return {"status": "error"}
            if s.db["followup"]:
                return {"status": "already_exists"}
            if not followup_ok(s.now, time):
                return {"status": "out_of_range"}
            p = s.p()
            fid = s.nid("FU")
            s.db["followup"].append(
                {
                    "followup_id": fid,
                    "account_id": p["account_id"],
                    "time": time,
                    "note": note,
                    "created_at": s.now,
                }
            )
            p["followup_time_c"] = time
            if followup_phase is not None:
                p["phase_c"] = followup_phase
            p["updated_at"] = s.now
            return {"status": "success", "data": {"followup_id": fid}}

        def send_material(s, material_id):
            if s.fault("send_material"):
                return {"status": "error"}
            if material_id not in TABLES["material_send"]["enums"]["material_id"] or any(
                x["material_id"] == material_id for x in s.db["material_send"]
            ):
                return {"status": "invalid_param"}
            s.db["material_send"].append(
                {"send_id": s.nid("MS"), "material_id": material_id, "sent_at": s.now}
            )
            return {"status": "success"}

        def transfer_to_human(s, reason, summary):
            if s.fault("transfer_to_human"):
                return {"status": "error"}
            m = re.match(r"\s*(H-0[1-9])", str(reason))
            std = [x for x in TABLES["transfer"]["enums"]["reason"] if m and x.startswith(m.group(1))]
            if not std:
                return {"status": "invalid_param"}  # 以 H-01 至 H-09 开头即可，按编号记成标准写法
            s.db["transfer"].append(
                {
                    "transfer_id": s.nid("H"),
                    "account_id": s.p()["account_id"],
                    "reason": std[0],
                    "summary": summary,
                    "created_at": s.now,
                    "expected_contact": contact_eta(s.now),
                }
            )
            return {"status": "success"}

    def replay(case, db_init):
        calls = subst(case.get("reference_calls") or [], case["bindings"])
        s = Sim(db_init, case["runtime"]["time"], case["runtime"].get("tool_faults"))
        log = []
        for c in sorted(calls, key=lambda x: x["seq"]):
            r = getattr(s, c["tool"])(**(c.get("args") or {}))
            log.append({"seq": c["seq"], "tool": c["tool"], "status": r["status"]})
            want = c.get("expect_status", "success")
            if r["status"] != want:
                raise ValueError(f"第 {c['seq']} 步 {c['tool']} 返回 {r['status']}，参考调用要求 {want}")
        return s.db, log

    # ---------- 3 比较（db_compare.yaml） ----------
    TRIGGERS = set()

    return SimpleNamespace(
        build_db_init=build_db_init,
        check_db_init=check_db_init,
        Sim=Sim,
        replay=replay,
        select_type=select_type,
        grade_ask=grade_ask,
        bookable=bookable,
        pay_deadline=pay_deadline,
        can_change=can_change,
        followup_ok=followup_ok,
        followup_default=followup_default,
        accompany_rule=accompany_rule,
        overlap=overlap,
        contact_eta=contact_eta,
        credit_ok=credit_ok,
    )
