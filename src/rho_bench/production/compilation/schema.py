"""Canonical author schema with scene-declared fixture shape."""

from pathlib import Path
from copy import deepcopy
from rho_bench.common import read


def owner_case_schema(fixture_contract):
    schema = deepcopy(read(Path(__file__).parents[2] / "contracts/schemas/owner-case-v1.json"))
    shape = fixture_contract["schema"]
    schema["properties"]["initial_environment"] = {k: v for k, v in shape.items() if k != "$defs"}
    schema.setdefault("$defs", {}).update(deepcopy(shape.get("$defs", {})))
    if fixture_contract.get("business_time_schema"):
        schema["properties"]["business_time"] = deepcopy(fixture_contract["business_time_schema"])
    for name, field in fixture_contract.get("case_properties", {}).items():
        if name in schema["properties"]:
            raise ValueError("Scene case field collides with core schema: " + name)
        schema["properties"][name] = deepcopy(field)
        schema["required"].append(name)
    return schema
