"""Record the sample visit with a fake Anthropic client, then replay it through the API in demo mode.

Guards the keyless demo: replay must work in a database that already holds other visits, and sign-off
must replay whatever the consultant decides (confirm, edit, reject).
"""
import json
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import api, demo
from app.config import get_settings

EVID = re.compile(r'<evidence id="([^"]+)"[^>]*>(.*?)</evidence>', re.S)


def _text_response(payload: dict, model: str):
    return SimpleNamespace(
        stop_reason="end_turn", model=model,
        content=[SimpleNamespace(type="text", text=json.dumps(payload))],
        usage=SimpleNamespace(input_tokens=100, output_tokens=50, cache_read_input_tokens=0, cache_creation_input_tokens=0),
    )


class FakeAnthropic:
    """Answers each stage plausibly, keyed off the output schema the request asks for."""

    def __init__(self):
        self.messages = SimpleNamespace(create=self._create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        props = kw["output_config"]["format"]["schema"]["properties"]
        user = kw["messages"][0]["content"]
        units = EVID.findall(user)
        if "candidate_standard_ids" in props:
            probe = None
            for uid, text in units:
                if "a little dirty" in text:
                    probe = {"evidence_id": uid, "standard_id": "GLF-CLN-03", "question": "What did you see?",
                             "options": [{"answer": "spill_wet", "outcome": "High"}, {"answer": "scuffs_only", "outcome": "Not a violation"}],
                             "why": "A spill is a safety finding; scuffs are not."}
                if "kind of messy" in text:
                    probe = {"evidence_id": uid, "standard_id": "GLF-CLN-01", "question": "What was wrong?",
                             "options": [{"answer": "floor_debris", "outcome": "Medium"}, {"answer": "clean", "outcome": "Not a violation"}],
                             "why": "Debris is a finding; clean is not."}
            return _text_response({"candidate_standard_ids": [], "hedges": [], "probe": probe}, kw["model"])
        if "findings" in props:
            findings = []
            for uid, text in units:
                if uid == "CHK-GLF-SAF-01":
                    findings.append({"status": "supported", "standard_id": "GLF-SAF-01", "severity": "high",
                                     "evidence": [{"evidence_id": uid, "quote": text.split(":")[-1].strip()}],
                                     "reasoning": "Checklist marked non-compliant.", "verify_on_site": False})
                if "Parking lot" in text:
                    findings.append({"status": "observation", "standard_id": None, "severity": None,
                                     "evidence": [{"evidence_id": uid, "quote": "line paint is faded"}],
                                     "reasoning": "No standard covers parking paint.", "verify_on_site": False})
                if "Waited 12 minutes" in text:
                    findings.append({"status": "supported", "standard_id": "GLF-OPS-01", "severity": "medium",
                                     "evidence": [{"evidence_id": uid, "quote": "Waited 12 minutes"}],
                                     "reasoning": "Wait exceeded 5 minutes.", "verify_on_site": False})
                if "felt rushed" in text:
                    findings.append({"status": "supported", "standard_id": "GLF-GST-01", "severity": "low",
                                     "evidence": [{"evidence_id": uid, "quote": "felt rushed"}],
                                     "reasoning": "Greeting rushed.", "verify_on_site": False})
            return _text_response({"findings": findings}, kw["model"])
        if "themes" in props:
            return _text_response({"themes": []}, kw["model"])
        if "links" in props:
            n = len(re.findall(r"^\[\d+\]", user.split("</themes>")[0], re.M))
            return _text_response({"links": [{"theme_index": i, "link_type": "no_matching_finding", "finding_id": None,
                                               "rationale": "none"} for i in range(n)]}, kw["model"])
        if "actions" in props:
            ids = [int(x) for x in re.findall(r'<finding id="(\d+)">', user)]
            return _text_response({"actions": [{"finding_id": i, "what_to_do": "Fix it.", "why_it_matters": "Standards."}
                                               for i in ids]}, kw["model"])
        raise AssertionError(f"unknown schema {list(props)}")


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    fixtures = tmp_path / "fixtures"
    settings = replace(get_settings(load_env=False), fixtures_dir=fixtures, google_maps_api_key=None,
                       anthropic_api_key="sk-test")
    import asyncio
    asyncio.run(demo.record(settings=settings, client=FakeAnthropic(), stats_path=tmp_path / "stats.json"))
    return settings


def _client(settings, tmp_path):
    app = api.create_app(replace(settings, demo_mode=True, record=False, db_path=tmp_path / "app.db"))
    return TestClient(app)


def _play(c, decide):
    vid = c.post("/api/demo/sample-visit", json={}).json()["visit_id"]
    r = c.post(f"/api/visits/{vid}/end")
    assert r.status_code == 200, r.text
    findings = r.json()["findings"]
    for f in findings:
        if f["status"] == "not_assessed":
            continue
        body = decide(f)
        assert c.post(f"/api/findings/{f['id']}/decision", json=body).status_code == 200
    r = c.post(f"/api/visits/{vid}/sign", json={"consultant_name": "Sample Consultant"})
    assert r.status_code == 200, r.text
    rep = c.get(f"/api/visits/{vid}/report")
    assert rep.status_code == 200
    return rep.json()


def test_sample_visit_replays_twice_in_same_database(recorded, tmp_path):
    c = _client(recorded, tmp_path)
    first = _play(c, lambda f: {"decision": "confirmed"})
    second = _play(c, lambda f: {"decision": "confirmed"})
    assert len(first["actions"]) == len(second["actions"]) >= 2


def test_sample_visit_replays_with_edits_and_rejections(recorded, tmp_path):
    c = _client(recorded, tmp_path)

    def decide(f):
        if f["standard_id"] == "GLF-OPS-01":
            return {"decision": "rejected", "reason": "Rush was a one-off tournament check-in."}
        if f["standard_id"] == "GLF-SAF-01":
            return {"decision": "edited", "severity_final": "critical", "reason": "Second extinguisher also out of date."}
        return {"decision": "confirmed"}
    report = _play(c, decide)
    stds = {a["standard_id"]: a for a in report["actions"]}
    assert "GLF-OPS-01" not in stds
    assert stds["GLF-SAF-01"]["severity_final"] == "critical"
    assert stds["GLF-SAF-01"]["deadline"]["contain_by"] is not None
    assert stds["GLF-SAF-01"]["action_text"]["what_to_do"]
