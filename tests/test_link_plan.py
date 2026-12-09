"""Stages 4, 5 and the sign-off gate."""
from datetime import date

import pytest

from app.config import ROOT, Settings
from app.deadlines import compute_deadline
from app.llm import LLMError
from app.models import ActionText, LinkResult, PlanResult, ThemeLink
from app.pipeline import Conflict, Ctx
from app.pipeline.evidence import segment_note
from app.pipeline.link import LINK_WORDING, run_link
from app.pipeline.plan import sign_blockers, sign_off
from app.standards import Registry
from app.store import Store

VISIT_DATE = date(2026, 12, 8)


class StubLLM:
    def __init__(self, **responses):
        self.responses = responses
        self.calls: list[dict] = []

    async def call(self, **kw):
        self.calls.append(kw)
        r = self.responses[kw["stage"]]
        if isinstance(r, list):
            r = r.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def users(self, stage):
        return [c["user"] for c in self.calls if c["stage"] == stage]


def _ctx(tmp_path, llm):
    settings = Settings(anthropic_api_key=None, google_maps_api_key=None, demo_mode=False, record=False,
                        synthetic_reviews=False, db_path=tmp_path / "t.db", fixtures_dir=tmp_path / "fx",
                        standards_dir=ROOT / "standards")
    return Ctx(settings=settings, store=Store(":memory:"), registry=Registry.from_settings(settings), llm=llm)


def _draft_visit(ctx, findings):
    """A visit in `draft` with the given finding dicts. Returns (visit_id, finding ids)."""
    loc = ctx.store.create_location("Wolf Creek Golf Club", "addr")
    vid = ctx.store.create_visit(loc, "Dana", VISIT_DATE, ctx.registry.version)
    for u in segment_note(1, "Cart barn extinguisher annual tag expired Aug 2025. Pro shop floor sticky.", "cart_barn"):
        ctx.store.add_evidence(vid, u)
    ctx.store.set_visit_status(vid, "assessing")
    ids = ctx.store.replace_draft_findings(vid, findings)
    ctx.store.set_visit_status(vid, "draft")
    return vid, ids


def _f(std, status="supported", severity="high", reasoning="r", quote="annual tag expired Aug 2025"):
    return {"status": status, "standard_id": std, "severity": severity, "reasoning": reasoning,
            "evidence": [{"evidence_id": "N-1.1", "quote": quote}], "verify_on_site": False}


def _themes(ctx, vid, *specs):
    ctx.store.save_themes(vid, [{"theme": t, "review_ids": ["REV-1", "REV-2"], "category": c} for t, c in specs])


# ---- stage 4: link ---------------------------------------------------------------

async def test_corroborates_cross_category_downgraded(tmp_path):
    ctx = _ctx(tmp_path, None)
    vid, (fid,) = _draft_visit(ctx, [_f("GLF-SAF-01")])  # safety
    _themes(ctx, vid, ("Slow check-in", "operating_procedures"))
    ctx.llm = StubLLM(link=LinkResult(links=[ThemeLink(theme_index=0, link_type="corroborates", finding_id=fid,
                                                        rationale="same")]))
    links = await run_link(vid, ctx, confirmed_only=False)
    assert links == [{"theme_index": 0, "link_type": "no_matching_finding", "finding_id": None,
                      "category": "operating_procedures", "rationale": links[0]["rationale"]}]
    saved = ctx.store.list_links(vid)
    assert saved[0]["link_type"] == "no_matching_finding" and saved[0]["finding_id"] is None


async def test_same_category_corroborates_kept(tmp_path):
    ctx = _ctx(tmp_path, None)
    vid, (fid,) = _draft_visit(ctx, [_f("GLF-SAF-01")])
    _themes(ctx, vid, ("Extinguishers look old", "safety"))
    ctx.llm = StubLLM(link=LinkResult(links=[ThemeLink(theme_index=0, link_type="corroborates", finding_id=fid,
                                                        rationale="Both about extinguishers.")]))
    links = await run_link(vid, ctx, confirmed_only=False)
    assert links[0]["link_type"] == "corroborates" and links[0]["finding_id"] == fid
    (user,) = ctx.llm.users("link")
    assert user == ("<themes>\n[0] (safety) Extinguishers look old\n</themes>\n<findings>\n"
                    f"[{fid}] (safety, cart_barn) {ctx.registry.get('GLF-SAF-01').title}\n</findings>")


async def test_every_theme_gets_one_link(tmp_path):
    ctx = _ctx(tmp_path, None)
    vid, (fid,) = _draft_visit(ctx, [_f("GLF-SAF-01")])
    _themes(ctx, vid, ("A", "safety"), ("B", "cleanliness"), ("C", "signage"))
    ctx.llm = StubLLM(link=LinkResult(links=[
        ThemeLink(theme_index=0, link_type="related_category", finding_id=fid, rationale="x"),
        ThemeLink(theme_index=0, link_type="no_matching_finding", finding_id=None, rationale="dup"),
        ThemeLink(theme_index=7, link_type="no_matching_finding", finding_id=None, rationale="out of range"),
    ]))
    links = await run_link(vid, ctx, confirmed_only=False)
    assert [lk["theme_index"] for lk in links] == [0, 1, 2]
    assert [lk["link_type"] for lk in links] == ["related_category", "no_matching_finding", "no_matching_finding"]
    assert len(ctx.store.list_links(vid)) == 3


async def test_link_no_themes_saves_empty(tmp_path):
    ctx = _ctx(tmp_path, StubLLM())
    vid, _ = _draft_visit(ctx, [_f("GLF-SAF-01")])
    assert await run_link(vid, ctx, confirmed_only=False) == []
    assert ctx.store.list_links(vid) == [] and ctx.llm.calls == []


def test_link_wording_exact():
    assert LINK_WORDING == {
        "corroborates": "Customers have mentioned something similar.",
        "related_category": "Customers raised a related concern in this category.",
        "no_matching_finding": "Raised by customers but not found in this audit. Verify on site.",
    }


# ---- sign-off gate -------------------------------------------------------------------

def test_sign_blockers_pure():
    base = {"consultant_decision": None, "status": "supported", "decision_bulk": False,
            "severity_proposed": "low", "severity_final": None, "id": 1}
    assert sign_blockers([{**base, "status": "not_assessed"}]) == []
    assert sign_blockers([base, {**base, "id": 2}]) == ["2 findings still need a decision"]
    crit = {**base, "consultant_decision": "confirmed", "decision_bulk": True, "severity_proposed": "critical"}
    assert len(sign_blockers([crit])) == 1


async def test_sign_off_blocked_with_undecided(tmp_path):
    ctx = _ctx(tmp_path, StubLLM())
    vid, (a, b) = _draft_visit(ctx, [_f("GLF-SAF-01"), _f("GLF-CRT-02")])
    ctx.store.decide_finding(a, "confirmed", None, None)
    with pytest.raises(Conflict, match="1 finding still needs a decision"):
        await sign_off(vid, "Dana", ctx)
    assert ctx.store.get_visit(vid)["status"] == "draft"
    assert ctx.llm.calls == []


async def test_sign_off_blocked_bulk_critical(tmp_path):
    ctx = _ctx(tmp_path, StubLLM())
    vid, (a,) = _draft_visit(ctx, [_f("GLF-SAF-01", severity="critical")])
    ctx.store.decide_finding(a, "confirmed", None, None, bulk=True)
    with pytest.raises(Conflict, match="critical"):
        await sign_off(vid, "Dana", ctx)
    assert ctx.store.get_visit(vid)["status"] == "draft"


async def test_sign_off_requires_draft(tmp_path):
    ctx = _ctx(tmp_path, StubLLM())
    loc = ctx.store.create_location("x")
    vid = ctx.store.create_visit(loc, "Dana", VISIT_DATE, None)
    with pytest.raises(Conflict):
        await sign_off(vid, "Dana", ctx)


def _offset_ids(ctx):
    """Create an earlier visit with findings so this test's finding ids are not 1..k."""
    loc = ctx.store.create_location("Other")
    v = ctx.store.create_visit(loc, "X", VISIT_DATE, None)
    ctx.store.set_visit_status(v, "assessing")
    ctx.store.replace_draft_findings(v, [_f("GLF-SAF-01"), _f("GLF-SAF-02"), _f("GLF-SAF-03")])


def _action(n=1, what="Replace the extinguisher.", why="Fire safety."):
    return PlanResult(actions=[ActionText(finding_id=n, what_to_do=what, why_it_matters=why)])


async def test_link_uses_visit_local_numbers(tmp_path):
    ctx = _ctx(tmp_path, None)
    _offset_ids(ctx)
    vid, (fid,) = _draft_visit(ctx, [_f("GLF-SAF-01")])
    assert fid != 1
    _themes(ctx, vid, ("Extinguishers look old", "safety"))
    ctx.llm = StubLLM(link=LinkResult(links=[ThemeLink(theme_index=0, link_type="corroborates", finding_id=1,
                                                        rationale="Both about extinguishers.")]))
    links = await run_link(vid, ctx, confirmed_only=False)
    (user,) = ctx.llm.users("link")
    assert "[1] (safety" in user and f"[{fid}]" not in user
    assert links[0]["finding_id"] == fid and ctx.store.list_links(vid)[0]["finding_id"] == fid


async def test_sign_off_filters_links_in_code_without_ai(tmp_path):
    ctx = _ctx(tmp_path, None)
    vid, (a, b) = _draft_visit(ctx, [_f("GLF-SAF-01"), _f("GLF-CRT-02", reasoning="charger cords")])
    _themes(ctx, vid, ("Extinguishers look old", "safety"), ("Cluttered cart barn", "cart_fleet"))
    ctx.store.save_links(vid, [
        {"theme_index": 0, "link_type": "corroborates", "finding_id": a, "category": "safety", "rationale": "x"},
        {"theme_index": 1, "link_type": "corroborates", "finding_id": b, "category": "cart_fleet", "rationale": "y"}])
    ctx.store.decide_finding(a, "confirmed", "high", None)
    ctx.store.decide_finding(b, "rejected", None, "not what I saw")
    ctx.llm = StubLLM(plan=[_action()])
    await sign_off(vid, "Dana", ctx)
    assert ctx.llm.users("link") == []
    links = {l["theme_index"]: l for l in ctx.store.list_links(vid)}
    assert links[0]["link_type"] == "corroborates" and links[0]["finding_id"] == a
    assert links[1]["link_type"] == "no_matching_finding" and links[1]["finding_id"] is None


async def test_plan_is_per_finding_and_independent_of_decisions(tmp_path):
    ctx = _ctx(tmp_path, None)
    _offset_ids(ctx)
    vid, (a, b, c, o) = _draft_visit(ctx, [
        _f("GLF-SAF-01", reasoning="Tag expired, fails annual inspection."),
        _f("GLF-CRT-02", reasoning="SECRET-REJECTED-REASONING"),
        _f("GLF-CLN-03", severity="medium", reasoning="Sticky floor by register.", quote="Pro shop floor sticky"),
        {"status": "observation", "standard_id": None, "severity": None, "reasoning": "OBS-TEXT", "evidence": []},
    ])
    ctx.store.decide_finding(a, "edited", "critical", "CONSULTANT-REASON-TEXT")
    ctx.store.decide_finding(b, "rejected", None, "not what I saw")
    ctx.store.decide_finding(c, "confirmed", "medium", None)
    ctx.store.decide_finding(o, "confirmed", None, None)
    ctx.llm = StubLLM(plan=[_action(what="Fix A."), _action(what="Fix C.")])
    out = await sign_off(vid, "Dana", ctx)
    users = ctx.llm.users("plan")
    assert len(users) == 2
    joined = chr(10).join(users)
    for secret in ("SECRET-REJECTED-REASONING", "CONSULTANT-REASON-TEXT", "OBS-TEXT", "critical", "Severity"):
        assert secret not in joined
    assert all('<finding id="1">' in u and u.startswith("<findings>" + chr(10)) for u in users)
    assert all(c["tier"] == "smart" for c in ctx.llm.calls)
    assert out["status"] == "released"
    assert {ctx.store.get_finding(a)["action_text"]["what_to_do"], ctx.store.get_finding(c)["action_text"]["what_to_do"]} == {"Fix A.", "Fix C."}
    assert ctx.store.get_finding(b)["action_text"] is None and ctx.store.get_finding(o)["deadline"] is None
    assert ctx.store.get_finding(a)["deadline"] == compute_deadline(ctx.registry.get("GLF-SAF-01"), "critical", VISIT_DATE)


async def test_plan_user_message_same_whatever_the_decision(tmp_path):
    from app.pipeline.plan import plan_user_message
    ctx = _ctx(tmp_path, None)
    vid, (a,) = _draft_visit(ctx, [_f("GLF-SAF-01")])
    before = plan_user_message(ctx, ctx.store.get_finding(a))
    ctx.store.decide_finding(a, "edited", "critical", "worse")
    assert plan_user_message(ctx, ctx.store.get_finding(a)) == before


async def test_plan_id_mismatch_is_invalid_json_and_not_released(tmp_path):
    ctx = _ctx(tmp_path, None)
    vid, (a,) = _draft_visit(ctx, [_f("GLF-SAF-01")])
    ctx.store.decide_finding(a, "confirmed", None, None)
    ctx.llm = StubLLM(plan=[_action(n=99)])
    with pytest.raises(LLMError) as exc:
        await sign_off(vid, "Dana", ctx)
    assert exc.value.kind == "invalid_json"
    assert ctx.store.get_visit(vid)["status"] == "draft"
    assert ctx.store.get_finding(a)["action_text"] is None


async def test_plan_failure_leaves_draft_without_partial_plan(tmp_path):
    ctx = _ctx(tmp_path, None)
    vid, (a, b) = _draft_visit(ctx, [_f("GLF-SAF-01"), _f("GLF-CRT-02")])
    ctx.store.decide_finding(a, "confirmed", None, None)
    ctx.store.decide_finding(b, "confirmed", None, None)
    ctx.llm = StubLLM(plan=[_action(), LLMError("api", "connection error")])
    with pytest.raises(LLMError):
        await sign_off(vid, "Dana", ctx)
    assert ctx.store.get_visit(vid)["status"] == "draft"
    assert all(ctx.store.get_finding(i)["action_text"] is None and ctx.store.get_finding(i)["deadline"] is None for i in (a, b))



def test_overstating_rationale_is_replaced_in_code():
    from app.pipeline.link import NEUTRAL_RATIONALE, enforce_links
    themes = [{"theme": "Old extinguishers", "category": "safety"}, {"theme": "Rude staff", "category": "guest_experience"}]
    findings = [{"id": 7, "n": 1, "category": "safety", "zones": ["cart_barn"], "standard_title": "Extinguishers"}]
    res = LinkResult(links=[
        ThemeLink(theme_index=0, link_type="corroborates", finding_id=1, rationale="The finding Confirms the reviews."),
        ThemeLink(theme_index=1, link_type="no_matching_finding", finding_id=None, rationale="Likely caused by short staffing."),
    ])
    out = enforce_links(res, themes, findings)
    assert [l["rationale"] for l in out] == [NEUTRAL_RATIONALE, NEUTRAL_RATIONALE]
    assert out[0]["finding_id"] == 7


def test_rationale_numbers_are_rewritten_to_real_finding_ids():
    from app.pipeline.link import enforce_links
    themes = [{"theme": "Old extinguishers", "category": "safety"}]
    findings = [{"id": 41, "n": 1, "category": "safety", "zones": ["cart_barn"], "standard_title": "Extinguishers"},
                {"id": 46, "n": 6, "category": "safety", "zones": ["cart_barn"], "standard_title": "Exits"}]
    res = LinkResult(links=[ThemeLink(theme_index=0, link_type="related_category", finding_id=6,
                                      rationale="Same area as finding 6 and [1], unlike Finding #1.")])
    (link,) = enforce_links(res, themes, findings)
    assert link["rationale"] == "Same area as finding #46 and finding #41, unlike Finding #41."
