from app.config import get_settings


def test_demo_mode_defaults_on_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    assert get_settings(load_env=False).demo_mode is True


def test_demo_mode_off_with_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.delenv("DEMO_MODE", raising=False)
    assert get_settings(load_env=False).demo_mode is False
    monkeypatch.setenv("DEMO_MODE", "1")
    assert get_settings(load_env=False).demo_mode is True
