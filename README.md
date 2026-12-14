# Internship Finder

Finds internship postings that match a student's profile. It uses TinyFish for web search, page fetching and browser agents. Each result is followed back to the employer's own careers page or ATS where possible, ranked against the profile, and re-checked before it is shown. Every field comes from a page the tool actually read. When a page does not state a value, the field says `not stated`.

Stack: Python 3.11 + FastAPI backend (`backend/`), Vite + vanilla JS frontend (`frontend/`), optional Gemini for parsing, matching and rationales.

```
backend/    Python pipeline (src/), FastAPI app (src/api.py), CLI, tests, fixture recorder
frontend/   Vite app: landing page + finder UI (index.html, src/main.js, src/api.js)
.env        one file for both apps (git-ignored); copy .env.example
dev.sh / dev.ps1   start both apps
```

## Setup

Requires Python 3.11 and Node 18+.

```bash
py -3.11 -m venv .venv                    # python3.11 -m venv .venv elsewhere
.venv/Scripts/python -m pip install -r backend/requirements.txt   # .venv/bin/python elsewhere
cd frontend && npm install && cd ..
cp .env.example .env                      # then fill in the keys
```

`.env` (repo root, git-ignored):

```
TINYFISH_API_KEY=...
GEMINI_API_KEY=...                        # optional; without it the regex/alias-map fallbacks are used
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
VITE_API_URL=http://localhost:8000        # where the frontend finds the API
```

Vite reads this same file (`envDir: '..'`) but only exposes `VITE_*` variables to the browser, so the API keys stay on the server.

Optional backend overrides (defaults in `backend/src/config.py`): `GEMINI_MODEL` (default `gemini-3.5-flash-lite`), `GEMINI_EMBED_MODEL`, `TASK_TIMEOUT_S` (60), `MAX_CONCURRENCY` (2), `MAX_RETRIES` (2), `VERIFY_TOP_N` (20), `MAX_LLM_POSTINGS` (60), `FX_USD` etc. for currency rates.

## Run

```bash
./dev.sh                    # Git Bash / macOS / Linux: backend + frontend, Ctrl+C stops both
./dev.ps1                   # PowerShell: backend in a new window, frontend here
```

Or by hand, in two terminals:

```bash
cd backend  && ../.venv/Scripts/python -m uvicorn src.api:app --port 8000
cd frontend && npm run dev                       # http://localhost:5173
```

### API

| Method | Path | |
|---|---|---|
| POST | `/search` | Body: `{profile, mode, companies, prefs, about_text?, resume_text?, allow_agent, max_agent_runs, session_id?}`. Starts a job and streams Server-Sent Events: `job` (with `job_id`), `progress`, `source_error`, `budget`, `partial`, `result`, `fatal`, and finally `end`. The job keeps running if the client disconnects. |
| GET | `/jobs/{job_id}/events?after=N` | Re-attach to a running job's event stream. |
| GET | `/results/{job_id}` | Status (`running` / `done` / `failed`), progress log, failed sources, budget, and rows (partial while running). Finished jobs are also served from disk after a restart. |
| GET | `/export/{job_id}?format=csv\|json\|ics` | Download the exports. |
| POST | `/rescore` | Re-rank a finished job for another profile or prefs, without any TinyFish call. |
| GET | `/modes`, `/health` | Mode explanations; backend and Gemini status. |

If the SSE stream drops, the frontend falls back to polling `/results/{job_id}` every 2 s.

CLI, with no UI (from `backend/`):

```bash
python -m src.cli --roles "software engineer" --skills "python, sql, react" \
  --grad-year 2027 --degree "B.Tech" --mode hybrid --companies "<name or careers URL>" \
  --locations Bengaluru --work-mode hybrid --stipend-min 20000
```

Other flags: `--resume FILE`, `--min-duration`, `--domains`, `--no-agent`, `--max-agent-runs`, `--session`.

Tests (from `backend/`, offline, replaying recorded fixtures; the API and edge-case tests use stub clients):

```bash
python -m pytest -q
python tools/record_fixtures.py <session_id>   # refresh fixtures from a real run's cache
python tools/audit_run.py <job_id> --sample 10 # validate an export and re-check 10 random results on their live pages
```

`COMPLIANCE.md` maps every item of the hackathon spec to the code and tests that implement it, with the live-run results.

## Inputs

- **Search mode** (default Hybrid). The UI explains each trade-off. The API takes `broad | companies | hybrid` and also accepts the spec's names `discover` and `target-company`; exports always use `discover | target-company | hybrid`.
  - *Discover* (`broad`): searches ATS domains, the web and job platforms using 6–10 queries built from the profile. Wide coverage, more noise.
  - *My target companies* (`companies`): only the companies you list, by name or careers URL. Precise, but only as wide as your list.
  - *Hybrid*: both. Your companies get a +10 priority boost and their own "Your companies" section.
- **Target companies** are required in target-company and Hybrid mode. Each entry must be a name or a careers URL (`careers.example.com/jobs` is normalised to `https://…`); anything else is rejected with a 422 that the UI shows.
- Skills, roles, degree, branch and graduation year.
- **Resume text** (optional). Only job-relevant skills, tools, domains and roles are extracted. The resume text is excluded from every saved file and is never cached; the Gemini call for it runs with caching off.
- **Preferences**: location, work mode, minimum duration, minimum stipend, domains. These affect **ranking only**. Roles that miss a preference are kept and carry a "below your prefs" badge.

## Architecture (7 stages)

Module paths are relative to `backend/`.

All TinyFish traffic goes through `src/client.py`. It caches every response to disk, limits concurrency with a semaphore of 2, sets a 60 s timeout per task, and retries only 5xx errors, timeouts and network errors, at most 2 times.

| # | Stage | Module | What it does |
|---|---|---|---|
| 1 | Profile | `src/profile.py`, `src/skills.py` | Splits the input into skills, soft skills, domains, roles, degree and grad year. Skills are normalized through an alias map, plus Gemini when a key is present; Gemini output is kept only if it appears in the input text. Skill level: mentioned 1 / project 2 / work 3. Roles are expanded into a title family. Builds 6–10 search queries. |
| 2 | Discovery | `src/discovery.py`, `src/ats.py` | **Broad**: TinySearch over ATS domains, the web and platforms. **Companies**: a name triggers "<name> careers internship" and "<name> intern" searches. A careers page or ATS board is accepted only if its domain or board token matches the name; otherwise the company is reported as not found. Detects Greenhouse, Lever, Ashby, SmartRecruiters and Workday, and reads their public JSON APIs. |
| 3 | Extraction | `src/extraction.py` | Uses TinyFetch first, up to 10 URLs per request. Listing pages are followed one hop to their detail pages. Job-platform pages are used for discovery only: the code looks for the employer's link on the page, then runs a targeted search, then matches on title. TinyAgent runs only when a listing needs clicking or pagination, or when the Workday API refuses; it is capped per run. Bot-blocked pages get one TinyAgent run with the stealth browser profile, which counts against the agent cap. Login and CAPTCHA pages are reported as blocked and are never bypassed. |
| 3b | Fields + classify | `src/extraction.py`, `src/classify.py` | Gemini returns strict JSON with `{value, snippet}` for each field. A value is kept only if its snippet occurs verbatim on the page; otherwise the field is `not stated`. Without Gemini, a labelled-field regex does the same job. Eligibility is quoted exactly and parsed into batch years, degree and branch. Responsibilities are up to 8 lines copied verbatim from under a responsibilities-type heading (Gemini's lines are kept only if they occur on the page); they are shown in the UI, not exported, because the output schema is fixed. The deadline is never derived from the posted date. The classifier keeps intern wording or a duration of 12 months or less. It drops full-time roles that require 1+ years of experience and have no intern wording. Ambiguous cases go to an LLM tiebreak, and the reason is shown under "dropped". |
| 4 | Normalize + dedupe | `src/normalize.py` | Normalizes dates, deadlines (ISO / `rolling` / `not stated`), stipends (to INR per month, keeping the original text), duration, cities and work mode. Merge key: company, fuzzy title (token-set ratio ≥ 85) and city set. The same role in several cities becomes one card that keeps every URL. Preferred source: official > ATS > platform. |
| 5 | Rank | `src/rank.py` | Skills 40 (required skills count double; alias → related → Gemini embedding similarity), role 15, eligibility 15 (pass 15 / unclear 7 / fail 0 plus a red flag), location/mode 10, stipend/duration 10 (`not stated` = neutral 5), freshness 5 (full under 7 days, falling to 0 at 60), authority 5 (official 5 / ATS 4 / platform 2). Labels: Strong 80+, Good 60–79, Stretch 40–59; below 40 is hidden behind "show more". Gemini writes the rationale from the computed numbers only; without Gemini a template is used. |
| 6 | Verify | `src/verify.py` | Re-fetches the top 20 without the cache. **Open** = HTTP 200, an apply control, and no closed phrases. **Closed** = closed phrases, a 404, a redirect to the job list, or a past deadline. **Unverified** = blocked, timed out, or outside the top 20. Confidence = 0.4·authority + 0.3·verified + 0.2·completeness + 0.1·freshness. |
| 7 | Export | `src/export.py` | Writes `exports/<session>/internships.json` (results plus run metadata), `internships.csv` (the exact output columns) and `deadlines.ics` (only for postings with an ISO deadline). Every row is built through the `Result` model, which enforces the field list and enums; `validate_export()` re-checks a written export. |

Progress is streamed as Server-Sent Events from `POST /search` and shown live in the UI (stage tracker, log, budget line). Partial results appear after normalize and after rank. Failed sources (blocked, captcha, login, timeout, not found, parse error, HTTP error) are collected and the run continues.

### Output fields

`search_mode, company, role_title, source_type, source_url, location, work_mode, duration, stipend, eligibility, skills_required, deadline, apply_url, preferred_source, all_source_urls, retrieved_at, match_score, match_rationale{matched_skills, missing_skills, explanation}, status, confidence`

`role_title` and `eligibility` are kept exactly as posted (a leading markdown bullet or `Title:` label is stripped). `search_mode` is `discover | target-company | hybrid`; `source_type` is `official career site | employer-linked ATS | job platform`; `work_mode` is `on-site | hybrid | remote`, or `not stated` when the page doesn't say (the one deviation from the spec's enum, so nothing is guessed); `deadline` is an ISO date, `rolling` or `not stated`; `status` is `open | closed | unverified`; `match_score` is 0–100 and `confidence` 0–1.

A page is labelled `official career site` only when its domain matches the employer named on it; a page on an unrelated domain, or one where no employer can be identified, is labelled `job platform` and followed through to the employer where possible.

### UI (`frontend/`)

- **Form**: search mode with its trade-off explained, profile, optional free text and resume (.txt), target companies, preferences, and a TinyAgent budget.
- **Live progress**: a 7-stage tracker, a running log including each failed source, and TinyFish usage so far. Partial results appear after normalize and after rank.
- **Results tab**: filters (status, source type, work mode, min score, text), a "Your companies" section, and one card per internship with score and label, status and confidence, location / work mode / duration / stipend / deadline / eligibility as posted, matched and missing skills, source type, retrieval time, the apply link and the source page. "Why this appears · why not higher" shows how it was found, the classifier reason, the score breakdown and all source links.
- **Other tabs**: Coverage by source category and status (plus dropped non-internships with reasons), Failed sources with reasons, Skill gap with a free-course link per skill, and Compare profiles A vs B.
- **Buttons**: "Change prefs & re-run" reuses the job id, so today's cached pages are not paid for again. "Re-score only" re-ranks the saved postings without any TinyFish call.
- **Exports**: CSV, JSON and `.ics`.
- A note reminds users that results are time-stamped and must be confirmed on the official page before applying.

## TinyFish cost strategy

- **Cheapest tool first.** Public ATS JSON APIs cost no TinyFish credits. TinyFetch, which takes up to 10 URLs per request, comes next. TinyAgent is the last resort and is limited by a hard cap (`max_agent_runs`, at most 5; the UI slider defaults to 3). The agent can also be switched off entirely.
- **Disk cache** keyed by request and day (`cache/<YYYY-MM-DD>/`). A same-day re-run, or "Change prefs & re-run", hits the cache. Verification is the only step that bypasses it on purpose.
- **Bounded work**: broad mode reads at most 20 pages, Gemini enrichment is limited to 60 postings, and verification covers the top 20 only.
- **No wasted retries**: 4xx responses, blocks and 429s are not retried.
- The UI's budget box shows the live counts: searches, fetch requests and URLs, agent runs used against the cap, ATS JSON calls, cache hits and LLM calls.

Example from a real hybrid run (two target companies, no Gemini key): 8 searches, 37 fetched URLs, 0 agent runs (served from cache), and 43 cache hits, producing 29 results.

## Known limitations

- **Gemini path not tested live.** The Gemini path (profile parsing, field extraction, LLM tiebreak, embeddings, rationales) is written against the current REST API but has **not been run with a real key** yet. All end-to-end runs so far used the regex and alias-map fallbacks. Without Gemini, field extraction is weaker, more fields come out `not stated`, and skill matching is alias-based only.
- **No-LLM mode quality**: platform-sourced rows dominate when the employer page cannot be found. Some stipend strings are passed through as written, for example an annual figure without a unit.
- **Workday**: listings come from the public `cxs` jobs API and detail pages are read with TinyFetch, because the detail API returns 403. When the list API refuses, TinyAgent is used, within the cap.
- **Bot protection**: blocked sites get one stealth-profile TinyAgent run, within the agent cap. Login and CAPTCHA pages are reported, never bypassed. Sites that rate-limit (429) are reported and not retried.
- **Platform detection** is a set of domain rules plus company-name matching, not a full list of job boards.
- **Currency**: conversion uses an approximate static FX table, overridable with `FX_<CUR>` environment variables.
- **Cache granularity**: the cache is keyed by day, so a posting that changes during the day is not seen until verification re-fetches it, and verification covers the top 20 only.
- **Data retention**: `backend/cache/<day>` and `backend/exports/<job>` (fetched page text and the job-relevant profile: skills, roles, degree, graduation year) are deleted after `RETAIN_DAYS` (default 1) when the backend starts and before each search. Resume and free text are never written to disk.
- **Region-varying pages**: searches are pinned to the request's country and company pages under an India path are preferred, but TinyFetch page reads are not geo-pinned.
- **Company names from ATS feeds**: Lever and Ashby feeds do not carry the company name, so it is derived from the board token (for example `weekdayworks` → `Weekdayworks`) unless you typed the company yourself.
- **Tracker**: the backend keeps `GET/POST /tracker` (a local `backend/data/tracker.json`, not per-user), but the current frontend has no tracker view.
- **Not implemented**: the TinyMonitor alert stretch goal.
- **Tests**: they cover the classifier, normalize/dedupe, scoring, verification, extraction, edge cases (blocked pages, stealth, pagination via agent, third-party boards), the output schema and the job API, replaying recorded TinyFish responses or stub clients. They do not call the live APIs; `tools/audit_run.py` is the live check.
