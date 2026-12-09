"""Keep released franchisee reports on GitHub.

Each released report is committed as one JSON file to the `reports/` folder of a dedicated branch
(default `reports`). Render only redeploys on `main`, so saving a report never restarts the app,
and the files outlive Render's temporary database. The repo is public, so reviewer identities are
dropped before saving.
"""
from __future__ import annotations

import base64
import copy
import json
import re
from datetime import datetime
from typing import Any

import httpx

from app.config import Settings

API = "https://api.github.com"
FOLDER = "reports"
TIMEOUT_S = 15.0
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.json$")


class ArchiveError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "location"


def report_filename(report: dict, visit_id: int, released_at: str) -> str:
    stamp = datetime.fromisoformat(released_at).strftime("%Y-%m-%dT%H%M%SZ")
    return f"{stamp}-{_slug((report.get('location') or {}).get('name', ''))}-visit-{visit_id}.json"


def sanitize_report(report: dict) -> dict:
    """A copy without reviewer names or profile links (the review text stays)."""
    out = copy.deepcopy(report)
    for r in ((out.get("reviews") or {}).get("reviews") or []):
        r["author"] = "Google reviewer"
        r["author_uri"] = None
    return out


def _headers(settings: Settings, write: bool) -> dict[str, str]:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if settings.github_token:
        h["Authorization"] = f"Bearer {settings.github_token}"
    elif write:
        raise ArchiveError("no GITHUB_TOKEN set, so the report was not saved to GitHub")
    return h


async def _send(client: httpx.AsyncClient, method: str, path: str, **kw: Any) -> httpx.Response:
    try:
        return await client.request(method, API + path, **kw)
    except httpx.HTTPError as e:
        raise ArchiveError(f"GitHub request failed: {type(e).__name__}") from e


def _fail(resp: httpx.Response, what: str) -> ArchiveError:
    try:
        msg = resp.json().get("message")
    except (ValueError, AttributeError):
        msg = None
    return ArchiveError(f"GitHub {what} failed (HTTP {resp.status_code}){': ' + msg if msg else ''}")


async def _ensure_branch(client: httpx.AsyncClient, settings: Settings) -> None:
    repo, branch = settings.github_repo, settings.github_reports_branch
    resp = await _send(client, "GET", f"/repos/{repo}/git/ref/heads/{branch}")
    if resp.status_code == 200:
        return
    if resp.status_code != 404:
        raise _fail(resp, "branch lookup")
    meta = await _send(client, "GET", f"/repos/{repo}")
    if meta.status_code != 200:
        raise _fail(meta, "repository lookup")
    base = await _send(client, "GET", f"/repos/{repo}/git/ref/heads/{meta.json().get('default_branch', 'main')}")
    if base.status_code != 200:
        raise _fail(base, "branch lookup")
    made = await _send(client, "POST", f"/repos/{repo}/git/refs",
                       json={"ref": f"refs/heads/{branch}", "sha": base.json()["object"]["sha"]})
    if made.status_code not in (201, 422):  # 422: created meanwhile
        raise _fail(made, "branch creation")


async def save_report(report: dict, filename: str, settings: Settings,
                      transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """Commit the (sanitized) report; returns {"path", "url"}."""
    headers = _headers(settings, write=True)
    if not _SAFE_NAME.match(filename):
        raise ArchiveError("invalid report file name")
    path = f"{FOLDER}/{filename}"
    body = json.dumps(sanitize_report(report), indent=2, ensure_ascii=False) + "\n"
    async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=transport, headers=headers) as client:
        await _ensure_branch(client, settings)
        resp = await _send(client, "PUT", f"/repos/{settings.github_repo}/contents/{path}", json={
            "message": f"Report: {filename}",
            "content": base64.b64encode(body.encode("utf-8")).decode("ascii"),
            "branch": settings.github_reports_branch,
        })
    if resp.status_code not in (200, 201):
        raise _fail(resp, "save")
    return {"path": path, "url": (resp.json().get("content") or {}).get("html_url")}


async def list_reports(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> list[dict]:
    """Saved reports, newest first. Empty before the first report is saved."""
    async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=transport, headers=_headers(settings, write=False)) as client:
        resp = await _send(client, "GET", f"/repos/{settings.github_repo}/contents/{FOLDER}",
                           params={"ref": settings.github_reports_branch})
    if resp.status_code == 404:
        return []
    if resp.status_code != 200:
        raise _fail(resp, "listing")
    names = [f["name"] for f in resp.json() if f.get("type") == "file" and _SAFE_NAME.match(f.get("name", ""))]
    return [{"name": n} for n in sorted(names, reverse=True)]


async def get_report(name: str, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    if not _SAFE_NAME.match(name):
        raise ArchiveError("invalid report file name")
    async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=transport, headers=_headers(settings, write=False)) as client:
        resp = await _send(client, "GET", f"/repos/{settings.github_repo}/contents/{FOLDER}/{name}",
                           params={"ref": settings.github_reports_branch})
    if resp.status_code == 404:
        raise ArchiveError("report not found")
    if resp.status_code != 200:
        raise _fail(resp, "download")
    data = resp.json()
    try:
        return json.loads(base64.b64decode(data["content"]).decode("utf-8"))
    except (KeyError, ValueError) as e:
        raise ArchiveError("saved report is unreadable") from e
