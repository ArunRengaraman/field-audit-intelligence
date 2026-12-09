"""SerpApi Google Maps Reviews: real, dated reviews when Google's Places API returns none."""
import json
from dataclasses import replace
from datetime import date

import httpx
import pytest

from app.config import get_settings
from app.reviews import filter_reviews, parse_reviews, sample_statement
from app.serpapi import SerpApiError, fetch_serpapi_reviews, to_places_reviews

VISIT = date(2026, 12, 9)


def _rev(i, rating, iso, text="Slow check-in again."):
    return {"position": i, "rating": float(rating), "date": "a week ago", "iso_date": iso,
            "snippet": text + " (trunc", "extracted_snippet": {"original": text},
            "user": {"name": f"Guest {i}", "link": f"https://www.google.com/maps/contrib/{i}"},
            "link": f"https://www.google.com/maps/reviews/{i}", "review_id": f"r{i}"}


def _settings(tmp_path, key="k", **kw):
    base = dict(fixtures_dir=tmp_path, demo_mode=False, record=False, serpapi_api_key=key)
    return replace(get_settings(load_env=False), **{**base, **kw})


def test_maps_serpapi_reviews_to_places_shape():
    (r,) = to_places_reviews([_rev(1, 2, "2026-11-20T10:00:00Z", "Dirty restroom.")])
    assert r == {"rating": 2, "text": {"text": "Dirty restroom.", "languageCode": "en"},
                 "publishTime": "2026-11-20T10:00:00Z",
                 "authorAttribution": {"displayName": "Guest 1", "uri": "https://www.google.com/maps/contrib/1"}}
    reviews = parse_reviews({"reviews": [r]})
    assert reviews[0].id == "REV-1" and reviews[0].rating == 2


async def test_fetch_newest_first_and_pages_until_older_than_90_days(tmp_path):
    from app import serpapi; serpapi._CACHE.clear()
    seen = []
    pages = {
        None: {"place_info": {"rating": 4.0, "reviews": 382},
               "reviews": [_rev(1, 2, "2026-12-01T00:00:00Z"), _rev(2, 5, "2026-11-01T00:00:00Z")],
               "serpapi_pagination": {"next_page_token": "T2"}},
        "T2": {"reviews": [_rev(3, 3, "2026-10-01T00:00:00Z"), _rev(4, 1, "2026-05-01T00:00:00Z")],
               "serpapi_pagination": {"next_page_token": "T3"}},
    }

    def handler(request):
        q = dict(request.url.params)
        seen.append(q)
        return httpx.Response(200, json=pages[q.get("next_page_token")])

    out = await fetch_serpapi_reviews("PID", _settings(tmp_path), VISIT, transport=httpx.MockTransport(handler))
    assert seen[0]["engine"] == "google_maps_reviews" and seen[0]["place_id"] == "PID"
    assert seen[0]["sort_by"] == "newestFirst" and seen[0]["api_key"] == "k"
    assert len(seen) == 2  # page 2 reached a review older than 90 days, so no page 3
    assert [r["rating"] for r in out["reviews"]] == [2, 5, 3, 1]
    assert out["source"] == "serpapi" and out["place_info"]["reviews"] == 382


async def test_fetch_stops_at_page_cap(tmp_path):
    from app import serpapi; serpapi._CACHE.clear()
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"reviews": [_rev(len(calls), 4, "2026-12-05T00:00:00Z")],
                                         "serpapi_pagination": {"next_page_token": f"T{len(calls)}"}})

    await fetch_serpapi_reviews("PID", _settings(tmp_path), VISIT, transport=httpx.MockTransport(handler))
    assert len(calls) == 2


async def test_error_body_raises(tmp_path):
    from app import serpapi; serpapi._CACHE.clear()
    def handler(request):
        return httpx.Response(401, json={"error": "Invalid API key."})

    with pytest.raises(SerpApiError) as e:
        await fetch_serpapi_reviews("PID", _settings(tmp_path), VISIT, transport=httpx.MockTransport(handler))
    assert "Invalid API key" in e.value.reason


async def test_records_then_replays_without_key(tmp_path):
    from app import serpapi; serpapi._CACHE.clear()
    def handler(request):
        return httpx.Response(200, json={"reviews": [_rev(1, 2, "2026-12-01T00:00:00Z")]})

    await fetch_serpapi_reviews("PID", _settings(tmp_path, record=True), VISIT, transport=httpx.MockTransport(handler))
    assert (tmp_path / "places" / "serpapi_reviews.json").exists()

    def boom(request):
        raise AssertionError("live call in replay")

    out = await fetch_serpapi_reviews("PID", _settings(tmp_path, key=None, demo_mode=True), VISIT,
                                      transport=httpx.MockTransport(boom))
    assert out["reviews"][0]["rating"] == 2


async def test_no_key_and_no_recording_is_an_error(tmp_path):
    with pytest.raises(SerpApiError):
        await fetch_serpapi_reviews("PID", _settings(tmp_path, key=None), VISIT)


def test_statement_names_the_source_honestly():
    reviews = parse_reviews({"reviews": to_places_reviews([_rev(1, 2, "2026-12-01T00:00:00Z"),
                                                           _rev(2, 5, "2026-01-01T00:00:00Z")])})
    s = sample_statement(filter_reviews(reviews, VISIT, source="serpapi"))
    assert s.startswith("Based on the 2 most recent Google reviews, collected through SerpApi")
    assert "1 are from the last 90 days; 1 negative, 0 mixed." in s
    assert "context only" in s and "5 most relevant" not in s


async def test_live_fetch_is_cached_for_hours(tmp_path):
    from app import serpapi
    serpapi._CACHE.clear()
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"reviews": [_rev(1, 2, "2026-12-01T00:00:00Z")]})

    t = httpx.MockTransport(handler)
    await fetch_serpapi_reviews("PID", _settings(tmp_path), VISIT, transport=t)
    await fetch_serpapi_reviews("PID", _settings(tmp_path), VISIT, transport=t)
    assert len(calls) == 1
    await fetch_serpapi_reviews("OTHER", _settings(tmp_path), VISIT, transport=t)
    assert len(calls) == 2


async def test_recording_drops_reviewer_names_and_links(tmp_path):
    from app import serpapi
    serpapi._CACHE.clear()

    def handler(request):
        return httpx.Response(200, json={"reviews": [_rev(1, 2, "2026-12-01T00:00:00Z")]})

    live = await fetch_serpapi_reviews("PID", _settings(tmp_path, record=True), VISIT, transport=httpx.MockTransport(handler))
    assert live["reviews"][0]["authorAttribution"]["displayName"] == "Guest 1"  # live view keeps attribution
    saved = json.loads((tmp_path / "places" / "serpapi_reviews.json").read_text(encoding="utf-8"))
    assert saved["reviews"][0]["authorAttribution"] == {"displayName": "Google reviewer", "uri": None}
    assert "Guest 1" not in json.dumps(saved) and "contrib" not in json.dumps(saved)


def test_statement_does_not_comment_on_googles_api():
    reviews = parse_reviews({"reviews": to_places_reviews([_rev(1, 2, "2026-12-01T00:00:00Z")])})
    s = sample_statement(filter_reviews(reviews, VISIT, source="serpapi"))
    assert "own API" not in s
    assert s.startswith("Based on the 1 most recent Google reviews, collected through SerpApi. 1 are from the last 90 days")
