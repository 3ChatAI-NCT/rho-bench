"""Scene selection is explicit. Unknown kinds never fall back to Beauty."""

from threading import RLock

_ADAPTERS = {}
_LOCK = RLock()


def register(adapter):
    with _LOCK:
        key = (adapter.kind, adapter.version)
        if key in _ADAPTERS and _ADAPTERS[key] is not adapter:
            raise ValueError("Scene version already registered: " + str(key))
        _ADAPTERS[key] = adapter
        return adapter


def get_scene(kind, version):
    with _LOCK:
        if ("beauty", "v25") not in _ADAPTERS:
            from rho_bench.scenes.beauty.adapter import BeautyScene

            register(BeautyScene())
        if ("beauty", "v4") not in _ADAPTERS:
            from rho_bench.scenes.beauty.v4 import BeautyV4Scene

            register(BeautyV4Scene())
        if ("saas", "v4") not in _ADAPTERS:
            from rho_bench.scenes.saas.adapter import SaaSScene

            register(SaaSScene())
        if ("saas", "v41") not in _ADAPTERS:
            from rho_bench.scenes.saas.v41 import SaaSV41Scene

            register(SaaSV41Scene())
        if ("coding", "v41") not in _ADAPTERS:
            from rho_bench.scenes.coding.adapter import CodingScene

            register(CodingScene())
        if ("beauty", "v41") not in _ADAPTERS:
            from rho_bench.scenes.beauty.v41 import BeautyV41Scene

            register(BeautyV41Scene())
        try:
            return _ADAPTERS[(kind, version)]
        except KeyError as exc:
            raise ValueError(f"Unknown scene adapter: {kind}@{version}") from exc
