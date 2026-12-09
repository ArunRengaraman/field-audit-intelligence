"""Real, dated Google reviews through SerpApi's Google Maps Reviews API.

Google's Places API (New) currently returns no individual reviews for these places, so the
90-day filter and negative-review themes need another source. SerpApi collects reviews from
Google Maps; the app labels them as such everywhere they appear.
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings
from app.reviews import RECENT_DAYS, parse_publish_time

SEARCH_URL = "https://serpapi.com/search"
PER_PAGE = 20
MAX_PAGES = 2  # at most 2 searches per visit (the free plan allows 250 a month)
TIMEOUT_S = 20.0
FIXTURE = "serpapi_reviews.json"
CACHE_SECONDS = 6 * 3600  # repeat visits reuse a fetch, protecting the monthly search quota
_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}


class SerpApiError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def to_places_reviews(items: list[dict]) -> list[dict]:
    """SerpApi review objects -> the Places review shape that app.reviews.parse_reviews reads."""
    out = []
    for r in items:
        if not r.get("iso_date") or r.get("rating") is None:
            continue
        text = (r.get("extracted_snippet") or {}).get("original") or r.get("snippet") or ""
        user = r.get("user") or {}
        out.append({"rating": int(round(float(r["rating"]))),
                    "text": {"text": text, "languageCode": "en"},
                    "publishTime": r["iso_date"],
                    "authorAttribution": {"displayName": user.get("name") or "", "uri": user.get("link")}})
    return out


def _fixture_path(settings: Settings) -> Path:
    return Path(settings.fixtures_dir) / "places" / FIXTURE


def _use_fixture(settings: Settings) -> bool:
    return settings.demo_mode or (not settings.serpapi_api_key and _fixture_path(settings).exists())


async def _page(client: httpx.AsyncClient, params: dict[str, Any]) -> dict:
    try:
        resp = await client.get(SEARCH_URL, params=params)
    except httpx.TimeoutException as e:
        raise SerpApiError("SerpApi request timed out") from e
    except httpx.HTTPError as e:
        raise SerpApiError(f"SerpApi request failed: {type(e).__name__}") from e
    try:
        data = resp.json()
    except ValueError as e:
        raise SerpApiError(f"SerpApi returned invalid JSON (HTTP {resp.status_code})") from e
    if not isinstance(data, dict):
        raise SerpApiError("SerpApi returned unexpected JSON")
    if data.get("error") or resp.status_code >= 400:
        raise SerpApiError(f"SerpApi: {data.get('error') or f'HTTP {resp.status_code}'}")
    return data


async def fetch_serpapi_reviews(place_id: str, settings: Settings, visit_date: date,
                                transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """Newest reviews first, paging until a review is older than 90 days (at most MAX_PAGES).
    Returns {"source": "serpapi", "place_info": {...}, "reviews": [Places-shaped review], "fetched_at"}."""
    path = _fixture_path(settings)
    if _use_fixture(settings):
        if not path.exists():
            raise SerpApiError("no recorded SerpApi reviews")
        return json.loads(path.read_text(encoding="utf-8"))
    if not settings.serpapi_api_key:
        raise SerpApiError("no SerpApi key")
    cache_key = (place_id, visit_date.isoformat())
    hit = _CACHE.get(cache_key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]

    cutoff = visit_date - timedelta(days=RECENT_DAYS)
    params: dict[str, Any] = {"engine": "google_maps_reviews", "place_id": place_id, "sort_by": "newestFirst",
                              "hl": "en", "api_key": settings.serpapi_api_key}
    items: list[dict] = []
    place_info: dict = {}
    async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=transport) as client:
        for page in range(MAX_PAGES):
            data = await _page(client, params if page == 0 else {**params, "num": PER_PAGE})
            place_info = place_info or data.get("place_info") or {}
            batch = data.get("reviews") or []
            items += batch
            token = (data.get("serpapi_pagination") or {}).get("next_page_token")
            oldest = min((parse_publish_time(r["iso_date"]).date() for r in batch if r.get("iso_date")), default=None)
            if not token or not batch or (oldest is not None and oldest < cutoff):
                break
            params["next_page_token"] = token

    out = {"source": "serpapi", "fetched_at": datetime.now(timezone.utc).isoformat(),
           "place_info": {k: place_info.get(k) for k in ("title", "rating", "reviews")},
           "reviews": to_places_reviews(items)}
    _CACHE[cache_key] = (time.monotonic(), out)
    if settings.record:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Recordings are committed to a public repo: keep the review text, drop who wrote it.
        anon = {**out, "reviews": [{**r, "authorAttribution": {"displayName": "Google reviewer", "uri": None}}
                                   for r in out["reviews"]]}
        path.write_text(json.dumps(anon, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out
