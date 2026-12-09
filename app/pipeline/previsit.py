"""Stage 0: pre-visit public reviews -> snapshot + themes. Never blocks the audit."""
from __future__ import annotations

from datetime import datetime, timezone

from app.llm import LLMError, load_prompt, wrap_reviews
from app.models import Review, ThemesResult
from app.pipeline import Ctx
from app.places import PlacesError, fetch_details, resolve_place_id
from app.serpapi import SerpApiError, fetch_serpapi_reviews
from app.serpapi import _fixture_path as _serp_fixture
from app.reviews import filter_reviews, parse_reviews, sample_statement, unavailable_statement

SINGLE_REVIEW_PREFIX = "One guest reported: "


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def themes_user_message(ctx: Ctx, reviews: list[Review]) -> str:
    return f"<categories>{', '.join(ctx.registry.categories)}</categories>\n{wrap_reviews(reviews)}"


def enforce_theme_rules(themes: ThemesResult, known_ids: set[str], categories: list[str]) -> list[dict]:
    """Code rules on model themes: drop unknown REV ids, drop themes left with none,
    prefix single-review themes, clear categories the registry doesn't have."""
    out: list[dict] = []
    for t in themes.themes:
        ids = list(dict.fromkeys(i for i in t.review_ids if i in known_ids))
        if not ids:
            continue
        text = t.theme.strip()
        if len(ids) < 2 and not text.startswith(SINGLE_REVIEW_PREFIX):
            text = SINGLE_REVIEW_PREFIX + text
        out.append({"theme": text, "review_ids": ids, "category": t.category if t.category in categories else None})
    return out


def review_summary(details: dict) -> dict | None:
    """Google's AI summary of the place's reviews. Shown as-is with Google's disclosure; never used
    as evidence or to make themes (it has no dates or ratings per review)."""
    s = details.get("reviewSummary") or {}
    text = (s.get("text") or {}).get("text")
    if not text:
        return None
    return {"text": text, "disclosure": (s.get("disclosureText") or {}).get("text") or "Summarized with Gemini",
            "reviews_uri": s.get("reviewsUri"), "flag_uri": s.get("flagContentUri")}


def _as_date(d):
    from datetime import date
    return d if isinstance(d, date) and not isinstance(d, datetime) else (
        d.date() if isinstance(d, datetime) else date.fromisoformat(str(d)[:10]))


def _unavailable(reason: str, place_id: str | None) -> dict:
    return {
        "available": False, "synthetic": False, "fetched_at": _now(), "place_id": place_id,
        "google_maps_uri": None, "reason": reason, "n_returned": 0, "n_recent": 0, "n_negative": 0,
        "n_mixed": 0, "statement": unavailable_statement(reason), "reviews": [],
        "rating": None, "user_rating_count": None, "summary": None,
        "review_source": "google", "review_source_error": None,
    }


async def _fetch(visit: dict, ctx: Ctx) -> tuple[dict, list[Review], object]:
    loc = ctx.store.get_location(visit["location_id"])
    place_id = loc.get("google_place_id") or None
    if not place_id:
        query = f"{loc['name']}, {loc['address']}" if loc.get("address") else loc["name"]
        place_id = await resolve_place_id(query, ctx.settings)
        ctx.store.set_place_id(loc["id"], place_id)
    details = await fetch_details(place_id, ctx.settings)
    source, source_error = "google", None
    # Places returns no individual reviews today; SerpApi supplies real, dated ones when set up.
    # An explicit choice of synthetic reviews always wins.
    if not details.get("synthetic") and (ctx.settings.serpapi_api_key or _serp_fixture(ctx.settings).exists()):
        try:
            serp = await fetch_serpapi_reviews(place_id, ctx.settings, _as_date(visit["visit_date"]))
            details = {**details, "reviews": serp["reviews"]}
            source = "serpapi"
        except SerpApiError as err:
            source_error = err.reason
    reviews = parse_reviews(details)
    f = filter_reviews(reviews, visit["visit_date"], source=source)
    negative = {r.id for r in f.negative}
    mixed = {r.id for r in f.mixed}
    recent = {r.id for r in f.recent}
    snapshot = {
        "available": True,
        "synthetic": bool(details.get("synthetic", False)),
        "fetched_at": details.get("fetched_at") or _now(),
        "place_id": place_id,
        "google_maps_uri": details.get("googleMapsUri"),
        "n_returned": f.n_returned,
        "n_recent": len(f.recent),
        "n_negative": len(f.negative),
        "n_mixed": len(f.mixed),
        "statement": sample_statement(f),
        "rating": details.get("rating"),
        "user_rating_count": details.get("userRatingCount"),
        "summary": review_summary(details),
        "review_source": source,
        "review_source_error": source_error,
        "reviews": [
            {**r.model_dump(mode="json"), "recent": r.id in recent,
             "bucket": "negative" if r.id in negative else "mixed" if r.id in mixed else "other"}
            for r in reviews
        ],
    }
    # star-only reviews count in the numbers, but have no words to summarise into themes
    return snapshot, [r for r in f.negative + f.mixed if r.text.strip()], f


async def run_previsit(visit_id: int, ctx: Ctx) -> dict:
    visit = ctx.store.get_visit(visit_id)
    try:
        snapshot, to_summarise, _ = await _fetch(visit, ctx)
    except PlacesError as err:
        snapshot, to_summarise = _unavailable(err.reason, None), []
    except Exception as err:  # reviews are never a blocking dependency
        snapshot, to_summarise = _unavailable(f"unexpected error: {type(err).__name__}", None), []
    ctx.store.save_review_snapshot(visit_id, snapshot)

    themes: list[dict] = []
    if to_summarise:
        system, version = load_prompt("themes")
        try:
            result = await ctx.llm.call(
                stage="themes", tier="fast", system=system, user=themes_user_message(ctx, to_summarise),
                schema=ThemesResult, prompt_version=version, visit_id=visit_id,
            )
            themes = enforce_theme_rules(result, {r.id for r in to_summarise}, ctx.registry.categories)
        except LLMError as err:
            ctx.store.log_event(visit_id, "themes_failed", {"kind": err.kind, "message": err.message})
        except Exception as err:
            ctx.store.log_event(visit_id, "themes_failed", {"kind": "unexpected", "message": type(err).__name__})
    ctx.store.save_themes(visit_id, themes)
    await _link_if_visit_already_ended(visit_id, ctx)
    return {**snapshot, "themes": themes}


async def _link_if_visit_already_ended(visit_id: int, ctx: Ctx) -> None:
    """If the consultant ended the visit before the reviews arrived, linking already ran on no themes: run it again."""
    from app.pipeline.link import run_link
    status = (ctx.store.get_visit(visit_id) or {}).get("status")
    if status not in ("draft", "signed", "released"):
        return  # still walking or assessing: ending the visit links with these themes
    try:
        await run_link(visit_id, ctx, confirmed_only=status != "draft")
    except LLMError as err:  # links are context only
        ctx.store.log_event(visit_id, "link_failed", {"error": err.kind, "message": err.message})
