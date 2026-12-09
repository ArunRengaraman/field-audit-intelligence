"""Stage 2: end-of-visit assessment, then stage 3 validation.

Isolation: this stage never reads review data. Its inputs are consultant evidence and standards only.
"""
from __future__ import annotations

from app.llm import LLMError, load_prompt, wrap_evidence
from app.models import AssessResult, DraftFinding, EvidenceUnit
from app.pipeline import Conflict, Ctx
from app.pipeline.evidence import checklist_unit, probe_unit
from app.pipeline.validate import checklist_failures, not_assessed, validate


def collect_evidence(visit_id: int, ctx: Ctx) -> list[EvidenceUnit]:
    """All consultant evidence for the visit: checklist (sorted by standard), notes and photos (entry order),
    answered probes (by probe id)."""
    stored = ctx.store.list_evidence(visit_id)
    by_id = {u.id: u for u in stored}

    checklist: list[EvidenceUnit] = []
    for sid, answer in ctx.store.list_checklist(visit_id).items():
        std = ctx.registry.get(sid)
        if std is None:
            continue
        prior = by_id.get(f"CHK-{sid}")
        zone = prior.zone if prior else std.zones[0]
        checklist.append(checklist_unit(sid, answer, std.title, zone))

    other = [u for u in stored if not u.id.startswith(("CHK-", "PR-"))]

    probes: list[EvidenceUnit] = []
    for p in ctx.store.list_probes(visit_id):
        if p["status"] != "answered" or p["answer"] is None:
            continue
        pid = f"PR-{p['n']}"
        if pid in by_id:
            probes.append(by_id[pid])
            continue
        src = by_id.get(p["evidence_id"])
        std = ctx.registry.get(p["standard_id"])
        if src is None and std is None:
            continue  # no zone to anchor it; cannot happen for probes created by stage 1
        zone = src.zone if src else std.zones[0]
        probes.append(probe_unit(p["n"], p["question"], p["answer"], zone))

    return checklist + other + probes


def assess_user_message(ctx: Ctx, visit_date, units: list[EvidenceUnit]) -> str:
    zones = {u.zone for u in units}
    ids = [s.id for s in ctx.registry.all() if zones.intersection(s.zones)]
    return (f"<visit_date>{visit_date.isoformat()}</visit_date>\n"
            f"<standards>\n{ctx.registry.render_block(ids)}\n</standards>\n{wrap_evidence(units)}")


async def run_assess(visit_id: int, ctx: Ctx) -> dict:
    visit = ctx.store.get_visit(visit_id)
    if visit is None:
        raise KeyError(f"visit {visit_id} not found")
    if visit["status"] == "in_progress":
        ctx.store.set_visit_status(visit_id, "assessing")
    elif visit["status"] != "assessing":
        raise Conflict(f"visit is {visit['status']}; assessment runs only on a visit in progress")

    try:
        units = collect_evidence(visit_id, ctx)
        drafts: list[DraftFinding] = []
        if units:
            system, version = load_prompt("assess")
            result: AssessResult = await ctx.llm.call(
                stage="assess", tier="smart", system=system,
                user=assess_user_message(ctx, visit["visit_date"], units),
                schema=AssessResult, prompt_version=version, visit_id=visit_id,
            )
            drafts = result.findings

        evidence = {u.id: u for u in units}
        report = validate(drafts, evidence, ctx.registry)
        missed = checklist_failures(ctx.registry, evidence, report.accepted)
        report.accepted += missed
        report.adjustments += [f"{f.standard_id}: checklist answered N with no finding; added at default severity"
                               for f in missed]
        zones = {u.zone for u in units}
        unassessed = not_assessed(ctx.registry, zones, ctx.store.list_checklist(visit_id), report.accepted)
        ctx.store.replace_draft_findings(visit_id, [f.model_dump() for f in report.accepted + unassessed])
    except LLMError as err:
        ctx.store.set_visit_status(visit_id, "in_progress")
        return {"error": err.message, "error_kind": err.kind}
    except BaseException:  # includes a cancelled request, which would otherwise leave the visit stuck in "assessing"
        ctx.store.set_visit_status(visit_id, "in_progress")
        raise

    validation = {
        "rejected": [{"reason": reason, "standard_id": d.standard_id,
                      "evidence_ids": [c.evidence_id for c in d.evidence]}
                     for d, reason in report.rejected],
        "adjustments": list(report.adjustments),
    }
    ctx.store.log_event(visit_id, "validation", validation)
    ctx.store.set_visit_status(visit_id, "draft")
    return {"status": "draft", "findings": ctx.store.list_findings(visit_id), "validation": validation}
