"""Audit pipeline stages. Shared context and errors live here."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class Conflict(Exception):
    """Action not allowed in the current state (mapped to HTTP 409)."""


@dataclass
class Ctx:
    settings: Any   # app.config.Settings
    store: Any      # app.store.Store
    registry: Any   # app.standards.Registry
    llm: Any        # app.llm.LLM
