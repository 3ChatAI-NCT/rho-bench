"""Program-owned outcome class for scenes whose cases carry no structured database expectation.

Each scene's markers live in configs/evaluation/outcomes/<scene>.yaml; this module holds no scene content.
"""

from pathlib import Path

import yaml
from pydantic import Field, model_validator

from rho_bench.common import ROOT
from rho_bench.contracts.base import Model

CONFIG = ROOT / "configs" / "evaluation" / "outcomes"
CLASSES = ("达成转化", "留住机会", "正确不转化", "正确转交")


class Marker(Model):
    added: str | None = None
    field: str | None = None

    @model_validator(mode="after")
    def one_kind(self):
        if (self.added is None) == (self.field is None):
            raise ValueError("A marker names exactly one of added or field")
        if self.field is not None and "." not in self.field:
            raise ValueError("A field marker is written as table.field")
        return self


class OutcomeRules(Model):
    scene: str
    scene_versions: list[str] = Field(min_length=1)
    markers: dict[str, Marker] = Field(min_length=1)
    priority: list[str] | None = None
    default: str | None = None

    @model_validator(mode="after")
    def known_classes(self):
        named = set(self.markers) | ({self.default} if self.default else set()) | set(self.priority or [])
        unknown = named - set(CLASSES)
        if unknown:
            raise ValueError(f"Unknown outcome classes: {sorted(unknown)}")
        if self.priority is not None and not set(self.markers) <= set(self.priority):
            raise ValueError("Priority must rank every marked outcome class")
        return self


def rules(scene, version, path=None):
    """The outcome markers for one scene version, or None when no rules cover it."""
    path = Path(path) if path else CONFIG / f"{scene}.yaml"
    if not path.exists():
        return None
    value = OutcomeRules.model_validate(yaml.safe_load(path.read_text()))
    if value.scene != scene:
        raise ValueError(f"Outcome rules are for {value.scene}, not {scene}")
    return value if version in value.scene_versions else None


def present(marker, initial, final):
    if marker.added:
        return len(final.get(marker.added) or []) > len(initial.get(marker.added) or [])
    table, field = marker.field.split(".", 1)
    before, after = (initial.get(table) or [{}])[0], (final.get(table) or [{}])[0]
    return after.get(field) not in (None, "", False) and after.get(field) != before.get(field)


def classify(initial, final, rules):
    """One marker decides the class; several follow the priority order, or conflict without one;
    none falls back to the default."""
    found = [name for name, marker in rules.markers.items() if present(marker, initial, final)]
    if not found:
        actual = rules.default
    elif len(found) == 1 or rules.priority:
        actual = min(found, key=rules.priority.index) if rules.priority else found[0]
    else:
        actual = None
    return {"actual": actual, "markers": found}


def expected(spec, classes=CLASSES):
    """The standard outcome classes a case allows; free-text outcomes and other branch labels are ignored."""
    results = {o.get("result") if isinstance(o, dict) else o for o in spec["expected_outcomes"]}
    return sorted(results & set(classes))
