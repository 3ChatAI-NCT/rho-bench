"""Read exact English release members and the native engine bindings shipped with this version."""

import gzip
import hashlib
import json
from functools import lru_cache
from importlib.resources import files
from zipfile import ZipFile

from rho_bench.contracts.case import CasePackage

from .locale import Locale, LocalScene

# 3chat/rho-bench v0.5.0 and v1.0.0 republish the English v1.0.1 tasks unchanged; only their manifest labels differ.
RELEASE_FILES = {
    "judge/core-business.md": {"6a104ca674c8f51426e9155a98e9020117a9d8d9903d03c9794a8f1aee006c3e"},
    "judge/core-response.schema.json": {"d0a3997787f7317483808cac501e8a2d1f458724ddbdd4372850a869abecfa37"},
    "manifest.json": {
        "61886f878eecafa15478fa711dd510fc0697ca25ca52fef2c6e24d84db6d5e4b",  # English v1.0.1
        "b7afad4fa1459a1d27eae4fd6e1d39171f7faa5419fcd47c52555bd2a1b13164",  # 3chat/rho-bench v0.5.0
        "e820750df000e93555a820a665adf9e024685cd89dde1ac8db55be4c186fe4a1",  # 3chat/rho-bench v1.0.0
    },
    "metadata/task-index.jsonl": {"7cab8e0090a44f329ad01ed7e3149a21c897f65cd41dbc9c256d0f7a8a7ab946"},
}


def verify_release(dataset):
    for name, accepted in RELEASE_FILES.items():
        if hashlib.sha256((dataset / name).read_bytes()).hexdigest() not in accepted:
            raise ValueError(f"{name} differs from the supported English release")


@lru_cache(maxsize=3)
def table(name):
    data = files(__package__).joinpath("data", name + ".json.gz")
    with data.open("rb") as stream, gzip.open(stream, "rt", encoding="utf-8") as decoded:
        return json.load(decoded)


def load_case(dataset, case):
    verify_release(dataset)
    bindings = table("bindings")
    record = bindings["cases"][case]
    with (dataset / "metadata/task-index.jsonl").open() as stream:
        rows = [row for line in stream if (row := json.loads(line))["case_id"] == case]
    if len(rows) != 1:
        raise ValueError(f"Expected exactly one published member for {case}")
    (row,) = rows
    if row["scene"] not in {"beauty", "coding", "saas"}:
        raise ValueError("Unknown release scene")
    with ZipFile(dataset / "packages" / (row["scene"] + ".zip")) as archive:
        raw = archive.read(row["member"])
    if hashlib.sha256(raw).hexdigest() != record["sha256"] or row["sha256"] != record["sha256"]:
        raise ValueError("Case member differs from frozen English release")
    pkg = CasePackage.model_validate_json(raw)
    if (pkg.case_id, pkg.content_hash) != (case, record["package"]):
        raise ValueError("English case identity mismatch")
    catalog = {**table("catalog"), **bindings["overlays"][record["overlay"]]}
    locale = Locale(catalog, table("runtime"))
    native = {
        "scene_kind": pkg.scene_kind,
        "scene_version": pkg.scene_version,
        "execution": {
            "initial_environment": bindings["fixtures"][record["fixture"]],
            "business_time": pkg.execution["business_time"],
        },
        "assets": bindings["assets"][record["assets"]],
    }
    return pkg, locale, LocalScene(native, locale), row
