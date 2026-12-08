from dataclasses import replace
from datetime import date

import pytest

from app.config import get_settings
from app.models import EvidenceUnit, ProbeCandidate, ProbeOption
from app.pipeline import Conflict, Ctx
from app.pipeline.inputs import apply_checklist, apply_probe_answer
from app.standards import Registry
from app.store import Store


@pytest.fixture
def ctx():
    s = get_settings(load_env=False)
    store = Store(":memory:")
    return Ctx(settings=s, store=store, registry=Registry.from_settings(s), llm=None)


def _visit(ctx):
    return ctx.store.create_visit(ctx.store.create_location("L"), "C", date(2026, 12, 8), "v")


def test_apply_checklist_uses_given_zone_when_valid(ctx):
    v = _visit(ctx)
    unit = apply_checklist(ctx, v, "GLF-SAF-01", "N", zone="cart_barn")
    assert unit.id == "CHK-GLF-SAF-01" and unit.zone == "cart_barn"
    assert ctx.store.list_checklist(v) == {"GLF-SAF-01": "N"}


def test_apply_checklist_unknown_standard_raises(ctx):
    with pytest.raises(KeyError):
        apply_checklist(ctx, _visit(ctx), "NOPE", "Y")


def test_apply_probe_answer_creates_pr_unit_and_rejects_reanswer(ctx):
    v = _visit(ctx)
    ctx.store.add_evidence(v, EvidenceUnit(id="N-1.1", type="note", text="x", zone="pro_shop"))
    pid = ctx.store.add_probe(v, ProbeCandidate(evidence_id="N-1.1", standard_id="GLF-CLN-03", question="Q?",
                                                options=[ProbeOption(answer="a", outcome="1"), ProbeOption(answer="b", outcome="2")], why="w"))
    unit = apply_probe_answer(ctx, pid, "a")
    assert unit.id == f"PR-{pid}" and unit.zone == "pro_shop"
    with pytest.raises(Conflict):
        apply_probe_answer(ctx, pid, None)


def test_apply_probe_answer_invalid_option_raises_valueerror(ctx):
    v = _visit(ctx)
    ctx.store.add_evidence(v, EvidenceUnit(id="N-1.1", type="note", text="x", zone="pro_shop"))
    pid = ctx.store.add_probe(v, ProbeCandidate(evidence_id="N-1.1", standard_id="GLF-CLN-03", question="Q?",
                                                options=[ProbeOption(answer="a", outcome="1"), ProbeOption(answer="b", outcome="2")], why="w"))
    with pytest.raises(ValueError):
        apply_probe_answer(ctx, pid, "zzz")
