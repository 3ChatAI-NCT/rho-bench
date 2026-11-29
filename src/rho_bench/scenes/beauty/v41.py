"""Explicit BEAUTY V4.1 runtime, separate from the earlier v4/v2.5 adapter."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import yaml

from rho_bench.common import digest
from rho_bench.planning.materials.sources import extract
from rho_bench.runtime.environment.documents import DocumentWorkspace
from rho_bench.scenes.coding.adapter import local_time
from .assets import KNOWLEDGE_NAMES, mount_workspace
from .knowledge import KnowledgeRetriever
from .v41_initial import build_initial
from .v41_tools import BusinessTools


def compile_assets(source):
    if not isinstance(source, dict) or set(source) != {"bench", "parameters"}:
        raise ValueError("Beauty V4.1 requires explicit bench and parameters paths")
    root, parameter_path = Path(source["bench"]), Path(source["parameters"])
    documents = {
        str(p.relative_to(root / "workspace")): p.read_text()
        for p in sorted((root / "workspace").rglob("*"))
        if p.is_file()
    }
    paths = [p for p in (root / "workspace").rglob("*") if p.is_file()]
    paths += [p for p in (root / "environment").rglob("*") if p.is_file()]
    knowledge = {}
    for p in sorted((root / "environment/knowledge").glob("*.md")):
        name = KNOWLEDGE_NAMES[p.name.split("_")[0]]
        blocks = extract(p.read_bytes(), ".md")
        knowledge[name] = {
            "document_id": "BEAUTY-V41-K-" + p.name.split("_")[0],
            "blocks": blocks,
            "text_hash": digest(blocks),
        }
    if set(knowledge) != set(KNOWLEDGE_NAMES.values()) or "README.md" not in documents:
        raise ValueError("Incomplete Beauty V4.1 public/knowledge assets")
    provenance = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    provenance["parameters"] = hashlib.sha256(parameter_path.read_bytes()).hexdigest()
    schema = yaml.safe_load((root / "environment/db_schema.yaml").read_text())
    if schema["scene"] != "BEAUTY-01" or set(schema["tables"]) != {
        "product",
        "activity",
        "inventory",
        "customer_profile",
        "member",
        "coupon",
        "order",
        "ticket",
        "transfer",
    }:
        raise ValueError("Expected nine-table BEAUTY V4.1 contract")
    master = yaml.safe_load(parameter_path.read_text())
    master_tables = {
        t: json.loads((root / f"environment/master_data/{t}.json").read_text())
        for t in ("product", "activity", "inventory")
    }
    # The parameter table is the runtime catalog while master_data/product.json
    # is the authoritative time-projected product table used by db_init. Keep
    # sale status and release windows identical so query_product and the initial
    # database cannot disagree about a time-gated SKU.
    catalog_products = {row["sku_id"]: row for row in master_tables["product"]}
    for product in master["products"]:
        source_product = catalog_products.get(product.get("sku"))
        if source_product is None:
            continue
        product["sale_status"] = source_product["sale_status"]
        if source_product.get("release") is not None:
            product["release"] = deepcopy(source_product["release"])
    value = {
        "version": "beauty-v41-assets-1",
        "source_id": "BEAUTY-01-v4.1",
        "source_hash": digest(provenance),
        "provenance": provenance,
        "documents": documents,
        "knowledge": knowledge,
        "tools": json.loads((root / "environment/tools.json").read_text()),
        "schema": schema,
        "master": master,
        "master_tables": master_tables,
        "initialization": yaml.safe_load((root / "environment/db_init_rules.yaml").read_text()),
        "tool_contract": yaml.safe_load((root / "environment/tool_rules.yaml").read_text()),
        "calculation_contract": yaml.safe_load((root / "environment/calc_rules.yaml").read_text()),
    }
    # Normalize source YAML dates into portable JSON values before hashing.
    value = json.loads(json.dumps(value, ensure_ascii=False, default=str))
    return {**value, "content_hash": digest(value)}


class BeautyV41Environment(DocumentWorkspace):
    def __init__(self, execution, assets, directory, log, client, model):
        self.assets, self.log = deepcopy(assets), log
        self.workspace = (Path(directory) / "workspace").resolve()
        self.document_manifest = mount_workspace(assets, self.workspace)
        self.initial = build_initial(execution, assets)
        fixture = execution["initial_environment"]
        self.sim = BusinessTools(
            self.initial,
            local_time(execution["business_time"]),
            fixture["bindings"]["customer_id"],
            assets,
            fixture.get("tool_faults", []),
        )
        self.retriever = KnowledgeRetriever(assets["knowledge"], client, model)
        self.cache = {}
        self.document_tools = {n: getattr(self, n) for n in ("read", "grep", "find", "ls")}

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
        if call_id in self.cache:
            prior, value = self.cache[call_id]
            if prior != signature:
                raise ValueError("Call ID reused with different arguments")
            self.log.add(
                "tool",
                turn,
                name=name,
                arguments=deepcopy(arguments),
                call_id=call_id,
                result=deepcopy(value),
                cached=True,
            )
            return deepcopy(value)
        before = deepcopy(self.state)
        if name in self.document_tools:
            fn = self.document_tools[name]
            try:
                value = {
                    "status": "success",
                    "data": fn(**fn.arguments_model.model_validate(arguments).model_dump()),
                }
            except (ValueError, KeyError, TypeError) as error:
                value = {"status": "invalid_param", "data": None, "message": str(error)[:500]}
        elif name == "search_knowledge":
            from jsonschema import ValidationError

            try:
                self.sim.validators[name].validate(arguments)
                value = self.retriever.search(**arguments)
            except (ValidationError, ValueError) as error:
                value = {"status": "invalid_param", "data": None, "message": str(error)[:500]}
        else:
            value = self.sim.invoke(name, arguments)
        event = self.log.add(
            "tool", turn, name=name, arguments=deepcopy(arguments), call_id=call_id, result=deepcopy(value)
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
        self.cache[call_id] = signature, deepcopy(value)
        return deepcopy(value)


class BeautyV41Scene:
    kind = "beauty"
    version = "v41"
    compile_assets = staticmethod(compile_assets)
    prepare_assets = staticmethod(deepcopy)

    def validate_assets(self, assets):
        if (
            assets.get("version") != "beauty-v41-assets-1"
            or digest({k: v for k, v in assets.items() if k != "content_hash"}) != assets["content_hash"]
        ):
            raise ValueError("Beauty V4.1 assets changed or unsupported version")

    def fixture_contract(self, assets):
        self.validate_assets(assets)
        from rho_bench.scenes.v41_contract import fixture_contract

        return fixture_contract(assets, ("customer_id", "mobile"))

    def validate_execution(self, execution, assets):
        self.validate_assets(assets)
        return build_initial(execution, assets)

    def apply_authoring_policies(self, assets, binding):
        if binding:
            raise ValueError("Beauty V4.1 source policies cannot silently inherit historical overrides")
        return deepcopy(assets)

    def create_environment(self, execution, assets, directory, log, clients, model):
        self.validate_assets(assets)
        return BeautyV41Environment(execution, assets, directory, log, clients("environment"), model)

    def agent_view(self, entry, execution):
        return {
            "role": "Montvel 曼薇尔智能美容顾问，职责见公开文档",
            "context": entry["context"],
            "time": local_time(execution["business_time"]),
            "entrypoint": "README.md",
            "nickname": "客户",
        }
