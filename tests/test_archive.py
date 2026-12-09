"""Released reports are kept on the repo's `reports` branch, which survives Render restarts."""
import base64
import json
from dataclasses import replace

import httpx
import pytest

from app.archive import ArchiveError, get_report, list_reports, report_filename, sanitize_report, save_report
from app.config import get_settings

REPORT = {"location": {"name": "Wolf Creek Golf Club"}, "visit_date": "2026-12-09", "summary": {"critical": 1},
          "actions": [], "observations": [], "not_assessed": [], "disputes": [],
          "reviews": {"reviews": [{"id": "REV-1", "author": "Jane Doe", "author_uri": "https://maps/contrib/1", "text": "Slow."}]}}


def _settings(token="tok"):
    return replace(get_settings(load_env=False), github_token=token, github_repo="me/repo", github_reports_branch="reports")


def test_filename_is_dated_and_safe():
    name = report_filename(REPORT, 7, "2026-12-09T15:30:12+00:00")
    assert name == "2026-12-09T153012Z-wolf-creek-golf-club-visit-7.json"


def test_sanitize_drops_reviewer_identity_and_keeps_text():
    out = sanitize_report(REPORT)
    r = out["reviews"]["reviews"][0]
    assert r["author"] == "Google reviewer" and r["author_uri"] is None and r["text"] == "Slow."
    assert REPORT["reviews"]["reviews"][0]["author"] == "Jane Doe"  # input untouched


async def test_save_creates_branch_then_commits_file():
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path))
        assert req.headers["Authorization"] == "Bearer tok"
        if req.url.path == "/repos/me/repo/git/ref/heads/reports":
            return httpx.Response(404, json={"message": "Not Found"})
        if req.url.path == "/repos/me/repo":
            return httpx.Response(200, json={"default_branch": "main"})
        if req.url.path == "/repos/me/repo/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "abc"}})
        if req.method == "POST" and req.url.path == "/repos/me/repo/git/refs":
            assert json.loads(req.content) == {"ref": "refs/heads/reports", "sha": "abc"}
            return httpx.Response(201, json={})
        if req.method == "PUT":
            body = json.loads(req.content)
            assert body["branch"] == "reports"
            saved = json.loads(base64.b64decode(body["content"]))
            assert saved["reviews"]["reviews"][0]["author"] == "Google reviewer"
            return httpx.Response(201, json={"content": {"html_url": "https://github.com/me/repo/blob/reports/reports/x.json"}})
        raise AssertionError(req.url.path)

    out = await save_report(REPORT, "x.json", _settings(), transport=httpx.MockTransport(handler))
    assert out == {"path": "reports/x.json", "url": "https://github.com/me/repo/blob/reports/reports/x.json"}
    assert ("PUT", "/repos/me/repo/contents/reports/x.json") in calls
    assert ("POST", "/repos/me/repo/git/refs") in calls


async def test_save_without_token_raises():
    with pytest.raises(ArchiveError, match="GITHUB_TOKEN"):
        await save_report(REPORT, "x.json", _settings(token=None))


async def test_save_reports_github_error_message():
    def handler(req):
        if "git/ref" in req.url.path:
            return httpx.Response(200, json={"object": {"sha": "abc"}})
        return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})

    with pytest.raises(ArchiveError, match="not accessible"):
        await save_report(REPORT, "x.json", _settings(), transport=httpx.MockTransport(handler))


async def test_list_newest_first_and_only_json():
    def handler(req):
        assert req.url.params["ref"] == "reports"
        return httpx.Response(200, json=[{"name": "2026-12-08T1Z-a-visit-1.json", "type": "file"},
                                         {"name": "2026-12-09T1Z-a-visit-2.json", "type": "file"},
                                         {"name": "README.md", "type": "file"}])

    out = await list_reports(_settings(), transport=httpx.MockTransport(handler))
    assert [r["name"] for r in out] == ["2026-12-09T1Z-a-visit-2.json", "2026-12-08T1Z-a-visit-1.json"]


async def test_list_is_empty_before_the_first_report():
    out = await list_reports(_settings(), transport=httpx.MockTransport(lambda req: httpx.Response(404, json={})))
    assert out == []


async def test_get_report_decodes_and_rejects_bad_names():
    content = base64.b64encode(json.dumps({"visit_date": "2026-12-09"}).encode()).decode()

    def handler(req):
        return httpx.Response(200, json={"content": content, "encoding": "base64"})

    out = await get_report("2026-12-09T1Z-a-visit-2.json", _settings(), transport=httpx.MockTransport(handler))
    assert out["visit_date"] == "2026-12-09"
    with pytest.raises(ArchiveError):
        await get_report("../secrets.json", _settings(), transport=httpx.MockTransport(handler))
