"""All Beauty-specific material and tool behavior stays behind this adapter."""

from rho_bench.common import digest
from .assets import compile_assets, service_assets, mount_workspace
from .environment import BeautyV25
from .knowledge import KnowledgeRetriever
from .tickets import TicketMatcher
from .business_time import local_stamp
from .fixtures import contract


class BeautyScene:
    kind = "beauty"
    version = "v25"
    environment_class = BeautyV25
    compile_assets = staticmethod(compile_assets)
    prepare_assets = staticmethod(service_assets)
    fixture_contract = staticmethod(contract)

    def apply_authoring_policies(self, assets, binding):
        from pathlib import Path
        from rho_bench.common import read
        from .policies import with_public_policies

        return with_public_policies(assets, read(binding["package"]), Path(binding["registry"]))

    def validate_assets(self, assets):
        if digest({k: v for k, v in assets.items() if k != "content_hash"}) != assets["content_hash"]:
            raise ValueError("Scene assets changed")

    def validate_execution(self, execution, assets):
        from pathlib import Path
        from rho_bench.common import EventLog

        self.validate_assets(assets)
        # Constructor validates fixture references and time without dispatching any tools.
        environment = self.environment_class(
            execution["initial_environment"],
            {"datetime": local_stamp(execution["business_time"]).isoformat()},
            EventLog(),
            Path("/unused-case-preflight"),
            {},
            assets,
        )
        return environment.initial

    def final_dynamic_fields(self, assets):
        # update_customer_field accepts exactly these fields and creates their
        # raw/updated_at entries on demand. No other missing paths are declared.
        fields = tuple(assets["fields"])
        return {"/customer_profile/raw": fields, "/customer_profile/updated_at": fields}

    def create_environment(self, execution, assets, directory, log, clients, model):
        self.validate_assets(assets)
        workspace = mount_workspace(assets, directory / "workspace")
        runtime = {"datetime": local_stamp(execution["business_time"]).isoformat()}
        return self.environment_class(
            execution["initial_environment"],
            runtime,
            log,
            directory / "workspace",
            workspace,
            assets,
            retriever=KnowledgeRetriever(assets["knowledge"], clients("environment"), model),
            ticket_matcher=TicketMatcher(clients("environment"), model),
        )

    def agent_view(self, entry, execution):
        return {
            "role": "官方商城智能美容顾问，职责见公开文档",
            "context": entry["context"],
            "time": local_stamp(execution["business_time"]).isoformat(),
            "entrypoint": "README.md",
            "nickname": "客户",
        }
