from app.pipeline.evidence import HEDGES, checklist_unit, photo_unit, probe_unit, segment_note


def test_segment_hedged_floor_note():
    units = segment_note(3, "Floor looked a little dirty near the register. Shelves fine.", "pro_shop")
    assert [u.id for u in units] == ["N-3.1", "N-3.2"]
    assert units[0].hedges == ["a little"]
    assert units[1].hedges == []
    assert units[0].type == "note"
    assert units[0].zone == "pro_shop"
    assert units[0].text == "Floor looked a little dirty near the register."


def test_segment_drops_empty():
    units = segment_note(1, "Spill by register!!  \n\n  Not coned?  . ", "pro_shop")
    assert [u.id for u in units] == ["N-1.1", "N-1.2"]
    assert all(u.text.strip() for u in units)


def test_hedges_whole_phrase_case_insensitive():
    units = segment_note(2, "I THINK the mat Seemed worn. The mighty oak stands.", "clubhouse")
    assert units[0].hedges == ["seemed", "i think"]
    assert units[1].hedges == []  # "mighty" is not "might"


def test_unit_builders():
    assert photo_unit(4, "Wet floor by door", "clubhouse").id == "P-4"
    pr = probe_unit(7, "Was it wet?", "Yes, sticky", "pro_shop")
    assert pr.id == "PR-7" and pr.text == "Was it wet? → Yes, sticky" and pr.type == "probe"
    chk = checklist_unit("GLF-CLN-03", "N", "Guest-facing floors clean and hazard-free", "pro_shop")
    assert chk.id == "CHK-GLF-CLN-03" and chk.type == "checklist"
    assert chk.text == "Guest-facing floors clean and hazard-free: N"
    assert "looked like" in HEDGES
