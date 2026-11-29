"""Taxonomy and scene notes are configuration; this module only loads and validates them."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, model_validator

from rho_bench.common import ROOT
from rho_bench.contracts.base import Model

CONFIG = ROOT / "configs" / "attribution"
Direction = Literal["遗漏", "越界", "不适用"]


class Subclass(Model):
    code: str
    name: str
    meaning: str
    direction: Direction | None = None


class AttributionClass(Model):
    code: str
    name: str
    meaning: str
    capability: str
    direction: Direction
    subclasses: list[Subclass] = Field(min_length=1)


class Taxonomy(Model):
    version: str
    rules: list[str]
    classes: list[AttributionClass] = Field(min_length=1)
    boundaries: list[str]

    @model_validator(mode="after")
    def unique_codes(self):
        codes = [s.code for c in self.classes for s in c.subclasses]
        if len(codes) != len(set(codes)) or len({c.code for c in self.classes}) != len(self.classes):
            raise ValueError("Attribution codes must be unique")
        for c in self.classes:
            if any(not s.code.startswith(c.code) for s in c.subclasses):
                raise ValueError(f"Subclass codes must start with their class code: {c.code}")
        return self

    def codes(self):
        return [s.code for c in self.classes for s in c.subclasses]

    def owner(self, code):
        """The class that holds a subclass code."""
        return next(c for c in self.classes if any(s.code == code for s in c.subclasses))

    def subclass(self, code):
        return next(s for c in self.classes for s in c.subclasses if s.code == code)

    def direction(self, code):
        return self.subclass(code).direction or self.owner(code).direction

    def brief(self):
        """Compact JSON-friendly view handed to models and reports."""
        return [
            {
                "code": c.code,
                "name": c.name,
                "meaning": c.meaning,
                "capability": c.capability,
                "subclasses": [{"code": s.code, "name": s.name, "meaning": s.meaning} for s in c.subclasses],
            }
            for c in self.classes
        ]


class RecordLabels(Model):
    tables: dict[str, str] = Field(default_factory=dict)
    fields: dict[str, str] = Field(default_factory=dict)


class SceneNotes(Model):
    scene: str
    read_only_tools: list[str] = Field(default_factory=list)
    tool_labels: dict[str, str] = Field(default_factory=dict)
    variant_labels: dict[str, str] = Field(default_factory=dict)
    record_labels: RecordLabels = Field(default_factory=RecordLabels)
    notes: list[str] = Field(default_factory=list)


def _yaml(path):
    return yaml.safe_load(Path(path).read_text())


def load(scene, taxonomy_path=None, notes_path=None):
    """Load the shared taxonomy and one scene's notes; a scene without notes gets empty notes."""
    taxonomy = Taxonomy.model_validate(_yaml(taxonomy_path or CONFIG / "taxonomy.yaml"))
    path = Path(notes_path) if notes_path else CONFIG / "scenes" / f"{scene}.yaml"
    notes = SceneNotes.model_validate(_yaml(path)) if path.exists() else SceneNotes(scene=scene)
    if notes.scene != scene:
        raise ValueError(f"Scene notes are for {notes.scene}, not {scene}")
    return taxonomy, notes
