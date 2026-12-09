"""Stage 4: link review themes to findings, with the link rules enforced in code."""
from __future__ import annotations

import asyncio

import re

from app.llm import load_prompt
from app.models import LinkResult
from app.pipeline import Ctx

# Fixed display copy per link type. Rendered by code (attached at read time), never by the LLM.
LINK_WORDING: dict[str, str] = {
    "corroborates": "Customers have mentioned something similar.",
    "related_category": "Customers raised a related concern in this category.",
    "no_matching_finding": "Raised by customers but not found in this audit. Verify on site.",
}

DOWNGRADED_RATIONALE = "The cited finding is not in this theme's category, so no audit finding is linked."
MISSING_RATIONALE = "No audit finding was linked to this theme."
NEUTRAL_RATIONALE = "The review theme and the finding concern the same area; this is context, not proof."
# Causal or proving language is never shown, whatever the AI wrote (spec: links must not overstate causation).
OVERSTATING = re.compile(r"\b(confirm(s|ed|ing)?|prove(s|d|n)?|proof|caused|because of|due to|result(s|ed)? (of|from))\b",
                         re.IGNORECASE)
NOT_KEPT_RATIONALE = "The linked finding was not kept by the consultant, so no audit finding is linked."


def keep_confirmed_links(links: list[dict], kept_ids: set[int]) -> list[dict]:
    """Franchisee view: a link may only point at a finding the consultant kept. Plain code, no AI call."""
    out = []
    for lk in links:
        lk = dict(lk)
        if lk["finding_id"] is not None and lk["finding_id"] not in kept_ids:
            lk.update(link_type="no_matching_finding", finding_id=None, rationale=NOT_KEPT_RATIONALE)
        out.append(lk)
    return out


def _esc(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;")


def link_candidates(visit_id: int, ctx: Ctx, confirmed_only: bool) -> list[dict]:
    """Findings eligible for linking, as {id, n, category, zones, standard_title}. Only findings tied to a standard.

    n is a visit-local number (1..k in list order) shown to the AI instead of the database id, so the
    prompt is the same for the same visit content in any database (record/replay depends on it)."""
    zones_by_unit = {u.id: u.zone for u in ctx.store.list_evidence(visit_id)}
    out: list[dict] = []
    for f in ctx.store.list_findings(visit_id):
        if f["status"] == "not_assessed":
            continue
        if confirmed_only:
            if f["consultant_decision"] not in ("confirmed", "edited"):
                continue
        elif f["consultant_decision"] == "rejected":
            continue
        std = ctx.registry.get(f["standard_id"])
        if std is None:
            continue
        zones = sorted({zones_by_unit[c["evidence_id"]] for c in f["evidence"] if c["evidence_id"] in zones_by_unit})
        out.append({"id": f["id"], "n": len(out) + 1, "category": std.category, "zones": zones or sorted(std.zones),
                    "standard_title": std.title})
    return out


def link_user_message(themes: list[dict], findings: list[dict]) -> str:
    theme_lines = "\n".join(f"[{i}] ({_esc(t['category'] or 'uncategorised')}) {_esc(t['theme'])}"
                            for i, t in enumerate(themes))
    finding_lines = "\n".join(f"[{f['n']}] ({f['category']}, {'/'.join(f['zones'])}) {_esc(f['standard_title'])}"
                              for f in findings)
    return f"<themes>\n{theme_lines}\n</themes>\n<findings>\n{finding_lines}\n</findings>"


def enforce_links(result: LinkResult | None, themes: list[dict], findings: list[dict]) -> list[dict]:
    """Exactly one link per theme; matches must be to a known finding in the theme's own category."""
    by_n = {f["n"]: f for f in findings}
    chosen: dict[int, dict] = {}
    for lk in (result.links if result else []):
        if not 0 <= lk.theme_index < len(themes) or lk.theme_index in chosen:
            continue
        theme_cat = themes[lk.theme_index]["category"]
        target = by_n.get(lk.finding_id)
        link = {"theme_index": lk.theme_index, "link_type": lk.link_type,
                "finding_id": target["id"] if target else None, "category": theme_cat, "rationale": lk.rationale}
        if lk.link_type == "no_matching_finding":
            link["finding_id"] = None
        elif theme_cat is None or target is None or target["category"] != theme_cat:
            link.update(link_type="no_matching_finding", finding_id=None, rationale=DOWNGRADED_RATIONALE)
        link["rationale"] = real_finding_numbers(link["rationale"], by_n)
        if OVERSTATING.search(link["rationale"] or ""):
            link["rationale"] = NEUTRAL_RATIONALE
        chosen[lk.theme_index] = link
    return [chosen.get(i) or {"theme_index": i, "link_type": "no_matching_finding", "finding_id": None,
                              "category": t["category"], "rationale": MISSING_RATIONALE}
            for i, t in enumerate(themes)]


_FINDING_NUMBER = re.compile(r"\b([Ff])inding\s*#?(\d+)\b")
_BRACKET_NUMBER = re.compile(r"\[(\d+)\]")


def real_finding_numbers(text: str | None, by_n: dict[int, dict]) -> str | None:
    """The AI sees findings as [1], [2], ...; show the finding numbers the app displays instead."""
    if not text:
        return text

    def word(m: re.Match) -> str:
        f = by_n.get(int(m.group(2)))
        return f"{m.group(1)}inding #{f['id']}" if f else m.group(0)

    def bracket(m: re.Match) -> str:
        f = by_n.get(int(m.group(1)))
        return f"finding #{f['id']}" if f else m.group(0)

    return _BRACKET_NUMBER.sub(bracket, _FINDING_NUMBER.sub(word, text))


_LINK_LOCKS: dict[int, asyncio.Lock] = {}


async def run_link(visit_id: int, ctx: Ctx, confirmed_only: bool) -> list[dict]:
    # Ending the visit and late-arriving review themes can both link; one at a time, each reading the latest themes.
    async with _LINK_LOCKS.setdefault(visit_id, asyncio.Lock()):
        return await _run_link(visit_id, ctx, confirmed_only)


async def _run_link(visit_id: int, ctx: Ctx, confirmed_only: bool) -> list[dict]:
    themes = ctx.store.list_themes(visit_id)
    if not themes:
        ctx.store.save_links(visit_id, [])
        return []
    findings = link_candidates(visit_id, ctx, confirmed_only)
    result = None
    if findings:  # with no findings every theme is no_matching_finding; no AI call needed
        system, version = load_prompt("link")
        result = await ctx.llm.call(
            stage="link", tier="fast", system=system, user=link_user_message(themes, findings),
            schema=LinkResult, prompt_version=version, visit_id=visit_id,
        )
    links = enforce_links(result, themes, findings)
    ctx.store.save_links(visit_id, links)
    return links
