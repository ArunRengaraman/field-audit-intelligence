"""Stage 5: sign-off gate, rule-based deadlines and franchisee action-plan wording."""
from __future__ import annotations

import asyncio

from app.deadlines import compute_deadline
from app.llm import LLMError, load_prompt
from app.models import PlanResult
from app.pipeline import Conflict, Ctx
from app.pipeline.link import keep_confirmed_links

ACTION_DECISIONS = ("confirmed", "edited")
NON_ACTION_STATUSES = ("observation", "not_assessed")


def _esc(text) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;")


def _severity(f: dict) -> str | None:
    return f.get("severity_final") or f.get("severity_proposed")


def sign_blockers(findings: list[dict]) -> list[str]:
    """Reasons sign-off is not allowed yet. Empty list = can sign."""
    blockers: list[str] = []
    undecided = [f for f in findings if f["consultant_decision"] is None and f["status"] != "not_assessed"]
    if undecided:
        n = len(undecided)
        blockers.append(f"{n} finding still needs a decision" if n == 1 else f"{n} findings still need a decision")
    for f in findings:
        if f["consultant_decision"] in ACTION_DECISIONS and f.get("decision_bulk") and _severity(f) == "critical":
            blockers.append(f"Finding {f['id']} is critical and must be confirmed individually, not in bulk")
    return blockers


def confirmed_set(findings: list[dict]) -> list[dict]:
    """Findings that become franchisee actions: kept by the consultant and scored (not observations)."""
    return [f for f in findings
            if f["consultant_decision"] in ACTION_DECISIONS and f["status"] not in NON_ACTION_STATUSES]


def plan_user_message(ctx: Ctx, f: dict) -> str:
    """One finding, numbered 1. Built only from what the AI assessed (standard, evidence, reasoning):
    no database id, severity or consultant note, so the prompt does not change with the consultant's
    decision and a recorded demo replays after any edit (deadlines come from rules, not this call)."""
    std = ctx.registry.get(f["standard_id"])
    lines = ['<finding id="1">']
    if std is not None:
        lines += [f"Standard: {std.id} {_esc(std.title)}", f"Requirement: {_esc(std.requirement)}"]
    lines.append("Evidence:")
    lines += [f'- [{_esc(c["evidence_id"])}] "{_esc(c["quote"])}"' for c in f["evidence"]]
    lines.append(f"Reasoning: {_esc(f['reasoning'] or '')}")
    lines.append("</finding>")
    return "<findings>\n" + "\n".join(lines) + "\n</findings>"


async def _plan_one(ctx: Ctx, visit_id: int, f: dict, system: str, version: str) -> dict:
    result: PlanResult = await ctx.llm.call(
        stage="plan", tier="smart", system=system, user=plan_user_message(ctx, f),
        schema=PlanResult, prompt_version=version, visit_id=visit_id,
    )
    if len(result.actions) != 1 or result.actions[0].finding_id != 1:
        got = [a.finding_id for a in result.actions]
        raise LLMError("invalid_json", f"plan for finding {f['id']} returned finding ids {got}, expected [1]")
    a = result.actions[0]
    return {"what_to_do": a.what_to_do, "why_it_matters": a.why_it_matters}


async def sign_off(visit_id: int, consultant_name: str, ctx: Ctx) -> dict:
    """Release the visit. Raises Conflict when blocked; LLMError (nothing saved) when the AI step fails."""
    visit = ctx.store.get_visit(visit_id)
    if visit is None:
        raise KeyError(f"visit {visit_id} not found")
    if visit["status"] != "draft":
        raise Conflict(f"visit is {visit['status']}; only a draft can be signed off")
    if not (consultant_name or "").strip():
        raise ValueError("consultant_name is required")
    findings = ctx.store.list_findings(visit_id)
    blockers = sign_blockers(findings)
    if blockers:
        raise Conflict("; ".join(blockers))

    confirmed = confirmed_set(findings)
    deadlines: dict[int, dict | None] = {}
    for f in confirmed:
        std = ctx.registry.get(f["standard_id"])
        sev = _severity(f)
        deadlines[f["id"]] = compute_deadline(std, sev, visit["visit_date"]) if std and sev else None

    # One AI call per action, all before anything is saved: any failure leaves the visit in draft
    # with no partial plan.
    actions: dict[int, dict] = {}
    if confirmed:
        system, version = load_prompt("plan")
        texts = await asyncio.gather(*(_plan_one(ctx, visit_id, f, system, version) for f in confirmed))
        actions = {f["id"]: t for f, t in zip(confirmed, texts)}

    # Franchisee-view links: only to findings the consultant kept. Plain code, no second AI call.
    kept = {f["id"] for f in findings if f["consultant_decision"] in ACTION_DECISIONS}
    ctx.store.save_links(visit_id, keep_confirmed_links(ctx.store.list_links(visit_id), kept))

    for f in confirmed:
        ctx.store.set_finding_plan(f["id"], deadlines[f["id"]], actions.get(f["id"]))
    ctx.store.set_visit_status(visit_id, "signed")
    ctx.store.set_visit_status(visit_id, "released")
    ctx.store.log_event(visit_id, "release", {"consultant_name": consultant_name, "n_actions": len(confirmed)})
    return {"status": "released", "findings": ctx.store.list_findings(visit_id),
            "links": ctx.store.list_links(visit_id)}
