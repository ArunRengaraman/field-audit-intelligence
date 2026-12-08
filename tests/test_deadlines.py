from datetime import date

from app.config import ROOT
from app.deadlines import compute_deadline
from app.standards import Registry

VISIT = date(2026, 12, 8)


def _reg():
    return Registry.load(ROOT / "standards" / "broadpeak-core-sample.yaml", ROOT / "standards" / "golf-overlay-sample.yaml")


def test_deadline_critical():
    # GLF-CLN-03 has no critical window, so the default applies.
    d = compute_deadline(_reg().get("GLF-CLN-03"), "critical", VISIT)
    assert d["contain_by"] == "2026-12-09"
    assert d["due"] == "2026-12-11"
    assert d["rule"].startswith("default critical")


def test_deadline_critical_from_standard_hours():
    d = compute_deadline(_reg().get("GLF-SAF-01"), "critical", VISIT)
    assert d["contain_by"] == "2026-12-09"
    assert d["due"] == "2026-12-11"
    assert "GLF-SAF-01" in d["rule"]


def test_deadline_medium_default():
    # GLF-SAF-01 has no medium window.
    d = compute_deadline(_reg().get("GLF-SAF-01"), "medium", VISIT)
    assert d["due"] == "2027-01-07"
    assert d["contain_by"] is None
    assert d["rule"].startswith("default medium")


def test_deadline_standard_override():
    d = compute_deadline(_reg().get("GLF-CLN-03"), "high", VISIT)
    assert d["due"] == "2026-12-15"
    assert "GLF-CLN-03" in d["rule"]
    assert d["contain_by"] is None
