"""Consultant inputs that need no AI: checklist answers and answers to clarifying questions."""
from __future__ import annotations

from ..models import EvidenceUnit
from . import Conflict, Ctx
from .evidence import checklist_unit, probe_unit


def apply_checklist(ctx: Ctx, visit_id: int, standard_id: str, answer: str, zone: str | None = None) -> EvidenceUnit:
    s = ctx.registry.get(standard_id)
    if s is None:
        raise KeyError(standard_id)
    z = zone if zone in s.zones else s.zones[0]
    ctx.store.set_checklist(visit_id, standard_id, answer)
    unit = checklist_unit(standard_id, answer, s.title, z)
    ctx.store.put_evidence(visit_id, unit)
    ctx.store.log_event(visit_id, "checklist", {"standard_id": standard_id, "answer": answer})
    return unit


def apply_probe_answer(ctx: Ctx, probe_id: int, answer: str | None) -> EvidenceUnit | None:
    """Record an answer (or a skip, when answer is None). Raises KeyError, Conflict or ValueError."""
    p = ctx.store.get_probe(probe_id)
    if p is None:
        raise KeyError(probe_id)
    if p["status"] != "open":
        raise Conflict("This question was already answered or skipped.")
    valid = [o["answer"] for o in p["options"]]
    if answer is not None and answer not in valid:
        raise ValueError(f"Answer must be one of {valid}")
    ctx.store.answer_probe(probe_id, answer)
    unit = None
    if answer is not None:
        src = ctx.store.get_evidence(p["visit_id"], p["evidence_id"])
        unit = probe_unit(p["n"], p["question"], answer, src.zone if src else "clubhouse")
        ctx.store.put_evidence(p["visit_id"], unit)
    ctx.store.log_event(p["visit_id"], "probe_answer", {"probe_id": probe_id, "answer": answer})
    return unit
