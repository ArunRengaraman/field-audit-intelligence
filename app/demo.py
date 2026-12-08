"""Seeded Wolf Creek sample visit, plus a CLI to record live fixtures and measure cost/latency.

    python -m app.demo --record   # live run (needs keys): records fixtures, writes fixtures/run_stats.json
    python -m app.demo --stats    # print fixtures/run_stats.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
from dataclasses import replace
from datetime import date
from pathlib import Path

from .config import ROOT, get_settings
from .llm import LLM
from .pipeline import Ctx
from .pipeline.assess import run_assess
from .pipeline.inputs import apply_checklist, apply_probe_answer
from .pipeline.link import run_link
from .pipeline.note import process_note
from .pipeline.plan import sign_off
from .pipeline.previsit import run_previsit
from .standards import Registry
from .store import Store

SCRIPT_PATH = ROOT / "fixtures" / "sample_visit.json"
STATS_PATH = ROOT / "fixtures" / "run_stats.json"
# $ per million tokens (input, output), Claude API list prices.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00)}


def choose_answer(options: list[dict], prefer: list[str]) -> str | None:
    """Pick the option matching a preferred answer exactly, then by substring; None if nothing fits."""
    answers = [o["answer"] for o in options]
    for p in prefer:
        if p in answers:
            return p
    for p in prefer:
        for a in answers:
            if p.lower() in a.lower():
                return a
    return None


async def load_sample_visit(ctx: Ctx, script_path: Path = SCRIPT_PATH) -> int:
    """Create the scripted visit and replay its inputs through the real pipeline functions.

    Stops at status in_progress so the user presses "End visit" themselves.
    """
    script = json.loads(Path(script_path).read_text(encoding="utf-8"))
    loc = ctx.store.list_locations()[0]
    vid = ctx.store.create_visit(loc["id"], script["consultant_name"], date.fromisoformat(script["visit_date"]),
                                 ctx.registry.version)
    ctx.store.log_event(vid, "sample_visit", {"script": script_path.name if isinstance(script_path, Path) else str(script_path)})
    await run_previsit(vid, ctx)
    answers = script.get("probe_answers", {})
    for step in script["steps"]:
        if step["type"] == "checklist":
            apply_checklist(ctx, vid, step["standard_id"], step["answer"], step.get("zone"))
            continue
        result = await process_note(vid, step["zone"], step["text"], step["type"], ctx)
        probe = result.get("probe")
        if not probe:
            continue
        rule = answers.get(probe["standard_id"])
        if rule is None:
            continue  # leave open for the user to answer in the UI
        if rule.get("skip"):
            apply_probe_answer(ctx, probe["id"], None)
        else:
            apply_probe_answer(ctx, probe["id"], choose_answer(probe["options"], rule.get("prefer", [])))
    return vid


# ---- recording & stats --------------------------------------------------------

def _stats(store: Store, vid: int) -> dict:
    calls = [e["payload"] for e in store.list_events(vid) if e["kind"] == "llm_call"]
    per_stage: dict[str, dict] = {}
    total = 0.0
    for c in calls:
        usage = c.get("usage") or {}
        model = c.get("model") or ""
        price = next((p for m, p in PRICES.items() if model.startswith(m)), (0.0, 0.0))
        inp = (usage.get("input_tokens") or 0) + (usage.get("cache_read_input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0)
        out = usage.get("output_tokens") or 0
        cost = inp / 1e6 * price[0] + out / 1e6 * price[1]  # cache discounts ignored: conservative
        total += cost
        s = per_stage.setdefault(c["stage"], {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "latencies_ms": [], "model": model})
        s["calls"] += 1
        s["input_tokens"] += inp
        s["output_tokens"] += out
        s["cost_usd"] += cost
        if c.get("latency_ms") is not None:
            s["latencies_ms"].append(c["latency_ms"])
    for s in per_stage.values():
        lat = s.pop("latencies_ms")
        s["median_latency_ms"] = round(statistics.median(lat)) if lat else None
        s["cost_usd"] = round(s["cost_usd"], 5)
    return {"llm_calls": len(calls), "total_cost_usd": round(total, 4), "per_stage": per_stage}


async def record(settings=None, client=None, stats_path: Path = STATS_PATH) -> dict:
    settings = replace(settings or get_settings(), demo_mode=False, record=True)
    if not settings.anthropic_api_key:
        raise SystemExit("ANTHROPIC_API_KEY is not set in .env")
    db = Path(tempfile.mkdtemp()) / "record.db"
    store = Store(db)
    store.create_location("Wolf Creek Golf Club", "3000 Union Rd SW, Atlanta, GA 30331", "broadpeak-golf-sample")
    registry = Registry.from_settings(settings)
    ctx = Ctx(settings=settings, store=store, registry=registry, llm=LLM(settings, store=store, client=client))
    vid = await load_sample_visit(ctx)
    result = await run_assess(vid, ctx)
    if result.get("error"):
        raise SystemExit(f"assess failed: {result}")
    await run_link(vid, ctx, confirmed_only=False)
    for f in store.list_findings(vid):
        if f["status"] != "not_assessed":
            store.decide_finding(f["id"], "confirmed", f["severity_proposed"], None, bulk=False)
    await sign_off(vid, "Sample Consultant", ctx)
    stats = _stats(store, vid)
    stats["findings"] = [{"status": f["status"], "standard_id": f["standard_id"], "severity": f["severity_proposed"]}
                         for f in store.list_findings(vid) if f["status"] != "not_assessed"]
    stats["probes"] = [{"standard_id": p["standard_id"], "question": p["question"], "status": p["status"]}
                       for p in store.list_probes(vid)]
    stats["reviews"] = {k: (store.get_review_snapshot(vid) or {}).get(k) for k in ("available", "n_returned", "n_recent", "n_negative", "n_mixed", "reason")}
    Path(stats_path).write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    return stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()
    if a.record:
        print(json.dumps(asyncio.run(record()), indent=2))
    elif a.stats:
        print(STATS_PATH.read_text(encoding="utf-8") if STATS_PATH.exists() else "No run_stats.json yet; run --record.")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
