"""Public-review parsing, 90-day filter and the fixed sample-size copy."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from app.models import Review

RECENT_DAYS = 90

SAMPLE_STATEMENT = (
    "Based on the {n_returned} most relevant reviews Google returns (Google does not provide full history). "
    "{n_recent} are from the last 90 days; {n_negative} negative, {n_mixed} mixed. "
    "Public reviews are context only and did not determine any finding."
)
SERPAPI_STATEMENT = (
    "Based on the {n_returned} most recent Google reviews, collected through SerpApi "
    "(Google's own API does not provide them). "
    "{n_recent} are from the last 90 days; {n_negative} negative, {n_mixed} mixed. "
    "Public reviews are context only and did not determine any finding."
)
SERPAPI_ZERO_NEGATIVE = "No negative reviews among the {n_recent} from the last 90 days."
ZERO_NEGATIVE = "No negative reviews among the {n_returned} Google returned."
UNAVAILABLE = "Public reviews unavailable for this visit ({reason})."


@dataclass
class ReviewFilter:
    recent: list[Review] = field(default_factory=list)
    negative: list[Review] = field(default_factory=list)  # subset of recent, rating <= 2
    mixed: list[Review] = field(default_factory=list)  # subset of recent, rating == 3
    n_returned: int = 0
    source: str = "google"  # "google" (Places API) or "serpapi"


_FRACTION = re.compile(r"\.(\d+)")


def parse_publish_time(raw: str) -> datetime:
    """Parse an RFC 3339 timestamp ("Z" suffix, 0-9 fractional digits) as an aware UTC datetime."""
    s = raw.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    # fromisoformat accepts at most 6 fractional digits; Google may send up to 9.
    s = _FRACTION.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), s, count=1)
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_reviews(details: dict) -> list[Review]:
    out: list[Review] = []
    for i, r in enumerate(details.get("reviews") or [], start=1):
        author = r.get("authorAttribution") or {}
        text = (r.get("text") or {}).get("text") or ""
        out.append(
            Review(
                id=f"REV-{i}",
                rating=int(r.get("rating") or 0),
                text=text,
                publish_time=parse_publish_time(r["publishTime"]),
                author=author.get("displayName") or "",
                author_uri=author.get("uri") or None,
            )
        )
    return out


def _is_recent(review: Review, visit_date: date) -> bool:
    pt = review.publish_time
    if pt.tzinfo is None:
        pt = pt.replace(tzinfo=timezone.utc)
    delta = (visit_date - pt.astimezone(timezone.utc).date()).days
    # Within 90 days before the visit; allow up to one day after (time-zone slack).
    return -1 <= delta <= RECENT_DAYS


def filter_reviews(reviews: list[Review], visit_date: date | datetime, source: str = "google") -> ReviewFilter:
    if isinstance(visit_date, datetime):
        visit_date = visit_date.date()
    recent = [r for r in reviews if _is_recent(r, visit_date)]
    return ReviewFilter(
        recent=recent,
        negative=[r for r in recent if r.rating <= 2],
        mixed=[r for r in recent if r.rating == 3],
        n_returned=len(reviews),
        source=source,
    )


NONE_RETURNED = ("Google returned no individual reviews for this place (Google does not provide full history). "
                 "Public reviews are context only and did not determine any finding.")


def sample_statement(f: ReviewFilter) -> str:
    if f.source == "serpapi":
        s = SERPAPI_STATEMENT.format(n_returned=f.n_returned, n_recent=len(f.recent),
                                     n_negative=len(f.negative), n_mixed=len(f.mixed))
        if not f.negative:
            s += " " + SERPAPI_ZERO_NEGATIVE.format(n_recent=len(f.recent))
        return s
    if f.n_returned == 0:
        return NONE_RETURNED
    s = SAMPLE_STATEMENT.format(
        n_returned=f.n_returned,
        n_recent=len(f.recent),
        n_negative=len(f.negative),
        n_mixed=len(f.mixed),
    )
    if len(f.negative) == 0:
        s += " " + ZERO_NEGATIVE.format(n_returned=f.n_returned)
    return s


def unavailable_statement(reason: str) -> str:
    return UNAVAILABLE.format(reason=reason)
