"""Reuse only completed, hash-bound API responses from a terminal attempt."""

from pathlib import Path
from shutil import copyfile

from rho_bench.common import digest, read


def recovered_clients(factory, previous, output, package_hash, models):
    previous = previous.resolve()
    manifest = read(previous / "run/manifest.json")
    if manifest["case_package_hash"] != package_hash or manifest["config"]["models"] != models:
        raise ValueError("Prior attempt belongs to a different case or set of models")
    if manifest["status"] == "running" or (previous / "result.json").exists():
        raise ValueError("Choose a terminal incomplete attempt")

    def create(directory, **options):
        directory = Path(directory)
        client = factory(directory, **options)
        source = previous / directory.relative_to(output)
        for receipt in source.glob("[0-9][0-9][0-9][0-9]-*-????????????.json"):
            saved = read(receipt)
            key = digest(saved["request"])
            if (
                key != saved["request_sha256"]
                or not receipt.stem.endswith(key[:12])
                or "message" not in saved
            ):
                raise ValueError(f"Invalid completed response: {receipt.name}")
            copyfile(receipt, directory / receipt.name)
        return client

    return create
