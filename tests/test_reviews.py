import json
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.config import ROOT, Settings
from app.models import Review
from app.places import PlacesError, fetch_details, resolve_place_id
from app.reviews import (
    ReviewFilter,
    filter_reviews,
    parse_reviews,
    sample_statement,
    unavailable_statement,
)

TEST_FIXTURES = Path(__file__).parent / "fixtures_places"
VISIT = date(2026, 12, 8)


def _settings(tmp_path, *, key=None, demo=False, record=False, synthetic=False, with_fixtures=False):
    fixtures_dir = tmp_path / "fixtures"
    places = fixtures_dir / "places"
    places.mkdir(parents=True, exist_ok=True)
    if with_fixtures:
        for f in TEST_FIXTURES.glob("*.json"):
            shutil.copy(f, places / f.name)
    return Settings(
        anthropic_api_key=None,
        google_maps_api_key=key,
        demo_mode=demo,
        record=record,
        synthetic_reviews=synthetic,
        db_path=tmp_path / "t.db",
        fixtures_dir=fixtures_dir,
        standards_dir=ROOT / "standards",
    )


def _rev(i, rating, when):
    return Review(id=f"REV-{i}", rating=rating, text="t", publish_time=when, author="a")


def _at(d: date, hour=12):
    return datetime(d.year, d.month, d.day, hour, tzinfo=timezone.utc)


# ---- filter ---------------------------------------------------------------

def test_filter_90_day_boundary():
    in_ = _rev(1, 1, _at(VISIT - timedelta(days=90)))
    out = _rev(2, 1, _at(VISIT - timedelta(days=91)))
    f = filter_reviews([in_, out], VISIT)
    assert [r.id for r in f.recent] == ["REV-1"]
    assert f.n_returned == 2


def test_filter_excludes_future_reviews():
    future = _rev(1, 1, _at(VISIT + timedelta(days=3)))
    next_day = _rev(2, 1, _at(VISIT + timedelta(days=1), hour=1))
    f = filter_reviews([future, next_day], VISIT)
    assert [r.id for r in f.recent] == ["REV-2"]


def test_rating_buckets():
    when = _at(VISIT - timedelta(days=10))
    reviews = [_rev(i, r, when) for i, r in enumerate([1, 2, 3, 4, 5], start=1)]
    f = filter_reviews(reviews, VISIT)
    assert [r.rating for r in f.negative] == [1, 2]
    assert [r.rating for r in f.mixed] == [3]
    assert len(f.recent) == 5


def test_negative_and_mixed_are_subsets_of_recent():
    old = _at(VISIT - timedelta(days=200))
    f = filter_reviews([_rev(1, 1, old), _rev(2, 3, old)], VISIT)
    assert f.recent == [] and f.negative == [] and f.mixed == []


# ---- copy -----------------------------------------------------------------

def test_sample_statement_exact_copy():
    when = _at(VISIT - timedelta(days=5))
    recent = [_rev(1, 1, when), _rev(2, 3, when)]
    f = ReviewFilter(recent=recent, negative=[recent[0]], mixed=[recent[1]], n_returned=5)
    assert sample_statement(f) == (
        "Based on the 5 most relevant reviews Google returns (Google does not provide full history). "
        "2 are from the last 90 days; 1 negative, 1 mixed. "
        "Public reviews are context only and did not determine any finding."
    )


def test_zero_negative_never_says_no_negative_reviews():
    f = ReviewFilter(recent=[], negative=[], mixed=[], n_returned=5)
    s = sample_statement(f)
    assert "among the 5 Google returned" in s
    assert s.endswith(" No negative reviews among the 5 Google returned.")
    sentences = [x.strip() for x in s.replace(". ", ".\n").splitlines()]
    assert "No negative reviews." not in sentences


def test_unavailable_statement():
    assert unavailable_statement("no API key") == "Public reviews unavailable for this visit (no API key)."


# ---- parse ----------------------------------------------------------------

def test_parse_reviews_handles_missing_text():
    details = json.loads((TEST_FIXTURES / "details.json").read_text())
    reviews = parse_reviews(details)
    assert [r.id for r in reviews] == ["REV-1", "REV-2"]
    assert reviews[0].text.startswith("Greens were rough")
    assert reviews[0].author == "Test Guest A"
    assert reviews[0].author_uri == "https://example.test/a"
    assert reviews[0].publish_time == datetime(2026, 11, 1, 14, 22, 11, 123456, tzinfo=timezone.utc)
    assert reviews[1].text == ""
    assert reviews[1].author_uri is None


def test_parse_reviews_nanosecond_publish_time():
    r = parse_reviews({"reviews": [{"rating": 3, "publishTime": "2026-10-03T14:22:11.123456789Z"}]})
    assert r[0].publish_time == datetime(2026, 10, 3, 14, 22, 11, 123456, tzinfo=timezone.utc)
    assert r[0].author == ""


def test_parse_reviews_empty():
    assert parse_reviews({}) == []


# ---- places client ----------------------------------------------------------

async def test_missing_key_raises_places_error(tmp_path):
    s = _settings(tmp_path, key=None, demo=False)
    with pytest.raises(PlacesError):
        await resolve_place_id("Wolf Creek", s)
    with pytest.raises(PlacesError):
        await fetch_details("ChIJx", s)


async def test_demo_mode_missing_fixture_raises(tmp_path):
    s = _settings(tmp_path, key="k", demo=True)
    with pytest.raises(PlacesError, match="no recorded Places data"):
        await fetch_details("ChIJx", s)


async def test_fixture_mode_reads_files_without_http(tmp_path):
    def boom(request):
        raise AssertionError("no HTTP in fixture mode")

    s = _settings(tmp_path, key=None, demo=False, with_fixtures=True)
    t = httpx.MockTransport(boom)
    assert await resolve_place_id("Wolf Creek", s, transport=t) == "ChIJtest-wolf-creek"
    d = await fetch_details("ChIJtest-wolf-creek", s, transport=t)
    assert len(d["reviews"]) == 2
    assert "synthetic" not in d


async def test_synthetic_reviews_flag(tmp_path):
    s = _settings(tmp_path, demo=True, synthetic=True, with_fixtures=True)
    d = await fetch_details("ChIJtest-wolf-creek", s)
    assert d["synthetic"] is True
    assert d["reviews"][0]["text"]["text"].startswith("Synthetic")


async def test_live_calls_send_headers_and_record(tmp_path):
    seen = []
    search = json.loads((TEST_FIXTURES / "search.json").read_text())
    details = json.loads((TEST_FIXTURES / "details.json").read_text())

    def handler(request: httpx.Request):
        seen.append(request)
        assert request.headers["X-Goog-Api-Key"] == "test-key"
        if request.method == "POST":
            assert str(request.url) == "https://places.googleapis.com/v1/places:searchText"
            assert request.headers["X-Goog-FieldMask"] == "places.id,places.displayName,places.formattedAddress"
            assert json.loads(request.content) == {"textQuery": "Wolf Creek"}
            return httpx.Response(200, json=search)
        assert str(request.url) == "https://places.googleapis.com/v1/places/ChIJtest-wolf-creek"
        assert request.headers["X-Goog-FieldMask"] == "id,displayName,rating,userRatingCount,reviews,reviewSummary,googleMapsUri"
        return httpx.Response(200, json=details)

    s = _settings(tmp_path, key="test-key", record=True)
    t = httpx.MockTransport(handler)
    pid = await resolve_place_id("Wolf Creek", s, transport=t)
    d = await fetch_details(pid, s, transport=t)
    assert pid == "ChIJtest-wolf-creek" and len(d["reviews"]) == 2
    assert len(seen) == 2
    rec = json.loads((s.fixtures_dir / "places" / "details.json").read_text())
    assert "fetched_at" in rec and len(rec["reviews"]) == 2
    assert "fetched_at" in json.loads((s.fixtures_dir / "places" / "search.json").read_text())


async def test_live_http_error_raises_places_error(tmp_path):
    s = _settings(tmp_path, key="bad")
    t = httpx.MockTransport(lambda r: httpx.Response(403, json={"error": {"message": "denied"}}))
    with pytest.raises(PlacesError) as e:
        await fetch_details("ChIJx", s, transport=t)
    assert "403" in e.value.reason


async def test_live_timeout_raises_places_error(tmp_path):
    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)

    s = _settings(tmp_path, key="k")
    with pytest.raises(PlacesError):
        await resolve_place_id("Wolf Creek", s, transport=httpx.MockTransport(slow))


async def test_search_with_no_results_raises(tmp_path):
    s = _settings(tmp_path, key="k")
    t = httpx.MockTransport(lambda r: httpx.Response(200, json={}))
    with pytest.raises(PlacesError):
        await resolve_place_id("nowhere", s, transport=t)


def test_no_reviews_returned_has_its_own_statement():
    from app.reviews import NONE_RETURNED, ReviewFilter
    s = sample_statement(ReviewFilter(recent=[], negative=[], mixed=[], n_returned=0))
    assert s == NONE_RETURNED
    assert "0 most relevant" not in s and "context only" in s


async def test_synthetic_reviews_win_even_with_a_live_key(tmp_path):
    from dataclasses import replace
    from app.config import get_settings
    (tmp_path / "places").mkdir()
    (tmp_path / "places" / "details_synthetic.json").write_text(json.dumps({"id": "x", "reviews": []}), encoding="utf-8")
    def boom(request):
        raise AssertionError("live Places call made in synthetic mode")
    s = replace(get_settings(load_env=False), demo_mode=False, record=True, synthetic_reviews=True,
                google_maps_api_key="k", fixtures_dir=tmp_path)
    data = await fetch_details("x", s, transport=httpx.MockTransport(boom))
    assert data["synthetic"] is True
