"""Reuse only completed, hash-bound dialogue responses from a terminal attempt.

Only the conversation calls (``run/<role>-calls``) are copied. Simulation audit and every judge
(``run/assessment``, ``core-calls``, ``focal``) are asked again: a replayed judge reply that failed its
output contract would fail the same way on every resume."""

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
        relative = directory.relative_to(output)
        if relative.parent != Path("run"):
            return client
        source = previous / relative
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
