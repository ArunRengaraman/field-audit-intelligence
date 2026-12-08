"""Rule-based remediation deadlines. The LLM never sets dates."""
from __future__ import annotations

import math
from datetime import date, timedelta

from app.models import Severity
from app.standards import Standard

DEFAULT_WINDOWS: dict[str, str] = {"critical": "72h", "high": "7d", "medium": "30d", "low": "60d"}
CONTAIN_DAYS = 1  # critical: contain within 24h


def window_days(window: str) -> int:
    """'7d' -> 7, '72h' -> 3 (hours round up to whole days)."""
    w = window.strip().lower()
    n = int(w[:-1])
    if w.endswith("h"):
        return math.ceil(n / 24)
    if w.endswith("d"):
        return n
    raise ValueError(f"bad remediation window {window!r}")


def _human(window: str) -> str:
    w = window.strip().lower()
    return f"{int(w[:-1])}h" if w.endswith("h") else f"{int(w[:-1])} days"


def compute_deadline(standard: Standard, severity: Severity, visit_date: date) -> dict:
    window = standard.remediation_window.get(severity)
    if window:
        source = f"{standard.id} {severity}"
    else:
        window = DEFAULT_WINDOWS[severity]
        source = f"default {severity}"
    due = visit_date + timedelta(days=window_days(window))
    if severity == "critical":
        contain_by = (visit_date + timedelta(days=CONTAIN_DAYS)).isoformat()
        rule = f"{source} → contain within 24h, fix within {_human(window)}"
    else:
        contain_by = None
        rule = f"{source} → {_human(window)} from visit date"
    return {"due": due.isoformat(), "rule": rule, "contain_by": contain_by}
