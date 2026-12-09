"""Google Places API (New) client with fixture replay/record."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings, get_settings

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
DETAILS_URL = "https://places.googleapis.com/v1/places/{place_id}"
SEARCH_FIELDS = "places.id,places.displayName,places.formattedAddress"
DETAILS_FIELDS = "id,displayName,rating,userRatingCount,reviews,reviewSummary,googleMapsUri"
TIMEOUT_S = 10.0

WOLF_CREEK_QUERY = "Wolf Creek Golf Club, 3000 Union Rd SW, Atlanta, GA 30331"


class PlacesError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---- fixtures ---------------------------------------------------------------

def _places_dir(settings: Settings) -> Path:
    return Path(settings.fixtures_dir) / "places"


def _details_fixture(settings: Settings) -> Path:
    d = _places_dir(settings)
    if settings.synthetic_reviews and (d / "details_synthetic.json").exists():
        return d / "details_synthetic.json"
    return d / "details.json"


def _use_fixtures(settings: Settings) -> bool:
    # Synthetic reviews are an explicit demo choice, so they win over a live key.
    if settings.demo_mode or _details_fixture(settings).name == "details_synthetic.json":
        return True
    return not settings.google_maps_api_key and (_places_dir(settings) / "details.json").exists()


def _read_fixture(path: Path) -> dict:
    if not path.exists():
        raise PlacesError("no recorded Places data")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PlacesError(f"recorded Places data unreadable: {e}") from e


def _write_fixture(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"fetched_at": datetime.now(timezone.utc).isoformat(), **data}
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ---- HTTP -------------------------------------------------------------------

async def _request(
    method: str,
    url: str,
    settings: Settings,
    field_mask: str,
    transport: httpx.AsyncBaseTransport | None,
    body: dict | None = None,
) -> dict:
    if not settings.google_maps_api_key:
        raise PlacesError("no Google Maps API key")
    headers = {"X-Goog-Api-Key": settings.google_maps_api_key, "X-Goog-FieldMask": field_mask}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=transport) as client:
            resp = await client.request(method, url, headers=headers, json=body)
    except httpx.TimeoutException as e:
        raise PlacesError("Places request timed out") from e
    except httpx.HTTPError as e:
        raise PlacesError(f"Places request failed: {type(e).__name__}") from e
    if resp.status_code >= 400:
        raise PlacesError(f"Places API HTTP {resp.status_code}{_error_message(resp)}")
    try:
        data = resp.json()
    except ValueError as e:
        raise PlacesError("Places API returned invalid JSON") from e
    if not isinstance(data, dict):
        raise PlacesError("Places API returned unexpected JSON")
    return data


def _error_message(resp: httpx.Response) -> str:
    try:
        msg = resp.json().get("error", {}).get("message")
    except (ValueError, AttributeError):
        msg = None
    return f": {msg}" if msg else ""


# ---- public API ---------------------------------------------------------------

async def resolve_place_id(
    query: str,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Text Search; returns the first place id."""
    path = _places_dir(settings) / "search.json"
    if _use_fixtures(settings):
        data = _read_fixture(path)
    else:
        data = await _request("POST", SEARCH_URL, settings, SEARCH_FIELDS, transport, body={"textQuery": query})
        if settings.record:
            _write_fixture(path, data)
    places = data.get("places") or []
    if not places or not places[0].get("id"):
        raise PlacesError("place not found")
    return places[0]["id"]


async def fetch_details(
    place_id: str,
    settings: Settings,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Place Details (with up to 5 reviews)."""
    if _use_fixtures(settings):
        path = _details_fixture(settings)
        data = _read_fixture(path)
        if path.name == "details_synthetic.json":
            data["synthetic"] = True
        return data
    data = await _request("GET", DETAILS_URL.format(place_id=place_id), settings, DETAILS_FIELDS, transport)
    if settings.record:
        _write_fixture(_places_dir(settings) / "details.json", data)
    return data


async def record_wolf_creek(settings: Settings | None = None) -> dict[str, Any]:
    """Force a live Places call for Wolf Creek and record search.json / details.json."""
    from app.reviews import filter_reviews, parse_reviews

    settings = settings or get_settings()
    live = replace(settings, demo_mode=False, record=True, synthetic_reviews=False)
    if not live.google_maps_api_key:
        raise PlacesError("no Google Maps API key")
    place_id = await resolve_place_id(WOLF_CREEK_QUERY, live)
    details = await fetch_details(place_id, live)
    f = filter_reviews(parse_reviews(details), date.today())
    print(
        f"place_id={place_id}: {f.n_returned} reviews returned, "
        f"{len(f.recent)} recent, {len(f.negative)} negative"
    )
    return details
