// Thin client for the FastAPI backend. The base URL comes from VITE_API_URL (root .env).
export const API_URL = (import.meta.env.VITE_API_URL || 'http://localhost:8000').replace(/\/+$/, '');

async function asJson(res) {
  if (!res.ok) {
    let detail = '';
    try {
      const d = (await res.json()).detail;
      detail = Array.isArray(d) ? d.map((x) => String(x.msg || '').replace(/^Value error, /, '')).join('; ') : String(d ?? '');
    } catch { /* not JSON */ }
    const err = new Error(detail || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export const getHealth = () => fetch(`${API_URL}/health`).then(asJson);
export const getModes = () => fetch(`${API_URL}/modes`).then(asJson);
export const getResults = (jobId) => fetch(`${API_URL}/results/${encodeURIComponent(jobId)}`).then(asJson);
export const exportUrl = (jobId, format) => `${API_URL}/export/${encodeURIComponent(jobId)}?format=${format}`;

export const rescore = (body) => fetch(`${API_URL}/rescore`, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
}).then(asJson);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/**
 * POST /search and read its Server-Sent Events. Calls onEvent(ev) for every event.
 * If the stream breaks after the job id is known, falls back to polling GET /results/{job_id}
 * and reports the outcome as a synthetic "result" / "fatal" event, so the UI always settles.
 */
export async function startSearch(body, onEvent, { signal } = {}) {
  let jobId = null;
  let finished = false;
  const handle = (ev) => {
    if (ev.type === 'job') jobId = ev.job_id;
    if (ev.type === 'end') finished = true;
    onEvent(ev);
  };

  try {
    const res = await fetch(`${API_URL}/search`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(body), signal,
    });
    if (!res.ok) await asJson(res); // throws with the server's validation message
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
      let cut;
      while ((cut = buf.indexOf('\n\n')) !== -1) {
        const block = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        const data = block.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trimStart()).join('\n');
        if (data) handle(JSON.parse(data));
      }
    }
  } catch (err) {
    if (signal?.aborted) throw err;
    if (!jobId) throw err; // never reached the backend: let the caller show it
    onEvent({ type: 'progress', stage: 'connection', message: `stream interrupted (${err.message}); polling for results` });
  }

  if (finished || !jobId) return jobId;
  // Stream ended without an "end" event: poll until the job settles.
  for (;;) {
    const r = await getResults(jobId);
    if (r.status !== 'running') {
      if (r.status === 'done') onEvent({ type: 'result', session_id: jobId, rows: r.rows, meta: r.meta });
      else onEvent({ type: 'fatal', message: r.error || 'search failed' });
      onEvent({ type: 'end', job_id: jobId, status: r.status });
      return jobId;
    }
    await sleep(2000);
  }
}
