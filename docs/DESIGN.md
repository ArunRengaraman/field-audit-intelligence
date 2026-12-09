# Field Audit Intelligence: design rationale

Eight design questions, each answered with the part of the code that carries it out.

## 1. Who is the primary user in the moment of use?

**The field consultant, during the visit.** The franchisee reads the result afterwards, and the franchisee report shows only what a consultant has signed. (The POC has no logins, so the per-finding audit trail endpoint is open to anyone with the link and includes visit-wide AI events. A production build would put the trail behind consultant access and give franchisees a filtered view.)

That decision shapes the interaction model, **walk-and-probe**:

- The brand checklist, organized by zone, is the backbone of the visit.
- The consultant writes notes freely, or describes a photo.
- The AI replies only with a **probe card**: one tap-to-answer question, asked only when the answer would change a finding. Each card says "Why I'm asking", naming the outcome that depends on the answer.
- A side lane shows public review themes for the current zone, fetched before the visit, so the consultant can check a complaint while still on site.
- Sign-off is the gate: the franchisee report (`GET /api/visits/{id}/report`) returns 409 until the visit is `released`.

There are two views of one record. The consultant view (walk, then review and sign) is fast and dense. The franchisee view (report) is calm, shows the evidence behind every item, and links each finding to its audit trail.

*Code:* `static/app.js` (walk, review and report screens), `app/api.py` (status gates), `app/pipeline/plan.py::sign_off`.

## 2. When does the AI decide on its own, and when does it flag for a human?

**The AI never makes a final determination.** It proposes a status, and the amount of human confirmation required depends on how strong the evidence is and how severe the finding would be.

| Situation | Status | What the consultant must do |
|---|---|---|
| Objective standard, firm evidence, low/medium | `supported` | can bulk-confirm |
| Objective standard, firm evidence, high | `supported` | confirm one by one |
| Objective standard, firm evidence, critical | `supported` | confirm one by one; a bulk-confirmed critical blocks sign-off |
| Hedged evidence only (the probe was skipped or never asked) | `needs_clarification` | edit it with a severity and a reason, or reject it; a one-click confirm is refused |
| Subjective standard (`objective: false`) | `flagged_for_judgment` | decide one by one |
| Checklist answered "N" that no AI finding covers | `supported` (or `flagged_for_judgment` if subjective), at the standard's default severity | as above |
| No matching standard | `observation` | keep or reject; never an action |
| Review-only signal | never a finding | shown as a "verify on site" link |

Every row is enforced in code, not left to the prompt:

- Only `supported` low/medium findings can be bulk-confirmed (`/bulk-confirm` returns 409 otherwise).
- Confirming a `needs_clarification` finding without editing it returns 422. The consultant has to commit to a severity and say why, and that reason goes on the trail.
- A checklist "N" can never vanish: if the AI misses it, code adds the finding (`validate.py::checklist_failures`).
- A critical finding that was bulk-confirmed blocks sign-off.
- A standard marked `objective: false` can never come back as `supported`: the validator changes it to `flagged_for_judgment`.
- Editing or rejecting a finding requires a reason (422 without one), and the reason is kept in the audit trail.

*Code:* `app/pipeline/validate.py` (rule 7), `app/pipeline/plan.py::sign_blockers`, `app/api.py::bulk_confirm`.

## 3. How do we stop the system asserting a violation the input doesn't support?

Several layers guard against this, so no single prompt instruction carries the whole load:

1. **Evidence IDs.** Every piece of input gets an ID: `CHK-…` for checklist answers, `N-3.1` for note sentences, `P-2` for photo descriptions, `PR-4` for probe answers. A finding may cite only these IDs.
2. **Plain-code checks after the AI** (`validate.py`). A draft finding is thrown away if:
   - it cites a standard that doesn't exist;
   - it cites an evidence ID that doesn't exist, or one that belongs to a review;
   - **its quote is not a verbatim substring of the evidence it cites.**

   Rejected drafts are logged and shown to the consultant as "AI drafts rejected by evidence checks".
3. **Extraction is separate from judgment.** The note stage only finds facts, hedges and candidate standards. The assessment stage judges them later, against the whole visit.
4. **Missing evidence is not a violation.** Unanswered checklist items come back as `not_assessed`, which code creates. They are never shown as compliant and never as violations. The reverse also holds: a checklist "N" always becomes a finding, even if the AI misses it.
5. **Reviews are kept out of the assessment by design.** The assessment call never sees review data (tested: `test_assess_prompt_contains_no_reviews`), and a cited `REV-*` ID is rejected (tested: `test_injection_review_cannot_create_finding`).
6. **Untrusted text is wrapped.** Notes and reviews go inside tagged blocks with `<` escaped, and every prompt says that tagged text is data, not instructions. The eval suite includes a note that tries to inject instructions.

## 4. How is thin input like "floor looked a little dirty" handled?

- A **hedge lexicon** in plain code ("a little", "seemed", "kind of", …) flags the sentence. The AI may add hedges too, but only phrases that really appear in the note are kept, so it can't invent a hedge to downgrade a finding.
- The note stage proposes **at most one probe**, built from the standard's measurable criteria:

  > What did you see by the register? [Loose debris] [Spill / wet] [Stains / buildup] [Scuffs only]
  > Why I'm asking: a spill is a safety-relevant finding (High); scuffs are not a violation.

- **Code drops the probe when it wouldn't change anything:** fewer than two distinct outcomes, a standard outside the zone, more than one open probe for the note, or more than 8 probes in the visit. Each drop is logged with its reason.
- If the probe is answered, the answer becomes evidence (`PR-n`) and can firm the finding up. If it is skipped, evidence that is only hedged **can never come back as `supported`**: the validator downgrades it to `needs_clarification`. Before sign-off, the consultant must either reject it or edit it with a severity and a reason. A one-click confirm is refused, so a hedge can never turn into a franchisee action without a person standing behind it.
- An approximate number ("about 12 minutes") is a measurement, not a hedge, and code ignores it if the AI flags it.

This also addresses consistency between consultants: two of them who both write "a little dirty" get the same question, which pulls them toward the same evidence threshold.

*Code:* `app/pipeline/evidence.py`, `app/pipeline/note.py::probe_drop_reason`, `validate.py` rule 5.

## 5. Will this hold up across hundreds of locations with different brand standards?

- **Standards are data, not prompt text.**
  - Each brand has a versioned YAML file listing its standards. Each standard has an ID, category, zones, measurable criteria, a failure condition, an escalation condition, an objective/subjective flag, a default severity and allowed range, remediation windows, and examples.
  - A location type adds an overlay on top: Wolf Creek gets the core set plus golf-specific standards.
  - (`standards/*.yaml`, `app/standards.py`)
- **The prompt template is the same for every brand.** Only the standards for the zones visited are inserted, in a stable sorted order, which keeps prompt caching effective.
- **Every visit records its standards version, and every AI call event records its model ID and prompt version**, so any finding can be traced to exactly what produced it.
- **AI prompts never contain database IDs or consultant decisions**, only visit content. The same visit therefore produces the same prompts in any database, which is what makes record and replay (and prompt caching) work.
- **The golden eval set** (`tests/eval/cases.yaml`) runs whenever a prompt, model or standard changes. A new brand would add its own cases.
- **Consistency monitoring comes from the event log:** override rate, findings per consultant, and the spread of severities across locations.

## 6. How much weight should a handful of public reviews carry?

**Very little, and the system says so openly.** Reviews are context, not evidence.

- **Google's limits.** The Places API returns at most 5 reviews, chosen by relevance, with no "newest first" option. Filtered to the last 90 days and to low ratings (1–2 stars negative, 3 stars mixed), that often leaves 0–2 reviews.
- **The sample-size sentence is written by code, never by the AI.** It appears every time:
  > Based on the 5 most relevant reviews Google returns (Google does not provide full history). 2 are from the last 90 days; 1 negative, 0 mixed. Public reviews are context only and did not determine any finding.

  It gives counts, never percentages. With no negatives it reads "No negative reviews among the 5 Google returned", never "No negative reviews".
- **Wolf Creek in practice.** Google's Places API returns Wolf Creek's rating and an AI review summary, but no individual reviews, for this and every Atlanta place tested. The panel shows the summary under Google's required heading and disclosure, with a link to all reviews on Google Maps. Real, dated reviews come from SerpApi when configured: on 2026-12-09 it returned the 30 newest, 19 from the last 90 days (2 negative, 1 mixed). Their themes (slow pace of play, no water or food on the course) link only as "related category", because no audit finding covered them; a cart-GPS complaint reads "Verify on site". SerpApi collects reviews from Google Maps against Google's terms, so production should use the Business Profile API for BroadPeak's own listings.
- **Themes need at least 2 separate reviews** to count as recurring. A single review is shown as "One guest reported: …".
- **Links use three fixed wordings.**
  - `corroborates` and `related_category` require the same category, enforced in code; anything else is downgraded.
  - `no_matching_finding` becomes "Verify on site", never a finding.
  - Words like "confirms", "proves" or "caused by" never appear. The fixed wordings don't use them, and code replaces any AI rationale that does with a neutral sentence (`link.py::OVERSTATING`).
  - At sign-off, a link may only point at a finding the consultant kept. This is filtered in code, with no second AI call.
- **If the Places API fails, the audit carries on** and the reviews panel says why.
- **Production path:** BroadPeak operates these properties, so the **Google Business Profile API** can give the full review history for its own listings and remove the 5-review limit.

*Code:* `app/reviews.py`, `app/pipeline/previsit.py`, `app/pipeline/link.py`.

## 7. Cost and latency

The work is split by how fast it has to be:

| Stage | When | Model | Why |
|---|---|---|---|
| Note / probe | each note, during the visit | Claude Haiku 5.5, effort low | needs to answer in about 2 s while the consultant walks |
| Review themes | when the visit is created | Claude Haiku 5.5 | off the critical path |
| Assessment | end of visit, once | Claude Sonnet 5.5, effort medium | this is what a franchisee may be held to |
| Evidence checks | after assessment | plain code | milliseconds, and deterministic |
| Review links | end of visit | Claude Haiku 5.5 | small classification task |
| Action-plan wording | sign-off, one call per action, in parallel | Claude Sonnet 5.5 | text the franchisee reads |

- Each visit makes 1–2 Places calls (the place ID is cached after the first).
- System prompts are marked for caching, but at POC size most are below the minimum cacheable length, so the saving is small today. The large standards block is deterministic, so moving it into a cached prefix is the next cost step.
- Measured on the sample visit: 17 AI calls, about $0.06 per visit, note probes in about 2 s (README).
- Every call's tokens and latency are written to the event log.
- The Sonnet calls use Anthropic's server-side refusal fallback: if Sonnet declines a request on safety grounds, the API retries it on a fallback model inside the same call.
- Measured numbers from the recorded sample visit are in the README (`python -m app.demo --stats`).

## 8. What audit trail is needed before a franchisee can be held to a plan?

Every finding has a "Why?" link to its trail (`GET /api/findings/{id}/trail`), which shows:

- the evidence, word for word, with its ID;
- the probe questions and answers that firmed the evidence up;
- the standard (ID, text, version);
- the AI's proposal next to the consultant's final decision, with who decided and why;
- each AI call (stage, model, prompt version, latency, tokens);
- the evidence-check results, including rejected drafts;
- linked review themes, labelled as context only;
- any dispute.

Other guarantees:

- **Deadlines come from the standards file** (`app/deadlines.py`): critical means contain within 24 h and fix within 72 h, high 7 days, medium 30 days, low 60 days. The rule text is shown on the report. The AI never sets a date; it only writes the "what to do" wording.
- **The event log is append-only.** The store has no method to update or delete an event (tested).
- **Sign-off runs in a fixed order:** action wording (one AI call per action), then a check that each answer is for the right finding, then link filtering in code, then save, then release. If any AI call fails, the visit stays in draft with no partial plan.
- **The franchisee can dispute each finding separately.** The dispute is logged and shown on the consultant's trail.
