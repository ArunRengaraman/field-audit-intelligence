// Field Audit Intelligence — single-page front end (vanilla JS, no build step).
// Routes: #/  #/walk/{id}  #/review/{id}  #/report/{id}  #/trail/{findingId}  #/why/{findingId}  #/reports  #/reports/{file}
// Every piece of server text goes through esc() before it touches innerHTML.

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;', '`': '&#96;' };

/** Escape any value for safe use in HTML text and quoted attributes. */
export function esc(value) {
  if (value === null || value === undefined) return '';
  return String(value).replace(/[&<>"'`]/g, (c) => ESC_MAP[c]);
}

/** Only http(s) URLs are allowed into href attributes; anything else becomes "#". */
export function safeUrl(url) {
  if (typeof url !== 'string') return '#';
  const trimmed = url.trim();
  return /^https?:\/\//i.test(trimmed) ? esc(trimmed) : '#';
}

/** Probe answer keys ("spill_wet") → button labels ("spill wet"). */
export function labelize(answer) {
  return String(answer ?? '').replace(/_/g, ' ');
}

export const STATUS_ORDER = ['flagged_for_judgment', 'supported', 'needs_clarification', 'observation', 'not_assessed'];

export const STATUS_LABEL = {
  flagged_for_judgment: 'Flagged for your judgment',
  supported: 'Supported by evidence',
  needs_clarification: 'Needs clarification',
  observation: 'Observations (not scored)',
  not_assessed: 'Not assessed',
};

export const STATUS_HINT = {
  flagged_for_judgment: 'The AI could not decide; these need a consultant call.',
  supported: 'Evidence directly supports a breach of the standard.',
  needs_clarification: 'Evidence is thin or hedged and the question budget ran out or was skipped.',
  observation: 'Noted, but not scored against the location.',
  not_assessed: 'No evidence was captured for these standards.',
};

export const SEVERITIES = ['low', 'medium', 'high', 'critical'];

// Fallback only: the server sends the fixed link wording; this mirrors the fixed copy.
const LINK_WORDING = {
  corroborates: 'Customers have mentioned something similar.',
  related_category: 'Customers raised a related concern in this category.',
  no_matching_finding: 'Raised by customers but not found in this audit. Verify on site.',
};

const SINGLE_REVIEW_PREFIX = 'One guest reported: ';

function humanize(key) {
  const s = labelize(key);
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function plural(n, one, many) {
  return `${n} ${n === 1 ? one : (many || one + 's')}`;
}

function fmtDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toISOString().slice(0, 10);
}

function fmtDateTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toISOString().replace('T', ' ').slice(0, 19) + 'Z';
}

function severityOf(f) {
  return f.severity_final || f.severity_proposed || null;
}

function sevChip(sev) {
  if (!sev) return '<span class="chip chip-none">No severity</span>';
  return `<span class="chip sev sev-${esc(sev)}">${esc(humanize(sev))}</span>`;
}

function evId(id) {
  return `<code class="eid">${esc(id)}</code>`;
}

/**
 * Render unit_text with the quote highlighted. Both halves are escaped; the match
 * is located on the raw text (exact first, then case-insensitive).
 */
export function highlightQuote(unitText, quote) {
  const text = String(unitText ?? '');
  const q = String(quote ?? '');
  if (!q) return esc(text);
  let idx = text.indexOf(q);
  if (idx < 0) idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx < 0) {
    // Quote not found in the unit text: show both, quote highlighted on its own.
    return `${esc(text)} <span class="quote-fallback">(quoted: <mark>${esc(q)}</mark>)</span>`;
  }
  return esc(text.slice(0, idx)) + '<mark>' + esc(text.slice(idx, idx + q.length)) + '</mark>' + esc(text.slice(idx + q.length));
}

export function themeText(theme) {
  const t = String(theme.theme ?? '');
  const single = !theme.recurring && (theme.review_ids || []).length <= 1;
  if (single && !t.startsWith(SINGLE_REVIEW_PREFIX)) return SINGLE_REVIEW_PREFIX + t;
  return t;
}

export function synthBadge() {
  return '<span class="badge-synthetic" role="note">SYNTHETIC REVIEWS</span>';
}

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

export class ApiError extends Error {
  constructor(status, detail) {
    super(detail || `Request failed (${status})`);
    this.status = status;
    this.detail = detail || `Request failed (${status})`;
  }
}

function detailText(detail) {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map((d) => (d && d.msg) || JSON.stringify(d)).join('; ');
  if (detail && typeof detail === 'object') return JSON.stringify(detail);
  return '';
}

export async function api(path, { method = 'GET', body } = {}) {
  const opts = { method, headers: { Accept: 'application/json' } };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new ApiError(0, 'Network error — is the server running?');
  }
  let data = null;
  const text = await res.text();
  if (text) {
    try { data = JSON.parse(text); } catch { data = null; }
  }
  if (!res.ok) {
    throw new ApiError(res.status, detailText(data && data.detail) || `${res.status} ${res.statusText}`);
  }
  return data;
}

// ---------------------------------------------------------------------------
// Reviews (shared by walk, setup brief, review screen and report)
// ---------------------------------------------------------------------------

function renderCitedReview(r) {
  const stars = Number.isFinite(Number(r.rating)) ? `${Number(r.rating)}★` : '';
  const bucket = r.bucket && r.bucket !== 'other' ? `<span class="chip chip-${esc(r.bucket)}">${esc(r.bucket)}</span>` : '';
  const author = safeUrl(r.author_uri) !== '#'
    ? `<a href="${safeUrl(r.author_uri)}" target="_blank" rel="noopener noreferrer">${esc(r.author || 'Google user')}</a>`
    : esc(r.author || 'Google user');
  return `<li class="cited-review">
    <div class="cited-meta">${evId(r.id)} <span class="rating">${esc(stars)}</span> ${bucket} ${r.recent ? '<span class="chip">last 90 days</span>' : ''}</div>
    <blockquote>${r.text && r.text.trim() ? esc(r.text) : '<span class="muted">(star rating only, no written review)</span>'}</blockquote>
    <div class="attribution">— ${author}${r.publish_time ? `, ${esc(fmtDate(r.publish_time))}` : ''}</div>
  </li>`;
}

function renderTheme(theme, rv, opts) {
  const links = (rv.links || []).filter((l) => l.theme_index === theme.index);
  const reviewsById = new Map((rv.reviews || []).map((r) => [r.id, r]));
  const cited = (theme.review_ids || []).map((id) => reviewsById.get(id)).filter(Boolean);
  const count = (theme.review_ids || []).length;
  const linkHtml = links.map((l) => {
    const wording = l.wording || LINK_WORDING[l.link_type] || '';
    const route = opts.trail === undefined ? 'trail' : opts.trail;  // 'why' on the franchisee report; null in saved copies
    const findingLink = l.finding_id === null || l.finding_id === undefined ? ''
      : route ? ` <a href="#/${route}/${encodeURIComponent(l.finding_id)}">Related finding #${esc(l.finding_id)}</a>`
        : ` Related finding #${esc(l.finding_id)}`;
    return `<li class="link link-${esc(l.link_type)}">${esc(wording)}${findingLink}</li>`;
  }).join('');
  return `<li class="theme">
    <div class="theme-head">
      <span class="theme-text">${esc(themeText(theme))}</span>
      <span class="theme-meta">${theme.category ? `<span class="chip">${esc(humanize(theme.category))}</span>` : ''}
      <span class="muted small">${esc(plural(count, 'review'))}${theme.recurring ? ' · recurring' : ''} · ${(theme.review_ids || []).map(evId).join(' ')}</span></span>
    </div>
    ${linkHtml ? `<ul class="links">${linkHtml}</ul>` : ''}
    ${opts.showReviews !== false && cited.length ? `<ul class="cited">${cited.map(renderCitedReview).join('')}</ul>` : ''}
  </li>`;
}

/**
 * Render a reviews block.
 * opts.categories: Set of categories to filter themes by (null = all themes).
 */
/** Google's rating plus its AI review summary, shown as Google provides it (display only, never evidence). */
export function renderGoogleSummary(rv) {
  let html = '';
  if (rv.rating != null) {
    const n = rv.user_rating_count;
    html += `<p class="small"><strong>${esc(Number(rv.rating).toFixed(1))} ★</strong> on Google${n != null ? ` from ${esc(plural(n, 'rating'))}` : ''}</p>`;
  }
  const s = rv.summary;
  if (s && s.text) {
    html += `<section class="review-summary" aria-label="Review summary">
      <h3 class="review-summary-title">Review summary</h3>
      <p>${esc(s.text)}</p>
      <p class="small muted">${esc(s.disclosure || 'Summarized with Gemini')} · context only, not evidence</p>
      <p class="small">${s.reviews_uri ? `<a href="${safeUrl(s.reviews_uri)}" target="_blank" rel="noopener noreferrer">Read all reviews on Google Maps</a>` : ''}${s.flag_uri ? ` · <a href="${safeUrl(s.flag_uri)}" target="_blank" rel="noopener noreferrer">Report this summary</a>` : ''}</p>
    </section>`;
  } else if (rv.google_maps_uri && !rv.n_returned) {
    html += `<p class="small"><a href="${safeUrl(rv.google_maps_uri)}" target="_blank" rel="noopener noreferrer">Read reviews on Google Maps</a></p>`;
  }
  return html;
}

/** Every review fetched for this visit, newest first, in a collapsible list (themes show only the ones they cite). */
export function renderAllReviews(rv, opts = {}) {
  const all = Array.isArray(rv.reviews) ? rv.reviews.slice() : [];
  if (!all.length || opts.showReviews === false) return '';
  all.sort((a, b) => String(b.publish_time || '').localeCompare(String(a.publish_time || '')));
  const recent = all.filter((r) => r.recent).length;
  return `<details class="all-reviews">
    <summary>All ${esc(plural(all.length, 'review'))} fetched (${esc(String(recent))} from the last 90 days)</summary>
    <ul class="cited">${all.map(renderCitedReview).join('')}</ul>
  </details>`;
}

export function renderReviewsBody(rv, opts = {}) {
  if (!rv || rv.available === null || rv.available === undefined) {
    return '<p class="muted">Fetching public reviews… (this does not block the visit)</p>';
  }
  let html = '';
  if (rv.synthetic) html += `<p>${synthBadge()} <span class="small muted">These reviews are fabricated for the demo and are clearly labelled.</span></p>`;
  html += `<p class="statement">${esc(rv.statement)}</p>`;
  if (rv.available === false) return html;
  if (rv.review_source_error) html += `<p class="small muted">Recent individual reviews could not be fetched (${esc(rv.review_source_error)}).</p>`;
  html += renderGoogleSummary(rv);
  const all = Array.isArray(rv.themes) ? rv.themes : [];
  const themes = opts.categories ? all.filter((t) => opts.categories.has(t.category)) : all;
  if (themes.length) {
    html += `<ul class="themes">${themes.map((t) => renderTheme(t, rv, opts)).join('')}</ul>`;
  } else if (opts.categories && all.length) {
    html += `<p class="muted small">No review themes relate to this zone's standards (${esc(plural(all.length, 'theme'))} elsewhere).</p>`;
  } else {
    html += '<p class="muted small">No review themes.</p>';
  }
  html += renderAllReviews(rv, opts);
  const via = rv.review_source === 'serpapi' ? ' · collected via SerpApi' : '';
  if (rv.google_maps_uri) {
    html += `<p class="small attribution-line"><a href="${safeUrl(rv.google_maps_uri)}" target="_blank" rel="noopener noreferrer">Reviews from Google</a>${via}${rv.fetched_at ? ` · fetched ${esc(fmtDateTime(rv.fetched_at))}` : ''}</p>`;
  } else {
    html += `<p class="small attribution-line">Reviews from Google${via}</p>`;
  }
  return html;
}

// ---------------------------------------------------------------------------
// Setup (S1)
// ---------------------------------------------------------------------------

export function renderSetup(locations, config, ui = {}) {
  const locs = Array.isArray(locations) ? locations : [];
  const locHtml = locs.length
    ? locs.map((l, i) => `<label class="loc-card">
        <input type="radio" name="location_id" value="${esc(l.id)}" ${i === 0 ? 'checked' : ''}>
        <span>
          <span class="loc-name">${esc(l.name)}</span><br><span class="small muted">${esc(l.address)}</span>
          <span class="loc-meta"><span class="chip chip-zone">${esc(l.brand)}</span>${l.google_place_id ? '<span class="chip chip-status">Google place linked</span>' : '<span class="chip">Google place not yet linked</span>'}</span>
        </span>
      </label>`).join('')
    : '<p class="muted">No locations available.</p>';
  const today = new Date().toISOString().slice(0, 10);
  return `<section class="screen setup">
    <header class="page-head">
      <div>
        <div class="eyebrow">Brand standards audit</div>
        <h1>Start a visit</h1>
        <p class="subtitle">Walk the site zone by zone. The AI asks follow-up questions as you go, drafts findings at the end, and nothing reaches the franchisee until you sign.</p>
      </div>
    </header>
    <div class="setup-grid">
      <form data-form="start" class="card">
        <div class="card-head"><h2>Visit details</h2></div>
        <fieldset>
          <legend>Location</legend>
          ${locHtml}
        </fieldset>
        <div class="field-row">
          <div class="field">
            <label for="consultant-name">Consultant name</label>
            <input id="consultant-name" name="consultant_name" required autocomplete="name" placeholder="e.g. Dana Lee" value="${esc(ui.name || '')}">
          </div>
          <div class="field">
            <label for="visit-date">Visit date</label>
            <input id="visit-date" name="visit_date" type="date" value="${esc(today)}">
          </div>
        </div>
        <p class="small muted">Last audit: none on record. The pre-visit brief (zones to cover and public review themes) opens beside the walk.</p>
        ${ui.startError ? `<p class="error" role="alert">${esc(ui.startError)}</p>` : ''}
        <button type="submit" class="btn btn-primary btn-lg" ${ui.busy || !locs.length ? 'disabled' : ''}>Start visit</button>
      </form>
      <div class="setup-side">
        <div class="card sample-card">
          <h2>Try the sample visit</h2>
          <p class="small">Wolf Creek Golf Club with a scripted walk already in progress. End the visit, review the AI drafts and sign off.</p>
          ${config && config.synthetic_available ? `<div class="field-inline">
            <input type="checkbox" id="synthetic" ${ui.synthetic ? 'checked' : ''}>
            <label for="synthetic" class="small">Use synthetic reviews (labelled)</label>
          </div>` : ''}
          ${ui.sampleError ? `<p class="error" role="alert">${esc(ui.sampleError)}</p>` : ''}
          <button type="button" class="btn" data-act="sample" ${ui.busy ? 'disabled' : ''}>${ui.busy === 'sample' ? 'Loading…' : 'Load sample visit'}</button>
        </div>
        <div class="card">
          <h2>How a visit works</h2>
          <ol class="steps">
            <li><strong>Walk</strong><span>Answer the checklist and add notes or photo descriptions per zone. Vague notes get a quick AI follow-up.</span></li>
            <li><strong>Review &amp; sign</strong><span>The AI drafts findings that cite your evidence. You confirm, edit or reject each one.</span></li>
            <li><strong>Franchisee report</strong><span>A corrective action plan with deadlines, saved to GitHub. <a href="#/reports">Past reports</a></span></li>
          </ol>
        </div>
      </div>
    </div>
  </section>`;
}

// ---------------------------------------------------------------------------
// Walk (S2)
// ---------------------------------------------------------------------------

function noteKey(evidenceId) {
  // "N-3.1" → "N-3"; other IDs are their own key.
  const s = String(evidenceId ?? '');
  const dot = s.indexOf('.');
  return dot > 0 ? s.slice(0, dot) : s;
}

function probeZone(probe, evidenceById) {
  const ev = evidenceById.get(probe.evidence_id);
  return ev ? ev.zone : null;
}

/** Open probes for a zone, at most one per note (the oldest). */
export function openProbesForZone(visit, zoneKey) {
  const evidenceById = new Map((visit.evidence || []).map((e) => [e.id, e]));
  const seen = new Set();
  const out = [];
  for (const p of visit.probes || []) {
    if (p.status !== 'open') continue;
    if (probeZone(p, evidenceById) !== zoneKey) continue;
    const k = noteKey(p.evidence_id);
    if (seen.has(k)) continue;
    seen.add(k);
    out.push(p);
  }
  return out;
}

function zoneCategories(zone) {
  return new Set((zone && zone.standards ? zone.standards : []).map((s) => s.category).filter(Boolean));
}

function renderProbeCard(p, ui) {
  const busy = ui.busy === `probe-${p.id}`;
  const err = ui.probeErr && ui.probeErr[p.id];
  return `<div class="probe-card" role="group" aria-labelledby="probe-q-${esc(p.id)}">
    <div class="probe-label small">Question about ${evId(p.evidence_id)}${p.standard_id ? ` · ${evId(p.standard_id)}` : ''}</div>
    <p class="probe-q" id="probe-q-${esc(p.id)}">${esc(p.question)}</p>
    <div class="probe-options">
      ${(p.options || []).map((o) => `<button type="button" class="btn btn-option" data-act="answer" data-probe="${esc(p.id)}" data-answer="${esc(o.answer)}" ${busy ? 'disabled' : ''}>${esc(labelize(o.answer))}</button>`).join('')}
    </div>
    <p class="probe-why small"><strong>Why I'm asking:</strong> ${esc(p.why)}</p>
    ${err ? `<p class="error small" role="alert">${esc(err)}</p>` : ''}
    <div class="probe-foot"><button type="button" class="btn btn-ghost" data-act="skip" data-probe="${esc(p.id)}" ${busy ? 'disabled' : ''}>Skip</button></div>
  </div>`;
}

function renderChecklistRow(std, answer, ui) {
  const busy = ui.busy === `chk-${std.id}`;
  const btn = (val) => `<button type="button" class="btn btn-yn ${answer === val ? 'is-on' : ''} yn-${val.toLowerCase()}" aria-pressed="${answer === val}" data-act="check" data-std="${esc(std.id)}" data-val="${val}" ${busy ? 'disabled' : ''} aria-label="${esc(std.title)}: ${val === 'NA' ? 'not applicable' : val === 'Y' ? 'yes' : 'no'}">${val}</button>`;
  return `<li class="check-row">
    <div class="check-text">
      <span class="check-title">${esc(std.title)}</span>
      <span class="small muted">${evId(std.id)}${std.objective === false ? ' · subjective' : ''}</span>
      ${std.requirement ? `<details class="small"><summary>Requirement</summary><p>${esc(std.requirement)}</p></details>` : ''}
    </div>
    <div class="yn" role="group" aria-label="Answer for ${esc(std.title)}">${btn('Y')}${btn('N')}${btn('NA')}</div>
  </li>`;
}

function renderEvidenceList(units) {
  if (!units.length) return '<p class="muted small">Nothing captured in this zone yet.</p>';
  return `<ul class="evidence-list">${units.map((u) => `<li>
      ${evId(u.id)} <span class="small muted">${esc(u.type)}</span>
      <span class="ev-text">${esc(u.text)}</span>
      ${(u.hedges || []).length ? `<span class="small hedges">hedged: ${u.hedges.map((h) => `“${esc(h)}”`).join(', ')}</span>` : ''}
    </li>`).join('')}</ul>`;
}

function renderNoteMsg(msg) {
  if (!msg) return '';
  const saved = msg.ids && msg.ids.length ? `<p class="small">Saved as ${msg.ids.map(evId).join(' ')}</p>` : '';
  if (msg.type === 'ai') {
    return `<div class="banner banner-warn" role="alert">
      ${saved}
      <p>${/ai unavailable/i.test(String(msg.text)) ? '' : '<strong>AI unavailable for this note.</strong> '}${esc(msg.text)} Your note is saved.</p>
      <button type="button" class="btn" data-act="retry-note">Retry</button>
    </div>`;
  }
  if (msg.type === 'conflict') {
    return `<div class="banner banner-warn" role="alert">${saved}<p>${esc(msg.text)}</p></div>`;
  }
  if (msg.type === 'error') {
    return `<div class="banner banner-error" role="alert"><p>${esc(msg.text)}</p></div>`;
  }
  if (msg.type === 'saved') {
    return `<div class="banner banner-ok" role="status">${saved}${msg.probe ? '' : '<p class="small muted">No follow-up question needed.</p>'}</div>`;
  }
  return '';
}

export function renderWalkBrief(visit) {
  const zones = visit.zones || [];
  return `<p class="small"><strong>Zones to cover:</strong> ${zones.map((z) => esc(z.label)).join(', ') || '—'}</p>
    <p class="small"><strong>Last audit:</strong> none on record (POC)</p>
    <h3 class="h-small">Public reviews</h3>
    ${renderReviewsBody(visit.reviews, { categories: null, showReviews: false })}`;
}

export function renderWalk(visit, ui) {
  const zones = visit.zones || [];
  const zone = zones.find((z) => z.key === ui.zone) || zones[0] || null;
  const evidence = visit.evidence || [];
  const evidenceById = new Map(evidence.map((e) => [e.id, e]));
  const budget = visit.probe_budget || { used: 0, max: 0 };
  const editable = visit.status === 'in_progress';
  const loc = visit.location || {};

  const tabs = zones.map((z) => {
    const open = openProbesForZone(visit, z.key).length;
    const selected = zone && z.key === zone.key;
    return `<button type="button" role="tab" class="zone-tab ${selected ? 'is-active' : ''}" aria-selected="${selected}" data-act="zone" data-zone="${esc(z.key)}">
      <span class="zone-name">${esc(z.label)}</span>${open ? `<span class="dot" aria-label="${open} open questions">${open}</span>` : ''}${z.has_input ? '<span class="tick" aria-label="has input">✓</span>' : ''}
    </button>`;
  }).join('');

  let zoneHtml = '<p class="muted">This visit has no zones.</p>';
  if (zone) {
    const probes = openProbesForZone(visit, zone.key);
    const zoneUnits = evidence.filter((e) => e.zone === zone.key);
    const closed = (visit.probes || []).filter((p) => p.status !== 'open' && probeZone(p, evidenceById) === zone.key);
    const draft = (ui.drafts && ui.drafts[zone.key]) || '';
    const cats = zoneCategories(zone);
    zoneHtml = `
      <h2 class="zone-title">${esc(zone.label)}</h2>
      ${probes.length ? `<section class="open-probes" aria-label="Open questions">
        <h3 class="h-small">Open questions (${probes.length})</h3>
        ${probes.map((p) => renderProbeCard(p, ui)).join('')}
      </section>` : ''}
      <section aria-label="Checklist">
        <h3 class="h-small">Checklist</h3>
        ${(zone.standards || []).length
          ? `<ul class="checklist">${zone.standards.map((s) => renderChecklistRow(s, (visit.checklist || {})[s.id], ui)).join('')}</ul>`
          : '<p class="muted small">No standards in this zone.</p>'}
      </section>
      <section aria-label="Notes">
        <h3 class="h-small">Notes</h3>
        ${editable ? `<form data-form="note" class="note-form">
          <div class="toggle" role="radiogroup" aria-label="Input type">
            <label><input type="radio" name="kind" value="note" ${ui.kind !== 'photo' ? 'checked' : ''}> Note</label>
            <label><input type="radio" name="kind" value="photo" ${ui.kind === 'photo' ? 'checked' : ''}> Photo description</label>
          </div>
          <label for="note-text" class="sr-only">${ui.kind === 'photo' ? 'Describe the photo' : 'Note'}</label>
          <textarea id="note-text" name="text" rows="3" placeholder="${ui.kind === 'photo' ? 'Describe what the photo shows…' : 'What did you see? (Enter to save, Shift+Enter for a new line)'}" ${ui.busy === 'note' ? 'disabled' : ''}>${esc(draft)}</textarea>
          <div class="note-actions"><button type="submit" class="btn btn-primary" ${ui.busy === 'note' ? 'disabled' : ''}>${ui.busy === 'note' ? 'Saving…' : 'Add'}</button></div>
        </form>` : '<p class="small muted">The visit has ended; notes are read-only.</p>'}
        <div id="note-msg">${ui.noteMsg && ui.noteMsg.zone === zone.key ? renderNoteMsg(ui.noteMsg) : ''}</div>
        <h4 class="h-small">Evidence captured here</h4>
        ${renderEvidenceList(zoneUnits)}
        ${closed.length ? `<h4 class="h-small">Answered questions</h4><ul class="closed-probes small">${closed.map((p) => `<li>${evId(p.evidence_id)} ${esc(p.question)} → <strong>${p.status === 'skipped' ? 'skipped' : esc(labelize(p.answer))}</strong></li>`).join('')}</ul>` : ''}
      </section>
      `;
  }
  const lane = zone ? `<details class="review-lane" id="review-lane" ${ui.laneOpen === false ? '' : 'open'}>
        <summary>Customers say <span class="muted small">· context only</span>${visit.reviews && visit.reviews.synthetic ? ` ${synthBadge()}` : ''}</summary>
        <div id="lane-body">${renderReviewsBody(visit.reviews, { categories: zoneCategories(zone) })}</div>
      </details>` : '';

  const anyInput = zones.some((z) => z.has_input);
  const covered = zones.filter((z) => z.has_input).length;
  const endBtn = editable
    ? `<button type="button" class="btn btn-primary btn-lg" data-act="end" ${ui.busy === 'end' ? 'disabled' : ''}>${ui.busy === 'end' ? 'Assessing… (this can take a minute)' : (ui.endMsg ? 'Retry end visit' : 'End visit &amp; draft findings')}</button>`
    : `<a class="btn btn-primary btn-lg" href="#/review/${encodeURIComponent(visit.id)}">Go to review</a>`;
  return `<section class="screen walk">
    ${visitNav(visit.id, 'walk')}
    <header class="page-head">
      <div>
        <div class="eyebrow">Visit #${esc(visit.id)}</div>
        <h1>${esc(loc.name)}</h1>
        <div class="page-meta"><span>${esc(visit.visit_date)}</span><span class="sep">•</span><span>${esc(visit.consultant_name || '')}</span><span class="chip chip-status">${esc(humanize(visit.status || ''))}</span></div>
      </div>
      <div class="page-actions">${endBtn}</div>
    </header>
    ${ui.endMsg ? `<div class="banner banner-error" role="alert"><p>${esc(ui.endMsg)}</p></div>` : ''}
    <div class="walk-grid">
      <nav class="zone-tabs" role="tablist" aria-label="Zones">
        <div class="h-small">Zones</div>
        ${tabs}
        <div class="zone-progress small muted">${esc(covered)} of ${esc(zones.length)} zones covered
          <div class="progress" aria-hidden="true"><span style="width:${zones.length ? Math.round((covered / zones.length) * 100) : 0}%"></span></div>
        </div>
      </nav>
      <div class="zone">${zoneHtml}</div>
      <aside class="walk-side" aria-label="Visit context">
        <div class="budget-card">
          <div class="h-small">AI follow-up questions</div>
          <div><span class="num budget">${esc(budget.used)}</span> <span class="muted">of ${esc(budget.max)} used</span></div>
          <div class="progress" aria-hidden="true"><span style="width:${budget.max ? Math.round((budget.used / budget.max) * 100) : 0}%;background:var(--navy-600)"></span></div>
        </div>
        <details class="brief" id="brief" ${anyInput ? '' : 'open'}>
          <summary>Pre-visit brief</summary>
          <div id="brief-body">${renderWalkBrief(visit)}</div>
        </details>
        ${lane}
      </aside>
    </div>
  </section>`;
}

function visitNav(visitId, current) {
  const id = encodeURIComponent(visitId);
  const item = (key, n, label) => `<li><a class="step" href="#/${key}/${id}"${key === current ? ' aria-current="page"' : ''}><span class="step-num">${n}</span>${label}</a></li>`;
  return `<nav class="visit-nav no-print" aria-label="Visit steps"><ol class="stepper">${item('walk', 1, 'Walk')}${item('review', 2, 'Review &amp; sign')}${item('report', 3, 'Franchisee report')}</ol></nav>`;
}

// ---------------------------------------------------------------------------
// Review & sign-off (S3)
// ---------------------------------------------------------------------------

function renderEvidenceQuotes(evidence) {
  if (!evidence || !evidence.length) return '<p class="muted small">No evidence cited.</p>';
  return `<ul class="quotes">${evidence.map((e) => `<li>${evId(e.evidence_id)} <span class="unit">${highlightQuote(e.unit_text, e.quote)}</span></li>`).join('')}</ul>`;
}

function findingTitle(f) {
  if (!f.standard_id) return '<span class="std-title">No matching standard</span>';
  return `${evId(f.standard_id)} <span class="std-title">${esc(f.standard_title || '')}</span>`;
}

function decisionBadge(f) {
  if (!f.consultant_decision) return '';
  const sevChange = f.consultant_decision === 'edited' && f.severity_final ? ` → ${esc(humanize(f.severity_final))}` : '';
  return `<p class="decision decision-${esc(f.consultant_decision)}"><strong>${esc(humanize(f.consultant_decision))}</strong>${sevChange}${f.decision_reason ? ` — ${esc(f.decision_reason)}` : ''}</p>`;
}

function renderFindingActions(f, ui, editable) {
  if (!editable) return '';
  const mode = ui.open && ui.open[f.id];
  const err = ui.errors && ui.errors[f.id];
  const busy = ui.busy === `f-${f.id}`;
  // Severity only makes sense against a standard; not-assessed items have nothing to grade.
  const canEdit = f.status !== 'not_assessed' && !!f.standard_id;
  if (f.consultant_decision && mode !== 'change' && mode !== 'edit' && mode !== 'reject') {
    return `<div class="actions"><button type="button" class="btn btn-ghost" data-act="change" data-id="${esc(f.id)}">Change decision</button></div>`;
  }
  let form = '';
  if (mode === 'edit') {
    const cur = severityOf(f) || 'medium';
    form = `<form data-form="edit" data-id="${esc(f.id)}" class="decision-form">
      <div class="field"><label for="sev-${esc(f.id)}">Severity</label>
        <select id="sev-${esc(f.id)}" name="severity">${SEVERITIES.map((s) => `<option value="${s}" ${s === cur ? 'selected' : ''}>${humanize(s)}</option>`).join('')}</select></div>
      <div class="field"><label for="reason-e-${esc(f.id)}">Reason (required)</label>
        <textarea id="reason-e-${esc(f.id)}" name="reason" rows="2" required></textarea></div>
      <button type="submit" class="btn btn-primary" ${busy ? 'disabled' : ''}>Save edit</button>
      <button type="button" class="btn btn-ghost" data-act="cancel" data-id="${esc(f.id)}">Cancel</button>
    </form>`;
  } else if (mode === 'reject') {
    form = `<form data-form="reject" data-id="${esc(f.id)}" class="decision-form">
      <div class="field"><label for="reason-r-${esc(f.id)}">Reason for rejecting (required)</label>
        <textarea id="reason-r-${esc(f.id)}" name="reason" rows="2" required></textarea></div>
      <button type="submit" class="btn btn-danger" ${busy ? 'disabled' : ''}>Reject finding</button>
      <button type="button" class="btn btn-ghost" data-act="cancel" data-id="${esc(f.id)}">Cancel</button>
    </form>`;
  }
  const confirmLabel = f.needs_individual_confirm ? 'Confirm individually' : (f.status === 'observation' ? 'Keep as observation' : f.status === 'not_assessed' ? 'Acknowledge' : 'Confirm');
  const confirmBtn = f.status === 'needs_clarification'
    ? `<button type="button" class="btn btn-primary" data-act="edit" data-id="${esc(f.id)}" aria-expanded="${mode === 'edit'}">Confirm with reason</button>`
    : `<button type="button" class="btn btn-primary" data-act="confirm" data-id="${esc(f.id)}" ${busy ? 'disabled' : ''}>${confirmLabel}</button>`;
  return `<div class="actions">
      ${confirmBtn}
      ${canEdit && f.status !== 'needs_clarification' ? `<button type="button" class="btn" data-act="edit" data-id="${esc(f.id)}" aria-expanded="${mode === 'edit'}">Edit</button>` : ''}
      <button type="button" class="btn" data-act="reject" data-id="${esc(f.id)}" aria-expanded="${mode === 'reject'}">Reject</button>
      ${f.consultant_decision ? `<button type="button" class="btn btn-ghost" data-act="cancel" data-id="${esc(f.id)}">Keep current decision</button>` : ''}
    </div>
    ${form}
    ${err ? `<p class="error small" role="alert">${esc(err)}</p>` : ''}`;
}

export function renderFindingCard(f, ui = {}, { editable = false, compact = false, showWhy = true } = {}) {
  const sev = severityOf(f);
  return `<article class="finding sev-border-${esc(sev || 'none')}" id="finding-${esc(f.id)}">
    <header class="finding-head">
      <div class="finding-title">${findingTitle(f)}</div>
      <div class="finding-chips">
        ${f.status !== 'observation' && f.status !== 'not_assessed' ? sevChip(sev) : ''}
        ${f.needs_individual_confirm ? '<span class="chip chip-critical-note">Confirm individually</span>' : ''}
        ${f.category ? `<span class="chip">${esc(humanize(f.category))}</span>` : ''}
        ${(f.zones || []).map((z) => `<span class="chip chip-zone">${esc(humanize(z))}</span>`).join('')}
        ${f.verify_on_site ? '<span class="chip chip-verify">Verify on site</span>' : ''}
      </div>
    </header>
    ${compact ? '' : renderEvidenceQuotes(f.evidence)}
    ${f.reasoning && !compact ? `<p class="reasoning small"><strong>AI reasoning:</strong> ${esc(f.reasoning)}</p>` : ''}
    ${f.severity_proposed && f.severity_final && f.severity_final !== f.severity_proposed ? `<p class="small muted">AI proposed ${esc(f.severity_proposed)}; consultant set ${esc(f.severity_final)}.</p>` : ''}
    ${decisionBadge(f)}
    ${renderFindingActions(f, ui, editable)}
    ${showWhy ? `<p class="small why-link"><a href="#/trail/${encodeURIComponent(f.id)}">Why? Audit trail</a></p>` : ''}
  </article>`;
}

export function groupFindings(findings) {
  const groups = new Map(STATUS_ORDER.map((s) => [s, []]));
  for (const f of findings || []) {
    if (!groups.has(f.status)) groups.set(f.status, []);
    groups.get(f.status).push(f);
  }
  return groups;
}

export function renderReview(visit, ui = {}) {
  const status = visit.status;
  const findings = visit.findings || [];
  const editable = status === 'draft';
  const head = `${visitNav(visit.id, 'review')}
    <header class="page-head">
      <div>
        <div class="eyebrow">Visit #${esc(visit.id)} · ${esc((visit.location || {}).name)}</div>
        <h1>Review &amp; sign-off</h1>
        <div class="page-meta"><span>${esc(visit.visit_date)}</span><span class="sep">•</span><span>Standards ${esc(visit.standards_version)}</span><span class="chip chip-status">${esc(humanize(status || ''))}</span></div>
      </div>
    </header>`;

  if (status === 'in_progress' || status === 'assessing') {
    return `<section class="screen review">${head}
      <p class="banner banner-info">${status === 'assessing' ? 'The AI is assessing this visit. Refresh in a moment.' : 'This visit is still in progress. End the visit on the walk screen to draft findings.'}</p>
      <a class="btn" href="#/walk/${encodeURIComponent(visit.id)}">Back to walk</a></section>`;
  }

  const validation = visit.validation || { rejected: [], adjustments: [] };
  const rejected = validation.rejected || [];
  const adjustments = validation.adjustments || [];
  const bulkIds = findings.filter((f) => f.bulk_eligible).map((f) => f.id);
  const blockers = visit.sign_blockers || [];
  const groups = groupFindings(findings);

  const groupHtml = findings.length
    ? [...groups.entries()].filter(([, list]) => list.length).map(([st, list]) => `<section class="status-group status-${esc(st)}">
        <h2>${esc(STATUS_LABEL[st] || humanize(st))} <span class="count">${list.length}</span></h2>
        <p class="small muted">${esc(STATUS_HINT[st] || '')}</p>
        ${list.map((f) => renderFindingCard(f, ui, { editable })).join('')}
      </section>`).join('')
    : '<p class="muted">No findings were drafted for this visit.</p>';

  const valHtml = `<details class="validation card">
      <summary>AI drafts rejected by evidence checks: <strong>${rejected.length}</strong>${adjustments.length ? ` · ${esc(plural(adjustments.length, 'adjustment'))}` : ''}</summary>
      ${rejected.length ? `<ul class="small">${rejected.map((r) => `<li>${r.standard_id ? evId(r.standard_id) + ' ' : ''}${esc(r.reason || (typeof r === 'string' ? r : ''))}</li>`).join('')}</ul>` : '<p class="small muted">None rejected.</p>'}
      ${adjustments.length ? `<h3 class="h-small">Adjustments</h3><ul class="small">${adjustments.map((a) => `<li>${esc(typeof a === 'string' ? a : JSON.stringify(a))}</li>`).join('')}</ul>` : ''}
      <p class="small muted">Drafts are checked against your evidence before you see them; any draft quoting text you did not write is dropped.</p>
    </details>`;

  const reviewsHtml = `<details class="card review-context">
      <summary>Customers say (context only)${visit.reviews && visit.reviews.synthetic ? ` ${synthBadge()}` : ''}</summary>
      ${renderReviewsBody(visit.reviews, { categories: null })}
    </details>`;

  const disputes = visit.disputes || [];
  const disputeHtml = disputes.length ? `<section class="card"><h2>Franchisee disputes</h2><ul>${disputes.map((d) => `<li><a href="#/trail/${encodeURIComponent(d.finding_id)}">Finding #${esc(d.finding_id)}</a> · <span class="small muted">${esc(fmtDateTime(d.created_at))}</span><blockquote>${esc(d.text)}</blockquote></li>`).join('')}</ul></section>` : '';

  const signHtml = status === 'released' || status === 'signed'
    ? `<section class="card sign"><p class="banner banner-ok">${status === 'released' ? 'Signed and released to the franchisee.' : 'Signed.'}</p>
        <a class="btn btn-primary" href="#/report/${encodeURIComponent(visit.id)}">Open franchisee report</a></section>`
    : `<section class="card sign">
        <h2>Sign &amp; release</h2>
        <form data-form="sign">
          <div class="field"><label for="sign-name">Consultant name</label>
            <input id="sign-name" name="consultant_name" required value="${esc(ui.signName ?? visit.consultant_name ?? '')}"></div>
          <button type="submit" class="btn btn-primary" ${blockers.length || ui.busy === 'sign' ? 'disabled' : ''} aria-describedby="sign-blockers">Sign &amp; release to franchisee</button>
        </form>
        <div id="sign-blockers">${blockers.length ? `<p class="small">Cannot sign yet:</p><ul class="blockers small">${blockers.map((b) => `<li>${esc(b)}</li>`).join('')}</ul>` : (findings.length ? '<p class="small muted">All findings have a decision.</p>' : '<p class="small muted">No findings to decide.</p>')}</div>
        ${ui.signError ? `<p class="error" role="alert">${esc(ui.signError)}</p>` : ''}
      </section>`;

  const decided = findings.filter((f) => f.consultant_decision).length;
  const tally = `<section class="card">
      <h2>Progress</h2>
      <div><span class="num" style="font-size:1.5rem;font-weight:700">${esc(decided)}</span> <span class="muted">of ${esc(findings.length)} findings decided</span></div>
      <div class="progress" aria-hidden="true"><span style="width:${findings.length ? Math.round((decided / findings.length) * 100) : 0}%"></span></div>
      <ul class="tally" style="margin-top:0.9rem">${[...groups.entries()].filter(([, l]) => l.length).map(([st, l]) => `<li>${esc(STATUS_LABEL[st] || humanize(st))}<strong>${l.length}</strong></li>`).join('')}</ul>
    </section>`;

  return `<section class="screen review">${head}
    <div class="review-grid">
      <div class="review-main">
        ${editable && bulkIds.length ? `<div class="bulk card">
          <p class="small">${esc(plural(bulkIds.length, 'low or medium finding'))} supported by evidence can be confirmed together. Critical findings must be confirmed individually.</p>
          <button type="button" class="btn btn-primary" data-act="bulk" ${ui.busy === 'bulk' ? 'disabled' : ''}>Confirm ${bulkIds.length} eligible</button>
          ${ui.bulkError ? `<p class="error small" role="alert">${esc(ui.bulkError)}</p>` : ''}
        </div>` : ''}
        ${groupHtml}
        ${disputeHtml}
      </div>
      <aside class="review-side" aria-label="Sign-off">
        ${signHtml}
        ${tally}
        ${valHtml}
        ${reviewsHtml}
      </aside>
    </div>
  </section>`;
}

// ---------------------------------------------------------------------------
// Franchisee report (S4)
// ---------------------------------------------------------------------------

function renderActionCard(f, ui) {
  const sev = severityOf(f);
  const at = f.action_text || {};
  const d = f.deadline;
  const disputeState = (ui.disputes || {})[f.id];
  let dispute = '';
  if (disputeState === 'sent') {
    dispute = '<p class="banner banner-ok small">Dispute sent. Your consultant will see it in the audit trail.</p>';
  } else if (disputeState === 'open' || disputeState === 'busy' || (disputeState && disputeState.error)) {
    dispute = `<form data-form="dispute" data-id="${esc(f.id)}" class="decision-form no-print">
      <div class="field"><label for="dispute-${esc(f.id)}">What do you dispute about this finding?</label>
      <textarea id="dispute-${esc(f.id)}" name="text" rows="3" required></textarea></div>
      <button type="submit" class="btn btn-primary" ${disputeState === 'busy' ? 'disabled' : ''}>Send dispute</button>
      <button type="button" class="btn btn-ghost" data-act="dispute-cancel" data-id="${esc(f.id)}">Cancel</button>
      ${disputeState && disputeState.error ? `<p class="error small" role="alert">${esc(disputeState.error)}</p>` : ''}
    </form>`;
  } else {
    dispute = `<button type="button" class="btn btn-ghost no-print" data-act="dispute" data-id="${esc(f.id)}">Dispute this finding</button>`;
  }
  return `<article class="action-card sev-border-${esc(sev || 'none')}" id="finding-${esc(f.id)}">
    <header class="finding-head">
      <div class="finding-title">${findingTitle(f)}</div>
      <div class="finding-chips">${sevChip(sev)}${f.category ? `<span class="chip">${esc(humanize(f.category))}</span>` : ''}</div>
    </header>
    <h3 class="h-small">What was observed</h3>
    ${renderEvidenceQuotes(f.evidence)}
    <dl class="action-dl">
      <dt>Standard</dt><dd>${f.standard_id ? `${esc(f.standard_id)} — ${esc(f.standard_title || '')}` : 'No matching standard'}</dd>
      <dt>Why it matters</dt><dd>${esc(at.why_it_matters || '—')}</dd>
      <dt>What to do</dt><dd>${esc(at.what_to_do || '—')}</dd>
      <dt>Due</dt><dd>${d ? `<strong>${esc(d.due)}</strong>${d.contain_by ? ` · contain by <strong>${esc(d.contain_by)}</strong>` : ''}<br><span class="small muted">Rule: ${esc(d.rule)}</span>` : 'No deadline set'}</dd>
    </dl>
    ${f.consultant_decision === 'edited' ? `<p class="small muted">Severity set by the consultant${f.decision_reason ? `: ${esc(f.decision_reason)}` : ''}.</p>` : ''}
    ${ui.archived ? '' : `<div class="card-foot">${dispute} <a class="small" href="#/why/${encodeURIComponent(f.id)}">Why?</a></div>`}
  </article>`;
}

export function renderReport(report, ui = {}) {
  const loc = report.location || {};
  const s = report.summary || {};
  const actions = report.actions || [];
  const observations = report.observations || [];
  const notAssessed = report.not_assessed || [];
  const sevCount = (k) => Number(s[k] || 0);
  const scored = sevCount('critical') + sevCount('high') + sevCount('medium') + sevCount('low');
  const sentence = scored
    ? `This visit found ${plural(scored, 'item')} needing corrective action${sevCount('critical') ? `, including ${plural(sevCount('critical'), 'critical item')}` : ''}. ${plural(sevCount('observations'), 'observation')} ${sevCount('observations') === 1 ? 'is' : 'are'} noted but not scored.`
    : `No corrective actions from this visit. ${plural(sevCount('observations'), 'observation')} noted but not scored.`;
  const allFindings = [...actions, ...observations, ...notAssessed];
  const why = (f, label = 'Why?') => (ui.archived ? '' : `<a href="#/why/${encodeURIComponent(f.id)}">${label}</a>`);
  const nav = ui.archived
    ? `<nav class="visit-nav no-print" aria-label="Reports"><a href="#/reports">← Past reports</a></nav>
       <div class="banner banner-info no-print" role="status"><p>Saved copy from GitHub${report.released_at ? `, released ${esc(fmtDateTime(report.released_at))}` : ''}. Disputes and the audit trail are only available while the visit is still on the live server. Reviewer names are removed in saved copies.</p></div>`
    : `${visitNav(ui.visitId, 'report')}${renderArchiveStatus(report.archive)}`;

  return `<section class="screen report"><div class="report-paper">
    ${nav}
    <div class="report-tools no-print"><button type="button" class="btn" data-act="print">Print / save as PDF</button></div>
    <header class="report-head card">
      <div class="eyebrow">Franchisee report</div>
      <h1>Brand standards visit report</h1>
      <p class="loc"><strong>${esc(loc.name)}</strong><br><span>${esc(loc.address)}</span></p>
      <dl class="meta-dl">
        <dt>Visit date</dt><dd>${esc(report.visit_date)}</dd>
        <dt>Consultant</dt><dd>${esc(report.consultant_name)}</dd>
        <dt>Standards version</dt><dd>${esc(report.standards_version)}</dd>
      </dl>
    </header>
    <section class="card summary">
      <h2>Summary</h2>
      <ul class="counts">
        ${['critical', 'high', 'medium', 'low'].map((k) => `<li class="count-${k}"><span class="num">${sevCount(k)}</span>${humanize(k)}</li>`).join('')}
        <li><span class="num">${sevCount('observations')}</span>Observations</li>
        <li><span class="num">${sevCount('not_assessed')}</span>Not assessed</li>
      </ul>
      <p>${esc(sentence)}</p>
    </section>
    <section>
      <h2>Corrective action plan</h2>
      ${actions.length ? actions.map((f) => renderActionCard(f, ui)).join('') : '<p class="muted">No corrective actions.</p>'}
    </section>
    <section>
      <h2>Observations (not scored)</h2>
      <p class="small muted">Shown for transparency. These are not counted against the location.</p>
      ${observations.length ? observations.map((f) => `<article class="obs-card">
          <div class="finding-title">${findingTitle(f)}</div>
          ${renderEvidenceQuotes(f.evidence)}
          <p class="small">${why(f)}</p>
        </article>`).join('') : '<p class="muted">None.</p>'}
    </section>
    <section>
      <h2>Not assessed</h2>
      ${notAssessed.length ? `<ul class="compact-list small">${notAssessed.map((f) => `<li>${f.standard_id ? evId(f.standard_id) + ' ' : ''}${esc(f.standard_title || 'Unspecified')} ${why(f)}</li>`).join('')}</ul>` : '<p class="muted">None.</p>'}
    </section>
    <section class="card sentiment">
      <h2>Public sentiment (context only)</h2>
      ${renderReviewsBody(report.reviews, { categories: null, trail: ui.archived ? null : 'why' })}
    </section>
    ${ui.archived ? '' : `<footer class="report-foot">
      <p><strong>Every finding links to its audit trail.</strong></p>
      ${allFindings.length ? `<ul class="compact-list small">${allFindings.map((f) => `<li><a href="#/why/${encodeURIComponent(f.id)}">Why? #${esc(f.id)}</a> ${f.standard_id ? esc(f.standard_id) : 'No matching standard'}</li>`).join('')}</ul>` : ''}
    </footer>`}
  </div></section>`;
}

/** Where the released report was kept on GitHub (or why it was not). */
export function renderArchiveStatus(a) {
  if (!a) return '';
  if (a.saved) {
    return `<p class="small archive-status no-print">Saved to GitHub${a.url ? `: <a href="${safeUrl(a.url)}" target="_blank" rel="noopener noreferrer">${esc(a.path || 'view file')}</a>` : ''} · <a href="#/reports">Past reports</a></p>`;
  }
  return `<p class="small muted archive-status no-print">Not saved to GitHub (${esc(a.error || 'unknown error')}). This report is kept only until the server restarts.</p>`;
}

/** List of reports saved on GitHub, newest first. */
export function renderReportList(data) {
  const reports = (data && data.reports) || [];
  const label = (name) => {
    const m = /^(\d{4}-\d{2}-\d{2})T(\d{2})(\d{2})\d{2}Z-(.+)-visit-(\d+)\.json$/.exec(name);
    return m ? `${m[1]} ${m[2]}:${m[3]} UTC · ${m[4].split('-').map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(' ')} · visit ${m[5]}` : name;
  };
  return `<section class="screen reports">
    <header class="page-head">
      <div>
        <div class="eyebrow">Archive</div>
        <h1>Past reports</h1>
        <p class="subtitle">Released franchisee reports, kept on the <code>${esc(data.branch || 'reports')}</code> branch of ${esc(data.repo || 'the repository')} so they survive server restarts.</p>
      </div>
      <div class="page-actions"><a class="btn btn-primary" href="#/">New visit</a></div>
    </header>
    <div class="card flush">
    ${reports.length
      ? `<ul class="report-list">${reports.map((r) => {
          const [when, ...rest] = label(r.name).split(' · ');
          return `<li><a href="#/reports/${encodeURIComponent(r.name)}"><span><span class="rl-title">${esc(rest.join(' · ') || r.name)}</span><br><span class="rl-meta">Released ${esc(when)}</span></span><span class="rl-go">Open report →</span></a></li>`;
        }).join('')}</ul>`
      : '<p class="muted" style="padding:1.25rem 1.4rem">No reports saved yet. Reports are saved when a visit is signed and released.</p>'}
    </div>
  </section>`;
}

// ---------------------------------------------------------------------------
// Audit trail
// ---------------------------------------------------------------------------

function kv(label, value) {
  if (value === null || value === undefined || value === '') return '';
  const v = typeof value === 'object' ? JSON.stringify(value) : value;
  return `<dt>${esc(label)}</dt><dd>${esc(v)}</dd>`;
}

export function formatTokens(p) {
  const t = p.tokens ?? p.usage ?? null;
  if (typeof t === 'number' || typeof t === 'string') return String(t);
  const src = t && typeof t === 'object' ? t : p;
  const inT = src.input_tokens ?? src.input ?? src.in;
  const outT = src.output_tokens ?? src.output ?? src.out;
  if (inT === undefined && outT === undefined) return '';
  return `${inT ?? '?'} in / ${outT ?? '?'} out`;
}

function renderEvent(ev) {
  const p = ev.payload && typeof ev.payload === 'object' ? ev.payload : {};
  let body = '';
  if (ev.kind === 'llm_call') {
    const latency = p.latency_ms ?? p.latency;
    body = `<dl class="kv">${kv('Stage', p.stage)}${kv('Model', p.model)}${kv('Prompt version', p.prompt_version)}${kv('Latency', latency !== undefined ? `${latency}${p.latency_ms !== undefined ? ' ms' : ''}` : '')}${kv('Tokens', formatTokens(p))}${kv('Replayed', p.replayed ?? p.replay)}${kv('Error', p.error)}</dl>`;
  } else if (ev.kind === 'validation') {
    const rej = Array.isArray(p.rejected) ? p.rejected : [];
    const adj = Array.isArray(p.adjustments) ? p.adjustments : [];
    body = `<p class="small">Rejected: <strong>${rej.length}</strong></p>
      ${rej.length ? `<ul class="small">${rej.map((r) => `<li>${typeof r === 'string' ? esc(r) : `${r.standard_id ? evId(r.standard_id) + ' ' : ''}${esc(r.reason)}`}</li>`).join('')}</ul>` : ''}
      ${adj.length ? `<p class="small">Adjustments:</p><ul class="small">${adj.map((a) => `<li>${esc(typeof a === 'string' ? a : JSON.stringify(a))}</li>`).join('')}</ul>` : ''}`;
  } else if (ev.kind === 'decision') {
    const who = p.who ?? p.consultant ?? p.consultant_name ?? p.actor;
    const what = [p.decision, p.severity_final ? `severity ${p.severity_final}` : ''].filter(Boolean).join(', ');
    body = `<dl class="kv">${kv('Who', who)}${kv('What', what)}${kv('Reason', p.reason)}${kv('Bulk', p.bulk)}</dl>`;
  } else {
    const entries = Object.entries(p);
    body = entries.length ? `<dl class="kv">${entries.map(([k, v]) => kv(humanize(k), v)).join('')}</dl>` : '';
  }
  return `<li class="event event-${esc(ev.kind)}">
    <div class="event-head"><span class="chip">${esc(humanize(ev.kind))}</span> <span class="small muted">${esc(fmtDateTime(ev.created_at))}</span></div>
    ${body}
  </li>`;
}

export function renderTrail(trail) {
  const f = trail.finding || {};
  const std = trail.standard;
  const events = [...(trail.events || [])].sort((a, b) => String(a.created_at || '').localeCompare(String(b.created_at || '')));
  const units = trail.evidence_units || [];
  const probes = trail.probes || [];
  const links = trail.links || [];
  const disputes = trail.disputes || [];
  return `<section class="screen trail">
    <p class="no-print"><button type="button" class="btn btn-ghost" data-act="back">← Back</button></p>
    <header class="page-head">
      <div>
        <div class="eyebrow">Audit trail</div>
        <h1>Finding #${esc(f.id)}${std ? ` · ${esc(std.title)}` : ''}</h1>
        <div class="page-meta"><span class="chip chip-status">${esc(STATUS_LABEL[f.status] || humanize(f.status || ''))}</span><span>Every step from evidence to decision</span></div>
      </div>
    </header>
    <div class="trail-grid"><div class="trail-main">
    ${renderFindingCard(f, {}, { editable: false, showWhy: false })}
    <section class="card">
      <h2>Standard</h2>
      ${std ? `<p>${evId(std.id)} <strong>${esc(std.title)}</strong></p>
        <p>${esc(std.requirement)}</p>
        <p class="small muted">Category ${esc(humanize(std.category || ''))} · ${std.objective ? 'objective' : 'subjective'} · default severity ${esc(std.default_severity)} · zones ${esc((std.zones || []).join(', '))}</p>`
        : '<p class="muted">No matching standard — recorded as an observation only.</p>'}
    </section>
    <section class="card">
      <h2>Evidence units</h2>
      ${renderEvidenceList(units)}
    </section>
    ${probes.length ? `<section class="card"><h2>Questions asked</h2><ul>${probes.map((p) => `<li>${evId(p.evidence_id)} ${esc(p.question)} → <strong>${p.status === 'skipped' ? 'skipped' : p.status === 'open' ? 'unanswered' : esc(labelize(p.answer))}</strong><br><span class="small muted">Why asked: ${esc(p.why)}</span></li>`).join('')}</ul></section>` : ''}
    ${links.length ? `<section class="card"><h2>Public review links (context only)</h2><ul>${links.map((l) => `<li>${esc(l.wording || LINK_WORDING[l.link_type] || '')}${l.rationale ? `<br><span class="small muted">${esc(l.rationale)}</span>` : ''}</li>`).join('')}</ul></section>` : ''}
    ${disputes.length ? `<section class="card"><h2>Disputes</h2><ul>${disputes.map((d) => `<li><span class="small muted">${esc(fmtDateTime(d.created_at))}</span><blockquote>${esc(d.text)}</blockquote></li>`).join('')}</ul></section>` : ''}
    </div>
    <aside class="card trail-side">
      <h2>Timeline</h2>
      ${events.length ? `<ol class="events">${events.map(renderEvent).join('')}</ol>` : '<p class="muted">No events recorded.</p>'}
    </aside>
    </div>
  </section>`;
}

// ---------------------------------------------------------------------------
// Browser runtime (skipped when imported under node for render tests)
// ---------------------------------------------------------------------------

const hasDom = typeof document !== 'undefined' && typeof window !== 'undefined';

let appEl = null;
let config = {};
let handlers = {};
let routeSeq = 0;
let timers = [];

function clearTimers() {
  timers.forEach((t) => clearInterval(t));
  timers = [];
}

function toast(message, kind = 'info') {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = message;
  el.className = `toast toast-${kind}`;
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 5000);
}

function render(html) {
  appEl.innerHTML = html;
}

function renderFatal(err, backHref = '#/') {
  render(`<section class="screen"><div class="banner banner-error" role="alert"><p>${esc(err && err.detail ? err.detail : String(err))}</p></div><a class="btn" href="${esc(backHref)}">Back</a></section>`);
}

function go(hash) {
  if (location.hash === hash) router();
  else location.hash = hash;
}

async function router() {
  clearTimers();
  handlers = {};
  const seq = ++routeSeq;
  const parts = (location.hash || '#/').replace(/^#\/?/, '').split('/').filter(Boolean);
  const [name, id] = parts;
  window.scrollTo(0, 0);
  const navKey = name === 'reports' ? 'reports' : !name ? 'home' : null;
  document.querySelectorAll('.side-nav a').forEach((a) => {
    if (a.dataset.nav === navKey) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  try {
    if (!name) await showSetup(seq);
    else if (name === 'walk' && id) await showWalk(id, seq);
    else if (name === 'review' && id) await showReview(id, seq);
    else if (name === 'report' && id) await showReport(id, seq);
    else if (name === 'trail' && id) await showTrail(id, seq);
    else if (name === 'why' && id) await showTrail(id, seq, 'franchisee');
    else if (name === 'reports' && id) await showSavedReport(decodeURIComponent(id), seq);
    else if (name === 'reports') await showReportList(seq);
    else render('<section class="screen"><p>Page not found.</p><a class="btn" href="#/">Home</a></section>');
  } catch (err) {
    if (seq === routeSeq) renderFatal(err);
  }
}

// ---- setup ----
async function showSetup(seq) {
  const ui = { busy: false, synthetic: false, name: '' };
  let locations = [];
  try {
    locations = await api('/api/locations');
  } catch (err) {
    ui.startError = `Could not load locations: ${err.detail || err}`;
  }
  if (seq !== routeSeq) return;
  const draw = () => render(renderSetup(locations, config, ui));
  draw();
  handlers.sample = async () => {
    const box = document.getElementById('synthetic');
    ui.synthetic = !!(box && box.checked);
    ui.name = (document.getElementById('consultant-name') || {}).value || ui.name;
    ui.busy = 'sample';
    ui.sampleError = null;
    draw();
    try {
      const body = config.synthetic_available ? { synthetic_reviews: ui.synthetic } : {};
      const r = await api('/api/demo/sample-visit', { method: 'POST', body });
      go(`#/walk/${encodeURIComponent(r.visit_id)}`);
    } catch (err) {
      ui.busy = false;
      ui.sampleError = err.detail || String(err);
      draw();
    }
  };
  handlers['form:start'] = async (form) => {
    const fd = new FormData(form);
    const name = String(fd.get('consultant_name') || '').trim();
    ui.name = name;
    if (!name) { ui.startError = 'Enter the consultant name.'; draw(); return; }
    const body = { location_id: Number(fd.get('location_id')), consultant_name: name };
    const date = String(fd.get('visit_date') || '');
    if (date) body.visit_date = date;
    ui.busy = 'start';
    ui.startError = null;
    draw();
    try {
      const r = await api('/api/visits', { method: 'POST', body });
      go(`#/walk/${encodeURIComponent(r.visit_id)}`);
    } catch (err) {
      ui.busy = false;
      ui.startError = err.detail || String(err);
      draw();
    }
  };
}

// ---- walk ----
async function showWalk(id, seq) {
  let visit = await api(`/api/visits/${encodeURIComponent(id)}`);
  if (seq !== routeSeq) return;
  const ui = { zone: (visit.zones && visit.zones[0] && visit.zones[0].key) || null, kind: 'note', drafts: {}, noteMsg: null, endMsg: null, busy: false, laneOpen: true, probeErr: {}, lastNote: null };

  const draw = () => {
    const active = document.activeElement;
    const noteFocused = active && active.id === 'note-text';
    const briefEl = document.getElementById('brief');
    if (briefEl) ui.briefOpen = briefEl.open;
    let html = renderWalk(visit, ui);
    render(html);
    const brief = document.getElementById('brief');
    if (brief && ui.briefOpen !== undefined) brief.open = ui.briefOpen;
    const lane = document.getElementById('review-lane');
    if (lane) lane.addEventListener('toggle', () => { ui.laneOpen = lane.open; });
    const ta = document.getElementById('note-text');
    if (ta) {
      ta.addEventListener('input', () => { ui.drafts[ui.zone] = ta.value; });
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          ta.form.requestSubmit();
        }
      });
      if (noteFocused) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
    }
    document.querySelectorAll('input[name="kind"]').forEach((r) => r.addEventListener('change', () => {
      ui.kind = r.value;
      const t = document.getElementById('note-text');
      if (t) t.placeholder = ui.kind === 'photo' ? 'Describe what the photo shows…' : 'What did you see? (Enter to save, Shift+Enter for a new line)';
    }));
  };
  const refresh = async () => {
    const v = await api(`/api/visits/${encodeURIComponent(id)}`);
    if (seq !== routeSeq) return;
    visit = v;
    draw();
  };
  draw();

  // Poll only the reviews block while the pre-visit fetch is still running.
  const startPolling = () => {
    if (!visit.reviews || visit.reviews.available === null || visit.reviews.available === undefined) {
      const t = setInterval(async () => {
        try {
          const v = await api(`/api/visits/${encodeURIComponent(id)}`);
          if (seq !== routeSeq) return;
          visit.reviews = v.reviews;
          const zone = (visit.zones || []).find((z) => z.key === ui.zone);
          const lb = document.getElementById('lane-body');
          if (lb) lb.innerHTML = renderReviewsBody(visit.reviews, { categories: zoneCategories(zone) });
          const bb = document.getElementById('brief-body');
          if (bb) bb.innerHTML = renderWalkBrief(visit);
          const laneSummary = document.querySelector('#review-lane > summary');
          if (laneSummary && visit.reviews && visit.reviews.synthetic && !laneSummary.querySelector('.badge-synthetic')) laneSummary.insertAdjacentHTML('beforeend', ' ' + synthBadge());
          if (visit.reviews && visit.reviews.available !== null && visit.reviews.available !== undefined) {
            clearInterval(t);
          }
        } catch { /* keep polling quietly */ }
      }, 2000);
      timers.push(t);
    }
  };
  startPolling();

  handlers.zone = (el) => { ui.zone = el.dataset.zone; ui.noteMsg = null; draw(); };

  handlers.check = async (el) => {
    const std = el.dataset.std;
    ui.busy = `chk-${std}`;
    draw();
    try {
      await api(`/api/visits/${encodeURIComponent(id)}/checklist/${encodeURIComponent(std)}`, { method: 'PUT', body: { answer: el.dataset.val, zone: ui.zone || ((visit.zones || [])[0] || {}).key } });
    } catch (err) {
      toast(err.detail || String(err), 'error');
    }
    ui.busy = false;
    await refresh();
  };

  const sendNote = async (note) => {
    ui.busy = 'note';
    ui.lastNote = note;
    ui.noteMsg = null;
    draw();
    try {
      const r = await api(`/api/visits/${encodeURIComponent(id)}/notes`, { method: 'POST', body: note });
      ui.drafts[note.zone] = '';
      const ids = (r.evidence || []).map((e) => e.id);
      ui.noteMsg = r.ai_error
        ? { type: 'ai', text: r.ai_error, ids, zone: note.zone }
        : { type: 'saved', ids, probe: !!r.probe, zone: note.zone };
    } catch (err) {
      if (err.status === 409) {
        ui.drafts[note.zone] = '';
        ui.noteMsg = { type: 'conflict', text: err.detail, zone: note.zone };
      } else if (err.status === 502) {
        ui.noteMsg = { type: 'ai', text: err.detail, zone: note.zone };
      } else {
        ui.noteMsg = { type: 'error', text: err.detail || String(err), zone: note.zone };
      }
    }
    ui.busy = false;
    await refresh();
  };

  handlers['form:note'] = async (form) => {
    const fd = new FormData(form);
    const text = String(fd.get('text') || '').trim();
    if (!text) return;
    const kind = fd.get('kind') === 'photo' ? 'photo' : 'note';
    ui.kind = kind;
    await sendNote({ zone: ui.zone, text, kind });
    const ta = document.getElementById('note-text');
    if (ta) ta.focus();
  };

  handlers['retry-note'] = async () => {
    if (!ui.lastNote) return;
    // The note was already saved; retry only the AI step on that evidence, so it is not recorded twice.
    const ids = ui.noteMsg && ui.noteMsg.ids && ui.noteMsg.ids.length ? ui.noteMsg.ids : null;
    await sendNote(ids ? { ...ui.lastNote, retry_ids: ids } : ui.lastNote);
  };

  const answer = async (probeId, value) => {
    ui.busy = `probe-${probeId}`;
    delete ui.probeErr[probeId];
    draw();
    try {
      await api(`/api/probes/${encodeURIComponent(probeId)}/answer`, { method: 'POST', body: { answer: value } });
    } catch (err) {
      ui.probeErr[probeId] = err.detail || String(err);
    }
    ui.busy = false;
    await refresh();
  };
  handlers.answer = (el) => answer(el.dataset.probe, el.dataset.answer);
  handlers.skip = (el) => answer(el.dataset.probe, null);

  handlers.end = async () => {
    ui.busy = 'end';
    ui.endMsg = null;
    draw();
    try {
      await api(`/api/visits/${encodeURIComponent(id)}/end`, { method: 'POST' });
      go(`#/review/${encodeURIComponent(id)}`);
    } catch (err) {
      ui.busy = false;
      ui.endMsg = err.detail || String(err);
      await refresh().catch(() => draw());
    }
  };
}

// ---- review ----
async function showReview(id, seq) {
  let visit = await api(`/api/visits/${encodeURIComponent(id)}`);
  if (seq !== routeSeq) return;
  const ui = { open: {}, errors: {}, busy: false };
  const draw = () => {
    const nameEl = document.getElementById('sign-name');
    if (nameEl) ui.signName = nameEl.value;
    render(renderReview(visit, ui));
  };
  const refresh = async () => {
    const v = await api(`/api/visits/${encodeURIComponent(id)}`);
    if (seq !== routeSeq) return;
    visit = v;
    draw();
  };
  draw();

  const decide = async (fid, body) => {
    ui.busy = `f-${fid}`;
    delete ui.errors[fid];
    draw();
    try {
      await api(`/api/findings/${encodeURIComponent(fid)}/decision`, { method: 'POST', body });
      delete ui.open[fid];
    } catch (err) {
      ui.errors[fid] = err.detail || String(err);
    }
    ui.busy = false;
    await refresh();
  };

  handlers.confirm = (el) => decide(el.dataset.id, { decision: 'confirmed' });
  handlers.edit = (el) => { ui.open[el.dataset.id] = 'edit'; draw(); focusFirst(`#finding-${el.dataset.id} select`); };
  handlers.reject = (el) => { ui.open[el.dataset.id] = 'reject'; draw(); focusFirst(`#finding-${el.dataset.id} textarea`); };
  handlers.change = (el) => { ui.open[el.dataset.id] = 'change'; draw(); };
  handlers.cancel = (el) => { delete ui.open[el.dataset.id]; delete ui.errors[el.dataset.id]; draw(); };
  handlers['form:edit'] = (form) => {
    const fid = form.dataset.id;
    const fd = new FormData(form);
    const reason = String(fd.get('reason') || '').trim();
    if (!reason) { ui.errors[fid] = 'A reason is required.'; draw(); return; }
    decide(fid, { decision: 'edited', severity_final: String(fd.get('severity')), reason });
  };
  handlers['form:reject'] = (form) => {
    const fid = form.dataset.id;
    const reason = String(new FormData(form).get('reason') || '').trim();
    if (!reason) { ui.errors[fid] = 'A reason is required.'; draw(); return; }
    decide(fid, { decision: 'rejected', reason });
  };
  handlers.bulk = async () => {
    const ids = (visit.findings || []).filter((f) => f.bulk_eligible).map((f) => f.id);
    if (!ids.length) return;
    ui.busy = 'bulk';
    ui.bulkError = null;
    draw();
    try {
      visit = await api(`/api/visits/${encodeURIComponent(id)}/bulk-confirm`, { method: 'POST', body: { finding_ids: ids } });
      toast(`Confirmed ${ids.length} findings.`, 'ok');
    } catch (err) {
      ui.bulkError = err.detail || String(err);
    }
    ui.busy = false;
    await refresh();
  };
  handlers['form:sign'] = async (form) => {
    const name = String(new FormData(form).get('consultant_name') || '').trim();
    if (!name) { ui.signError = 'Enter your name to sign.'; draw(); return; }
    ui.busy = 'sign';
    ui.signError = null;
    draw();
    try {
      await api(`/api/visits/${encodeURIComponent(id)}/sign`, { method: 'POST', body: { consultant_name: name } });
      go(`#/report/${encodeURIComponent(id)}`);
    } catch (err) {
      ui.busy = false;
      ui.signError = err.detail || String(err);
      await refresh().catch(() => draw());
    }
  };
}

function focusFirst(selector) {
  const el = document.querySelector(selector);
  if (el) el.focus();
}

// ---- saved reports (GitHub) ----
async function showReportList(seq) {
  const data = await api('/api/archive');
  if (seq !== routeSeq) return;
  render(renderReportList(data));
}

async function showSavedReport(name, seq) {
  const report = await api(`/api/archive/${encodeURIComponent(name)}`);
  if (seq !== routeSeq) return;
  render(renderReport(report, { archived: true }));
  handlers.print = () => window.print();
}

// ---- report ----
async function showReport(id, seq) {
  let report;
  try {
    report = await api(`/api/visits/${encodeURIComponent(id)}/report`);
  } catch (err) {
    if (seq !== routeSeq) return;
    if (err.status === 409) {
      render(`<section class="screen">${visitNav(id, 'report')}<div class="banner banner-info" role="status"><p>${esc(err.detail)}</p></div>
        <a class="btn" href="#/review/${encodeURIComponent(id)}">Go to review &amp; sign-off</a></section>`);
      return;
    }
    throw err;
  }
  if (seq !== routeSeq) return;
  const ui = { visitId: id, disputes: {} };
  const draw = () => render(renderReport(report, ui));
  draw();
  handlers.print = () => window.print();
  handlers.dispute = (el) => { ui.disputes[el.dataset.id] = 'open'; draw(); focusFirst(`#dispute-${el.dataset.id}`); };
  handlers['dispute-cancel'] = (el) => { delete ui.disputes[el.dataset.id]; draw(); };
  handlers['form:dispute'] = async (form) => {
    const fid = form.dataset.id;
    const text = String(new FormData(form).get('text') || '').trim();
    if (!text) { ui.disputes[fid] = { error: 'Describe what you dispute.' }; draw(); return; }
    ui.disputes[fid] = 'busy';
    draw();
    try {
      await api(`/api/findings/${encodeURIComponent(fid)}/dispute`, { method: 'POST', body: { text } });
      ui.disputes[fid] = 'sent';
    } catch (err) {
      ui.disputes[fid] = { error: err.detail || String(err) };
    }
    draw();
  };
}

// ---- trail ----
async function showTrail(id, seq, audience = 'consultant') {
  const trail = await api(`/api/findings/${encodeURIComponent(id)}/trail?audience=${audience}`);
  if (seq !== routeSeq) return;
  render(renderTrail(trail));
  handlers.back = () => { if (history.length > 1) history.back(); else go('#/'); };
}

async function boot() {
  appEl = document.getElementById('app');
  appEl.addEventListener('click', (e) => {
    const el = e.target.closest('[data-act]');
    if (!el || !appEl.contains(el)) return;
    const fn = handlers[el.dataset.act];
    if (fn) { e.preventDefault(); fn(el, e); }
  });
  appEl.addEventListener('submit', (e) => {
    const form = e.target.closest('form[data-form]');
    if (!form) return;
    e.preventDefault();
    const fn = handlers[`form:${form.dataset.form}`];
    if (fn) fn(form, e);
  });
  try {
    config = (await api('/api/config')) || {};
  } catch {
    config = {};
  }
  const banner = document.getElementById('demo-banner');
  if (banner) banner.hidden = !config.demo_mode;
  window.addEventListener('hashchange', router);
  router();
}

if (hasDom) {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
}
