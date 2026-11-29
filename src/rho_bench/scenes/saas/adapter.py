"""Scene registration for SAAS-01 V4."""

from copy import deepcopy
from pathlib import Path
from rho_bench.common import digest, EventLog
from .assets import compile_assets, mount_workspace
from .fixtures import contract, build_initial, local_time
from .environment import SaaSEnvironment


class SaaSScene:
    kind = "saas"
    version = "v4"
    compile_assets = staticmethod(compile_assets)
    fixture_contract = staticmethod(contract)
    prepare_assets = staticmethod(deepcopy)

    def apply_authoring_policies(self, assets, binding):
        from rho_bench.common import read

        package = read(binding["package"])
        if package["source_id"] != assets["source_id"] or package["source_hash"] != assets["source_hash"]:
            raise ValueError("Policy package source differs from SaaS assets")
        if package.get("world_snapshot", {}).get("human_decisions"):
            raise ValueError("Nonempty policies require an explicit SaaS policy adapter")
        return deepcopy(assets)

    def validate_assets(self, assets):
        if (
            assets.get("version") != "saas-v4-assets-1"
            or digest({k: v for k, v in assets.items() if k != "content_hash"}) != assets["content_hash"]
        ):
            raise ValueError("SaaS assets changed or wrong version")

    def validate_execution(self, execution, assets):
        self.validate_assets(assets)
        return build_initial(execution["initial_environment"], assets, execution["business_time"])

    def create_environment(self, execution, assets, directory, log, clients, model):
        self.validate_assets(assets)
        directory = Path(directory)
        manifest = mount_workspace(assets, directory / "workspace")
        return SaaSEnvironment(
            execution["initial_environment"],
            execution["business_time"],
            assets,
            log,
            directory / "workspace",
            manifest,
        )

    def agent_view(self, entry, execution):
        return {
            "role": "启衡 CRM 智能售前顾问，职责见公开文档",
            "context": entry["context"],
            "time": local_time(execution["business_time"]).isoformat(),
            "entrypoint": "README.md",
            "nickname": "客户",
        }
