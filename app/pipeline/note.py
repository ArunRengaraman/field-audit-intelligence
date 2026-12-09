"""Stage 1: per-note evidence, standard matching, hedges and the probe policy."""
from __future__ import annotations

import re

from typing import Literal

from app.llm import LLMError, load_prompt, wrap_evidence
from app.models import EvidenceUnit, NoteResult, ProbeCandidate
from app.pipeline import Ctx
from app.pipeline.evidence import photo_unit, segment_note
from app.pipeline.validate import normalize

PROBES_PER_VISIT = 8
PROBES_PER_NOTE = 1


def note_user_message(ctx: Ctx, zone: str, units: list[EvidenceUnit]) -> str:
    ids = [s.id for s in ctx.registry.for_zone(zone)]
    return (f"<standards>\n{ctx.registry.render_block(ids)}\n</standards>\n"
            f"<zone>{zone}</zone>\n{wrap_evidence(units)}")


def probe_drop_reason(ctx: Ctx, visit_id: int, zone: str, units: list[EvidenceUnit],
                      probe: ProbeCandidate) -> str | None:
    """Code-enforced probe policy. Returns why the probe is dropped, or None to keep it."""
    outcomes = {normalize(o.outcome) for o in probe.options if o.outcome.strip()}
    if len(outcomes) < 2:
        return "fewer than 2 distinct outcomes"
    if probe.standard_id not in {s.id for s in ctx.registry.for_zone(zone)}:
        return f"standard {probe.standard_id} not in zone {zone}"
    unit_ids = {u.id for u in units}
    if probe.evidence_id not in unit_ids:
        return f"evidence {probe.evidence_id} is not part of this note"
    if ctx.store.probe_count(visit_id) >= PROBES_PER_VISIT:
        return f"visit probe budget reached ({PROBES_PER_VISIT})"
    open_for_note = [p for p in ctx.store.list_probes(visit_id)
                     if p["status"] == "open" and p["evidence_id"] in unit_ids]
    if len(open_for_note) >= PROBES_PER_NOTE:
        return "note already has an open probe"
    return None


# "about 12 minutes" states a measurement, not doubt about what was seen: never a hedge.
_APPROXIMATE = re.compile(r"^(about|around|roughly|approximately|approx|nearly|almost|over|under)(\s+\d.*)?$")


def _merge_hedges(ctx: Ctx, visit_id: int, units: list[EvidenceUnit], llm_hedges: list[str]) -> None:
    """Attach model-detected hedge phrases to the units that literally contain them; others are dropped."""
    for raw in llm_hedges:
        h = normalize(raw).strip(" .,;:!?\"'")
        if not h or _APPROXIMATE.match(h):
            continue
        for u in units:
            if h in normalize(u.text) and h not in {normalize(x) for x in u.hedges}:
                u.hedges = [*u.hedges, h]
                ctx.store.put_evidence(visit_id, u)


async def process_note(visit_id: int, zone: str, text: str, kind: Literal["note", "photo"], ctx: Ctx,
                       retry_ids: list[str] | None = None) -> dict:
    """retry_ids: re-run the AI on evidence already saved by an earlier attempt, instead of saving the note again."""
    if zone not in ctx.registry.zones:
        raise ValueError(f"unknown zone {zone!r}")
    if retry_ids:
        saved = {u.id: u for u in ctx.store.list_evidence(visit_id)}
        units = [saved.get(i) for i in retry_ids]
        if any(u is None or u.zone != zone or u.type != kind for u in units):
            raise ValueError("retry refers to evidence that is not this visit's note in this zone")
        return await _run_note_ai(visit_id, zone, units, ctx)
    if kind == "note":
        units = segment_note(ctx.store.next_note_number(visit_id), text, zone)
    elif kind == "photo":
        units = [photo_unit(ctx.store.next_photo_number(visit_id), text, zone)] if text.strip() else []
    else:
        raise ValueError(f"unknown kind {kind!r}")

    out: dict = {"evidence": [], "probe": None, "ai_error": None, "ai_error_kind": None}
    if not units:
        return out
    # Evidence is saved before any AI call, so an AI failure never loses the consultant's input.
    for u in units:
        ctx.store.add_evidence(visit_id, u)
    return await _run_note_ai(visit_id, zone, units, ctx)


async def _run_note_ai(visit_id: int, zone: str, units: list, ctx: Ctx) -> dict:
    out: dict = {"evidence": [], "probe": None, "ai_error": None, "ai_error_kind": None}
    system, version = load_prompt("note")
    try:
        result: NoteResult = await ctx.llm.call(
            stage="note", tier="fast", system=system, user=note_user_message(ctx, zone, units),
            schema=NoteResult, prompt_version=version, visit_id=visit_id,
        )
    except LLMError as err:
        out["evidence"] = [u.model_dump() for u in units]
        out["ai_error"] = err.message
        out["ai_error_kind"] = err.kind
        return out

    _merge_hedges(ctx, visit_id, units, result.hedges)
    out["evidence"] = [u.model_dump() for u in units]

    if result.probe is not None:
        reason = probe_drop_reason(ctx, visit_id, zone, units, result.probe)
        if reason is None:
            probe_id = ctx.store.add_probe(visit_id, result.probe)
            out["probe"] = next(p for p in ctx.store.list_probes(visit_id) if p["id"] == probe_id)
        else:
            ctx.store.log_event(visit_id, "probe_dropped", {
                "reason": reason, "evidence_id": result.probe.evidence_id,
                "standard_id": result.probe.standard_id, "question": result.probe.question,
            })
    return out
