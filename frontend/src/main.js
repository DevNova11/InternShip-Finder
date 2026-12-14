import './styles.css';
import { API_URL, exportUrl, getHealth, getModes, rescore, startSearch } from './api.js';
import { parseQuick } from './quick.js';

// ------------------------------------------------------------------ helpers
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const safeUrl = (u) => (/^https?:\/\//i.test(String(u || '')) ? String(u) : null); // only http(s) from scraped data
const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ''); } catch { return ''; } };
// the site's own /favicon.ico first; many sites serve it elsewhere, so fall back once to DuckDuckGo's public icon service, then give up
const favicon = (domain) => (domain && /^[a-z0-9.-]+$/i.test(domain)
  ? `<img src="https://${domain}/favicon.ico" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="if(this.dataset.f){this.remove()}else{this.dataset.f=1;this.src='https://icons.duckduckgo.com/ip3/${domain}.ico'}" />`
  : '');
const extLink = (u, text, cls = '') => (safeUrl(u) ? `<a class="${cls}" href="${esc(u)}" target="_blank" rel="noopener noreferrer">${text}</a>` : text);
const list = (s) => String(s || '').split(/[,\n;]/).map((x) => x.trim()).filter(Boolean);
const num = (v) => (v === '' || v == null ? null : Number(v));
const NS = 'not stated';

function relTime(iso) {
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return '';
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 45) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
const clock = (iso) => { const d = iso ? new Date(iso) : new Date(); return d.toTimeString().slice(0, 8); };
function fmtDeadline(d) {
  if (!d || d === NS) return '<span class="muted">Not stated</span>';
  if (d === 'rolling') return 'Rolling';
  const t = new Date(`${d}T00:00:00`);
  return Number.isNaN(t.getTime()) ? esc(d) : `<time datetime="${esc(d)}">${t.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })}</time>`;
}
const orNS = (v) => (!v || v === NS ? '<span class="muted">Not stated</span>' : esc(v));

const STAGES = ['profile', 'discovery', 'extraction', 'normalize', 'rank', 'verify', 'export'];
const stageIndex = (stage = '') => STAGES.findIndex((k) => stage.toLowerCase().includes(k));
const MODE_LINE = {
  hybrid: 'Your companies plus the open web, merged. Best coverage, slowest.',
  broad: 'Searches the open web, ATS boards and job sites. Widest reach, more noise.',
  companies: 'Only the companies you list. Most reliable, but only as wide as your list.',
};
const TYPE_LABEL = { 'official career site': 'Career site', 'employer-linked ATS': 'ATS', 'job platform': 'Job board' };

const state = {
  jobId: null, rows: [], meta: null, errors: [], running: false, modes: {}, stage: -1,
  expanded: new Set(), scrolledToResults: false,
};
const form = $('#search-form');

// ------------------------------------------------------------------ backend status + modes
async function checkBackend() {
  const el = $('#api-status');
  try {
    const h = await getHealth();
    el.textContent = h.llm ? 'Backend online · Gemini on' : 'Backend online · Gemini off';
    el.title = h.llm ? '' : 'Without a Gemini key, fields and skills are read with rules instead of an LLM.';
    el.dataset.state = 'ok';
  } catch {
    el.textContent = 'Backend offline';
    el.dataset.state = 'down';
    el.title = `Could not reach ${API_URL}. Start it with: cd backend && uvicorn src.api:app --port 8000`;
  }
}

function mode() { return $('input[name=mode]:checked').value; }

function updateModeUi() {
  const m = mode();
  $('#mode-help').textContent = MODE_LINE[m];
  $('#mode-help').title = state.modes[m] || '';
  $('#companies-box').disabled = m === 'broad';
  $('#companies-hint').textContent = m === 'broad' ? 'not used in Broad mode' : 'required for this mode';
}

// ------------------------------------------------------------------ quick text -> form
const touched = new Set(); // fields the user edited by hand are never overwritten by the parser

function applyQuick() {
  const text = $('#quick').value;
  const q = parseQuick(text);
  const fill = (name, value) => { if (!touched.has(name) && value) form.elements[name].value = value; };
  fill('roles', q.roles.join(', '));
  fill('skills', q.skills.join(', '));
  fill('grad_year', q.gradYear ? String(q.gradYear) : '');
  fill('degree', q.degree || '');
  const bits = [];
  if (q.roles.length) bits.push(`roles <b>${esc(q.roles.join(', '))}</b>`);
  if (q.skills.length) bits.push(`skills <b>${esc(q.skills.join(', '))}</b>`);
  if (q.gradYear) bits.push(`graduating <b>${q.gradYear}</b>`);
  if (q.degree) bits.push(`<b>${esc(q.degree)}</b>`);
  $('#detected').innerHTML = text.trim() ? (bits.length ? `Picked up: ${bits.join(' · ')}` : 'No roles or skills recognised yet. Mention a role like “SDE intern”.') : '';
}

function toggleDetails(open) {
  const btn = $('#details-toggle');
  const show = open ?? btn.getAttribute('aria-expanded') !== 'true';
  btn.setAttribute('aria-expanded', String(show));
  btn.textContent = show ? 'Hide details' : 'Add details';
  $('#details').hidden = !show;
}

// ------------------------------------------------------------------ form -> request
function readForm() {
  const f = new FormData(form);
  const m = mode();
  return {
    mode: m,
    profile: { roles: list(f.get('roles')), skills: list(f.get('skills')), degree: (f.get('degree') || '').trim(), grad_year: num(f.get('grad_year')) },
    prefs: {
      locations: list(f.get('locations')), work_mode: f.get('work_mode') || 'any',
      min_duration_months: num(f.get('min_duration_months')) || null, stipend_min: num(f.get('stipend_min')) || null,
      domains: list(f.get('domains')),
    },
    companies: m === 'broad' ? [] : String(f.get('companies') || '').split('\n').map((x) => x.trim()).filter(Boolean),
    about_text: ($('#quick').value || '').trim() || null, // the backend reads it once for skills; never stored
    resume_text: (f.get('resume_text') || '').trim() || null,
    allow_agent: f.get('allow_agent') === 'on',
    max_agent_runs: Number(f.get('max_agent_runs')),
  };
}

function formProblem(body) {
  const err = $('#form-error');
  const fail = (msg, field) => {
    toggleDetails(true);
    err.textContent = msg;
    err.hidden = false;
    form.elements[field]?.focus();
    return true;
  };
  err.hidden = true;
  if (!body.profile.roles.length) return fail('Add at least one role, like “SDE intern”. You can type it above or under Roles.', 'roles');
  if (body.mode !== 'broad' && !body.companies.length) return fail('Hybrid and Target companies need at least one company name or careers-page URL. Add one, or switch to Broad.', 'companies');
  const y = body.profile.grad_year;
  if (y != null && (y < 2020 || y > 2035)) return fail('Graduation year should be between 2020 and 2035.', 'grad_year');
  return false;
}

// ------------------------------------------------------------------ progress
function setBar(pct) {
  const bar = $('#bar');
  bar.firstElementChild.style.width = `${pct}%`;
  bar.setAttribute('aria-valuenow', String(Math.round(pct)));
}

function markStage(stage) {
  const i = stageIndex(stage);
  if (i > state.stage) { state.stage = i; setBar(((i + 0.5) / STAGES.length) * 100); }
}

function logLine(text, cls = '', ts) {
  const li = document.createElement('li');
  li.className = cls;
  li.innerHTML = `<time>${clock(ts)}</time>${text}`;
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
      logLine(esc(ev.message), '', ev.ts);
      break;
    case 'source_error': {
      state.errors.push(ev);
      const where = safeUrl(ev.source) ? host(ev.source) : ev.source;
      logLine(`Couldn't read ${esc(where)}: ${esc(ev.reason)}`, 'err', ev.ts);
      $('#count-failures').textContent = String(state.errors.length);
      break;
    }
    case 'budget':
      $('#budget').textContent = `${ev.search} searches · ${ev.fetch_urls} pages fetched · ${ev.ats_json} ATS feeds · `
        + `${ev.agent_runs} of ${ev.agent_cap} agent runs · ${ev.cache_hits} from cache`;
      break;
    case 'partial':
      markStage(ev.stage);
      state.rows = ev.rows;
      showResults();
      break;
    case 'result':
      state.rows = ev.rows;
      state.meta = ev.meta;
      state.errors = ev.meta?.source_errors ?? state.errors;
      showResults();
      break;
    case 'fatal':
      logLine(`Search stopped: ${esc(ev.message)}`, 'fatal', ev.ts);
      $('#progress-title').textContent = 'Search stopped';
      $('#progress').classList.add('failed');
      break;
    case 'end':
      if (ev.status === 'done') {
        setBar(100);
        const open = state.rows.filter((r) => r.result.status === 'open').length;
        $('#progress-title').textContent = `Done. ${state.rows.length} internships, ${open} confirmed open.`;
      }
      break;
    default:
      break;
  }
}

function setRunning(on) {
  state.running = on;
  document.body.classList.toggle('searching', on); // the orb breathes while a search runs
  $('#search-btn').disabled = on;
  $('#search-btn').textContent = on ? 'Searching…' : 'Find internships';
  $('#rerun-btn').disabled = on || !state.jobId;
  $('#rescore-btn').disabled = on || !state.meta;
}

async function runSearch(reuse) {
  applyQuick();
  const body = readForm();
  if (formProblem(body)) return;
  if (reuse && state.jobId) body.session_id = state.jobId;
  Object.assign(state, { rows: [], meta: null, errors: [], stage: -1, scrolledToResults: false });
  state.expanded.clear();
  if (!reuse) state.jobId = null;
  $('#count-failures').textContent = '';
  $('#progress').hidden = false;
  $('#progress').classList.remove('failed');
  $('#progress-title').textContent = 'Searching…';
  $('#progress-job').textContent = '';
  $('#log').innerHTML = '';
  $('#budget').textContent = '';
  $('#results-area').hidden = true;
  setBar(2);
  setRunning(true);
  $('#progress').scrollIntoView({ behavior: 'smooth', block: 'start' });
  try {
    await startSearch(body, onEvent);
  } catch (err) {
    $('#progress').classList.add('failed');
    if (err.status) {
      logLine(`Search not started: ${esc(err.message)}`, 'fatal');
      $('#progress-title').textContent = 'Check the form';
    } else {
      logLine(`Couldn't reach the backend at ${esc(API_URL)} (${esc(err.message)}). Start it with: cd backend && uvicorn src.api:app --port 8000`, 'fatal');
      $('#progress-title').textContent = 'Backend not reachable';
    }
  } finally {
    setRunning(false);
    renderAll();
  }
}

// ------------------------------------------------------------------ results table
const rowKey = (r) => `${r.result.apply_url}|${r.result.source_url}`;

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
  return !f.q || `${x.role_title} ${x.company} ${x.location} ${x.skills_required.join(' ')}`.toLowerCase().includes(f.q);
}

function sorted(rows) {
  const by = $('#sort').value;
  const out = rows.map((r, i) => ({ r, i }));
  const dl = (x) => (/^\d{4}-/.test(x.deadline) ? x.deadline : x.deadline === 'rolling' ? '9998' : '9999');
  const cmp = {
    rank: (a, b) => a.i - b.i,
    deadline: (a, b) => dl(a.r.result).localeCompare(dl(b.r.result)) || a.i - b.i,
    stipend: (a, b) => (b.r.extra?.stipend_inr_month ?? -1) - (a.r.extra?.stipend_inr_month ?? -1) || a.i - b.i,
    company: (a, b) => a.r.result.company.localeCompare(b.r.result.company) || a.i - b.i,
  }[by];
  return out.sort(cmp).map((x) => x.r);
}

const chips = (arr, cls) => (arr?.length ? `<span class="chips">${arr.map((s) => `<span class="chip ${cls}">${esc(s)}</span>`).join('')}</span>` : '<span class="muted">None</span>');

function rowHtml(r) {
  const x = r.result;
  const e = r.extra || {};
  const key = rowKey(r);
  const open = state.expanded.has(key);
  const domain = e.source_domain || host(x.source_url);
  const tags = [
    e.from_target ? '<span class="tag target">your company</span>' : '',
    ...(e.red_flags || []).map((f) => `<span class="tag flag">${esc(f)}</span>`),
  ].join(' ');
  const main = `<tr class="row ${esc(x.status)}" data-key="${esc(key)}" aria-expanded="${open}">
    <td><span class="score-pill ${x.match_score < 40 ? 'low' : ''}" title="${esc(e.label || '')} match">${esc(x.match_score)}</span></td>
    <td><button type="button" class="role" aria-expanded="${open}">${esc(x.role_title)}</button>
      <span class="sub company">${x.company === NS ? 'Company not stated' : esc(x.company)} ${tags}</span></td>
    <td>${orNS(x.location)}<span class="sub">${x.work_mode === NS ? 'mode not stated' : esc(x.work_mode)}</span></td>
    <td>${orNS(x.stipend)}</td>
    <td>${fmtDeadline(x.deadline)}</td>
    <td><span class="domain">${favicon(domain)}${esc(domain)}</span><span class="sub"><span class="tag">${esc(TYPE_LABEL[x.source_type] || x.source_type)}</span></span></td>
    <td><span class="dot ${esc(x.status)}">${esc(x.status[0].toUpperCase() + x.status.slice(1))}</span><span class="sub">checked ${relTime(x.retrieved_at)}</span></td>
  </tr>`;
  if (!open) return main;
  const mr = x.match_rationale || {};
  const comps = e.components || {};
  const max = e.max_components || {};
  const sources = (x.all_source_urls || []).map((u) => extLink(u, `${favicon(host(u))}${esc(host(u))}`)).join('');
  return `${main}<tr class="detail"><td colspan="7"><div class="detail-grid">
    <div>
      ${mr.explanation ? `<h4>Why it matches</h4><p>${esc(mr.explanation)}</p>` : ''}
      <h4>Skills you have</h4>${chips(mr.matched_skills, 'ok')}
      <h4>Skills you're missing</h4>${chips(mr.missing_skills, 'miss')}
      ${e.responsibilities?.length ? `<h4>What you'd do (as posted)</h4><ul>${e.responsibilities.map((l) => `<li>${esc(l)}</li>`).join('')}</ul>` : ''}
      <h4>Eligibility (as posted)</h4><p>${orNS(x.eligibility)}</p>
      <h4>Duration</h4><p>${orNS(x.duration)}</p>
    </div>
    <div>
      <h4>Why this appears</h4>
      <p>Found via ${esc((e.discovered_via || []).join('; ') || 'not recorded')}. ${esc(e.classifier_reason || '')}${e.classifier_reason ? '.' : ''}
        Read by ${esc(e.extraction_method || 'n/a')}.${e.status_detail ? ` Status: ${esc(e.status_detail)}.` : ''}</p>
      ${Object.keys(max).length ? `<h4>Score breakdown</h4><table class="points">${Object.keys(max).map((k) => `<tr><td>${esc(k.replace('_', ' / '))}</td><td class="num">${esc(Math.round((comps[k] ?? 0) * 10) / 10)} / ${esc(max[k])}</td></tr>`).join('')}</table>` : ''}
      ${(e.why_not_higher || []).length ? `<h4>Why not higher</h4><ul>${e.why_not_higher.map((l) => `<li>${esc(l)}</li>`).join('')}</ul>` : ''}
      ${e.below_prefs?.length ? `<h4>Below your preferences</h4><p>${esc(e.below_prefs.join(', '))}</p>` : ''}
      <h4>Sources</h4><p class="sources">${sources || '<span class="muted">None</span>'}</p>
      <div class="detail-actions">
        ${safeUrl(x.apply_url) ? extLink(x.apply_url, 'Apply on the official page', 'btn btn-primary btn-sm') : ''}
        ${safeUrl(x.preferred_source) && x.preferred_source !== x.apply_url ? extLink(x.preferred_source, 'Open source page', 'btn btn-outline btn-sm') : ''}
      </div>
    </div>
  </div></td></tr>`;
}

function renderResults() {
  const f = filters();
  const shown = sorted(state.rows.filter((r) => keep(r, f)));
  const low = state.rows.filter((r) => r.result.match_score < 40).length;
  const meta = state.meta || {};
  $('#count-results').textContent = state.rows.length ? String(state.rows.length) : '';
  $('#results-summary').textContent = state.rows.length
    ? `Showing ${shown.length} of ${state.rows.length}${low && !f.showLow ? ` · ${low} under 40 hidden` : ''}`
      + (state.meta ? '' : ' · still searching, more may appear')
      + (meta.ranking ? ` · ranked by ${meta.ranking}` : '')
    : '';
  // your companies first, as their own block, in rank order only
  const target = $('#sort').value === 'rank' ? shown.filter((r) => r.extra?.from_target) : [];
  const rest = shown.filter((r) => !target.includes(r));
  let html = target.map(rowHtml).join('');
  if (target.length && rest.length) html += '<tr class="group"><td colspan="7" class="muted small">Everything else</td></tr>';
  html += rest.map(rowHtml).join('');
  $('#results-list').innerHTML = html;
  $('#results-table').hidden = !shown.length;
  $('#results-empty').innerHTML = shown.length ? '' : emptyState();
  const ready = Boolean(state.meta && state.jobId);
  for (const fmt of ['csv', 'json', 'ics']) {
    const a = $(`#exp-${fmt}`);
    a.classList.toggle('disabled', !ready);
    if (ready) a.href = exportUrl(state.jobId, fmt); else a.removeAttribute('href');
  }
}

function emptyState() {
  if (state.running) return '<div class="empty"><p>Waiting for the first results…</p></div>';
  if (state.rows.length) {
    return '<div class="empty"><h3>Nothing matches these filters.</h3><p>Clear the search box, tick Closed, or include scores under 40.</p></div>';
  }
  const m = state.meta;
  if (!m) return '';
  const b = m.budget || {};
  const dropped = (m.dropped || []).length;
  const errs = (m.source_errors || []).length;
  const tips = [];
  if (m.search_mode !== 'discover') tips.push('try Broad mode');
  if ((m.prefs?.locations || []).length) tips.push('loosen location');
  tips.push('add a role variant like “software intern”');
  return `<div class="empty"><h3>No open internships matched.</h3>
    <p>We read ${b.fetch_urls ?? 0} pages and ${b.ats_json ?? 0} ATS feeds. ${dropped} weren't internships${errs ? `, and ${errs} sources couldn't be read (see Failed sources)` : ''}.</p>
    <p>Next: ${esc(tips.join(', '))}.</p></div>`;
}

const tableOf = (obj, k1, k2) => {
  const entries = Object.entries(obj || {});
  if (!entries.length) return '<p class="muted">Nothing yet.</p>';
  return `<table><thead><tr><th>${k1}</th><th>${k2}</th></tr></thead><tbody>${entries.map(([k, v]) => `<tr><td>${esc(k)}</td><td class="num">${esc(v)}</td></tr>`).join('')}</tbody></table>`;
};

function renderCoverage() {
  const m = state.meta;
  if (!m) { $('#coverage').innerHTML = '<p class="muted">Shown when the search finishes.</p>'; return; }
  const c = m.coverage || {};
  const dropped = m.dropped || [];
  $('#coverage').innerHTML = `
    <div class="cov-grid">
      <div class="box"><h4>Results by source</h4>${tableOf(c.by_source_type, 'Source', 'Results')}</div>
      <div class="box"><h4>Results by status</h4>${tableOf(c.by_status, 'Status', 'Results')}</div>
      <div class="box"><h4>Failures by kind</h4>${tableOf(c.failures_by_category, 'Kind', 'Sources')}</div>
      <div class="box"><h4>TinyFish usage</h4>${tableOf(m.budget, 'Counter', 'Count')}</div>
    </div>
    <div class="box"><h4>Read but not internships (${dropped.length})</h4>
      ${dropped.length ? `<table><thead><tr><th>Title</th><th>Company</th><th>Why dropped</th><th>Page</th></tr></thead><tbody>${dropped.map((d) => `<tr><td>${esc(d.role_title ?? '')}</td><td>${esc(d.company ?? '')}</td><td>${esc(d.reason ?? '')}</td><td>${extLink(d.url, esc(host(d.url) || 'page'))}</td></tr>`).join('')}</tbody></table>` : '<p class="muted">None.</p>'}
    </div>`;
}

function renderFailures() {
  const errs = state.meta?.source_errors ?? state.errors;
  $('#count-failures').textContent = errs.length ? String(errs.length) : '';
  $('#failures').innerHTML = errs.length
    ? `<div class="box"><table><thead><tr><th>Source</th><th>Kind</th><th>What happened</th><th>Stage</th></tr></thead><tbody>
        ${errs.map((e) => `<tr><td>${safeUrl(e.source) ? extLink(e.source, `${favicon(host(e.source))} ${esc(host(e.source))}`, 'domain') : esc(e.source)}</td><td><span class="tag">${esc(e.category)}</span></td><td>${esc(e.reason)}</td><td>${esc(e.stage)}</td></tr>`).join('')}
       </tbody></table><p class="muted small">Login walls and CAPTCHAs are listed here and never bypassed. The search carries on without these sources.</p></div>`
    : '<div class="box"><p class="muted">Every source was read.</p></div>';
}

function renderGap() {
  const gaps = state.meta?.skill_gap || [];
  $('#gap').innerHTML = gaps.length
    ? `<div class="box"><ul class="gap">${gaps.map((g) => `<li><b>${esc(g.skill)}</b>: missing in ${esc(g.missing_in)} of your top ${esc(g.of_top)} matches. ${g.resource_url ? extLink(g.resource_url, esc(g.resource_title || 'A free course')) : 'No free course found.'}</li>`).join('')}</ul>
       <p class="muted small">Each link is the top search result for a free course on that skill, not an endorsement.</p></div>`
    : `<div class="box"><p class="muted">${state.meta ? 'Your top matches don\'t ask for anything you\'re missing.' : 'Shown when the search finishes.'}</p></div>`;
}

function renderNote() {
  const at = state.meta?.generated_at;
  $('#timestamp-note').textContent = `${at ? `Checked ${relTime(at)}.` : 'Checking now.'} Listings change; confirm details on the official page before you apply.`;
}

function renderAll() {
  renderResults(); renderCoverage(); renderFailures(); renderGap(); renderNote();
  setRunning(state.running);
}

function showResults() {
  $('#results-area').hidden = false;
  if (state.meta) renderAll(); else { renderResults(); renderNote(); }
  if (!state.scrolledToResults) {
    state.scrolledToResults = true;
    $('#results-area').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

// ------------------------------------------------------------------ re-score + compare
async function doRescore(profile, prefs) {
  return (await rescore({ session_id: state.jobId, profile, prefs, mode: mode() })).rows;
}

async function rescoreOnly() {
  applyQuick();
  const btn = $('#rescore-btn');
  btn.disabled = true;
  try {
    const { profile, prefs } = readForm();
    state.rows = await doRescore(profile, prefs);
    renderResults();
  } catch (err) {
    $('#form-error').textContent = `Re-score failed: ${err.message}`;
    $('#form-error').hidden = false;
  } finally { setRunning(false); }
}

async function compare() {
  const out = $('#compare');
  const a = readForm();
  const b = { roles: list($('#cmp-roles').value), skills: list($('#cmp-skills').value), grad_year: num($('#cmp-grad').value) };
  if (!b.roles.length) { out.innerHTML = '<p class="form-error">Enter at least one role for profile B.</p>'; return; }
  out.innerHTML = '<p class="muted">Scoring…</p>';
  try {
    const [ra, rb] = await Promise.all([doRescore(a.profile, a.prefs), doRescore(b, a.prefs)]);
    const pos = new Map(rb.map((r, i) => [rowKey(r), [i + 1, r.result.match_score]]));
    out.innerHTML = `<table><thead><tr><th>Role</th><th>Company</th><th>Rank A</th><th>Score A</th><th>Rank B</th><th>Score B</th><th>Change</th></tr></thead><tbody>
      ${ra.map((r, i) => {
        const [rk, sc] = pos.get(rowKey(r)) || ['–', '–'];
        const d = typeof rk === 'number' ? rk - (i + 1) : null;
        return `<tr><td>${esc(r.result.role_title)}</td><td>${esc(r.result.company)}</td><td class="num">${i + 1}</td><td class="num">${esc(r.result.match_score)}</td><td class="num">${esc(rk)}</td><td class="num">${esc(sc)}</td><td class="num">${d == null ? '' : d > 0 ? `down ${d}` : d < 0 ? `up ${-d}` : 'same'}</td></tr>`;
      }).join('')}
    </tbody></table>`;
  } catch (err) {
    out.innerHTML = `<p class="form-error">Compare failed: ${esc(err.message)}</p>`;
  }
}

// ------------------------------------------------------------------ wiring
let quickTimer;
$('#quick').addEventListener('input', () => { clearTimeout(quickTimer); quickTimer = setTimeout(applyQuick, 200); });
for (const name of ['roles', 'skills', 'grad_year', 'degree']) {
  form.elements[name].addEventListener('input', () => touched.add(name));
}
$$('input[name=mode]').forEach((r) => r.addEventListener('change', updateModeUi));
$('#details-toggle').addEventListener('click', () => toggleDetails());
$('input[name=max_agent_runs]').addEventListener('input', (e) => { $('#agent-out').textContent = e.target.value; });
$('#f-minscore').addEventListener('input', (e) => { $('#minscore-out').textContent = e.target.value; });
$('#filters').addEventListener('input', renderResults);
$('#resume-file').addEventListener('change', async (e) => {
  const file = e.target.files?.[0];
  if (file) form.elements.resume_text.value = await file.text();
});
form.addEventListener('submit', (e) => { e.preventDefault(); runSearch(false); });
$('#quick').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); runSearch(false); } });
$('#rerun-btn').addEventListener('click', () => runSearch(true));
$('#rescore-btn').addEventListener('click', rescoreOnly);
$('#cmp-btn').addEventListener('click', compare);
$('#results-list').addEventListener('click', (e) => {
  const tr = e.target.closest('tr.row');
  if (!tr || e.target.closest('a')) return;
  const key = tr.dataset.key;
  if (state.expanded.has(key)) state.expanded.delete(key); else state.expanded.add(key);
  renderResults();
});
$$('.tabs [role=tab]').forEach((tab) => tab.addEventListener('click', () => {
  $$('.tabs [role=tab]').forEach((t) => t.setAttribute('aria-selected', String(t === tab)));
  $$('.tab').forEach((p) => { p.hidden = p.dataset.panel !== tab.dataset.tab; });
}));
setInterval(() => { if (state.rows.length) { renderResults(); renderNote(); } }, 60_000); // keep "x min ago" honest

updateModeUi();
checkBackend();
getModes().then((m) => { state.modes = m; updateModeUi(); }).catch(() => {});
