"""Package the checked-in Golden Case using the existing, source-verified beauty adapter."""

import argparse
from pathlib import Path

from jsonschema import Draft202012Validator

from rho_bench.common import ROOT, read, write
from rho_bench.planning.materials.sources import model_documents, validate_citations
from rho_bench.production.compilation.package import build_package
from rho_bench.production.compilation.schema import owner_case_schema
from rho_bench.scenes.registry import get_scene


def prepare(output):
    source_id = "source-c269f70100d8484a4136"
    scene = get_scene("beauty", "v25")
    assets = scene.compile_assets(ROOT / "materials/sources" / source_id)
    spec = read(Path(__file__).with_name("golden-case.json"))
    Draft202012Validator(owner_case_schema(scene.fixture_contract(assets))).validate(spec)
    validate_citations(spec["source_evidence"], model_documents(source_id))
    package = build_package(spec, assets, {})
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    write(output / "base-package.json", package.model_dump())
    print(output / "base-package.json")
    return package


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    prepare(parser.parse_args().output)
