"""Domain records and the JSON shapes each LLM stage must return."""
from __future__ import annotations

import copy
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

Severity = Literal["low", "medium", "high", "critical"]
SEVERITY_ORDER: list[str] = ["low", "medium", "high", "critical"]
Status = Literal["supported", "needs_clarification", "flagged_for_judgment", "observation", "not_assessed"]
Decision = Literal["confirmed", "edited", "rejected"]
LinkType = Literal["corroborates", "related_category", "no_matching_finding"]
EvidenceType = Literal["checklist", "note", "photo", "probe"]


# ---- domain -------------------------------------------------------------

class EvidenceUnit(BaseModel):
    id: str
    type: EvidenceType
    text: str
    zone: str
    hedges: list[str] = []


class Review(BaseModel):
    id: str
    rating: int
    text: str
    publish_time: datetime
    author: str
    author_uri: str | None = None


# ---- LLM outputs ----------------------------------------------------------

class ProbeOption(BaseModel):
    answer: str
    outcome: str


class ProbeCandidate(BaseModel):
    evidence_id: str
    standard_id: str
    question: str
    options: list[ProbeOption]
    why: str


class NoteResult(BaseModel):
    candidate_standard_ids: list[str]
    hedges: list[str]
    probe: ProbeCandidate | None


class EvidenceCite(BaseModel):
    evidence_id: str
    quote: str


class DraftFinding(BaseModel):
    status: Status
    standard_id: str | None
    evidence: list[EvidenceCite]
    severity: Severity | None
    reasoning: str
    verify_on_site: bool = False


class AssessResult(BaseModel):
    findings: list[DraftFinding]


class ReviewTheme(BaseModel):
    theme: str
    review_ids: list[str]
    category: str


class ThemesResult(BaseModel):
    themes: list[ReviewTheme]


class ThemeLink(BaseModel):
    theme_index: int
    link_type: LinkType
    finding_id: int | None
    rationale: str


class LinkResult(BaseModel):
    links: list[ThemeLink]


class ActionText(BaseModel):
    finding_id: int
    what_to_do: str
    why_it_matters: str


class PlanResult(BaseModel):
    actions: list[ActionText]


# ---- schema helper ---------------------------------------------------------

def strict_schema(model: type[BaseModel]) -> dict:
    """JSON Schema for structured outputs: $defs inlined, every object closed and fully required."""
    raw = model.model_json_schema()
    defs = raw.pop("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].split("/")[-1]
                return resolve(copy.deepcopy(defs[name]))
            out = {k: resolve(v) for k, v in node.items() if k not in ("title", "default")}
            if out.get("type") == "object" and "properties" in out:
                out["additionalProperties"] = False
                out["required"] = list(out["properties"].keys())
            return out
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(raw)
