"""Runtime settings, read from the environment (and .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

MODEL_FAST = "claude-haiku-5-5"
MODEL_SMART = "claude-sonnet-5-5"


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str | None
    google_maps_api_key: str | None
    demo_mode: bool
    record: bool
    synthetic_reviews: bool
    db_path: Path
    fixtures_dir: Path
    standards_dir: Path
    github_token: str | None = None  # saves released reports to GitHub
    github_repo: str = "ArunRengaraman/field-audit-intelligence"
    github_reports_branch: str = "reports"
    serpapi_api_key: str | None = None  # real dated reviews via SerpApi (Places returns none)
    replay_first: bool = False  # live mode: use a recording when one exists for the exact prompt
    daily_live_call_limit: int | None = None  # cap on live AI calls per UTC day (hosted demo)
    model_fast: str = MODEL_FAST
    model_smart: str = MODEL_SMART


def _flag(name: str) -> bool | None:
    raw = os.environ.get(name, "").strip()
    if raw == "":
        return None
    return raw.lower() in {"1", "true", "yes", "on"}


def get_settings(load_env: bool = True) -> Settings:
    if load_env:
        load_dotenv(ROOT / ".env", override=False)
    key = os.environ.get("ANTHROPIC_API_KEY") or None
    demo = _flag("DEMO_MODE")
    if demo is None:
        demo = key is None
    return Settings(
        anthropic_api_key=key,
        google_maps_api_key=os.environ.get("GOOGLE_MAPS_API_KEY") or None,
        demo_mode=demo,
        record=bool(_flag("RECORD_FIXTURES")),
        synthetic_reviews=bool(_flag("SYNTHETIC_REVIEWS")),
        db_path=Path(os.environ.get("DB_PATH", ROOT / "data" / "audit.db")),
        fixtures_dir=Path(os.environ.get("FIXTURES_DIR", ROOT / "fixtures")),
        standards_dir=ROOT / "standards",
        github_token=os.environ.get("GITHUB_TOKEN") or None,
        github_repo=os.environ.get("GITHUB_REPO") or "ArunRengaraman/field-audit-intelligence",
        github_reports_branch=os.environ.get("GITHUB_REPORTS_BRANCH") or "reports",
        serpapi_api_key=os.environ.get("SERPAPI_API_KEY") or None,
        replay_first=bool(_flag("REPLAY_FIRST")),
        daily_live_call_limit=int(os.environ["DAILY_AI_CALL_LIMIT"]) if os.environ.get("DAILY_AI_CALL_LIMIT", "").strip() else None,
    )
