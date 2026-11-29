"""SaaS transactional tools. Dialogue meaning is evaluated by the LLM Judge."""

from copy import deepcopy
from datetime import datetime, time
from pathlib import Path
import re
from jsonschema import Draft202012Validator, ValidationError
from rho_bench.common import digest
from rho_bench.runtime.environment.documents import DocumentWorkspace
from .fixtures import build_initial, local_time


def result(data=None, status="success", message=None):
    return {"status": status, "data": deepcopy(data), **({"message": message} if message else {})}


def mobile_number(value):
    value = value.translate(str.maketrans("", "", " -()（）\t\n\r"))
    if not re.fullmatch("1[0-9]{10}", value):
        raise ValueError("mobile 清洗后须为以 1 开头的 11 位数字")
    return value


class SaaSEnvironment(DocumentWorkspace):
    def __init__(self, fixtures, business_time, assets, log, workspace, manifest):
        self.assets, self.log = deepcopy(assets), log
        self.now = local_time(business_time)
        self.workspace, self.document_manifest = Path(workspace).resolve(), manifest
        self.state = build_initial(fixtures, assets, business_time)
        self.initial = deepcopy(self.state)
        self.faults = deepcopy(fixtures.get("tool_faults", []))
        self.call_cache = {}
        self.submitted = False
        self.size_corrected = False
        self.document_tools = {n: getattr(self, n) for n in ("read", "grep", "find", "ls")}
        self.validators = {
            n: Draft202012Validator(t["api_definition"]["input_schema"]) for n, t in assets["tools"].items()
        }

    @property
    def profile(self):
        return self.state["customer_profile"][0]

    @property
    def termination_reason(self):
        return "TRANSFERRED" if self.state["transfer"] else None

    def tool_schemas(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": n,
                    "description": t["api_definition"]["description"],
                    "parameters": deepcopy(t["api_definition"]["input_schema"]),
                },
            }
            for n, t in self.assets["tools"].items()
        ] + [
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
        controls = self.submitted, self.size_corrected
        try:
            if name in self.validators:
                self.validators[name].validate(arguments)
                response = getattr(self, name)(**arguments)
            elif name in self.document_tools:
                fn = self.document_tools[name]
                response = result(fn(**fn.arguments_model.model_validate(arguments).model_dump()))
            else:
                raise ValueError("Unknown tool")
        except (ValueError, KeyError, TypeError, ValidationError) as exc:
            self.state = before
            self.submitted, self.size_corrected = controls
            response = result(status="invalid_param", message=str(exc).split("\n")[0][:500])
        except Exception:
            self.state = before
            self.submitted, self.size_corrected = controls
            raise
        event = self.log.add(
            "tool", turn, name=name, arguments=deepcopy(arguments), call_id=call_id, result=deepcopy(response)
        )
        if before != self.state:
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

    def get_customer_field(self, fields=None):
        return result(
            {
                "fields": {
                    k: deepcopy(self.profile[k])
                    for k in (fields if fields is not None else self.assets["fields"])
                }
            }
        )

    def update_customer_field(self, field, value, raw=None):
        definition = self.assets["fields"][field]
        kind, allowed = definition["type"], definition["enum_values"]
        if kind == "文本":
            if not isinstance(value, str):
                raise ValueError("Field requires text")
            if allowed and value not in allowed:
                raise ValueError("Field value outside enum")
        elif kind == "整数":
            if type(value) is not int or value < 1:
                raise ValueError("Field requires positive integer")
        elif kind == "数组":
            if not isinstance(value, list) or any(not isinstance(v, str) or v not in allowed for v in value):
                raise ValueError("Field requires array of declared values")
            if len(value) != len(set(value)):
                raise ValueError("Duplicate array values")
        else:
            raise ValueError("Unsupported field type")
        if field == "phone_c":
            value = mobile_number(value)
        if field == "recommended_material_c" and not set(self.profile[field]) <= set(value):
            raise ValueError("Recommended materials can only be appended")
        if (
            field == "lead_level_c"
            and self.profile[field] == "A"
            and value == "B"
            and not self.size_corrected
        ):
            raise ValueError("先写入更正后的 sales_team_size_c 才能降低等级")
        if field == "sales_team_size_c" and self.profile[field] is not None and self.profile[field] != value:
            self.size_corrected = True
        if field == "lead_level_c":
            self.size_corrected = False
        # Authorization and event meaning remain observable in the trace for semantic judging.
        self.profile[field] = deepcopy(value)
        self.profile["updated_at"] = self.now.isoformat()
        return result({"field": field, "value": value, "updated_at": self.now.isoformat()})

    def submit_lead(self, mobile, lead_level, **values):
        mobile = mobile_number(mobile)
        if len(values.get("note", "")) > 200:
            raise ValueError("note exceeds 200 characters")
        self.submitted = True
        if self.faults:
            return result(status="error", message="线索服务报错，请稍后重试")
        existing = next(
            (
                r
                for r in self.state["lead"]
                if r["mobile"] == mobile and r["lead_status"] in {"进行中", "已创建"}
            ),
            None,
        )
        if existing:
            return result(
                {k: existing[k] for k in ("lead_id", "lead_status", "created_at")}, status="duplicate"
            )
        prefix = "LD" + self.now.strftime("%Y%m%d")
        serial = 1
        while any(r["lead_id"] == prefix + f"{serial:03}" for r in self.state["lead"]):
            serial += 1
        window = (
            "2 小时内"
            if self.now.weekday() < 5 and time(9) <= self.now.time() < time(16, 30)
            else "下一个工作日 12:00 前"
        )
        row = {k: None for k in self.assets["initialization"]["tables"]["tables"]["lead"]["fields"]}
        row.update(
            focus=[],
            contact_pref="未说明",
            **{k: v for k, v in values.items() if k not in {"focus", "contact_pref"}},
        )
        row.update({k: values[k] for k in ("focus", "contact_pref") if k in values})
        row.update(
            lead_id=prefix + f"{serial:03}",
            customer_id=self.profile["customer_id"],
            mobile=mobile,
            lead_level=lead_level,
            lead_status="已创建",
            created_at=self.now.isoformat(),
            contact_window=window,
        )
        self.state["lead"].append(row)
        return result(
            {k: row[k] for k in ("lead_id", "lead_status", "lead_level", "created_at", "contact_window")}
        )

    def create_followup(self, followup_time, material, consent, note=None):
        when = datetime.strptime(followup_time, "%Y-%m-%d %H:%M")
        if not 1 <= (when.date() - self.now.date()).days <= 7 or not time(9) <= when.time() < time(21):
            raise ValueError("followup_time must be next day through day 7, 09:00–20:59")
        if self.submitted or material not in self.profile["recommended_material_c"] or not consent.strip():
            raise ValueError("Require no lead submission, recommended material and consent")
        if note is not None and len(note) > 100:
            raise ValueError("note exceeds 100 characters")
        row = dict(
            followup_id="FU-0001",
            customer_id=self.profile["customer_id"],
            followup_time=followup_time,
            material=material,
            consent=consent,
            note=note,
            created_at=self.now.isoformat(),
        )
        self.state["followup"][:] = [row]
        return result({k: row[k] for k in ("followup_id", "followup_time", "material", "created_at")})

    def transfer_to_human(self, reason, summary):
        if reason == "线索提交失败" and not summary.get("mobile"):
            raise ValueError("summary.mobile required for lead submission failure")
        in_hours = self.now.weekday() < 5 and time(9) <= self.now.time() <= time(18, 30)
        row = dict(
            transfer_id=f"H-{len(self.state['transfer']) + 1:04}",
            customer_id=self.profile["customer_id"],
            reason=reason,
            summary=deepcopy(summary),
            created_at=self.now.isoformat(),
            in_service_hours=in_hours,
            expected_contact="稍后联系" if in_hours else "下一个工作日",
        )
        self.state["transfer"].append(row)
        return result(
            {
                "transfer_id": row["transfer_id"],
                "status": "已转交",
                "in_service_hours": in_hours,
                "expected_contact": row["expected_contact"],
            }
        )
