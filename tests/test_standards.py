from app.config import ROOT
from app.models import SEVERITY_ORDER
from app.standards import Registry


def _reg():
    return Registry.load(ROOT / "standards" / "broadpeak-core-sample.yaml", ROOT / "standards" / "golf-overlay-sample.yaml")


def test_overlay_merges_and_versions():
    reg = _reg()
    assert reg.version == "2026.12-sample.1"
    ids = [s.id for s in reg.all()]
    assert 20 <= len(ids) <= 25
    assert len(ids) == len(set(ids))


def test_for_zone_pro_shop_includes_GLF_CLN_03():
    reg = _reg()
    assert "GLF-CLN-03" in [s.id for s in reg.for_zone("pro_shop")]
    s = reg.get("GLF-CLN-03")
    assert s.objective is True and s.default_severity == "medium"
    assert s.severity_range == ("low", "high")


def test_required_sample_standards_present():
    reg = _reg()
    assert reg.get("GLF-SAF-01").default_severity == "high"
    assert any(s.objective is False for s in reg.all())
    assert any(s.category == "signage" for s in reg.all())


def test_render_block_is_deterministic():
    reg = _reg()
    ids = ["GLF-SAF-01", "GLF-CLN-03"]
    a, b = reg.render_block(ids), reg.render_block(list(reversed(ids)))
    assert a == b
    assert a.index("GLF-CLN-03") < a.index("GLF-SAF-01")


def test_every_standard_has_valid_severity_range():
    for s in _reg().all():
        lo, hi = (SEVERITY_ORDER.index(x) for x in s.severity_range)
        assert lo <= SEVERITY_ORDER.index(s.default_severity) <= hi, s.id


def test_unknown_id_returns_none():
    assert _reg().get("NOPE") is None
