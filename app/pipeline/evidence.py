"""Turn consultant input into evidence units with stable IDs."""
from __future__ import annotations

import re

from app.models import EvidenceUnit

HEDGES = ["a little", "a bit", "slightly", "seemed", "seems", "kind of", "sort of", "maybe", "might",
          "i think", "probably", "somewhat", "looked like"]

_HEDGE_RES = [(h, re.compile(r"\b" + r"\s+".join(map(re.escape, h.split())) + r"\b", re.IGNORECASE)) for h in HEDGES]
# A sentence is a run of non-terminators followed by any terminators it ends with.
_SENTENCE = re.compile(r"[^.!?\n]+[.!?]*")


def find_hedges(text: str) -> list[str]:
    """Lexicon hits, whole-phrase and case-insensitive, in lexicon order."""
    return [h for h, rx in _HEDGE_RES if rx.search(text)]


def segment_note(note_number: int, text: str, zone: str) -> list[EvidenceUnit]:
    units: list[EvidenceUnit] = []
    for frag in _SENTENCE.findall(text):
        frag = frag.strip()
        if not any(c.isalnum() for c in frag):
            continue
        units.append(EvidenceUnit(id=f"N-{note_number}.{len(units) + 1}", type="note", text=frag,
                                  zone=zone, hedges=find_hedges(frag)))
    return units


def photo_unit(n: int, text: str, zone: str) -> EvidenceUnit:
    return EvidenceUnit(id=f"P-{n}", type="photo", text=text.strip(), zone=zone, hedges=find_hedges(text))


def probe_unit(probe_id: int, question: str, answer: str, zone: str) -> EvidenceUnit:
    return EvidenceUnit(id=f"PR-{probe_id}", type="probe", text=f"{question} → {answer}", zone=zone,
                        hedges=find_hedges(answer))


def checklist_unit(standard_id: str, answer: str, title: str, zone: str) -> EvidenceUnit:
    return EvidenceUnit(id=f"CHK-{standard_id}", type="checklist", text=f"{title}: {answer}", zone=zone)
