"""Content-addressed JSON artifacts with typed references and immutable bytes."""

import json
from pathlib import Path
from rho_bench.common import digest, read

KINDS = {"sources", "scenes", "blueprints", "batches", "cases", "episodes", "assessments", "reports"}


class ArtifactStore:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def put(self, kind, value, dependencies=()):
        if kind not in KINDS:
            raise ValueError("Unknown artifact kind")
        for dep in dependencies:
            self.get(dep)
        envelope = {
            "schema_version": "artifact-1",
            "kind": kind,
            "dependencies": list(dependencies),
            "value": value,
        }
        identity = digest(envelope)
        reference = {"kind": kind, "hash": identity}
        path = self._path(reference)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive publication: another worker can create the same content, never replace it.
        import os, tempfile

        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(envelope, stream, ensure_ascii=False, sort_keys=True)
        try:
            try:
                os.link(temporary, path)
            except FileExistsError:
                self.get(reference)
        finally:
            temporary.unlink(missing_ok=True)
        return reference

    def _path(self, reference):
        kind, identity = reference["kind"], reference["hash"]
        if kind not in KINDS or len(identity) != 64 or any(c not in "0123456789abcdef" for c in identity):
            raise ValueError("Invalid artifact reference")
        return self.root / kind / identity[:2] / (identity + ".json")

    def get(self, reference):
        value = read(self._path(reference))
        if digest(value) != reference["hash"] or value["kind"] != reference["kind"]:
            raise ValueError("Artifact integrity mismatch")
        return value
