"""Stage 3: deterministic checks on draft findings. No LLM."""
from __future__ import annotations

import re
import string
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.models import SEVERITY_ORDER, DraftFinding, EvidenceCite, EvidenceUnit
from app.standards import Registry

NOT_ASSESSED_REASONING = "Checklist item not answered during this visit."
CHECKLIST_FAIL_REASONING = ("The consultant marked this checklist item as not met; "
                            "no other finding covered it, so it is listed at the standard's default severity.")

_QUOTE_MAP = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})
_WS = re.compile(r"\s+")
_EDGE_PUNCT = string.punctuation + " "


@dataclass
class ValidationReport:
    accepted: list[DraftFinding] = field(default_factory=list)
    rejected: list[tuple[DraftFinding, str]] = field(default_factory=list)
    adjustments: list[str] = field(default_factory=list)


def normalize(text: str) -> str:
    return _WS.sub(" ", text.translate(_QUOTE_MAP).lower()).strip()


def _normalize_quote(quote: str) -> str:
    return normalize(quote).strip(_EDGE_PUNCT)


def _is_firm(unit: EvidenceUnit) -> bool:
    return unit.id.startswith(("PR-", "CHK-")) or not unit.hedges


def _label(d: DraftFinding) -> str:
    cites = ",".join(c.evidence_id for c in d.evidence) or "no evidence"
    return f"{d.standard_id or 'observation'} [{cites}]"


def _check(d: DraftFinding, evidence: dict[str, EvidenceUnit], registry: Registry, adjustments: list[str]) -> str | None:
    """Apply rules 1–7 in order to `d` (a private copy). Returns a rejection reason, or None if accepted."""
    standard = registry.get(d.standard_id)

    # 1. unknown standard
    if standard is None:
        if d.status != "observation":
            return "unknown standard"
        if d.standard_id is not None:
            adjustments.append(f"{_label(d)}: unknown standard {d.standard_id} cleared on observation")
            d.standard_id = None

    # 2. evidence ids must exist and never be reviews
    for c in d.evidence:
        if c.evidence_id.startswith("REV-") or c.evidence_id not in evidence:
            return "invalid evidence id"

    # 3. quotes must be found verbatim (after normalisation) in the cited unit
    for c in d.evidence:
        q = _normalize_quote(c.quote)
        if not q or q not in normalize(evidence[c.evidence_id].text):
            return "quote not found in evidence"

    # 4. scored findings need evidence
    if d.status != "observation" and not d.evidence:
        return "no evidence"

    # 5. hedged-only evidence cannot support a finding
    if d.status == "supported" and not any(_is_firm(evidence[c.evidence_id]) for c in d.evidence):
        d.status = "needs_clarification"
        adjustments.append(f"{_label(d)}: supported → needs_clarification (only hedged evidence, no probe answer)")

    # 6. clamp severity into the standard's range
    if standard is not None and d.severity is not None:
        lo, hi = (SEVERITY_ORDER.index(s) for s in standard.severity_range)
        i = SEVERITY_ORDER.index(d.severity)
        clamped = SEVERITY_ORDER[min(max(i, lo), hi)]
        if clamped != d.severity:
            adjustments.append(f"{_label(d)}: severity {d.severity} clamped to {clamped} "
                               f"(allowed {standard.severity_range[0]}–{standard.severity_range[1]})")
            d.severity = clamped

    # 7. the AI does not decide subjective standards
    if d.status == "supported" and standard is not None and not standard.objective:
        d.status = "flagged_for_judgment"
        adjustments.append(f"{_label(d)}: supported → flagged_for_judgment (subjective standard)")

    return None


def validate(drafts: list[DraftFinding], evidence: dict[str, EvidenceUnit], registry: Registry) -> ValidationReport:
    report = ValidationReport()
    for original in drafts:
        d = original.model_copy(deep=True)
        reason = _check(d, evidence, registry, report.adjustments)
        if reason is None:
            report.accepted.append(d)
        else:
            report.rejected.append((original, reason))
    return report


def not_assessed(registry: Registry, visited_zones: Iterable[str], checklist: dict[str, str],
                 accepted: list[DraftFinding]) -> list[DraftFinding]:
    zones = set(visited_zones)
    covered = {d.standard_id for d in accepted if d.standard_id}
    out: list[DraftFinding] = []
    for s in registry.all():
        if not zones.intersection(s.zones) or s.id in covered:
            continue
        if (checklist.get(s.id) or "").strip():
            continue
        out.append(DraftFinding(status="not_assessed", standard_id=s.id, evidence=[], severity=None,
                                reasoning=NOT_ASSESSED_REASONING))
    return out


def checklist_failures(registry: Registry, evidence: dict[str, EvidenceUnit],
                       accepted: list[DraftFinding]) -> list[DraftFinding]:
    """A checklist "N" is firm evidence of a failure. If no accepted finding covers that standard (the AI
    missed it, or its finding was rejected by validation), add one so the answer can never vanish."""
    covered = {d.standard_id for d in accepted if d.standard_id}
    out: list[DraftFinding] = []
    for uid in sorted(evidence):
        if not uid.startswith("CHK-"):
            continue
        u = evidence[uid]
        std = registry.get(uid[len("CHK-"):])
        if std is None or std.id in covered or not u.text.rstrip().endswith(": N"):
            continue
        out.append(DraftFinding(status="supported" if std.objective else "flagged_for_judgment",
                                standard_id=std.id, evidence=[EvidenceCite(evidence_id=uid, quote=u.text)],
                                severity=std.default_severity, reasoning=CHECKLIST_FAIL_REASONING))
    return out
