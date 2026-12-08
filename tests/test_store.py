from datetime import date

import pytest

from app.models import EvidenceUnit, ProbeCandidate, ProbeOption
from app.store import InvalidTransition, Store


@pytest.fixture
def store():
    return Store(":memory:")


@pytest.fixture
def visit_id(store):
    loc = store.create_location(name="Wolf Creek Golf Club", address="3000 Union Rd SW", brand="golf",
                                standards_version="v1")
    return store.create_visit(loc, "Alex", date(2026, 12, 8), "v1")


def _candidate(eid="N-1.1"):
    return ProbeCandidate(
        evidence_id=eid, standard_id="GLF-CLN-03", question="Was it sticky?",
        options=[ProbeOption(answer="yes", outcome="supported"), ProbeOption(answer="no", outcome="observation")],
        why="decides severity",
    )


def test_visit_status_transitions(store, visit_id):
    assert store.get_visit(visit_id)["status"] == "in_progress"
    store.set_visit_status(visit_id, "assessing")
    store.set_visit_status(visit_id, "in_progress")  # failure path
    store.set_visit_status(visit_id, "assessing")
    store.set_visit_status(visit_id, "draft")
    with pytest.raises(InvalidTransition):
        store.set_visit_status(visit_id, "released")
    store.set_visit_status(visit_id, "signed")
    store.set_visit_status(visit_id, "released")
    assert store.get_visit(visit_id)["status"] == "released"


def test_note_numbering_per_visit(store, visit_id):
    other = store.create_visit(store.get_visit(visit_id)["location_id"], "Sam", date(2026, 12, 9), "v1")
    assert store.next_note_number(visit_id) == 1
    store.add_evidence(visit_id, EvidenceUnit(id="N-1.1", type="note", text="a", zone="pro_shop"))
    store.add_evidence(visit_id, EvidenceUnit(id="N-1.2", type="note", text="b", zone="pro_shop"))
    assert store.next_note_number(visit_id) == 2
    store.add_evidence(visit_id, EvidenceUnit(id="N-2.1", type="note", text="c", zone="pro_shop"))
    assert store.next_note_number(visit_id) == 3
    assert store.next_note_number(other) == 1
    assert store.next_photo_number(visit_id) == 1
    store.add_evidence(visit_id, EvidenceUnit(id="P-1", type="photo", text="d", zone="pro_shop"))
    assert store.next_photo_number(visit_id) == 2
    ev = store.list_evidence(visit_id)
    assert [u.id for u in ev] == ["N-1.1", "N-1.2", "N-2.1", "P-1"]
    assert store.get_evidence(visit_id, "N-1.2").text == "b"
    assert store.list_evidence(other) == []


def test_event_log_has_no_mutators(store, visit_id):
    for name in dir(store):
        assert not (("event" in name) and any(w in name for w in ("update", "delete", "remove", "clear")))
    assert not hasattr(store, "update_event")
    assert not hasattr(store, "delete_event")
    store.log_event(visit_id, "llm_call", {"ok": True})
    n1 = len(store.list_events(visit_id))
    store.log_event(visit_id, "validation", {"rejected": []})
    n2 = len(store.list_events(visit_id))
    assert n2 == n1 + 1
    ev = store.list_events(visit_id)[-1]
    assert set(ev) >= {"id", "visit_id", "finding_id", "kind", "payload", "created_at"}
    assert ev["payload"] == {"rejected": []}


def test_list_events_filters_by_finding(store, visit_id):
    [f1, f2] = store.replace_draft_findings(visit_id, [
        {"status": "supported", "standard_id": "A", "evidence": [], "severity": "low", "reasoning": "r"},
        {"status": "supported", "standard_id": "B", "evidence": [], "severity": "low", "reasoning": "r"},
    ])
    store.log_event(visit_id, "visit_level", {})
    store.log_event(visit_id, "decision", {"x": 1}, finding_id=f1)
    store.log_event(visit_id, "decision", {"x": 2}, finding_id=f2)
    kinds = [(e["kind"], e["finding_id"]) for e in store.list_events(visit_id, finding_id=f1)]
    assert kinds == [("visit_level", None), ("decision", f1)]
    assert len(store.list_events(visit_id)) == 3


def test_probe_skip_records_none(store, visit_id):
    p1 = store.add_probe(visit_id, _candidate("N-1.1"))
    p2 = store.add_probe(visit_id, _candidate("N-2.1"))
    assert store.open_probe_count(visit_id) == 2
    assert store.probe_count(visit_id) == 2
    store.answer_probe(p1, None)
    store.answer_probe(p2, "yes")
    assert store.open_probe_count(visit_id) == 0
    probes = {p["id"]: p for p in store.list_probes(visit_id)}
    assert probes[p1]["answer"] is None and probes[p1]["status"] == "skipped"
    assert probes[p2]["answer"] == "yes" and probes[p2]["status"] == "answered"
    assert probes[p2]["options"] == [{"answer": "yes", "outcome": "supported"},
                                     {"answer": "no", "outcome": "observation"}]
    assert probes[p2]["evidence_id"] == "N-2.1"
    assert probes[p2]["standard_id"] == "GLF-CLN-03"
    assert probes[p2]["why"] == "decides severity"


def test_checklist(store, visit_id):
    store.set_checklist(visit_id, "GLF-CLN-01", "Y")
    store.set_checklist(visit_id, "GLF-CLN-02", "N")
    store.set_checklist(visit_id, "GLF-CLN-01", "NA")
    assert store.list_checklist(visit_id) == {"GLF-CLN-01": "NA", "GLF-CLN-02": "N"}


def test_findings_roundtrip_and_decision(store, visit_id):
    draft = {"status": "supported", "standard_id": "GLF-CLN-03",
             "evidence": [{"evidence_id": "N-1.1", "quote": "dirty"}],
             "severity": "high", "reasoning": "floor dirty", "verify_on_site": False}
    ids = store.replace_draft_findings(visit_id, [draft])
    assert len(ids) == 1 and isinstance(ids[0], int)
    f = store.list_findings(visit_id)[0]
    assert f["id"] == ids[0]
    assert f["severity_proposed"] == "high" and f["severity_final"] is None
    assert f["evidence"] == [{"evidence_id": "N-1.1", "quote": "dirty"}]
    assert f["decision_bulk"] is False and f["deadline"] is None and f["action_text"] is None
    store.decide_finding(ids[0], "edited", "medium", "less bad", bulk=True)
    f = store.get_finding(ids[0])
    assert (f["consultant_decision"], f["severity_final"], f["decision_reason"], f["decision_bulk"]) == \
        ("edited", "medium", "less bad", True)
    store.set_finding_plan(ids[0], {"due": "2027-01-07", "rule": "r", "contain_by": None},
                           {"what_to_do": "mop", "why_it_matters": "guests"})
    f = store.get_finding(ids[0])
    assert f["deadline"]["due"] == "2027-01-07" and f["action_text"]["what_to_do"] == "mop"
    new_ids = store.replace_draft_findings(visit_id, [draft, draft])
    assert len(store.list_findings(visit_id)) == 2
    assert set(new_ids).isdisjoint(ids)


def test_location_reviews_themes_links_disputes(store, visit_id):
    loc_id = store.get_visit(visit_id)["location_id"]
    store.set_place_id(loc_id, "abc")
    assert store.get_location(loc_id)["google_place_id"] == "abc"
    assert store.get_review_snapshot(visit_id) is None
    store.save_review_snapshot(visit_id, {"unavailable": "no key"})
    assert store.get_review_snapshot(visit_id) == {"unavailable": "no key"}
    store.save_themes(visit_id, [{"theme": "slow", "review_ids": ["REV-1"], "category": "service"}])
    themes = store.list_themes(visit_id)
    assert themes[0]["theme"] == "slow" and themes[0]["review_ids"] == ["REV-1"]
    store.save_links(visit_id, [{"theme_index": 0, "link_type": "corroborates", "finding_id": None,
                                 "rationale": "x"}])
    store.save_links(visit_id, [{"theme_index": 0, "link_type": "no_matching_finding", "finding_id": None,
                                 "rationale": "y"}])
    links = store.list_links(visit_id)
    assert len(links) == 1 and links[0]["link_type"] == "no_matching_finding"
    [fid] = store.replace_draft_findings(visit_id, [
        {"status": "observation", "standard_id": None, "evidence": [], "severity": None, "reasoning": "r"}])
    store.add_dispute(fid, "not fair")
    d = store.list_disputes(visit_id)
    assert d[0]["finding_id"] == fid and d[0]["text"] == "not fair"


def test_file_db_creates_parent_dir(tmp_path):
    s = Store(tmp_path / "sub" / "audit.db")
    loc = s.create_location(name="x")
    assert s.get_location(loc)["name"] == "x"


def test_put_evidence_replaces_text_for_same_id():
    from datetime import date as _d
    from app.models import EvidenceUnit as _EU
    from app.store import Store as _S
    s = _S(":memory:")
    loc = s.create_location("L")
    v = s.create_visit(loc, "C", _d(2026, 12, 8), "x")
    s.put_evidence(v, _EU(id="CHK-GLF-CLN-03", type="checklist", text="Floors: Y", zone="pro_shop"))
    s.put_evidence(v, _EU(id="CHK-GLF-CLN-03", type="checklist", text="Floors: N", zone="pro_shop"))
    units = [u for u in s.list_evidence(v) if u.id == "CHK-GLF-CLN-03"]
    assert len(units) == 1 and units[0].text == "Floors: N"


def test_get_probe_returns_dict_or_none():
    from datetime import date as _d
    from app.models import ProbeCandidate, ProbeOption
    from app.store import Store as _S
    s = _S(":memory:")
    v = s.create_visit(s.create_location("L"), "C", _d(2026, 12, 8), "x")
    pid = s.add_probe(v, ProbeCandidate(evidence_id="N-1.1", standard_id="GLF-CLN-03", question="Q?",
                                        options=[ProbeOption(answer="a", outcome="x"), ProbeOption(answer="b", outcome="y")], why="w"))
    p = s.get_probe(pid)
    assert p["id"] == pid and p["visit_id"] == v and p["status"] == "open"
    assert s.get_probe(9999) is None


def test_list_locations():
    from app.store import Store as _S
    s = _S(":memory:")
    assert s.list_locations() == []
    s.create_location("Wolf Creek Golf Club", "addr")
    assert [l["name"] for l in s.list_locations()] == ["Wolf Creek Golf Club"]


def test_probe_numbers_are_per_visit():
    from datetime import date as _d
    from app.models import ProbeCandidate, ProbeOption
    from app.store import Store as _S
    s = _S(":memory:")
    loc = s.create_location("L")
    cand = ProbeCandidate(evidence_id="N-1.1", standard_id="GLF-CLN-03", question="Q?",
                          options=[ProbeOption(answer="a", outcome="x"), ProbeOption(answer="b", outcome="y")], why="w")
    v1, v2 = s.create_visit(loc, "C", _d(2026, 12, 8), "x"), s.create_visit(loc, "C", _d(2026, 12, 8), "x")
    s.add_probe(v1, cand); s.add_probe(v1, cand)
    pid = s.add_probe(v2, cand)
    assert [p["n"] for p in s.list_probes(v1)] == [1, 2]
    assert s.get_probe(pid)["n"] == 1
