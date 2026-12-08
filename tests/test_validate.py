from app.config import ROOT
from app.models import DraftFinding, EvidenceCite
from app.pipeline.evidence import checklist_unit, probe_unit, segment_note
from app.pipeline.validate import ValidationReport, not_assessed, validate
from app.standards import Registry


def _reg():
    return Registry.load(ROOT / "standards" / "broadpeak-core-sample.yaml", ROOT / "standards" / "golf-overlay-sample.yaml")


def _evidence():
    units = segment_note(3, "Floor looked a little dirty near the register. Spilled soda by the “register”, sticky.", "pro_shop")
    units.append(probe_unit(1, "Was it a spill or loose debris?", "Spill, sticky, not coned", "pro_shop"))
    units += segment_note(4, "Counter staff seemed rushed.", "pro_shop")
    return {u.id: u for u in units}


def _draft(status="supported", standard_id="GLF-CLN-03", cites=(("N-3.2", "Spilled soda"),), severity="medium"):
    return DraftFinding(status=status, standard_id=standard_id,
                        evidence=[EvidenceCite(evidence_id=e, quote=q) for e, q in cites],
                        severity=severity, reasoning="r")


def _run(*drafts) -> ValidationReport:
    return validate(list(drafts), _evidence(), _reg())


def test_clean_supported_finding_accepted():
    rep = _run(_draft())
    assert len(rep.accepted) == 1 and rep.rejected == [] and rep.adjustments == []
    assert rep.accepted[0].status == "supported"


def test_rejects_review_evidence():
    rep = _run(_draft(cites=(("REV-2", "floors were filthy"),)))
    assert rep.accepted == []
    assert rep.rejected[0][1] == "invalid evidence id"


def test_rejects_missing_evidence_id():
    rep = _run(_draft(cites=(("N-9.1", "Spilled soda"),)))
    assert rep.rejected[0][1] == "invalid evidence id"


def test_rejects_fabricated_quote():
    rep = _run(_draft(cites=(("N-3.2", "soda everywhere, guest slipped"),)))
    assert rep.rejected[0][1] == "quote not found in evidence"


def test_quote_normalisation():
    # case, whitespace, curly quotes and surrounding punctuation are normalised away
    rep = _run(_draft(cites=(("N-3.2", '‘spilled  SODA by the “register”, sticky...’'),)))
    assert len(rep.accepted) == 1, rep.rejected
    rep = _run(_draft(cites=(("N-3.2", 'by the "register", sticky'),)))
    assert len(rep.accepted) == 1, rep.rejected


def test_rejects_unknown_standard():
    rep = _run(_draft(standard_id="GLF-XXX-99"))
    assert rep.rejected[0][1] == "unknown standard"
    rep = _run(_draft(standard_id=None))
    assert rep.rejected[0][1] == "unknown standard"


def test_rejects_no_evidence():
    rep = _run(_draft(cites=()))
    assert rep.rejected[0][1] == "no evidence"


def test_observation_without_standard_ok():
    rep = _run(_draft(status="observation", standard_id=None, cites=(), severity=None))
    assert len(rep.accepted) == 1 and rep.rejected == []


def test_observation_with_unknown_standard_is_cleared():
    rep = _run(_draft(status="observation", standard_id="GLF-XXX-99", severity=None))
    assert len(rep.accepted) == 1
    assert rep.accepted[0].standard_id is None
    assert any("GLF-XXX-99" in a for a in rep.adjustments)


def test_hedged_only_supported_downgraded():
    rep = _run(_draft(cites=(("N-3.1", "looked a little dirty"),)))
    assert rep.accepted[0].status == "needs_clarification"
    assert len(rep.adjustments) == 1


def test_hedged_plus_probe_answer_stays_supported():
    rep = _run(_draft(cites=(("N-3.1", "looked a little dirty"), ("PR-1", "Spill, sticky, not coned"))))
    assert rep.accepted[0].status == "supported"
    assert rep.adjustments == []


def test_hedged_plus_checklist_stays_supported():
    ev = _evidence()
    chk = checklist_unit("GLF-CLN-03", "N", "Guest-facing floors clean and hazard-free", "pro_shop")
    ev[chk.id] = chk
    d = _draft(cites=(("N-3.1", "looked a little dirty"), (chk.id, "floors clean")))
    rep = validate([d], ev, _reg())
    assert rep.accepted[0].status == "supported"


def test_severity_clamped():
    rep = _run(_draft(severity="critical"))  # GLF-CLN-03 range is low–high
    assert rep.accepted[0].severity == "high"
    assert any("critical" in a and "high" in a for a in rep.adjustments)
    rep = _run(_draft(standard_id="GLF-SAF-01", severity="low"))  # range high–critical
    assert rep.accepted[0].severity == "high"


def test_subjective_supported_becomes_flagged():
    rep = _run(_draft(standard_id="GLF-GST-01", cites=(("N-4.1", "staff seemed rushed"), ("PR-1", "not coned")),
                      severity="low"))
    assert rep.accepted[0].status == "flagged_for_judgment"
    assert len(rep.adjustments) == 1


def test_subjective_hedged_downgrade_then_not_flagged():
    # rule 5 runs first: hedged-only supported → needs_clarification, so rule 7 no longer applies
    rep = _run(_draft(standard_id="GLF-GST-01", cites=(("N-4.1", "staff seemed rushed"),), severity="low"))
    assert rep.accepted[0].status == "needs_clarification"


def test_input_drafts_not_mutated():
    d = _draft(severity="critical")
    _run(d)
    assert d.severity == "critical"


def test_not_assessed_generated_for_unanswered_items():
    reg = _reg()
    accepted = [_draft(standard_id="GLF-CLN-03")]
    out = not_assessed(reg, {"pro_shop"}, {"GLF-SIG-01": "Y"}, accepted)
    ids = {f.standard_id for f in out}
    expected = {s.id for s in reg.for_zone("pro_shop")} - {"GLF-SIG-01", "GLF-CLN-03"}
    assert ids == expected
    assert "GLF-CRS-01" not in ids  # course zone not visited
    f = out[0]
    assert f.status == "not_assessed" and f.evidence == [] and f.severity is None
    assert f.reasoning == "Checklist item not answered during this visit."


def _chk(std_id, answer, reg):
    s = reg.get(std_id)
    return checklist_unit(std_id, answer, s.title, s.zones[0])


def test_checklist_no_without_finding_becomes_finding():
    from app.pipeline.validate import CHECKLIST_FAIL_REASONING, checklist_failures
    reg = _reg()
    u = _chk("GLF-SAF-01", "N", reg)
    (f,) = checklist_failures(reg, {u.id: u}, [])
    assert f.status == "supported" and f.standard_id == "GLF-SAF-01"
    assert f.severity == reg.get("GLF-SAF-01").default_severity
    assert [(c.evidence_id, c.quote) for c in f.evidence] == [(u.id, u.text)]
    assert f.reasoning == CHECKLIST_FAIL_REASONING
    # the generated finding passes the same validation as an AI finding
    assert validate([f], {u.id: u}, reg).rejected == []


def test_checklist_no_already_covered_or_yes_adds_nothing():
    from app.pipeline.validate import checklist_failures
    reg = _reg()
    no, yes = _chk("GLF-SAF-01", "N", reg), _chk("GLF-SIG-01", "Y", reg)
    covered = DraftFinding(status="supported", standard_id="GLF-SAF-01", evidence=[], severity="high", reasoning="r")
    assert checklist_failures(reg, {no.id: no, yes.id: yes}, [covered]) == []


def test_checklist_no_on_subjective_standard_is_flagged_for_judgment():
    from app.pipeline.validate import checklist_failures
    reg = _reg()
    u = _chk("GLF-GST-01", "N", reg)
    (f,) = checklist_failures(reg, {u.id: u}, [])
    assert f.status == "flagged_for_judgment"
