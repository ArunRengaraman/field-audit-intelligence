# API contract (front end ↔ FastAPI)

All JSON. Errors: HTTP status + `{"detail": "<message>"}`. 409 = not allowed in current state (show `detail` to the user). 502 = AI call failed (show `detail`, offer retry). 422 = bad input.

## Shapes

```jsonc
// Location
{"id": 1, "name": "Wolf Creek Golf Club", "address": "3000 Union Rd SW, Atlanta, GA 30331", "brand": "broadpeak-golf-sample", "google_place_id": "ChIJ…" | null}

// Standard (as sent to the UI)
{"id": "GLF-CLN-03", "category": "cleanliness", "title": "Guest-facing floors clean and hazard-free",
 "requirement": "…", "objective": true, "default_severity": "medium", "zones": ["pro_shop","clubhouse"]}

// EvidenceUnit
{"id": "N-3.1", "type": "checklist|note|photo|probe", "text": "…", "zone": "pro_shop", "hedges": ["a little"]}

// Probe
{"id": 4, "evidence_id": "N-3.1", "standard_id": "GLF-CLN-03", "question": "What did you see by the register?",
 "options": [{"answer": "spill_wet", "outcome": "High: slip hazard"}, …], "why": "A spill is a safety finding; scuffs are not a violation.",
 "answer": null | "spill_wet", "status": "open|answered|skipped"}

// Finding
{"id": 12, "status": "supported|needs_clarification|flagged_for_judgment|observation|not_assessed",
 "standard_id": "GLF-SAF-01" | null, "standard_title": "…" | null, "category": "safety" | null, "zones": ["cart_barn"],
 "severity_proposed": "high" | null, "severity_final": "high" | null,
 "evidence": [{"evidence_id": "N-1.1", "quote": "annual tag expired Aug 2025", "unit_text": "Cart barn extinguisher annual tag expired Aug 2025."}],
 "reasoning": "…", "verify_on_site": false,
 "consultant_decision": null | "confirmed|edited|rejected", "decision_reason": null | "…",
 "deadline": null | {"due": "2026-12-15", "contain_by": null | "2026-12-09", "rule": "GLF-SAF-01 high → 7 days from visit date"},
 "action_text": null | {"what_to_do": "…", "why_it_matters": "…"},
 "bulk_eligible": true,          // supported AND severity low/medium AND undecided
 "needs_individual_confirm": false  // severity critical
}

// Reviews block
{"available": true, "synthetic": false, "fetched_at": "2026-12-08T…Z",
 "statement": "<exact sample statement copy>",   // or the unavailable copy when available=false
 "n_returned": 5, "n_recent": 2, "n_negative": 1, "n_mixed": 0,
 "google_maps_uri": "https://maps.google.com/?cid=…",
 "rating": 4.0, "user_rating_count": 382,
 "summary": {"text": "People say…", "disclosure": "Summarized with Gemini",   // Google's AI review summary, display only; null if none
             "reviews_uri": "https://www.google.com/maps/…", "flag_uri": "https://www.google.com/local/content/rap/report?…"},
 "reviews": [{"id": "REV-1", "rating": 2, "text": "…", "publish_time": "2026-10-03T…Z", "author": "Jane D.", "author_uri": "…", "recent": true, "bucket": "negative|mixed|other"}],
 "themes": [{"index": 0, "theme": "Slow check-in at the pro shop", "review_ids": ["REV-1","REV-3"], "category": "operating_procedures", "recurring": true}],
 "links": [{"theme_index": 0, "link_type": "corroborates|related_category|no_matching_finding", "finding_id": 12 | null, "wording": "<fixed link copy>", "rationale": "…"}]
}
```

## Endpoints

| Method & path | Body | Returns |
|---|---|---|
| `GET /api/locations` | | `[Location]` |
| `POST /api/visits` | `{location_id, consultant_name, visit_date?: "YYYY-MM-DD"}` | `{visit_id}` (pre-visit review fetch runs in background; poll `GET /api/visits/{id}` until `reviews.available` is not null) |
| `GET /api/visits/{id}` | | `Visit` (below) |
| `PUT /api/visits/{id}/checklist/{standard_id}` | `{answer: "Y"|"N"|"NA", zone?: string}` (zone the answer was given in; ignored unless the standard covers it, default its first zone) | `{evidence: EvidenceUnit}` |
| `POST /api/visits/{id}/notes` | `{zone, text, kind: "note"|"photo"}` | `{evidence: [EvidenceUnit], probe: Probe|null, ai_error: string|null}`; 409 in demo mode for unrecorded text (evidence is still saved) |
| `POST /api/probes/{id}/answer` | `{answer: string|null}` (null = skip) | `{probe: Probe, evidence: EvidenceUnit|null}` |
| `POST /api/visits/{id}/end` | | `Visit` (status `draft`); 502 on AI failure (status back to `in_progress`) |
| `POST /api/findings/{id}/decision` | `{decision, severity_final?, reason?}` | `Finding`; 422 if reason missing for edited/rejected |
| `POST /api/visits/{id}/bulk-confirm` | `{finding_ids: [int]}` | `Visit`; 409 if any id not bulk-eligible |
| `POST /api/visits/{id}/sign` | `{consultant_name}` | `Visit` (status `released`); 409 with reason if blocked |
| `GET /api/visits/{id}/report` | | `Report` (below) plus `archive`: `{saved, path, url}` or `{saved: false, error}`; 409 unless released |
| `GET /api/archive` | | `{repo, branch, reports: [{name}]}`: reports saved on GitHub, newest first; 502 if GitHub fails |
| `GET /api/archive/{name}` | | the saved `Report` JSON (with `released_at`, reviewer names removed); 404 if missing |
| `POST /api/findings/{id}/dispute` | `{text}` | `{ok: true}`; 409 unless released |
| `GET /api/findings/{id}/trail` | | `Trail` (below) |
| `POST /api/demo/sample-visit` | `{synthetic_reviews?: bool}` | `{visit_id}` |
| `GET /api/config` | | `{demo_mode: bool, has_google_key: bool, synthetic_available: bool}` |

```jsonc
// Visit
{"id": 7, "status": "in_progress|assessing|draft|signed|released", "visit_date": "2026-12-08", "consultant_name": "…",
 "standards_version": "2026.12-sample.1", "location": Location,
 "zones": [{"key": "pro_shop", "label": "Pro shop", "standards": [Standard], "has_input": true}],
 "checklist": {"GLF-CLN-03": "N"},
 "evidence": [EvidenceUnit], "probes": [Probe],
 "probe_budget": {"used": 3, "max": 8},
 "reviews": ReviewsBlock | {"available": null},   // null while fetching
 "findings": [Finding],                           // empty until end
 "validation": {"rejected": [{"reason": "quote not found in evidence", "standard_id": "…"}], "adjustments": ["…"]},
 "sign_blockers": ["2 findings still need a decision"],   // empty list = can sign
 "disputes": [{"finding_id": 12, "text": "…", "created_at": "…"}]}

// Report (franchisee)
{"location": Location, "visit_date": "…", "consultant_name": "…", "standards_version": "…",
 "summary": {"critical": 0, "high": 1, "medium": 2, "low": 1, "observations": 2, "not_assessed": 5},
 "actions": [Finding],        // confirmed/edited only, with deadline + action_text, sorted by severity desc then due date
 "observations": [Finding],   // status observation, consultant confirmed (kept)
 "not_assessed": [Finding],
 "reviews": ReviewsBlock}

// Trail
{"finding": Finding, "standard": Standard | null, "evidence_units": [EvidenceUnit], "probes": [Probe],
 "events": [{"kind": "llm_call|validation|decision|release|dispute|…", "created_at": "…", "payload": {…}}],
 "links": [Link], "disputes": [...]}
```
