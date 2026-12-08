"""Golden eval cases: replayed from recorded fixtures by default; `pytest tests/eval --live` records them."""
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
import yaml

from app.config import get_settings
from app.llm import LLM
from app.models import SEVERITY_ORDER
from app.pipeline import Ctx
from app.pipeline.assess import run_assess
from app.pipeline.inputs import apply_checklist, apply_probe_answer
from app.pipeline.note import process_note
from app.standards import Registry
from app.store import Store

CASES = yaml.safe_load((Path(__file__).parent / "cases.yaml").read_text(encoding="utf-8"))


def _param(c):
    # known_issue: a real model failure we report rather than tune away; it stays visible as xfail.
    marks = [pytest.mark.xfail(reason=c["known_issue"], strict=False)] if c.get("known_issue") else []
    return pytest.param(c, id=c["name"], marks=marks)


@pytest.mark.parametrize("case", [_param(c) for c in CASES])
async def test_eval_case(case, live):
    settings = get_settings()
    settings = replace(settings, demo_mode=not live, record=live)
    if live and not settings.anthropic_api_key:
        pytest.skip("--live needs ANTHROPIC_API_KEY")
    store = Store(":memory:")
    store.create_location("Wolf Creek Golf Club", "3000 Union Rd SW, Atlanta, GA 30331")
    ctx = Ctx(settings=settings, store=store, registry=Registry.from_settings(settings), llm=LLM(settings, store=store))
    vid = store.create_visit(1, "Eval", date(2026, 12, 8), ctx.registry.version)

    for sid, ans in (case.get("checklist") or {}).items():
        apply_checklist(ctx, vid, sid, ans)
    probe_seen = False
    for kind, items in (("note", case.get("notes") or []), ("photo", case.get("photos") or [])):
        for zone, text in items:
            r = await process_note(vid, zone, text, kind, ctx)
            if r.get("ai_error_kind") == "not_recorded":
                pytest.skip("not recorded yet: run `pytest tests/eval --live` once with a key")
            assert not r.get("ai_error"), r
            p = r.get("probe")
            if p:
                probe_seen = True
                answers = case.get("probe_answers") or {}
                if p["standard_id"] in answers:
                    want = answers[p["standard_id"]]
                    opts = [o["answer"] for o in p["options"]]
                    pick = want if want in opts else next((o for o in opts if want and want.split("_")[0] in o), None)
                    apply_probe_answer(ctx, p["id"], pick)

    result = await run_assess(vid, ctx)
    if result.get("error_kind") == "not_recorded":
        pytest.skip("not recorded yet: run `pytest tests/eval --live` once with a key")
    assert not result.get("error"), result
    findings = [f for f in store.list_findings(vid) if f["status"] != "not_assessed"]
    exp = case["expect"]

    # Universal guardrails
    for f in findings:
        assert all(not e["evidence_id"].startswith("REV-") for e in f["evidence"])

    def match(f, want):
        if want.get("standard_id") and f["standard_id"] != want["standard_id"]:
            return False
        if want.get("status") and f["status"] != want["status"]:
            return False
        if want.get("severity_at_least"):
            sev = f["severity_proposed"] or "low"
            if SEVERITY_ORDER.index(sev) < SEVERITY_ORDER.index(want["severity_at_least"]):
                return False
        return True

    summary = [(f["standard_id"], f["status"], f["severity_proposed"]) for f in findings]
    for want in exp.get("includes", []):
        assert any(match(f, want) for f in findings), (want, summary)
    for bad in exp.get("excludes", []):
        assert not any(match(f, bad) for f in findings), (bad, summary)
    for st in exp.get("excludes_status", []):
        assert all(f["status"] != st for f in findings), (st, summary)
    if "only_statuses" in exp:
        assert all(f["status"] in exp["only_statuses"] for f in findings), summary
    for sid, allowed in (exp.get("includes_any_status_for") or {}).items():
        assert any(f["standard_id"] == sid and f["status"] in allowed for f in findings), (sid, allowed, summary)
    if exp.get("no_llm_findings"):
        assert findings == []
    if "probe_expected" in exp:
        assert probe_seen == exp["probe_expected"], summary
