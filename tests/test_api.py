from dataclasses import replace
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import api
from app.config import get_settings
from app.llm import LLMError
from app.models import EvidenceUnit


def _make_client(tmp_path, monkeypatch, **overrides):
    async def no_previsit(visit_id, ctx):
        ctx.store.save_review_snapshot(visit_id, {"available": False, "statement": "x", "reason": "test"})
    monkeypatch.setattr(api, "run_previsit", no_previsit)
    base = dict(db_path=tmp_path / "t.db", demo_mode=True, github_token=None, fixtures_dir=tmp_path / "fixtures")
    app = api.create_app(replace(get_settings(load_env=False), **{**base, **overrides}))
    c = TestClient(app)
    c.ctx = app.state.ctx
    return c


@pytest.fixture
def client(tmp_path, monkeypatch):
    return _make_client(tmp_path, monkeypatch)


@pytest.fixture
def live_client(tmp_path, monkeypatch):
    """Not demo mode: released reports are saved (save_report is stubbed in each test)."""
    return _make_client(tmp_path, monkeypatch, demo_mode=False, anthropic_api_key="test")


def _visit(c):
    loc = c.get("/api/locations").json()[0]["id"]
    return c.post("/api/visits", json={"location_id": loc, "consultant_name": "Sam", "visit_date": "2026-12-08"}).json()["visit_id"]


def _draft_with_findings(c, vid, findings):
    store = c.ctx.store
    store.add_evidence(vid, EvidenceUnit(id="N-1.1", type="note", text="Extinguisher tag expired Aug 2025.", zone="cart_barn"))
    store.set_visit_status(vid, "assessing")
    ids = store.replace_draft_findings(vid, findings)
    store.set_visit_status(vid, "draft")
    return ids


def _f(status="supported", sev="medium", std="GLF-CLN-03"):
    return {"status": status, "standard_id": std, "evidence": [{"evidence_id": "N-1.1", "quote": "tag expired"}],
            "severity": sev, "reasoning": "r", "verify_on_site": False}


def test_locations_seeded_with_wolf_creek(client):
    locs = client.get("/api/locations").json()
    assert locs[0]["name"] == "Wolf Creek Golf Club"


def test_report_409_before_release(client):
    vid = _visit(client)
    r = client.get(f"/api/visits/{vid}/report")
    assert r.status_code == 409


def test_dispute_409_before_release(client):
    vid = _visit(client)
    (fid,) = _draft_with_findings(client, vid, [_f()])
    r = client.post(f"/api/findings/{fid}/dispute", json={"text": "not true"})
    assert r.status_code == 409


def test_end_visit_idempotent(client, monkeypatch):
    calls = []

    async def fake_assess(visit_id, ctx):
        calls.append(visit_id)
        ctx.store.set_visit_status(visit_id, "assessing")
        ctx.store.set_visit_status(visit_id, "draft")
        return {"status": "draft"}

    async def fake_link(visit_id, ctx, confirmed_only):
        return []
    monkeypatch.setattr(api, "run_assess", fake_assess)
    monkeypatch.setattr(api, "run_link", fake_link)
    vid = _visit(client)
    assert client.post(f"/api/visits/{vid}/end").json()["status"] == "draft"
    assert client.post(f"/api/visits/{vid}/end").json()["status"] == "draft"
    assert calls == [vid]


def test_note_demo_unrecorded_returns_409_and_keeps_evidence(client, monkeypatch):
    async def fake_note(visit_id, zone, text, kind, ctx, retry_ids=None):
        unit = EvidenceUnit(id="N-1.1", type="note", text=text, zone=zone)
        ctx.store.add_evidence(visit_id, unit)
        return {"evidence": [unit], "probe": None, "ai_error": "x", "ai_error_kind": "not_recorded"}
    monkeypatch.setattr(api, "process_note", fake_note)
    vid = _visit(client)
    r = client.post(f"/api/visits/{vid}/notes", json={"zone": "pro_shop", "text": "Something new", "kind": "note"})
    assert r.status_code == 409
    assert "Demo mode replays the sample visit only" in r.json()["detail"]
    assert [e["id"] for e in client.get(f"/api/visits/{vid}").json()["evidence"]] == ["N-1.1"]


def test_note_llm_failure_returns_ai_error_200(client, monkeypatch):
    async def fake_note(visit_id, zone, text, kind, ctx, retry_ids=None):
        unit = EvidenceUnit(id="N-1.1", type="note", text=text, zone=zone)
        ctx.store.add_evidence(visit_id, unit)
        return {"evidence": [unit], "probe": None, "ai_error": "AI unavailable", "ai_error_kind": "api"}
    monkeypatch.setattr(api, "process_note", fake_note)
    vid = _visit(client)
    r = client.post(f"/api/visits/{vid}/notes", json={"zone": "pro_shop", "text": "Floor dirty", "kind": "note"})
    assert r.status_code == 200
    assert r.json()["ai_error"] == "AI unavailable"
    assert r.json()["evidence"][0]["id"] == "N-1.1"


def test_end_visit_ai_failure_returns_502(client, monkeypatch):
    async def failing(visit_id, ctx):
        raise LLMError("api", "boom")
    monkeypatch.setattr(api, "run_assess", failing)
    vid = _visit(client)
    assert client.post(f"/api/visits/{vid}/end").status_code == 502


def test_decision_reject_requires_reason(client):
    vid = _visit(client)
    (fid,) = _draft_with_findings(client, vid, [_f()])
    r = client.post(f"/api/findings/{fid}/decision", json={"decision": "rejected"})
    assert r.status_code == 422
    r = client.post(f"/api/findings/{fid}/decision", json={"decision": "rejected", "reason": "Fixed during visit"})
    assert r.status_code == 200 and r.json()["consultant_decision"] == "rejected"


def test_bulk_confirm_rejects_high(client):
    vid = _visit(client)
    low_id, high_id = _draft_with_findings(client, vid, [_f(sev="medium"), _f(sev="high", std="GLF-SAF-01")])
    r = client.post(f"/api/visits/{vid}/bulk-confirm", json={"finding_ids": [low_id, high_id]})
    assert r.status_code == 409
    r = client.post(f"/api/visits/{vid}/bulk-confirm", json={"finding_ids": [low_id]})
    assert r.status_code == 200


def test_sign_blocked_with_undecided(client):
    vid = _visit(client)
    _draft_with_findings(client, vid, [_f()])
    v = client.get(f"/api/visits/{vid}").json()
    assert v["sign_blockers"]
    assert client.post(f"/api/visits/{vid}/sign", json={"consultant_name": "Sam"}).status_code == 409


def test_checklist_reanswer_replaces_evidence(client):
    vid = _visit(client)
    client.put(f"/api/visits/{vid}/checklist/GLF-CLN-03", json={"answer": "Y"})
    client.put(f"/api/visits/{vid}/checklist/GLF-CLN-03", json={"answer": "N"})
    v = client.get(f"/api/visits/{vid}").json()
    chk = [e for e in v["evidence"] if e["id"] == "CHK-GLF-CLN-03"]
    assert len(chk) == 1 and chk[0]["text"].endswith("N")
    assert v["checklist"] == {"GLF-CLN-03": "N"}


def test_probe_answer_must_be_an_option(client):
    from app.models import ProbeCandidate, ProbeOption
    vid = _visit(client)
    client.ctx.store.add_evidence(vid, EvidenceUnit(id="N-1.1", type="note", text="floor a little dirty", zone="pro_shop"))
    pid = client.ctx.store.add_probe(vid, ProbeCandidate(
        evidence_id="N-1.1", standard_id="GLF-CLN-03", question="What did you see?",
        options=[ProbeOption(answer="spill_wet", outcome="High"), ProbeOption(answer="scuffs_only", outcome="None")], why="w"))
    assert client.post(f"/api/probes/{pid}/answer", json={"answer": "lava"}).status_code == 422
    r = client.post(f"/api/probes/{pid}/answer", json={"answer": "spill_wet"})
    assert r.status_code == 200 and r.json()["evidence"]["id"] == f"PR-{pid}"
    assert client.post(f"/api/probes/{pid}/answer", json={"answer": None}).status_code == 409


def test_notes_rejected_after_visit_ended(client):
    vid = _visit(client)
    _draft_with_findings(client, vid, [_f()])
    r = client.post(f"/api/visits/{vid}/notes", json={"zone": "pro_shop", "text": "late note", "kind": "note"})
    assert r.status_code == 409


def test_decision_event_records_who(client):
    vid = _visit(client)
    (fid,) = _draft_with_findings(client, vid, [_f()])
    client.post(f"/api/findings/{fid}/decision", json={"decision": "confirmed"})
    events = [e for e in client.get(f"/api/findings/{fid}/trail").json()["events"] if e["kind"] == "decision"]
    assert events and events[-1]["payload"]["who"] == "Sam"


def test_checklist_put_uses_zone_from_body(client):
    vid = _visit(client)
    std = client.ctx.registry.get("GLF-CLN-03")
    other = std.zones[1]  # clubhouse, not the first zone
    r = client.put(f"/api/visits/{vid}/checklist/GLF-CLN-03", json={"answer": "N", "zone": other})
    assert r.status_code == 200
    units = {u.id: u for u in client.ctx.store.list_evidence(vid)}
    assert units["CHK-GLF-CLN-03"].zone == other


def test_needs_clarification_cannot_be_plain_confirmed(client):
    vid = _visit(client)
    (fid,) = _draft_with_findings(client, vid, [_f(status="needs_clarification")])
    r = client.post(f"/api/findings/{fid}/decision", json={"decision": "confirmed"})
    assert r.status_code == 422 and "hedged" in r.json()["detail"]
    r = client.post(f"/api/findings/{fid}/decision",
                    json={"decision": "edited", "severity_final": "medium", "reason": "Saw the spill myself"})
    assert r.status_code == 200 and r.json()["consultant_decision"] == "edited"


def test_page_and_static_files_are_revalidated(client):
    for path in ("/", "/static/app.js", "/static/styles.css"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers.get("cache-control") == "no-cache", path


def _released(client, monkeypatch):
    async def fake_sign_off(visit_id, name, ctx):
        ctx.store.set_visit_status(visit_id, "signed")
        ctx.store.set_visit_status(visit_id, "released")
    monkeypatch.setattr(api, "sign_off", fake_sign_off)
    vid = _visit(client)
    _draft_with_findings(client, vid, [_f()])
    return vid


def test_sign_saves_report_to_github_and_report_shows_where(live_client, monkeypatch):
    client = live_client
    saved = []

    async def fake_save(report, filename, settings, transport=None):
        saved.append((report, filename))
        return {"path": f"reports/{filename}", "url": f"https://github.com/x/blob/reports/reports/{filename}"}
    monkeypatch.setattr(api, "save_report", fake_save)
    vid = _released(client, monkeypatch)
    assert client.post(f"/api/visits/{vid}/sign", json={"consultant_name": "Sam"}).status_code == 200
    ((report, filename),) = saved
    assert filename.endswith(f"-wolf-creek-golf-club-visit-{vid}.json") and report["visit_date"] == "2026-12-08"
    assert report["released_at"]
    arch = client.get(f"/api/visits/{vid}/report").json()["archive"]
    assert arch["saved"] is True and arch["url"].endswith(filename)


def test_sign_still_releases_when_github_save_fails(live_client, monkeypatch):
    client = live_client
    from app.archive import ArchiveError

    async def failing(*a, **k):
        raise ArchiveError("no GITHUB_TOKEN set, so the report was not saved to GitHub")
    monkeypatch.setattr(api, "save_report", failing)
    vid = _released(client, monkeypatch)
    assert client.post(f"/api/visits/{vid}/sign", json={"consultant_name": "Sam"}).status_code == 200
    arch = client.get(f"/api/visits/{vid}/report").json()["archive"]
    assert arch == {"saved": False, "error": "no GITHUB_TOKEN set, so the report was not saved to GitHub"}


def test_archive_list_and_open(client, monkeypatch):
    async def fake_list(settings, transport=None):
        return [{"name": "2026-12-09T1Z-a-visit-1.json"}]

    async def fake_get(name, settings, transport=None):
        return {"visit_date": "2026-12-09", "name_seen": name}
    monkeypatch.setattr(api, "list_reports", fake_list)
    monkeypatch.setattr(api, "get_report", fake_get)
    assert client.get("/api/archive").json()["reports"] == [{"name": "2026-12-09T1Z-a-visit-1.json"}]
    assert client.get("/api/archive/2026-12-09T1Z-a-visit-1.json").json()["name_seen"] == "2026-12-09T1Z-a-visit-1.json"


def test_archive_errors_are_502_not_500(client, monkeypatch):
    from app.archive import ArchiveError

    async def boom(*a, **k):
        raise ArchiveError("GitHub listing failed (HTTP 403)")
    monkeypatch.setattr(api, "list_reports", boom)
    r = client.get("/api/archive")
    assert r.status_code == 502 and "403" in r.json()["detail"]


def test_franchisee_trail_needs_release_and_hides_internal_events(client, monkeypatch):
    vid = _released(client, monkeypatch)
    fid = client.ctx.store.list_findings(vid)[0]["id"]
    client.ctx.store.log_event(vid, "validation", {"rejected": [{"reason": "fabricated quote"}]})
    client.ctx.store.log_event(vid, "llm_call", {"stage": "assess"})
    assert client.get(f"/api/findings/{fid}/trail?audience=franchisee").status_code == 409  # still a draft
    client.ctx.store.decide_finding(fid, "confirmed", "medium", None)
    client.ctx.store.log_event(vid, "decision", {"decision": "confirmed"}, finding_id=fid)
    monkeypatch.setattr(api, "save_report", lambda *a, **k: (_ for _ in ()).throw(__import__("app.archive", fromlist=["x"]).ArchiveError("off")))
    assert client.post(f"/api/visits/{vid}/sign", json={"consultant_name": "Sam"}).status_code == 200
    t = client.get(f"/api/findings/{fid}/trail?audience=franchisee").json()
    kinds = {e["kind"] for e in t["events"]}
    assert "decision" in kinds and not kinds & {"validation", "llm_call"}
    full = client.get(f"/api/findings/{fid}/trail").json()  # the consultant still sees everything
    assert {"validation", "llm_call"} <= {e["kind"] for e in full["events"]}


def test_franchisee_trail_hides_rejected_findings(client, monkeypatch):
    vid = _released(client, monkeypatch)
    fid = client.ctx.store.list_findings(vid)[0]["id"]
    client.ctx.store.decide_finding(fid, "rejected", None, "not seen")
    client.ctx.store.set_visit_status(vid, "signed")
    client.ctx.store.set_visit_status(vid, "released")
    assert client.get(f"/api/findings/{fid}/trail?audience=franchisee").status_code == 404


def test_note_retry_route_reuses_evidence(client):
    vid = _visit(client)
    r1 = client.post(f"/api/visits/{vid}/notes", json={"zone": "clubhouse", "text": "Spilled soda by the register.", "kind": "note"})
    ids = [e["id"] for e in (r1.json().get("evidence") or [])]
    assert ids
    client.post(f"/api/visits/{vid}/notes", json={"zone": "clubhouse", "text": "Spilled soda by the register.", "kind": "note",
                                                  "retry_ids": ids})
    assert len(client.ctx.store.list_evidence(vid)) == len(ids)


def test_demo_mode_never_saves_reports_to_github(client, monkeypatch):
    calls = []

    async def fake_save(*a, **k):
        calls.append(1)
        return {"path": "p", "url": "u"}
    monkeypatch.setattr(api, "save_report", fake_save)
    client.ctx.settings = replace(client.ctx.settings, github_token="tok")  # demo_mode is on in this fixture
    vid = _released(client, monkeypatch)
    assert client.post(f"/api/visits/{vid}/sign", json={"consultant_name": "Sam"}).status_code == 200
    assert calls == []
    arch = client.get(f"/api/visits/{vid}/report").json()["archive"]
    assert arch == {"saved": False, "error": "demo mode: recorded sample visits are not saved to GitHub"}
