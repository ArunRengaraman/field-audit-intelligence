"""Single entry point for every LLM call: live, record, or replay; always logged."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.models import EvidenceUnit, Review, strict_schema

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
SMART_BETAS = ["server-side-fallback-2026-07-01"]
MAX_TOKENS = 16000

ErrorKind = Literal["refusal", "max_tokens", "api", "not_recorded", "invalid_json", "limit"]

LIMIT_COPY = ("This hosted demo has used today's allowance of live AI calls. The sample visit still works; "
              "try your own notes again tomorrow, or run the app locally with your own key.")


class LLMError(Exception):
    def __init__(self, kind: ErrorKind, message: str = ""):
        super().__init__(f"{kind}: {message}" if message else kind)
        self.kind = kind
        self.message = message or kind


# ---- replay key / prompts ---------------------------------------------------

def replay_key(model: str, system: str, user: str, schema: type[BaseModel]) -> str:
    blob = json.dumps({"model": model, "system": system, "user": user, "schema": schema.__name__}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


_VERSION_RE = re.compile(r"^<!--\s*version:\s*(\S+)\s*-->\s*$")


def load_prompt(name: str, prompts_dir: Path = PROMPTS_DIR) -> tuple[str, str]:
    """Return (prompt text without the version line, version)."""
    raw = (Path(prompts_dir) / f"{name}.md").read_text(encoding="utf-8")
    first, _, rest = raw.partition("\n")
    match = _VERSION_RE.match(first.strip())
    if not match:
        raise ValueError(f"prompt {name!r} must start with '<!-- version: N -->'")
    return rest, match.group(1)


# ---- untrusted-text wrapping -----------------------------------------------

def _esc_text(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;")


def _esc_attr(value: Any) -> str:
    return _esc_text(str(value)).replace('"', "&quot;")


def wrap_evidence(units: list[EvidenceUnit]) -> str:
    return "\n".join(
        f'<evidence id="{_esc_attr(u.id)}" type="{_esc_attr(u.type)}" zone="{_esc_attr(u.zone)}">'
        f"{_esc_text(u.text)}</evidence>"
        for u in units
    )


def wrap_reviews(reviews: list[Review]) -> str:
    return "\n".join(
        f'<review id="{_esc_attr(r.id)}" rating="{r.rating}" date="{r.publish_time.date().isoformat()}">'
        f"{_esc_text(r.text)}</review>"
        for r in reviews
    )


# ---- wrapper ------------------------------------------------------------------

def _usage_dict(usage: Any) -> dict:
    if usage is None:
        return {}
    fields = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return {f: getattr(usage, f, None) for f in fields}


class LLM:
    def __init__(self, settings: Settings, store: Any = None, client: Any = None):
        self.settings = settings
        self._live_day: str | None = None
        self._live_count = 0
        self.store = store
        self._client = client

    def _take_live_slot(self) -> None:
        """Enforce the daily cap on live calls (counted per process, per UTC day)."""
        limit = self.settings.daily_live_call_limit
        if limit is None:
            return
        today = datetime.now(timezone.utc).date().isoformat()
        if self._live_day != today:
            self._live_day, self._live_count = today, 0
        if self._live_count >= limit:
            raise LLMError("limit", LIMIT_COPY)
        self._live_count += 1

    def _fixture_path(self, stage: str, key: str) -> Path:
        return Path(self.settings.fixtures_dir) / "llm" / f"{stage}-{key}.json"

    def _get_client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.AsyncAnthropic()
        return self._client

    async def call(
        self,
        *,
        stage: str,
        tier: Literal["fast", "smart"],
        system: str,
        user: str,
        schema: type[BaseModel],
        prompt_version: str,
        visit_id: int | None = None,
    ) -> BaseModel:
        model = self.settings.model_smart if tier == "smart" else self.settings.model_fast
        key = replay_key(model, system, user, schema)
        started = time.perf_counter()
        log: dict[str, Any] = {
            "stage": stage,
            "model": model,
            "prompt_version": prompt_version,
            "key": key,
            "usage": {},
            "replayed": self.settings.demo_mode,
            "ok": False,
            "error": None,
        }
        try:
            replay = self.settings.demo_mode or (
                self.settings.replay_first and self._fixture_path(stage, key).exists())
            log["replayed"] = replay
            if replay:
                result = self._replay(stage, key, schema, log)
            else:
                self._take_live_slot()
                result = await self._live(stage, tier, model, system, user, schema, log)
            log["ok"] = True
            return result
        except LLMError as exc:
            log["error"] = exc.kind
            raise
        finally:
            log["latency_ms"] = round((time.perf_counter() - started) * 1000)
            if self.store is not None:
                self.store.log_event(visit_id, "llm_call", log)

    def _replay(self, stage: str, key: str, schema: type[BaseModel], log: dict) -> BaseModel:
        path = self._fixture_path(stage, key)
        if not path.exists():
            raise LLMError(
                "not_recorded",
                "Demo mode replays the sample visit only; add an API key for live AI",
            )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            log["model"] = data.get("model", log["model"])
            log["usage"] = data.get("usage", {})
            return schema.model_validate(data["output"])
        except (json.JSONDecodeError, KeyError, ValidationError) as exc:
            raise LLMError("invalid_json", f"bad fixture {path.name}: {exc}") from exc

    async def _live(
        self,
        stage: str,
        tier: str,
        model: str,
        system: str,
        user: str,
        schema: type[BaseModel],
        log: dict,
    ) -> BaseModel:
        import anthropic

        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
            "output_config": {
                "effort": "medium" if tier == "smart" else "low",
                "format": {"type": "json_schema", "schema": strict_schema(schema)},
            },
        }
        client = self._get_client()
        try:
            if tier == "smart":
                response = await client.beta.messages.create(betas=SMART_BETAS, fallbacks="default", **kwargs)
            else:
                response = await client.messages.create(**kwargs)
        except anthropic.AuthenticationError as exc:
            raise LLMError("api", f"authentication failed: {exc}") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("api", f"rate limited: {exc}") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError("api", f"API status {exc.status_code}: {exc}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("api", f"connection error: {exc}") from exc
        except Exception as exc:  # any other client failure must take the retry path, never a 500
            raise LLMError("api", f"{type(exc).__name__}: {exc}") from exc

        log["model"] = getattr(response, "model", None) or model
        log["usage"] = _usage_dict(getattr(response, "usage", None))
        if response.stop_reason == "refusal":
            raise LLMError("refusal", "the model declined this request")
        if response.stop_reason == "max_tokens":
            raise LLMError("max_tokens", "response was cut off at max_tokens")

        text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise LLMError("invalid_json", "no text block in response")
        try:
            result = schema.model_validate_json(text)
        except ValidationError as exc:
            raise LLMError("invalid_json", str(exc)) from exc

        if self.settings.record:
            path = self._fixture_path(stage, log["key"])
            path.parent.mkdir(parents=True, exist_ok=True)
            fixture = {"output": result.model_dump(mode="json"), "model": log["model"], "usage": log["usage"], "stage": stage}
            path.write_text(json.dumps(fixture, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return result


# ---- live smoke check ----------------------------------------------------------

async def smoke() -> None:
    """One fast and one smart live call with a trivial schema. Needs ANTHROPIC_API_KEY."""
    from dataclasses import replace

    from app.config import get_settings

    class Echo(BaseModel):
        word: str
        length: int

    llm = LLM(replace(get_settings(), demo_mode=False, record=False))
    for tier in ("fast", "smart"):
        out = await llm.call(
            stage="smoke",
            tier=tier,
            system="Reply with the given word and its character count.",
            user="fairway",
            schema=Echo,
            prompt_version="0",
        )
        print(tier, out)


if __name__ == "__main__":
    import asyncio

    asyncio.run(smoke())
