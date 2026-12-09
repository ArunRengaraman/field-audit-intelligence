# Field Audit Intelligence

An AI assistant for franchise field audits. A consultant walks a property zone by zone, answering a checklist and adding notes and photo descriptions. The AI asks a follow-up question when a note is unclear, drafts findings that quote the consultant's own evidence, and, after the consultant signs off, produces a corrective action plan for the franchisee with deadlines. Recent Google reviews are shown alongside as context.

**Live demo:** https://field-audit-intelligence.onrender.com (the free host sleeps when idle, so the first load can take about a minute)

The example location is Wolf Creek Golf Club in Atlanta. The brand standards in `standards/` are a sample set, not BroadPeak's real standards.

## Run it locally

Requires Python 3.12.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m app
```

Open http://localhost:8000 and click **Load sample visit**. Without API keys the app replays a recorded visit, so it costs nothing.

To use it live, copy `.env.example` to `.env` and fill in the keys:

| Key | Used for |
|---|---|
| `ANTHROPIC_API_KEY` | The AI (Claude) |
| `GOOGLE_MAPS_API_KEY` | Finding the place, its rating and review summary (Places API (New)) |
| `SERPAPI_API_KEY` | Optional: recent individual Google reviews, through SerpApi |
| `GITHUB_TOKEN` | Optional: saves released reports to the `reports` branch |

## How it works

1. **Walk.** The consultant records checklist answers, notes and photo descriptions per zone. Vague notes get a short AI follow-up question.
2. **Review & sign.** The AI drafts findings with a severity. Each one must quote the consultant's evidence, and code checks every quote. The consultant confirms, edits or rejects each finding.
3. **Franchisee report.** Confirmed findings become an action plan with due dates set by fixed rules (critical: contain in 24 h, fix in 72 h; high: 7 days; medium: 30; low: 60).

Public reviews from the last 90 days are summarised into themes and linked to findings only as context. They never decide a finding.

Built with FastAPI, SQLite and plain JavaScript, using Claude Haiku 5.5 and Sonnet 5.5.

![Runtime architecture: the browser app calls a FastAPI service that runs the audit pipeline, calls Claude through one LLM gateway, looks up Google Places and SerpApi, stores visits in SQLite and saves released reports to GitHub](docs/architecture.svg)

## Deploy

`render.yaml` is a Render Blueprint: in Render, choose **New → Blueprint**, pick this repository and enter the keys. Released reports are saved to the `reports` branch, so they survive restarts.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

API reference: [docs/API.md](docs/API.md)
