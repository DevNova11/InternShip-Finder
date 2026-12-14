import './landing.css';
import './app.css';
import './landing.js';
import { API_URL, exportUrl, getHealth, getModes, rescore, startSearch } from './api.js';

// ------------------------------------------------------------------ helpers
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// Only http(s) links from scraped data become clickable.
const safeUrl = (u) => (/^https?:\/\//i.test(String(u || '')) ? String(u) : null);
const link = (u, text) => (safeUrl(u) ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(text ?? u)}</a>` : esc(text ?? u ?? 'not stated'));
const list = (s) => String(s || '').split(/[,\n;]/).map((x) => x.trim()).filter(Boolean);
const num = (v) => (v === '' || v == null ? null : Number(v));
const fmtTime = (iso) => { const d = new Date(iso); return Number.isNaN(d.getTime()) ? (iso || 'not stated') : d.toLocaleString(); };

const STAGES = [
  ['profile', 'Profile'], ['discovery', 'Discover'], ['extraction', 'Extract'], ['normalize', 'Normalize'],
  ['rank', 'Rank'], ['verify', 'Verify'], ['export', 'Export'],
];
const stageIndex = (stage = '') => STAGES.findIndex(([k]) => stage.toLowerCase().includes(k));

const state = { jobId: null, rows: [], meta: null, errors: [], running: false, modes: {}, controller: null };

// ------------------------------------------------------------------ backend status + modes
async function checkBackend() {
  const el = $('#api-status');
  try {
    const h = await getHealth();
    el.textContent = h.llm ? 'Backend online · Gemini on' : 'Backend online · Gemini off (rule-based)';
    el.dataset.state = 'ok';
  } catch {
    el.textContent = 'Backend offline';
    el.dataset.state = 'down';
    el.title = `Could not reach ${API_URL}. Start it with: cd backend && uvicorn src.api:app --port 8000`;
  }
}

async function loadModes() {
  try { state.modes = await getModes(); } catch { state.modes = {}; }
  updateModeUi();
}

function updateModeUi() {
  const mode = $('input[name=mode]:checked').value;
  $('#mode-help').textContent = state.modes[mode] || '';
  const box = $('#companies-box');
  box.disabled = mode === 'broad';
  box.classList.toggle('muted', mode === 'broad');
  $('textarea[name=companies]').required = mode === 'companies';
}

// ------------------------------------------------------------------ form -> request
function readForm() {
  const f = new FormData($('#search-form'));
  const mode = f.get('mode');
  const profile = {
    roles: list(f.get('roles')), skills: list(f.get('skills')),
    degree: (f.get('degree') || '').trim(), grad_year: num(f.get('grad_year')),
  };
  const prefs = {
    locations: list(f.get('locations')), work_mode: f.get('work_mode') || 'any',
    min_duration_months: num(f.get('min_duration_months')) || null, stipend_min: num(f.get('stipend_min')) || null,
    domains: list(f.get('domains')),
  };
  return {
    mode, profile, prefs,
    companies: mode === 'broad' ? [] : String(f.get('companies') || '').split('\n').map((x) => x.trim()).filter(Boolean),
    about_text: (f.get('about_text') || '').trim() || null,
    resume_text: (f.get('resume_text') || '').trim() || null,
    allow_agent: f.get('allow_agent') === 'on',
    max_agent_runs: Number(f.get('max_agent_runs')),
  };
}

// ------------------------------------------------------------------ progress
function resetProgress() {
  $('#progress').hidden = false;
  $('#progress-title').textContent = 'Searching…';
  $('#progress-job').textContent = '';
  $('#log').innerHTML = '';
  $('#budget').textContent = '';
  $('#stages').innerHTML = STAGES.map(([k, label]) => `<li data-stage="${k}">${label}</li>`).join('');
}

function markStage(stage) {
  const i = stageIndex(stage);
  if (i < 0) return;
  $$('#stages li').forEach((li, j) => {
    if (j < i) li.dataset.state = 'done';
    else if (j === i && li.dataset.state !== 'done') li.dataset.state = 'active';
  });
}

function logLine(html, cls = '') {
  const li = document.createElement('li');
  li.className = cls;
  li.innerHTML = html;
  const log = $('#log');
  log.appendChild(li);
  log.scrollTop = log.scrollHeight;
}

function onEvent(ev) {
  switch (ev.type) {
    case 'job':
      state.jobId = ev.job_id;
      $('#progress-job').textContent = `job ${ev.job_id}`;
      break;
    case 'progress':
      markStage(ev.stage);
      logLine(`<b>${esc(ev.stage)}</b> ${esc(ev.message)}`);
      break;
    case 'source_error':
      state.errors.push(ev);
      logLine(`<span class="tag warn">${esc(ev.category)}</span> ${esc(ev.source)}: ${esc(ev.reason)}`, 'err');
      $('#count-failures').textContent = `(${state.errors.length})`;
      break;
    case 'budget':
      $('#budget').textContent = `TinyFish used so far: ${ev.search} searches · ${ev.fetch_urls} fetched URLs · `
        + `${ev.agent_runs}/${ev.agent_cap} agent runs · ${ev.ats_json} ATS feed calls · ${ev.llm_calls} LLM calls · ${ev.cache_hits} cache hits`;
      break;
    case 'partial':
      markStage(ev.stage);
      state.rows = ev.rows;
      showResults(true);
      break;
    case 'result':
      state.rows = ev.rows;
      state.meta = ev.meta;
      state.errors = ev.meta?.source_errors ?? state.errors;
      showResults(false);
      break;
    case 'fatal':
      logLine(`<b>Search failed:</b> ${esc(ev.message)}`, 'err');
      $('#progress-title').textContent = 'Search failed';
      break;
    case 'end':
      if (ev.status === 'done') {
        $$('#stages li').forEach((li) => { li.dataset.state = 'done'; });
        $('#progress-title').textContent = `Done: ${state.rows.length} internships`;
      }
      break;
    default:
      break;
  }
}

function setRunning(on) {
  state.running = on;
  $('#search-btn').disabled = on;
  $('#search-btn').textContent = on ? 'Searching…' : 'Search';
  $('#rerun-btn').disabled = on || !state.jobId;
  $('#rescore-btn').disabled = on || !state.meta;
}

async function runSearch(reuse) {
  const form = $('#search-form');
  if (!form.reportValidity()) return;
  const body = readForm();
  if (reuse && state.jobId) body.session_id = state.jobId;
  state.rows = []; state.meta = null; state.errors = [];
  if (!reuse) state.jobId = null;
  $('#count-failures').textContent = '';
  resetProgress();
  setRunning(true);
  $('#progress').scrollIntoView({ behavior: 'smooth', block: 'start' });
  try {
    await startSearch(body, onEvent);
  } catch (err) {
    logLine(`<b>Could not reach the backend</b> at ${esc(API_URL)} (${esc(err.message)}). `
      + 'Start it with <code>cd backend &amp;&amp; uvicorn src.api:app --port 8000</code>.', 'err');
    $('#progress-title').textContent = 'Backend not reachable';
  } finally {
    setRunning(false);
    renderAll();
  }
}

// ------------------------------------------------------------------ results
const BADGE = { Strong: 'strong', Good: 'good', Stretch: 'stretch', Low: 'low' };

function filters() {
  const checked = (n) => $$(`input[name=${n}]:checked`).map((i) => i.value);
  return {
    status: checked('f-status'), source: checked('f-source'), wm: checked('f-wm'),
    min: Number($('#f-minscore').value), showLow: $('#f-showlow').checked, q: $('#f-text').value.trim().toLowerCase(),
  };
}

function keep(r, f) {
  const x = r.result;
  if (!f.status.includes(x.status) || !f.source.includes(x.source_type)) return false;
  if (f.wm.length && !f.wm.includes(x.work_mode)) return false;
  if (x.match_score < (f.showLow ? f.min : Math.max(f.min, 40))) return false;
  return !f.q || JSON.stringify(x).toLowerCase().includes(f.q);
}

const chips = (arr, cls) => (arr?.length ? arr.map((s) => `<span class="chip ${cls}">${esc(s)}</span>`).join('') : '<span class="dim">none</span>');

function card(r) {
  const x = r.result;
  const e = r.extra || {};
  const mr = x.match_rationale || {};
  const comps = e.components || {};
  const max = e.max_components || {};
  const badges = [
    e.label ? `<span class="badge ${BADGE[e.label] || ''}">${esc(e.label)}</span>` : '',
    e.from_target ? '<span class="badge target">your company</span>' : '',
    ...(e.below_prefs?.length ? [`<span class="badge dim">below your prefs: ${esc(e.below_prefs.join(', '))}</span>`] : []),
    ...(e.red_flags || []).map((fl) => `<span class="badge flag">${esc(fl)}</span>`),
  ].join('');
  const sources = (x.all_source_urls || []).map((u, i) => link(u, `[${i + 1}] ${(() => { try { return new URL(u).hostname; } catch { return u; } })()}`)).join(' ');
  return `
  <article class="result card status-${esc(x.status)}">
    <div class="score" title="match score out of 100">${esc(x.match_score)}</div>
    <div class="result-main">
      <header>
        <h3>${esc(x.role_title)}</h3>
        <p class="company">${esc(x.company)} <span class="status ${esc(x.status)}">${esc(x.status)}</span>
          <span class="dim">confidence ${Number(x.confidence ?? 0).toFixed(2)}</span></p>
        <div class="badges">${badges}</div>
      </header>
      <dl class="facts">
        <div><dt>Location</dt><dd>${esc(x.location)}</dd></div>
        <div><dt>Work mode</dt><dd>${esc(x.work_mode)}</dd></div>
        <div><dt>Duration</dt><dd>${esc(x.duration)}</dd></div>
        <div><dt>Stipend</dt><dd>${esc(x.stipend)}</dd></div>
        <div><dt>Deadline</dt><dd>${esc(x.deadline)}</dd></div>
        <div><dt>Source</dt><dd>${esc(x.source_type)}</dd></div>
      </dl>
      <p class="elig"><b>Eligibility (as posted):</b> ${esc(x.eligibility)}</p>
      <div class="skills"><b>Matched</b> ${chips(mr.matched_skills, 'ok')}</div>
      <div class="skills"><b>Missing</b> ${chips(mr.missing_skills, 'miss')}</div>
      ${mr.explanation ? `<p class="why">${esc(mr.explanation)}</p>` : ''}
      <details class="more">
        <summary>Why this appears · why not higher</summary>
        <p><b>Found via:</b> ${esc((e.discovered_via || []).join('; ') || 'not recorded')}.
          <b>Classifier:</b> ${esc(e.classifier_reason || 'n/a')}. <b>Extracted by:</b> ${esc(e.extraction_method || 'n/a')}.
          ${e.status_detail ? `<b>Status check:</b> ${esc(e.status_detail)}.` : ''}</p>
        <table class="comp"><thead><tr><th>Component</th><th>Points</th><th>Max</th></tr></thead><tbody>
          ${Object.keys(max).map((k) => `<tr><td>${esc(k)}</td><td>${esc(comps[k] ?? 0)}</td><td>${esc(max[k])}</td></tr>`).join('')}
        </tbody></table>
        ${(e.why_not_higher || []).map((l) => `<p class="dim">${esc(l)}</p>`).join('')}
        <p><b>All sources:</b> ${sources || 'none'}</p>
      </details>
      <footer>
        ${safeUrl(x.apply_url) ? `<a class="btn primary" href="${esc(x.apply_url)}" target="_blank" rel="noopener noreferrer">Apply ↗</a>` : '<span class="dim">no apply link stated</span>'}
        ${safeUrl(x.preferred_source) ? `<a class="btn" href="${esc(x.preferred_source)}" target="_blank" rel="noopener noreferrer">Source page</a>` : ''}
        <span class="dim">retrieved ${esc(fmtTime(x.retrieved_at))}</span>
      </footer>
    </div>
  </article>`;
}

function renderResults() {
  const f = filters();
  const shown = state.rows.filter((r) => keep(r, f));
  const low = state.rows.filter((r) => r.result.match_score < 40).length;
  const meta = state.meta || {};
  $('#count-results').textContent = `(${state.rows.length})`;
  $('#results-summary').textContent = `${shown.length} shown of ${state.rows.length}`
    + ` · ${low} scored below 40 (tick “Show scores below 40” to see them)`
    + (meta.ranking ? ` · ranking: ${meta.ranking}` : '') + (meta.llm ? ` · LLM: ${meta.llm}` : '')
    + (state.meta ? '' : ' · partial results, still searching');
  const target = shown.filter((r) => r.extra?.from_target);
  const rest = shown.filter((r) => !r.extra?.from_target);
  let html = '';
  if (target.length) html += `<h3 class="group">Your companies</h3>${target.map(card).join('')}<h3 class="group">Everything else</h3>`;
  html += rest.map(card).join('');
  if (!shown.length) html = `<p class="empty">${state.rows.length ? 'No results match these filters.' : (state.running ? 'Waiting for the first results…' : 'No internships found for this search. See “Failed sources” for what could not be read.')}</p>`;
  $('#results-list').innerHTML = html;
  const ready = Boolean(state.meta && state.jobId);
  for (const fmt of ['csv', 'json', 'ics']) {
    const a = $(`#exp-${fmt}`);
    a.classList.toggle('disabled', !ready);
    if (ready) a.href = exportUrl(state.jobId, fmt); else a.removeAttribute('href');
  }
}

const tableOf = (obj, k1, k2) => {
  const entries = Object.entries(obj || {});
  if (!entries.length) return '<p class="dim">nothing yet</p>';
  return `<table><thead><tr><th>${k1}</th><th>${k2}</th></tr></thead><tbody>${entries.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join('')}</tbody></table>`;
};

function renderCoverage() {
  const m = state.meta;
  if (!m) { $('#coverage').innerHTML = '<p class="dim">Available when the search finishes.</p>'; return; }
  const c = m.coverage || {};
  const b = m.budget || {};
  $('#coverage').innerHTML = `
    <div class="cov-grid">
      <div class="card"><h4>Results by source category</h4>${tableOf(c.by_source_type, 'Source', 'Results')}</div>
      <div class="card"><h4>Results by status</h4>${tableOf(c.by_status, 'Status', 'Results')}</div>
      <div class="card"><h4>Failures by category</h4>${tableOf(c.failures_by_category, 'Category', 'Sources')}</div>
      <div class="card"><h4>TinyFish budget used</h4>${tableOf(b, 'Counter', 'Value')}</div>
    </div>
    <div class="card"><h4>Dropped as not internships (${(m.dropped || []).length})</h4>
      ${(m.dropped || []).length ? `<table><thead><tr><th>Title</th><th>Company</th><th>Reason</th><th>Source</th></tr></thead><tbody>${m.dropped.map((d) => `<tr><td>${esc(d.role_title ?? '')}</td><td>${esc(d.company ?? '')}</td><td>${esc(d.reason ?? '')}</td><td>${link(d.url ?? d.source_url, 'page')}</td></tr>`).join('')}</tbody></table>` : '<p class="dim">none</p>'}
    </div>`;
}

function renderFailures() {
  const errs = state.meta?.source_errors ?? state.errors;
  $('#count-failures').textContent = errs.length ? `(${errs.length})` : '';
  $('#failures').innerHTML = errs.length
    ? `<div class="card"><table><thead><tr><th>Source</th><th>Category</th><th>Reason</th><th>Stage</th></tr></thead><tbody>
        ${errs.map((e) => `<tr><td class="wrap">${safeUrl(e.source) ? link(e.source) : esc(e.source)}</td><td><span class="tag warn">${esc(e.category)}</span></td><td>${esc(e.reason)}</td><td>${esc(e.stage)}</td></tr>`).join('')}
       </tbody></table><p class="hint">Login walls and CAPTCHAs are reported here and never bypassed. The search continues without these sources.</p></div>`
    : '<p class="card">No source failed.</p>';
}

function renderGap() {
  const gaps = state.meta?.skill_gap || [];
  $('#gap').innerHTML = gaps.length
    ? `<div class="card"><ul class="gap">${gaps.map((g) => `<li><b>${esc(g.skill)}</b>: missing in ${esc(g.missing_in)} of your top ${esc(g.of_top)} matches · ${g.resource_url ? link(g.resource_url, g.resource_title || 'free resource') : 'no resource found'}</li>`).join('')}</ul>
       <p class="hint">Each link is the top search result for a free course on that skill, not an endorsement.</p></div>`
    : `<p class="card">${state.meta ? 'No missing skills across the top matches.' : 'Available when the search finishes.'}</p>`;
}

function renderNote() {
  const at = state.meta?.generated_at;
  $('#timestamp-note').textContent = `Results ${at ? `retrieved ${fmtTime(at)}` : 'are being retrieved now'} and can change at any time. `
    + 'Fields shown as “not stated” were not on the page; we never guess them. Always confirm details on the official page before applying.';
}

function renderAll() {
  renderResults(); renderCoverage(); renderFailures(); renderGap(); renderNote();
  setRunning(state.running);
}

function showResults(partial) {
  $('#results-area').hidden = false;
  if (partial) { renderResults(); renderNote(); } else renderAll();
}

// ------------------------------------------------------------------ re-score + compare
async function doRescore(profile, prefs) {
  const r = await rescore({ session_id: state.jobId, profile, prefs, mode: readForm().mode });
  return r.rows;
}

async function rescoreOnly() {
  const btn = $('#rescore-btn');
  btn.disabled = true;
  try {
    const { profile, prefs } = readForm();
    state.rows = await doRescore(profile, prefs);
    renderResults();
  } catch (err) {
    alert(`Re-score failed: ${err.message}`);
  } finally { setRunning(false); }
}

async function compare() {
  const out = $('#compare');
  const a = readForm();
  const b = { roles: list($('#cmp-roles').value), skills: list($('#cmp-skills').value), grad_year: num($('#cmp-grad').value) };
  if (!b.roles.length) { out.innerHTML = '<p class="err">Enter at least one role for profile B.</p>'; return; }
  out.innerHTML = '<p class="dim">Scoring…</p>';
  try {
    const [ra, rb] = await Promise.all([doRescore(a.profile, a.prefs), doRescore(b, a.prefs)]);
    const pos = new Map(rb.map((r, i) => [r.result.apply_url, [i + 1, r.result.match_score]]));
    out.innerHTML = `<table><thead><tr><th>Role</th><th>Company</th><th>Rank A</th><th>Score A</th><th>Rank B</th><th>Score B</th><th>Change</th></tr></thead><tbody>
      ${ra.map((r, i) => { const [rk, sc] = pos.get(r.result.apply_url) || ['–', '–']; const d = typeof rk === 'number' ? rk - (i + 1) : ''; return `<tr><td>${esc(r.result.role_title)}</td><td>${esc(r.result.company)}</td><td>${i + 1}</td><td>${esc(r.result.match_score)}</td><td>${esc(rk)}</td><td>${esc(sc)}</td><td>${d === '' ? '' : (d > 0 ? `▼${d}` : d < 0 ? `▲${-d}` : '=')}</td></tr>`; }).join('')}
    </tbody></table>`;
  } catch (err) {
    out.innerHTML = `<p class="err">Compare failed: ${esc(err.message)}</p>`;
  }
}

// ------------------------------------------------------------------ wiring
$$('input[name=mode]').forEach((r) => r.addEventListener('change', updateModeUi));
$('input[name=max_agent_runs]').addEventListener('input', (e) => { $('#agent-out').textContent = e.target.value; });
$('#f-minscore').addEventListener('input', (e) => { $('#minscore-out').textContent = e.target.value; });
$('#filters').addEventListener('input', renderResults);
$('#resume-file').addEventListener('change', async (e) => {
  const file = e.target.files?.[0];
  if (file) $('textarea[name=resume_text]').value = await file.text();
});
$('#search-form').addEventListener('submit', (e) => { e.preventDefault(); runSearch(false); });
$('#rerun-btn').addEventListener('click', () => runSearch(true));
$('#rescore-btn').addEventListener('click', rescoreOnly);
$('#cmp-btn').addEventListener('click', compare);
$$('.tabs [role=tab]').forEach((tab) => tab.addEventListener('click', () => {
  $$('.tabs [role=tab]').forEach((t) => t.setAttribute('aria-selected', String(t === tab)));
  $$('.tab').forEach((p) => { p.hidden = p.dataset.panel !== tab.dataset.tab; });
}));

checkBackend();
loadModes();
