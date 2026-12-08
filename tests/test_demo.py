import json

import pytest

from app.config import ROOT, get_settings
from app.models import NoteResult, ProbeCandidate, ProbeOption
from app.pipeline import Ctx
from app.demo import choose_answer, load_sample_visit
from app.standards import Registry
from app.store import Store


class StubLLM:
    """Returns a probe for hedged notes so the loader's probe handling is exercised."""

    async def call(self, *, stage, user, schema, **kw):
        if stage == "note" and "a little dirty" in user:
            return NoteResult(candidate_standard_ids=["GLF-CLN-03"], hedges=["a little"], probe=ProbeCandidate(
                evidence_id="N-2.1", standard_id="GLF-CLN-03", question="What did you see?",
                options=[ProbeOption(answer="spill_wet", outcome="High"), ProbeOption(answer="scuffs_only", outcome="None")], why="w"))
        if stage == "note" and "kind of messy" in user:
            return NoteResult(candidate_standard_ids=["GLF-CLN-01"], hedges=["kind of"], probe=ProbeCandidate(
                evidence_id="N-3.1", standard_id="GLF-CLN-01", question="What was wrong?",
                options=[ProbeOption(answer="floor_debris", outcome="Medium"), ProbeOption(answer="clean", outcome="None")], why="w"))
        if stage == "note":
            return NoteResult(candidate_standard_ids=[], hedges=[], probe=None)
        raise AssertionError(f"unexpected stage {stage}")


@pytest.fixture
def ctx(monkeypatch):
    s = get_settings(load_env=False)
    store = Store(":memory:")
    store.create_location("Wolf Creek Golf Club", "3000 Union Rd SW, Atlanta, GA 30331")

    async def no_previsit(visit_id, ctx):
        return {}
    monkeypatch.setattr("app.demo.run_previsit", no_previsit)
    return Ctx(settings=s, store=store, registry=Registry.from_settings(s), llm=StubLLM())


def test_sample_script_covers_spec_paths():
    script = json.loads((ROOT / "fixtures" / "sample_visit.json").read_text(encoding="utf-8"))
    texts = " ".join(st.get("text", "") for st in script["steps"])
    assert "Floor looked a little dirty near the register." in texts
    assert "Staff greeting at the bag drop felt rushed." in texts
    assert "Parking lot line paint is faded." in texts
    assert any(st["type"] == "checklist" and st["standard_id"] == "GLF-SAF-01" and st["answer"] == "N" for st in script["steps"])
    assert any(v.get("skip") for v in script["probe_answers"].values())


async def test_loader_answers_and_skips_probes(ctx):
    vid = await load_sample_visit(ctx)
    v = ctx.store.get_visit(vid)
    assert v["status"] == "in_progress" and v["consultant_name"] == "Sample Consultant"
    probes = {p["standard_id"]: p for p in ctx.store.list_probes(vid)}
    assert probes["GLF-CLN-03"]["status"] == "answered" and probes["GLF-CLN-03"]["answer"] == "spill_wet"
    assert probes["GLF-CLN-01"]["status"] == "skipped"
    assert ctx.store.list_checklist(vid) == {"GLF-SAF-01": "N", "GLF-SIG-01": "Y"}
    assert any(u.type == "photo" for u in ctx.store.list_evidence(vid))


def test_choose_answer_falls_back_to_substring_then_none():
    opts = [{"answer": "spill_or_wet_floor"}, {"answer": "scuffs_only"}]
    assert choose_answer(opts, ["spill_wet", "spill"]) == "spill_or_wet_floor"
    assert choose_answer(opts, ["lava"]) is None
