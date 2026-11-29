"""Portable CODING V4.1 assets and the supplied reference tool implementation."""

from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, ValidationError

from rho_bench.common import digest
from rho_bench.runtime.environment.documents import DocumentWorkspace
from rho_bench.scenes.beauty.assets import mount_workspace
from .reference import build_engine


PROFILE_HISTORY_FIELDS = frozenset(
    {"consultant_role_c"}
    | {f"learner{slot}_{field}_c" for slot in (1, 2) for field in ("name", "age", "experience", "goal")}
)
FOLLOWUP_PHASE = "待跟进"
FOLLOWUP_RECORD = "create_followup 写入跟进记录；customer_profile.followup_time_c、phase_c = 待跟进"


def engine_options(assets):
    alignment = assets.get("source_alignment", {})
    if set(alignment) - {"preexisting_profile_fields", "followup_phase", "session_query_faults"}:
        raise ValueError("Unknown Coding source alignment")
    if type(alignment.get("session_query_faults", False)) is not bool:
        raise ValueError("Invalid Coding session query fault setting")
    fields = alignment.get("preexisting_profile_fields", [])
    if (
        not isinstance(fields, list)
        or any(not isinstance(field, str) for field in fields)
        or len(set(fields)) != len(fields)
        or set(fields) - PROFILE_HISTORY_FIELDS
        or set(fields) - set(assets["schema"]["tables"]["customer_profile"]["fields"])
    ):
        raise ValueError("Invalid historical Coding profile fields")
    phase = alignment.get("followup_phase")
    if phase is not None and (
        phase != FOLLOWUP_PHASE
        or assets["master"].get("followup", {}).get("record") != FOLLOWUP_RECORD
        or phase not in assets["schema"]["tables"]["customer_profile"]["enums"]["phase_c"]
    ):
        raise ValueError("Coding followup stage must match the documented source")
    return {"preexisting_profile_fields": frozenset(fields), "followup_phase": phase}


def engine_for(assets):
    return build_engine(assets["schema"], assets["master"], **engine_options(assets))


def align_frozen_seed_assets(assets, *, profile_fields=(), followup=False, session_query_faults=False):
    """Seal only the selected case's source-backed runtime changes."""
    CodingScene().validate_assets(assets)
    value = deepcopy(assets)
    if value.get("source_alignment"):
        raise ValueError("Expected original Coding assets")
    alignment = {}
    if session_query_faults:
        alignment["session_query_faults"] = True
    if profile_fields:
        alignment["preexisting_profile_fields"] = sorted(profile_fields)
        value["initialization"]["selected_seed_profile_history"] = (
            "冻结题设明确已有咨询档案时，仅允许预置以下已知历史字段："
            + "、".join(alignment["preexisting_profile_fields"])
            + "。新客仍为默认值；该配置不创建预约，也不预置跟进、付款或未预约原因。"
        )
    if followup:
        alignment["followup_phase"] = FOLLOWUP_PHASE
        definition = value["tools"]["create_followup"]["api_definition"]
        definition["description"] += "\n成功时同步写入客户阶段“待跟进”。"
        contract = value["tool_contract"]["tools"]["create_followup"]
        contract["writes"] += "；customer_profile.phase_c 由系统写为待跟进"
        contract["basis"] += "；主数据 followup.record；T02 phase_c"
    value["source_alignment"] = alignment
    engine_options(value)
    value["content_hash"] = digest({key: item for key, item in value.items() if key != "content_hash"})
    return value


def local_time(value):
    if isinstance(value, dict):
        value = value["datetime"]
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        from zoneinfo import ZoneInfo

        parsed = parsed.astimezone(ZoneInfo("Asia/Shanghai"))
    return parsed.strftime("%Y-%m-%d %H:%M")


def tool_definitions(raw):
    learner = {
        "type": "object",
        "properties": {
            name: {"type": "integer" if name == "age" else "string"}
            for name in ("name", "age", "experience", "trial_type", "session_id", "goal")
        },
        "required": ["name", "age", "experience", "trial_type", "session_id"],
        "additionalProperties": False,
    }
    tools = {}
    for name, definition in raw.items():
        props, required = {}, []
        for field, source in definition.get("parameters", {}).items():
            shape = deepcopy(source)
            if shape.pop("required", False):
                required.append(field)
            if field == "learners":
                shape["items"] = deepcopy(learner)
            elif field == "learner":
                shape.update(deepcopy(learner))
            elif shape.get("type") == "array":
                shape.setdefault("items", {"type": "string"})
            if name == "update_customer_field" and field == "value":
                # T01's generic string conflicts with T02's integer fields and
                # the supplied reference calls. Preserve both documented types.
                shape["type"] = ["string", "integer"]
            props[field] = shape
        schema = {"type": "object", "properties": props, "required": required, "additionalProperties": False}
        Draft202012Validator.check_schema(schema)
        tools[name] = {
            "api_definition": {
                "name": name,
                "input_schema": schema,
                "description": definition["description"] + "\n" + "\n".join(definition.get("notes", [])),
            },
            "source_definition": deepcopy(definition),
        }
    return tools


def compile_assets(source):
    """Read the explicit V4.1 bench layout; never select historical defaults."""
    root = Path(source)
    documents = {
        str(p.relative_to(root / "workspace")): p.read_text()
        for p in sorted((root / "workspace").rglob("*"))
        if p.is_file()
    }
    if "README.md" not in documents:
        raise ValueError("Coding bench workspace README is required")
    documents["docs/runtime-interface-clarification.md"] = (
        "# V4.1 字段类型说明\n\n"
        "update_customer_field 的 value 依 T02 字段类型传文本或整数。"
        "T01 汇总接口把 value 统写为 string；T02 的年龄、人数等字段和交接包参考调用使用整数。"
        "运行接口同时接受这两种类型；系统写入字段仍不可修改，业务约束不变。\n"
    )
    paths = [
        root / "environment" / name
        for name in (
            "db_schema.yaml",
            "db_init_rules.yaml",
            "tool_rules.yaml",
            "calc_rules.yaml",
            "tools.json",
        )
    ]
    master = root / "environment/master_data/参数与主数据表.yaml"
    schema = yaml.safe_load(paths[0].read_text())
    if schema.get("scene") != "CODING-01" or schema.get("version") != "V4.1":
        raise ValueError("Explicit CODING-01 V4.1 package required")
    provenance = {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in [*paths, master, *(root / "workspace").rglob("*.md")]
    }
    value = {
        "version": "coding-v41-assets-1",
        "source_id": "CODING-01-v4.1",
        "source_hash": digest(provenance),
        "provenance": provenance,
        "documents": documents,
        "knowledge": {},
        "tools": tool_definitions(json.loads(paths[-1].read_text())),
        "schema": schema,
        "master": yaml.safe_load(master.read_text()),
        "initialization": yaml.safe_load(paths[1].read_text()),
        "tool_contract": yaml.safe_load(paths[2].read_text()),
        "calculation_contract": yaml.safe_load(paths[3].read_text()),
    }
    return {**value, "content_hash": digest(value)}


def fixture_case(execution, assets=None):
    fixtures = execution["initial_environment"]
    if assets and assets.get("source_alignment", {}).get("session_query_faults"):
        faults = [f for f in fixtures.get("tool_faults", []) if f.get("tool") == "query_trial_sessions"]
        if len(faults) > 1 or any(
            f.get("result") != "error" or type(f.get("times")) is not int or f["times"] <= 0 for f in faults
        ):
            raise ValueError("Session query fault requires one error entry with a positive retry count")
    return {
        "bindings": deepcopy(fixtures["bindings"]),
        "runtime": {"time": local_time(execution["business_time"])},
        "db_seed": deepcopy(fixtures.get("db_seed", {})),
        "case": {},
    }


class CodingEnvironment(DocumentWorkspace):
    def __init__(self, execution, assets, directory, log):
        self.assets, self.log = deepcopy(assets), log
        self.workspace = (Path(directory) / "workspace").resolve()
        self.document_manifest = mount_workspace(assets, self.workspace)
        self.engine = engine_for(assets)
        case = fixture_case(execution, assets)
        self.session_query_faults = assets.get("source_alignment", {}).get("session_query_faults", False)
        self.initial = self.engine.build_db_init(case)
        self.sim = self.engine.Sim(
            self.initial, case["runtime"]["time"], execution["initial_environment"].get("tool_faults", [])
        )
        self.call_cache = {}
        self.document_tools = {n: getattr(self, n) for n in ("read", "grep", "find", "ls")}
        self.validators = {
            n: Draft202012Validator(t["api_definition"]["input_schema"]) for n, t in assets["tools"].items()
        }

    @property
    def state(self):
        return self.sim.db

    @property
    def termination_reason(self):
        return "TRANSFERRED" if len(self.state["transfer"]) > len(self.initial["transfer"]) else None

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
        controls = deepcopy(self.sim.__dict__)
        try:
            if name in self.validators:
                self.validators[name].validate(arguments)
                if name == "query_trial_sessions" and self.session_query_faults and self.sim.fault(name):
                    response = {"status": "error"}
                else:
                    response = getattr(self.sim, name)(**arguments)
            elif name in self.document_tools:
                fn = self.document_tools[name]
                response = {
                    "status": "success",
                    "data": fn(**fn.arguments_model.model_validate(arguments).model_dump()),
                }
            else:
                raise ValueError("Unknown tool")
        except (ValueError, KeyError, TypeError, ValidationError) as error:
            self.sim.__dict__.clear()
            self.sim.__dict__.update(controls)
            response = {"status": "invalid_param", "message": str(error).split("\n")[0][:500]}
        except Exception:
            self.sim.__dict__.clear()
            self.sim.__dict__.update(controls)
            raise
        response = deepcopy(response)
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


class CodingScene:
    kind = "coding"
    version = "v41"
    compile_assets = staticmethod(compile_assets)
    prepare_assets = staticmethod(deepcopy)

    def validate_assets(self, assets):
        if (
            assets.get("version") != "coding-v41-assets-1"
            or digest({k: v for k, v in assets.items() if k != "content_hash"}) != assets["content_hash"]
        ):
            raise ValueError("Coding assets changed or unsupported version")
        engine_options(assets)

    def fixture_contract(self, assets):
        self.validate_assets(assets)
        from rho_bench.scenes.v41_contract import fixture_contract

        return fixture_contract(assets, ("account_id",))

    def validate_execution(self, execution, assets):
        self.validate_assets(assets)
        return engine_for(assets).build_db_init(fixture_case(execution, assets))

    def apply_authoring_policies(self, assets, binding):
        if binding:
            raise ValueError(
                "Coding V4.1 uses its source policies; external overrides require explicit support"
            )
        return deepcopy(assets)

    def create_environment(self, execution, assets, directory, log, clients, model):
        self.validate_assets(assets)
        return CodingEnvironment(execution, assets, directory, log)

    def agent_view(self, entry, execution):
        return {
            "role": "CodeNest 智能课程顾问，职责见公开文档",
            "context": entry["context"],
            "time": local_time(execution["business_time"]),
            "entrypoint": "README.md",
            "nickname": "客户",
        }
