# Field Audit Intelligence

An AI agent that sits inside a franchise field audit. A consultant walks a property (the example is Wolf Creek Golf Club in Atlanta). The AI asks only the questions that would change a finding, drafts findings that must quote the consultant's own evidence, shows recent public Google reviews as clearly labelled context, and, once the consultant signs off, produces a corrective action plan for the franchisee with rule-based deadlines.

- **Design rationale** (who it's for, when the AI decides vs. flags, reviews, cost, audit trail): [docs/DESIGN.md](docs/DESIGN.md)
- **HTTP API:** [docs/API.md](docs/API.md)

> The brand standards in `standards/` are a **sample set**, not BroadPeak's real standards.

## Quick start (no API keys needed)

Requires Python 3.12.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt   # needs anthropic>=2.18; a venv avoids clashes with other packages
python -m app
```

Open http://localhost:8000 and click **Load sample visit**. Demo mode replays recorded AI and Google responses, so it costs nothing. Text you type yourself needs live mode.

## Live mode

```bash
cp .env.example .env    # then fill in ANTHROPIC_API_KEY and GOOGLE_MAPS_API_KEY
python -m app
```

The Google key needs **Places API (New)** enabled. `DEMO_MODE` defaults to off when `ANTHROPIC_API_KEY` is set.

**About Wolf Creek's reviews.** Google's Places API (New) returns Wolf Creek's rating (4.0 from 382 ratings) and an AI review summary, but no individual reviews. The app shows both, with a link to all reviews on Google Maps. For the real, dated reviews that the 90-day filter, negative-review themes and links need, set `SERPAPI_API_KEY`: the app then fetches the newest reviews through [SerpApi](https://serpapi.com/google-maps-reviews-api) (at most 2 searches per visit, cached for 6 hours) and labels them "collected via SerpApi". SerpApi collects them from Google Maps, which Google's terms do not allow, so for production use the Google Business Profile API for BroadPeak's own listings. The recorded sample visit includes real SerpApi reviews from 2026-12-09. An opt-in synthetic review file (`fixtures/places/details_synthetic.json`, badged "synthetic") is still available.

## Deploy (Render)

`render.yaml` is a Render Blueprint. In Render: **New → Blueprint**, pick this repository, and enter `ANTHROPIC_API_KEY`, `GOOGLE_MAPS_API_KEY` and (optional, for real reviews) `SERPAPI_API_KEY` when asked. The hosted app is set up for a public link:

- `REPLAY_FIRST=1`: the sample visit replays its recordings and costs nothing; only text a visitor types reaches the live AI.
- `DAILY_AI_CALL_LIMIT=200`: once a day's live calls are used up, the app says so (HTTP 429) instead of spending more. At about $0.003 per call, that caps AI spend near $0.60 a day.
- Notes are limited to 2,000 characters.
- On the free plan, the service sleeps when idle (the first visit takes about a minute to wake), and its SQLite data resets on each restart.
- **Released reports are kept on GitHub.** With `GITHUB_TOKEN` set (a fine-grained token for this repository with *Contents: read and write*), each released franchisee report is committed as JSON to `reports/` on the `reports` branch. Render deploys only from `main`, so saving never restarts the app. **Past reports** (`#/reports`) lists and opens them after any restart. The repository is public, so saved copies drop reviewer names. Visits still in progress are not saved.

## Demo walkthrough

1. **Load sample visit.** The pre-visit brief shows the zones to cover and what Wolf Creek's recent Google reviews say, with the sample size stated.
2. **Walk.** Open the *Pro shop* zone. The note "Floor looked a little dirty near the register" produced a **probe card**: one question, with "Why I'm asking" naming the outcome that depends on the answer. The restroom note's probe was skipped on purpose.
3. Add your own note (live mode) or press **End visit**.
4. **Review & sign.** Findings are grouped by status: *flagged for judgment*, *supported*, *needs clarification*, *observation*, *not assessed*. Each shows the consultant's own words with the quoted part highlighted. Confirm, edit or reject them; edits and rejections need a reason. Anything the evidence checks threw out is listed too.
5. **Sign & release.** This writes the action-plan wording, applies the deadline rules and releases the report.
6. **Franchisee report.** For each finding: evidence, standard, what to do, due date and the rule behind it, a Dispute button, and a **Why?** link to the full audit trail.

## How it works

```
Browser (vanilla JS, mobile-first)
   │  REST/JSON
FastAPI app
   ├── standards/      brand standards (versioned YAML; core + golf overlay)
   ├── pipeline/
   │     ├── previsit.py   Places lookup → 90-day filter → review themes   [Haiku 5.5]
   │     ├── note.py       split note → match standards → probe?          [Haiku 5.5]
   │     ├── assess.py     all evidence → draft findings (no reviews)     [Sonnet 5.5]
   │     ├── validate.py   evidence checks in plain code: quotes, IDs, hedges, severity range
   │     ├── link.py       review themes ↔ findings (same category only)  [Haiku 5.5]
   │     └── plan.py       sign-off gate + action-plan wording            [Sonnet 5.5]
   ├── deadlines.py    deadlines from the standard's rules (never from the AI)
   ├── llm.py          Anthropic client + record/replay + event logging
   ├── places.py       Google Places API (New)
   └── store.py        SQLite, append-only event log
```

## Cost and latency (measured)

From the recorded sample visit (`python -m app.demo --stats`):

<!-- STATS -->
Measured on 2026-12-09 by recording the sample visit live (`python -m app.demo --record`; prices are list prices per million tokens, as set in `app/demo.py`).

| Stage | Model | Calls | Median latency | Cost |
|---|---|---|---|---|
| themes | claude-haiku-5-5 | 1 | 6.0 s | $0.0003 |
| note | claude-haiku-5-5 | 7 | 1.4 s | $0.0027 |
| assess | claude-sonnet-5-5 | 1 | 7.6 s | $0.0268 |
| link | claude-haiku-5-5 | 1 | 3.9 s | $0.0005 |
| plan | claude-sonnet-5-5 | 7 | 2.9 s | $0.0282 |
| **Total** | | **17** | | **$0.058** |

- Note probes answer in about 2 s, the target while the consultant is walking.
- The 7 action-plan calls run in parallel, so sign-off takes about as long as one call.
- Eval: 14 of 15 golden cases pass live. The failure is kept as a known issue (`consistency_consultant_b`): with the same facts as case a, the assessment asked for a guest count the standard does not require.
<!-- /STATS -->

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest                    # unit, API and stage tests + eval cases (replayed)
python -m pytest tests/eval --live  # re-run the 15 golden eval cases live and re-record them
```

## Known limitations

- **Google's Places API returns no individual reviews for Wolf Creek** (at most 5 when it does). Real reviews come from SerpApi when configured, and the sample size and source are stated every time. In production, use the Google Business Profile API for BroadPeak's own listings.
- **The standards are a sample set.** Real brand standards would go in as new YAML files plus their own eval cases.
- **No authentication or roles.** The consultant's name is typed in.
- **Disputes are recorded, not resolved.** There is no dispute workflow.
- **Photos are written descriptions,** as the brief allows.
- **Retrying a note after an AI failure saves its evidence again** under a new note number.
