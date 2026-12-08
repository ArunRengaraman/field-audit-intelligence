"""Brand standards registry: versioned YAML data, not prompt text."""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel

from .config import Settings
from .models import Severity

ZONES = ["clubhouse", "pro_shop", "food_beverage", "restrooms", "cart_barn", "course", "entrance_signage"]
ZONE_LABELS = {
    "clubhouse": "Clubhouse",
    "pro_shop": "Pro shop",
    "food_beverage": "Food & beverage",
    "restrooms": "Restrooms",
    "cart_barn": "Cart barn",
    "course": "Course",
    "entrance_signage": "Entrance & signage",
}


class Criterion(BaseModel):
    key: str
    options: list[str]


class Standard(BaseModel):
    id: str
    category: str
    zones: list[str]
    title: str
    requirement: str
    measurable_criteria: list[Criterion]
    failure_when: str
    escalate_when: str | None = None
    objective: bool
    default_severity: Severity
    severity_range: tuple[Severity, Severity]
    remediation_window: dict[Severity, str]
    evidence_required: str
    examples: dict[str, str]


class Registry:
    def __init__(self, version: str, standards: list[Standard], categories: list[str]):
        self.version = version
        self._by_id = {s.id: s for s in standards}
        self.categories = categories

    @classmethod
    def load(cls, core: Path, overlay: Path | None = None) -> "Registry":
        docs = [yaml.safe_load(Path(core).read_text(encoding="utf-8"))]
        if overlay:
            docs.append(yaml.safe_load(Path(overlay).read_text(encoding="utf-8")))
        standards: list[Standard] = []
        categories: list[str] = []
        for d in docs:
            categories += d.get("categories", [])
            for raw in d["standards"]:
                s = Standard.model_validate(raw)
                if any(x.id == s.id for x in standards):
                    raise ValueError(f"duplicate standard id {s.id}")
                bad = [z for z in s.zones if z not in ZONES]
                if bad:
                    raise ValueError(f"{s.id}: unknown zones {bad}")
                standards.append(s)
        return cls(docs[-1]["version"], standards, categories)

    @classmethod
    def from_settings(cls, settings: Settings) -> "Registry":
        d = settings.standards_dir
        return cls.load(d / "broadpeak-core-sample.yaml", d / "golf-overlay-sample.yaml")

    def all(self) -> list[Standard]:
        return sorted(self._by_id.values(), key=lambda s: s.id)

    def get(self, standard_id: str | None) -> Standard | None:
        return self._by_id.get(standard_id) if standard_id else None

    def for_zone(self, zone: str) -> list[Standard]:
        return [s for s in self.all() if zone in s.zones]

    @property
    def zones(self) -> list[str]:
        return list(ZONES)

    def render_block(self, ids: list[str]) -> str:
        """Stable text block for prompts (sorted by id, so prompt caching and replay keys are stable)."""
        parts = []
        for sid in sorted(set(ids)):
            s = self._by_id[sid]
            crit = "; ".join(f"{c.key} ∈ {{{', '.join(c.options)}}}" for c in s.measurable_criteria)
            parts.append(
                f'<standard id="{s.id}" category="{s.category}" objective="{str(s.objective).lower()}">\n'
                f"Title: {s.title}\nRequirement: {s.requirement}\nMeasurable criteria: {crit}\n"
                f"Fails when: {s.failure_when}\nEscalate when: {s.escalate_when or 'n/a'}\n"
                f"Default severity: {s.default_severity} (allowed {s.severity_range[0]}–{s.severity_range[1]})\n"
                f"Evidence required: {s.evidence_required}\n"
                f"Example pass: {s.examples.get('pass', '')}\nExample fail: {s.examples.get('fail', '')}\n"
                f"Example ambiguous: {s.examples.get('ambiguous', '')}\n</standard>"
            )
        return "\n".join(parts)
