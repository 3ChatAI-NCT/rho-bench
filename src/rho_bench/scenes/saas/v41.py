"""SaaS V4.1 bench adapter, isolated from historical V4 assets."""

from copy import deepcopy
from pathlib import Path
import hashlib
import json
import yaml
from jsonschema import Draft202012Validator
from rho_bench.common import digest
from rho_bench.scenes.coding.adapter import CodingEnvironment, local_time
from rho_bench.scenes.beauty.assets import mount_workspace
from .v41_reference import build_engine


def engine_for_assets(assets):
    return build_engine(assets["schema"], **assets.get("simulation_clock", {}))


def fixture_case(execution):
    f = execution["initial_environment"]
    return {
        "bindings": deepcopy(f["bindings"]),
        "db_seed": deepcopy(f["db_seed"]),
        "runtime": {
            "time": local_time(execution["business_time"]),
            "tool_faults": deepcopy(f.get("tool_faults", [])),
        },
    }


def compile_assets(source):
    root = Path(source)
    documents = {
        str(p.relative_to(root / "workspace")): p.read_text()
        for p in (root / "workspace").rglob("*")
        if p.is_file() and not p.name.startswith(".")
    }
    schema = yaml.safe_load((root / "environment/db_schema.yaml").read_text())
    if schema["scene"] != "SAAS-01" or schema["version"] != "V4.1":
        raise ValueError("SAAS-01 V4.1 required")
    tools = json.loads((root / "environment/tools.json").read_text())
    for tool in tools.values():
        Draft202012Validator.check_schema(tool["api_definition"]["input_schema"])
    provenance = {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file() and not p.name.startswith(".")
    }
    value = {
        "version": "saas-v41-assets-1",
        "source_id": "SAAS-01-v4.1",
        "source_hash": digest(provenance),
        "provenance": provenance,
        "documents": documents,
        "knowledge": {},
        "tools": tools,
        "schema": schema,
        "initialization": yaml.safe_load((root / "environment/db_init_rules.yaml").read_text()),
        "tool_contract": yaml.safe_load((root / "environment/tool_rules.yaml").read_text()),
    }
    return {**value, "content_hash": digest(value)}


class SaaSV41Environment(CodingEnvironment):
    def __init__(self, execution, assets, directory, log):
        self.assets, self.log = deepcopy(assets), log
        self.workspace = (Path(directory) / "workspace").resolve()
        self.document_manifest = mount_workspace(assets, self.workspace)
        self.engine = engine_for_assets(assets)
        case = fixture_case(execution)
        self.initial = self.engine.build_db_init(case)
        self.sim = self.engine.Sim(self.initial, case["runtime"]["time"], case["runtime"]["tool_faults"])
        self.call_cache = {}
        self.document_tools = {n: getattr(self, n) for n in ("read", "grep", "find", "ls")}
        self.validators = {
            n: Draft202012Validator(t["api_definition"]["input_schema"]) for n, t in assets["tools"].items()
        }


class SaaSV41Scene:
    kind = "saas"
    version = "v41"
    compile_assets = staticmethod(compile_assets)
    prepare_assets = staticmethod(deepcopy)

    def validate_assets(self, assets):
        if (
            assets.get("version") != "saas-v41-assets-1"
            or digest({k: v for k, v in assets.items() if k != "content_hash"}) != assets["content_hash"]
        ):
            raise ValueError("SaaS V4.1 assets changed")

    def fixture_contract(self, assets):
        self.validate_assets(assets)
        from rho_bench.scenes.v41_contract import fixture_contract

        return fixture_contract(assets, ("customer_id", "mobile"))

    def validate_execution(self, execution, assets):
        self.validate_assets(assets)
        return engine_for_assets(assets).build_db_init(fixture_case(execution))

    def apply_authoring_policies(self, assets, binding):
        if binding:
            raise ValueError("SaaS V4.1 requires source-bound policies")
        return deepcopy(assets)

    def create_environment(self, execution, assets, directory, log, clients, model):
        self.validate_assets(assets)
        return SaaSV41Environment(execution, assets, directory, log)

    def agent_view(self, entry, execution):
        return {
            "role": "启衡 CRM 智能售前顾问，职责见公开文档",
            "context": entry["context"],
            "time": local_time(execution["business_time"]),
            "entrypoint": "README.md",
            "nickname": "客户",
        }
