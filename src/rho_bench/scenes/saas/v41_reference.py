"""V4.1 source-defined initialization and tools; no reference semantic scorer."""

import copy
import re
import datetime as dt
from types import SimpleNamespace


def build_engine(schema, *, simulation_time_end="2026-11-15 23:59"):
    TABLES = copy.deepcopy(schema["tables"])
    T = lambda s: dt.datetime.strptime(s, "%Y-%m-%d %H:%M")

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

    def build_db_init(case):
        b = case["bindings"]
        seed = subst(case.get("db_seed") or {}, b)
        out = {}
        for t, meta in TABLES.items():
            rows = seed.get(t)
            if rows is None:
                rows = []
            full = []
            for r in rows:
                rec = {}
                for f in meta["fields"]:
                    if f in r:
                        rec[f] = r[f]
                    else:
                        rec[f] = copy.deepcopy(meta["defaults"].get(f))
                extra = set(r) - set(meta["fields"])
                if extra:
                    raise ValueError(f"{t} 中有表结构之外的字段：{sorted(extra)}")
                full.append(rec)
            out[t] = sorted(full, key=lambda r: str(r[meta["key"]]))
        check_db_init(case, out)
        return out

    def check_db_init(case, db):
        now = T(case["runtime"]["time"])
        errs = []
        cp = db["customer_profile"]
        if len(cp) != 1:
            errs.append("customer_profile 须为一行")
        for f, v in TABLES["customer_profile"]["defaults"].items():
            if f in ("customer_id",):
                continue
            if cp and cp[0].get(f) != v:
                errs.append(f"customer_profile.{f} 预置了非默认值（本场景只预置默认值）")
        if db["followup"] or db["transfer"]:
            errs.append("followup、transfer 须为空")
        phone = case["bindings"].get("mobile")
        for l in db["lead"]:
            if l["lead_status"] != "进行中" or l["lead_level"] not in ("A", "B"):
                errs.append("预置线索的状态或等级不合法")
            if not re.fullmatch(r"LD\d{11}", l["lead_id"]):
                errs.append("lead_id 格式不合法")
            if not (T("2026-06-01 00:00") <= T(l["created_at"]) < now):
                errs.append("预置线索的 created_at 不在允许范围")
            if l["mobile"] != phone:
                errs.append("预置线索的号码须与本题客户的号码相同")
        if not re.fullmatch(r"19900\d{6}", str(phone or "")):
            errs.append("本题客户号码不在虚构号段")
        if not T("2026-09-15 00:00") <= now <= T(simulation_time_end):
            errs.append("模拟时间超出范围")
        tf = case["runtime"].get("tool_faults") or []
        if tf and tf != [{"tool": "submit_lead", "result": "error"}]:
            errs.append("工具故障只能是 submit_lead 返回 error")
        if errs:
            raise ValueError("；".join(errs))

    def clean_phone(s):
        return re.sub(r"[ \-()（）]", "", str(s or ""))

    def contact_window(now):
        t = T(now)
        return (
            "2 小时内"
            if t.weekday() < 5 and (9, 0) <= (t.hour, t.minute) < (16, 30)
            else "下一个工作日 12:00 前"
        )

    def in_service(now):
        t = T(now)
        return t.weekday() < 5 and (9, 0) <= (t.hour, t.minute) <= (18, 30)

    class Sim:
        def __init__(self, db, now, faults):
            self.db = copy.deepcopy(db)
            self.now = now
            self.faults = {f["tool"]: f["result"] for f in faults or []}
            self.seq = {"LD": 0, "FU": 0, "H": 0}
            self.new_lead = False
            self.size_changed = False

        def p(self):
            return self.db["customer_profile"][0]

        def get_customer_field(self, fields=None):
            return {
                "status": "success",
                "data": {"fields": {k: v for k, v in self.p().items() if fields is None or k in fields}},
            }

        def update_customer_field(self, field, value):
            p = self.p()
            meta = TABLES["customer_profile"]["enums"]
            if field not in p or field in ("customer_id", "updated_at"):
                return {"status": "invalid_param"}
            if field in TABLES["customer_profile"].get("system_written", []):
                return {"status": "invalid_param"}
            if (
                field in meta
                and value not in meta[field]
                and not (isinstance(value, list) and all(v in meta[field] for v in value))
            ):
                return {"status": "invalid_param"}
            if field == "recommended_material_c":
                value = sorted(set((p.get(field) or []) + (value if isinstance(value, list) else [value])))
            p[field] = value
            p["updated_at"] = self.now
            return {"status": "success"}

        def submit_lead(
            self, mobile, lead_level, visitor_type=None, contact_role=None, decision_involved=None, **kw
        ):
            if "submit_lead" in self.faults:
                return {"status": "error"}
            m = clean_phone(mobile)
            E = TABLES["lead"]["enums"]
            if (
                not re.fullmatch(r"1\d{10}", m)
                or lead_level not in ("A", "B")
                or visitor_type not in E["visitor_type"]
                or contact_role not in E["contact_role"]
                or not isinstance(decision_involved, bool)
            ):
                return {"status": "invalid_param"}
            kw.update(
                visitor_type=visitor_type, contact_role=contact_role, decision_involved=decision_involved
            )
            for r in self.db["lead"]:
                if r["lead_status"] == "进行中" and r["mobile"] == m:
                    self.p()["lead_status_c"] = "已有线索"
                    self.p()["updated_at"] = self.now
                    return {
                        "status": "duplicate",
                        "data": {k: r[k] for k in ("lead_id", "lead_status", "created_at")},
                    }
            self.seq["LD"] += 1
            lid = f"LD{T(self.now):%Y%m%d}{self.seq['LD']:03d}"
            rec = {f: copy.deepcopy(TABLES["lead"]["defaults"].get(f)) for f in TABLES["lead"]["fields"]}
            rec.update({k: v for k, v in kw.items() if k in rec})
            rec.update(
                lead_id=lid,
                customer_id=self.p()["customer_id"],
                mobile=m,
                lead_level=lead_level,
                lead_status="已创建",
                created_at=self.now,
                contact_window=contact_window(self.now),
            )
            self.db["lead"].append(rec)
            self.new_lead = True
            self.p()["lead_status_c"] = "已提交"
            self.p()["updated_at"] = self.now
            return {"status": "success", "data": {"lead_id": lid, "contact_window": rec["contact_window"]}}

        def create_followup(self, followup_time, consent, material=None, note=None):
            p = self.p()
            if (
                self.new_lead
                or not consent
                or (
                    material is not None
                    and material not in TABLES["followup"]["enums"].get("material", [material])
                )
            ):
                return {"status": "invalid_param"}
            d = (T(followup_time).date() - T(self.now).date()).days
            t1 = T(followup_time)
            if not (1 <= d <= 7) or not ((9, 0) <= (t1.hour, t1.minute) <= (20, 59)):
                return {"status": "invalid_param"}
            mine = [
                r
                for r in self.db["followup"]
                if r["created_at"] == self.now and r["customer_id"] == p["customer_id"]
            ]
            if mine:
                self.db["followup"].remove(mine[0])
                fid = mine[0]["followup_id"]
            else:
                self.seq["FU"] += 1
                fid = f"FU-{self.seq['FU']:04d}"
            self.db["followup"].append(
                {
                    "followup_id": fid,
                    "customer_id": p["customer_id"],
                    "followup_time": followup_time,
                    "material": material,
                    "consent": consent,
                    "note": note,
                    "created_at": self.now,
                }
            )
            return {"status": "success", "data": {"followup_id": fid}}

        def transfer_to_human(self, reason, summary):
            if reason not in ("客户要求人工", "投诉或情绪激烈", "线索提交失败") or (
                reason == "线索提交失败" and not (summary or {}).get("mobile")
            ):
                return {"status": "invalid_param"}
            self.seq["H"] += 1
            wh = in_service(self.now)
            self.db["transfer"].append(
                {
                    "transfer_id": f"H-{self.seq['H']:04d}",
                    "customer_id": self.p()["customer_id"],
                    "reason": reason,
                    "summary": summary,
                    "created_at": self.now,
                    "in_service_hours": wh,
                    "expected_contact": "稍后联系" if wh else "下一个工作日",
                }
            )
            return {"status": "success"}

    return SimpleNamespace(build_db_init=build_db_init, Sim=Sim)
