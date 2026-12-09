"""HTTP API. Shapes are documented in docs/API.md."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .archive import ArchiveError, get_report, list_reports, report_filename, save_report
from .config import ROOT, Settings, get_settings
from .llm import LLM, LLMError
from .models import SEVERITY_ORDER
from .pipeline import Conflict, Ctx
from .pipeline.assess import run_assess
from .pipeline.inputs import apply_checklist, apply_probe_answer
from .pipeline.link import LINK_WORDING, run_link
from .pipeline.note import process_note
from .pipeline.plan import sign_blockers, sign_off
from .pipeline.previsit import run_previsit
from .standards import ZONE_LABELS, Registry
from .store import Store

WOLF_CREEK = {"name": "Wolf Creek Golf Club", "address": "3000 Union Rd SW, Atlanta, GA 30331",
              "brand": "broadpeak-golf-sample"}
NOT_RECORDED_COPY = "Demo mode replays the sample visit only; add an API key for live AI"
STATUS_ORDER = ["in_progress", "assessing", "draft", "signed", "released"]


# ---- request bodies -------------------------------------------------------

class VisitIn(BaseModel):
    location_id: int
    consultant_name: str
    visit_date: date | None = None


class ChecklistIn(BaseModel):
    answer: Literal["Y", "N", "NA"]
    zone: str | None = None


class NoteIn(BaseModel):
    zone: str
    text: str = Field(min_length=1, max_length=2000)
    kind: Literal["note", "photo"] = "note"
    retry_ids: list[str] | None = Field(default=None, max_length=50)  # re-run the AI on already-saved evidence


class ProbeAnswerIn(BaseModel):
    answer: str | None = None


class DecisionIn(BaseModel):
    decision: Literal["confirmed", "edited", "rejected"]
    severity_final: Literal["low", "medium", "high", "critical"] | None = None
    reason: str | None = None


class BulkIn(BaseModel):
    finding_ids: list[int]


class SignIn(BaseModel):
    consultant_name: str


class DisputeIn(BaseModel):
    text: str


class SampleIn(BaseModel):
    synthetic_reviews: bool = False


# ---- app factory ------------------------------------------------------------

def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    store = Store(settings.db_path)
    store.recover_interrupted()
    registry = Registry.from_settings(settings)
    ctx = Ctx(settings=settings, store=store, registry=registry, llm=LLM(settings, store=store))
    if not store.list_locations():
        store.create_location(WOLF_CREEK["name"], WOLF_CREEK["address"], WOLF_CREEK["brand"], registry.version)

    app = FastAPI(title="Field Audit Intelligence")
    app.state.ctx = ctx

    # ---- helpers -----------------------------------------------------------

    def visit_or_404(visit_id: int) -> dict:
        v = store.get_visit(visit_id)
        if v is None:
            raise HTTPException(404, "Visit not found")
        return v

    def finding_or_404(finding_id: int) -> dict:
        f = store.get_finding(finding_id)
        if f is None:
            raise HTTPException(404, "Finding not found")
        return f

    def require_status(v: dict, *allowed: str, action: str) -> None:
        if v["status"] not in allowed:
            raise HTTPException(409, f"Cannot {action} while the visit is '{v['status']}'.")

    def std_out(s) -> dict:
        return {"id": s.id, "category": s.category, "title": s.title, "requirement": s.requirement,
                "objective": s.objective, "default_severity": s.default_severity, "zones": s.zones}

    def finding_out(f: dict, units: dict) -> dict:
        s = registry.get(f["standard_id"])
        sev = f["severity_final"] or f["severity_proposed"]
        undecided = f["consultant_decision"] is None
        return {
            "id": f["id"], "status": f["status"], "standard_id": f["standard_id"],
            "standard_title": s.title if s else None, "category": s.category if s else None,
            "zones": s.zones if s else sorted({units[e["evidence_id"]].zone for e in f["evidence"] if e["evidence_id"] in units}),
            "severity_proposed": f["severity_proposed"], "severity_final": f["severity_final"],
            "evidence": [{**e, "unit_text": units[e["evidence_id"]].text if e["evidence_id"] in units else None}
                         for e in f["evidence"]],
            "reasoning": f["reasoning"], "verify_on_site": bool(f["verify_on_site"]),
            "consultant_decision": f["consultant_decision"], "decision_reason": f["decision_reason"],
            "deadline": f["deadline"], "action_text": f["action_text"],
            "bulk_eligible": f["status"] == "supported" and sev in ("low", "medium") and undecided,
            "needs_individual_confirm": sev == "critical",
        }

    def reviews_out(visit_id: int) -> dict:
        snap = store.get_review_snapshot(visit_id)
        if snap is None:
            return {"available": None}
        themes = [{"index": i, "theme": t["theme"], "review_ids": t["review_ids"], "category": t["category"],
                   "recurring": len(set(t["review_ids"])) >= 2}
                  for i, t in enumerate(store.list_themes(visit_id))]
        links = [{"theme_index": l["theme_index"], "link_type": l["link_type"], "finding_id": l["finding_id"],
                  "wording": LINK_WORDING[l["link_type"]], "rationale": l["rationale"]}
                 for l in store.list_links(visit_id)]
        return {**snap, "themes": themes, "links": links}

    def last_validation(visit_id: int) -> dict:
        events = [e for e in store.list_events(visit_id) if e["kind"] == "validation"]
        if not events:
            return {"rejected": [], "adjustments": []}
        p = events[-1]["payload"]
        return {"rejected": p.get("rejected", []), "adjustments": p.get("adjustments", [])}

    def visit_out(visit_id: int) -> dict:
        v = visit_or_404(visit_id)
        units = store.list_evidence(visit_id)
        by_id = {u.id: u for u in units}
        checklist = store.list_checklist(visit_id)
        probes = store.list_probes(visit_id)
        findings = store.list_findings(visit_id)
        zones = []
        for z in registry.zones:
            stds = registry.for_zone(z)
            has_input = any(u.zone == z for u in units)
            zones.append({"key": z, "label": ZONE_LABELS[z], "standards": [std_out(s) for s in stds],
                          "has_input": has_input})
        loc = store.get_location(v["location_id"])
        return {
            "id": v["id"], "status": v["status"], "visit_date": v["visit_date"].isoformat(),
            "consultant_name": v["consultant_name"], "standards_version": v["standards_version"],
            "location": loc_out(loc), "zones": zones, "checklist": checklist,
            "evidence": [u.model_dump() for u in units], "probes": probes,
            "probe_budget": {"used": len(probes), "max": 8},
            "reviews": reviews_out(visit_id),
            "findings": [finding_out(f, by_id) for f in findings],
            "validation": last_validation(visit_id),
            "sign_blockers": sign_blockers(findings) if v["status"] == "draft" else [],
            "disputes": store.list_disputes(visit_id),
        }

    def loc_out(loc: dict) -> dict:
        return {"id": loc["id"], "name": loc["name"], "address": loc["address"], "brand": loc["brand"],
                "google_place_id": loc["google_place_id"]}

    def llm_http_error(err: LLMError) -> HTTPException:
        if err.kind == "not_recorded":
            return HTTPException(409, NOT_RECORDED_COPY)
        if err.kind == "limit":
            return HTTPException(429, err.message)
        return HTTPException(502, f"AI step failed ({err.kind}). {err.message}".strip())

    # ---- routes ------------------------------------------------------------

    @app.get("/api/config")
    def config():
        return {"demo_mode": settings.demo_mode, "has_google_key": bool(settings.google_maps_api_key),
                "synthetic_available": (settings.fixtures_dir / "places" / "details_synthetic.json").exists()}

    @app.get("/api/locations")
    def locations():
        return [loc_out(l) for l in store.list_locations()]

    @app.post("/api/visits")
    def create_visit(body: VisitIn, bg: BackgroundTasks):
        if store.get_location(body.location_id) is None:
            raise HTTPException(404, "Location not found")
        if not body.consultant_name.strip():
            raise HTTPException(422, "Consultant name is required")
        vid = store.create_visit(body.location_id, body.consultant_name.strip(),
                                 body.visit_date or date.today(), registry.version)
        bg.add_task(run_previsit, vid, ctx)
        return {"visit_id": vid}

    @app.get("/api/visits/{visit_id}")
    def get_visit(visit_id: int):
        return visit_out(visit_id)

    @app.put("/api/visits/{visit_id}/checklist/{standard_id}")
    def put_checklist(visit_id: int, standard_id: str, body: ChecklistIn):
        v = visit_or_404(visit_id)
        require_status(v, "in_progress", action="change the checklist")
        try:
            unit = apply_checklist(ctx, visit_id, standard_id, body.answer, body.zone)
        except KeyError:
            raise HTTPException(404, "Standard not found")
        return {"evidence": unit.model_dump()}

    @app.post("/api/visits/{visit_id}/notes")
    async def post_note(visit_id: int, body: NoteIn):
        v = visit_or_404(visit_id)
        require_status(v, "in_progress", action="add notes")
        if body.zone not in registry.zones:
            raise HTTPException(422, "Unknown zone")
        if not body.text.strip():
            raise HTTPException(422, "Note is empty")
        try:
            result = await process_note(visit_id, body.zone, body.text.strip(), body.kind, ctx, retry_ids=body.retry_ids)
        except ValueError as err:
            raise HTTPException(422, str(err))
        if result.get("ai_error_kind") == "not_recorded":
            return JSONResponse(status_code=409, content={
                "detail": NOT_RECORDED_COPY, "evidence": [e if isinstance(e, dict) else e.model_dump() for e in result["evidence"]]})
        return {"evidence": [e if isinstance(e, dict) else e.model_dump() for e in result["evidence"]],
                "probe": result.get("probe"), "ai_error": result.get("ai_error")}

    @app.post("/api/probes/{probe_id}/answer")
    def answer_probe(probe_id: int, body: ProbeAnswerIn):
        p = store.get_probe(probe_id)
        if p is None:
            raise HTTPException(404, "Question not found")
        v = visit_or_404(p["visit_id"])
        require_status(v, "in_progress", action="answer questions")
        try:
            unit = apply_probe_answer(ctx, probe_id, body.answer)
        except Conflict as err:
            raise HTTPException(409, str(err))
        except ValueError as err:
            raise HTTPException(422, str(err))
        return {"probe": store.get_probe(probe_id), "evidence": unit.model_dump() if unit else None}

    @app.post("/api/visits/{visit_id}/end")
    async def end_visit(visit_id: int):
        v = visit_or_404(visit_id)
        if v["status"] == "assessing":
            raise HTTPException(409, "Assessment is already running.")
        if v["status"] != "in_progress":
            return visit_out(visit_id)  # idempotent
        try:
            result = await run_assess(visit_id, ctx)
        except LLMError as err:
            raise llm_http_error(err)
        if isinstance(result, dict) and result.get("error"):
            kind = result.get("error_kind") or ("not_recorded" if NOT_RECORDED_COPY in str(result["error"]) else "api")
            raise llm_http_error(LLMError(kind, str(result["error"])))
        try:
            await run_link(visit_id, ctx, confirmed_only=False)
        except LLMError as err:  # links are context only; never block the audit
            store.log_event(visit_id, "link_failed", {"error": err.kind, "message": err.message})
        return visit_out(visit_id)

    @app.post("/api/findings/{finding_id}/decision")
    def decide(finding_id: int, body: DecisionIn):
        f = finding_or_404(finding_id)
        v = visit_or_404(f["visit_id"])
        require_status(v, "draft", action="change decisions")
        reason = (body.reason or "").strip() or None
        if body.decision in ("edited", "rejected") and not reason:
            raise HTTPException(422, "A reason is required when editing or rejecting a finding.")
        if body.decision == "confirmed" and f["status"] == "needs_clarification":
            raise HTTPException(422, "This finding rests on hedged evidence only. Edit it with a severity and the "
                                     "reason you are sure, or reject it.")
        if body.decision == "edited" and body.severity_final is None:
            raise HTTPException(422, "Choose the corrected severity.")
        sev = body.severity_final if body.decision == "edited" else f["severity_proposed"]
        store.decide_finding(finding_id, body.decision, sev, reason, bulk=False)
        store.log_event(f["visit_id"], "decision", {"who": v["consultant_name"], "decision": body.decision, "severity_final": sev,
                                                    "reason": reason, "bulk": False,
                                                    "proposed": f["severity_proposed"], "status": f["status"]},
                        finding_id=finding_id)
        units = {u.id: u for u in store.list_evidence(f["visit_id"])}
        return finding_out(store.get_finding(finding_id), units)

    @app.post("/api/visits/{visit_id}/bulk-confirm")
    def bulk_confirm(visit_id: int, body: BulkIn):
        v = visit_or_404(visit_id)
        require_status(v, "draft", action="confirm findings")
        units = {u.id: u for u in store.list_evidence(visit_id)}
        found = {f["id"]: f for f in store.list_findings(visit_id)}
        bad = [i for i in body.finding_ids if i not in found or not finding_out(found[i], units)["bulk_eligible"]]
        if bad:
            raise HTTPException(409, f"Findings {bad} need an individual decision (only undecided, supported, low/medium findings can be bulk-confirmed).")
        for i in body.finding_ids:
            f = found[i]
            store.decide_finding(i, "confirmed", f["severity_proposed"], None, bulk=True)
            store.log_event(visit_id, "decision", {"who": v["consultant_name"], "decision": "confirmed", "severity_final": f["severity_proposed"],
                                                   "reason": None, "bulk": True}, finding_id=i)
        return visit_out(visit_id)

    @app.post("/api/visits/{visit_id}/sign")
    async def sign(visit_id: int, body: SignIn):
        v = visit_or_404(visit_id)
        require_status(v, "draft", action="sign")
        if not body.consultant_name.strip():
            raise HTTPException(422, "Consultant name is required to sign.")
        try:
            await sign_off(visit_id, body.consultant_name.strip(), ctx)
        except Conflict as err:
            raise HTTPException(409, str(err))
        except LLMError as err:
            raise llm_http_error(err)
        await archive_report(visit_id)
        return visit_out(visit_id)

    async def archive_report(visit_id: int) -> None:
        """Keep a copy of the released report on GitHub. A failure never undoes the release."""
        if settings.demo_mode:  # a replayed sample with no keys is not a real audit
            store.log_event(visit_id, "report_archived", {
                "saved": False, "error": "demo mode: recorded sample visits are not saved to GitHub"})
            return
        released_at = datetime.now(timezone.utc).isoformat()
        report = {**build_report(visit_id), "released_at": released_at}
        try:
            out = await save_report(report, report_filename(report, visit_id, released_at), settings)
            store.log_event(visit_id, "report_archived", {"saved": True, **out})
        except ArchiveError as err:
            store.log_event(visit_id, "report_archived", {"saved": False, "error": err.reason})

    def archive_status(visit_id: int) -> dict | None:
        events = [e for e in store.list_events(visit_id) if e["kind"] == "report_archived"]
        return events[-1]["payload"] if events else None

    @app.get("/api/visits/{visit_id}/report")
    def report(visit_id: int):
        v = visit_or_404(visit_id)
        require_status(v, "released", action="view the franchisee report")
        return {**build_report(visit_id), "archive": archive_status(visit_id)}

    @app.get("/api/archive")
    async def archive_list():
        try:
            return {"repo": settings.github_repo, "branch": settings.github_reports_branch,
                    "reports": await list_reports(settings)}
        except ArchiveError as err:
            raise HTTPException(502, err.reason)

    @app.get("/api/archive/{name}")
    async def archive_get(name: str):
        try:
            return await get_report(name, settings)
        except ArchiveError as err:
            raise HTTPException(404 if err.reason in ("report not found", "invalid report file name") else 502, err.reason)

    def build_report(visit_id: int) -> dict:
        out = visit_out(visit_id)
        fs = out["findings"]
        actions = [f for f in fs if f["consultant_decision"] in ("confirmed", "edited")
                   and f["status"] not in ("observation", "not_assessed")]
        sev_rank = lambda f: -SEVERITY_ORDER.index(f["severity_final"] or f["severity_proposed"] or "low")
        actions.sort(key=lambda f: (sev_rank(f), (f["deadline"] or {}).get("due") or "9999"))
        observations = [f for f in fs if f["status"] == "observation" and f["consultant_decision"] in ("confirmed", "edited")]
        not_assessed = [f for f in fs if f["status"] == "not_assessed"]
        summary = {s: sum(1 for f in actions if (f["severity_final"] or f["severity_proposed"]) == s)
                   for s in ("critical", "high", "medium", "low")}
        summary.update({"observations": len(observations), "not_assessed": len(not_assessed)})
        return {"location": out["location"], "visit_date": out["visit_date"], "consultant_name": out["consultant_name"],
                "standards_version": out["standards_version"], "summary": summary, "actions": actions,
                "observations": observations, "not_assessed": not_assessed, "reviews": out["reviews"],
                "disputes": out["disputes"]}

    @app.post("/api/findings/{finding_id}/dispute")
    def dispute(finding_id: int, body: DisputeIn):
        f = finding_or_404(finding_id)
        v = visit_or_404(f["visit_id"])
        require_status(v, "released", action="dispute a finding")
        if not body.text.strip():
            raise HTTPException(422, "Please describe what you dispute.")
        store.add_dispute(finding_id, body.text.strip())
        store.log_event(f["visit_id"], "dispute", {"text": body.text.strip()}, finding_id=finding_id)
        return {"ok": True}

    @app.get("/api/findings/{finding_id}/trail")
    def trail(finding_id: int, audience: Literal["consultant", "franchisee"] = "consultant"):
        f = finding_or_404(finding_id)
        vid = f["visit_id"]
        franchisee = audience == "franchisee"
        if franchisee:
            # The franchisee sees only what the consultant released, never internal drafting steps.
            require_status(visit_or_404(vid), "released", action="view why a finding was made")
            if f["consultant_decision"] not in ("confirmed", "edited") and f["status"] != "not_assessed":
                raise HTTPException(404, "Finding not found")
        units = {u.id: u for u in store.list_evidence(vid)}
        cited = [e["evidence_id"] for e in f["evidence"]]
        probes = [p for p in store.list_probes(vid)
                  if p["evidence_id"] in cited or f"PR-{p['n']}" in cited
                  or (f["standard_id"] and p["standard_id"] == f["standard_id"])]
        s = registry.get(f["standard_id"])
        events = [{"kind": e["kind"], "created_at": e["created_at"], "payload": e["payload"],
                   "finding_id": e["finding_id"]} for e in store.list_events(vid, finding_id=finding_id)
                  if not franchisee or e["finding_id"] == finding_id]
        links = [l for l in reviews_out(vid).get("links", []) if l["finding_id"] == finding_id]
        return {"finding": finding_out(f, units), "standard": std_out(s) if s else None,
                "evidence_units": [units[i].model_dump() for i in cited if i in units], "probes": probes,
                "events": events, "links": links,
                "disputes": [d for d in store.list_disputes(vid) if d["finding_id"] == finding_id]}

    @app.post("/api/demo/sample-visit")
    async def sample_visit(body: SampleIn | None = None):
        try:
            from .demo import load_sample_visit
        except ImportError:
            raise HTTPException(501, "Sample visit not available in this build.")
        run_ctx = ctx
        if body and body.synthetic_reviews:
            run_ctx = replace(ctx, settings=replace(settings, synthetic_reviews=True))
        vid = await load_sample_visit(run_ctx)
        return {"visit_id": vid}

    static_dir = ROOT / "static"
    if static_dir.exists():
        @app.middleware("http")
        async def revalidate_page_files(request, call_next):
            # Browsers must check for new page code on every load (ETag keeps it cheap),
            # so a deploy is visible without a hard refresh.
            response = await call_next(request)
            if request.url.path == "/" or request.url.path.startswith("/static/"):
                response.headers["Cache-Control"] = "no-cache"
            return response

        app.mount("/static", StaticFiles(directory=static_dir), name="static")

        @app.get("/")
        def index():
            return FileResponse(Path(static_dir) / "index.html")

    return app
