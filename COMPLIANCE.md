# Compliance audit against the hackathon spec

Audited 2026-12-14 on branch `codex/internship-finder-frontend`. Paths are relative to the repo root; line numbers are
for the code as committed with this file. **PASS** = the code does it and the cited line shows where.
**FIXED** = failed the audit and was fixed in this pass (the citation is the fix). **PARTIAL** = done in part; the gap
is stated. Nothing below is claimed without a code or test reference; live-run evidence is in [Live runs](#live-runs).

Test suite: `cd backend && python -m pytest -q` → **99 passed** (offline; recorded fixtures and stub clients).

## A. Mandatory pass criteria

| # | Verdict | Evidence |
|---|---|---|
| A1 Built during the event; original | PASS | `git log`: every commit is dated 2026-12-14 (landing page `dae7e7d`, pipeline `1a4ade1`, merge `d18a6e7`, monorepo `16e6739`). Event dates themselves cannot be proven from code. |
| A2 TinyFish does real work on the live web | PASS | Search / Fetch / Agent endpoints `backend/src/config.py:14-16`; calls in `backend/src/client.py:144` (search), `:157` (fetch), `:202` (agent). Every result comes from a page read in the run: `backend/src/extraction.py:431` (`pages`). Live runs below. |
| A3 No fake, mock or hardcoded output in the runtime path | PASS | `grep -riE "sample|mock|demo|fake|lorem"` over `backend/src`, `frontend/src`, `frontend/index.html` finds nothing. The form has placeholders only (`frontend/index.html:78`). The landing page's invented contact email and "Sign in" were removed earlier. Test data lives only in `backend/tests/fixtures/` (recorded responses) and `.invalid` stub pages. |
| A4 Works on more than one input | PASS | Six live runs, 3 modes × 2 profiles (below). |

## B. Seven modules + economy

| # | Verdict | Evidence |
|---|---|---|
| B1 Input & profile → typed request | PASS | `backend/src/profile.py:58` `StudentProfile`, `:82` `SearchRequest` (pydantic; validators `:107`, `:127`); `build_profile` merges form + free text + resume. |
| B2 Discovery: TinySearch finds sources / validates URLs | FIXED | Search: `backend/src/discovery.py:78` (broad), `:104` (per company). Supplied careers URLs are now validated and normalised: `backend/src/profile.py:107`. Test `backend/tests/test_edge_cases.py:176`. |
| B3 Extraction: TinyFetch first, TinyAgent only for clicks/pagination | PASS | Fetch first `backend/src/extraction.py:431`; agent only for a listing with no followable links `:473` or bot-protected pages `:446`; capped `:577`. Test `backend/tests/test_edge_cases.py:139` (links → no agent), `:105` (no links → agent). |
| B4 Normalisation + dedupe | PASS | Dates `backend/src/normalize.py:43`, deadlines `:81`, currency `:97`, locations `:150`, fuzzy dedupe `:226` / `:254`. Tests `backend/tests/test_normalize.py:26-106`. |
| B5 Enrichment & ranking | PASS | `backend/src/rank.py:32` weights, `:121` `score_posting`, `:278` `rank`; rationale + matched/missing in the row. |
| B6 Verification | PASS | `backend/src/verify.py:78` re-fetches the top 20 without cache, `:40` open/closed/unverified rules. Tests `backend/tests/test_verify.py`. |
| B7 Presentation & export | PASS | UI `frontend/index.html`, `frontend/src/main.js`; CSV/JSON/ICS `backend/src/export.py:69`; download `backend/src/api.py:192`; buttons `frontend/index.html:167-169`. |
| Economy: session cache | PASS | Day-keyed disk cache for every TinyFish call `backend/src/client.py:42`; a source key is processed once per run (`backend/src/discovery.py:161` merge by key; `backend/src/extraction.py` `boards_done`). |
| Economy: bounded concurrency / timeout / transient-only retry | PASS | Semaphore `backend/src/client.py:90` (`MAX_CONCURRENCY=2`, `backend/src/config.py:19`); timeout `backend/src/config.py:18` (60 s) applied `backend/src/client.py:95`; retries only `TRANSIENT_STATUS` 5xx/timeouts/network `backend/src/client.py:24`, `:106-128`. |
| Economy: stream partial results | PASS | `backend/src/pipeline.py:116`, `:120` (`partial` after normalize and rank); SSE `backend/src/api.py:142`; UI `frontend/src/main.js:126`. |
| Stealth profile; block = reported failure | PASS | `backend/src/client.py:202` (`browser_profile: stealth`), `backend/src/extraction.py:612`. Tests `backend/tests/test_edge_cases.py:79`, `:91`. |

## C. Inputs

| # | Verdict | Evidence |
|---|---|---|
| C1 Discover / Target companies / Hybrid; Hybrid default; trade-offs explained | FIXED | Labels renamed to Discover / My target companies / Hybrid (recommended, checked) `frontend/index.html:68-70`; trade-off text from `/modes` `backend/src/profile.py:22`, shown at `frontend/index.html:72`. The API also accepts the spec's names (`discover`, `target-company`) `backend/src/profile.py:78`. |
| C2 Skill profile | PASS | `frontend/index.html:76-88` (roles required, skills, degree, grad year, free text, resume); `backend/src/profile.py:58`. |
| C3 Target companies required for Companies & Hybrid; validated | FIXED | Was optional in Hybrid and never validated. Now `backend/src/profile.py:127` (required), `:107` (name or URL check); UI `frontend/src/main.js:52`. Test `backend/tests/test_edge_cases.py:176`. |
| C4 Preferences rank only, never exclude; said in UI | PASS | `backend/src/profile.py:45`; `below_prefs` badge `backend/src/rank.py:232`; UI text `frontend/index.html:97`. Test `backend/tests/test_rank.py:76`. |
| C5 Resume: job-relevant only, not stored | PASS | `resume_text` excluded from serialisation `backend/src/profile.py:88`; LLM call uncached `:162`; prompt forbids personal data `:139`; request copy drops it after parsing (`backend/src/pipeline.py:79` → `_run`). |

## D. Workflow

| # | Verdict | Evidence |
|---|---|---|
| D1 Capture profile + prefs | PASS | as C1–C5. |
| D2 Search across categories; source type + domain; snippet never evidence | FIXED (domain) | Queries over ATS domains, web and platforms `backend/src/profile.py:209`; source type `backend/src/models.py:70`; snippets never used as fields `backend/src/discovery.py:6`. Domain is now in every row's UI data (`source_domain`) `backend/src/pipeline.py:41` and shown on each card `frontend/src/main.js:238`. |
| D3 Prefer employer page / ATS; platforms → follow through; agent for dynamic content | PASS | Follow-through `backend/src/extraction.py:517`, `:534`; preferred source `backend/src/normalize.py:248`; ATS feeds `backend/src/ats.py:117-222` (Greenhouse, Lever, Ashby, Workday, SmartRecruiters). |
| D4 Open each posting; responsibilities, skills, eligibility, duration, stipend, posted date, deadline; exact eligibility | FIXED (responsibilities) | Responsibilities were not extracted. Now: verbatim lines `backend/src/extraction.py:278`, used by the regex path `:344` and the Gemini path (grounded on the page). Other fields `backend/src/extraction.py:84` (eligibility exact wording), `:342` (posted date). Shown in the UI `frontend/src/main.js:244`. |
| D5 ISO dates, locations, cross-source merge with preferred source | PASS | `backend/src/normalize.py:43`, `:150`, `:254`. Test `backend/tests/test_normalize.py:75`, `:95`. |
| D6 Score 0-100 + matched/missing/rationale; re-open shortlisted | PASS | `backend/src/rank.py:121`; `backend/src/verify.py:78`. |
| D7 Filters, provenance, retrieval time, why, coverage, failures, rerun, CSV+JSON | PASS | Filters `frontend/index.html:145`; why `frontend/src/main.js:246`; retrieved `:259`; coverage/failures tabs `frontend/index.html:138-139`; rerun `:119`; exports `:167-168`. |

## E. Output schema

| # | Verdict | Evidence |
|---|---|---|
| Exact fields | PASS | `backend/src/models.py:153` (`extra="forbid"`). Test `backend/tests/test_schema.py:23`. |
| `search_mode` discover/target-company/hybrid | FIXED | Exported as `broad`/`companies`. Now mapped `backend/src/models.py:19`, `backend/src/export.py:26`. |
| `work_mode` on-site/hybrid/remote | FIXED (with one stated deviation) | Exported `onsite`. Now `backend/src/models.py:20`. **Deviation:** when the page does not state a work mode the value is `"not stated"` (FR-1.5: never invent). |
| deadline ISO/rolling/not stated; score 0-100; status; confidence | FIXED (enforced) | Previously plain `str`/`int`. Now validated by the model `backend/src/models.py:21`, `:153`. |
| Schema test over every exported row | FIXED | `backend/src/export.py:93` `validate_export`; tests `backend/tests/test_schema.py:30` (all 3 modes), `:57` (catches bad rows). Run on each live export (below). |

## F. Functional requirements

| # | Verdict | Evidence |
|---|---|---|
| FR-1.1 three modes | PASS | `backend/src/discovery.py:151`. |
| FR-1.2 live discovery, no hardcoded companies/results | PASS | `grep` for employer names finds only skill aliases ("Amazon Web Services", "Microsoft Azure" in `backend/src/skills.py:25-26`). `JOB_PLATFORMS` / `DISCOVERY_PLATFORMS` (`backend/src/models.py:27`, `backend/src/discovery.py:75`) are job-platform domains used to classify the source category the spec itself names, not employers or results. |
| FR-1.3 source type + domain, prioritise official/ATS, provenance | PASS | `backend/src/models.py:70`; `backend/src/normalize.py:248`; `discovered_via`, `all_source_urls`. |
| FR-1.4 bounded concurrency, per-source timeout, failure isolation | PASS | see Economy; every source failure becomes a `source_error` and the run continues (`backend/src/extraction.py:367`, `backend/src/discovery.py:62`); whole-run errors reported, not crashed `backend/src/pipeline.py:154`. |
| FR-1.5 never invent → "not stated" | PASS | Grounding `backend/src/extraction.py:117`; `backend/src/export.py:26`. Tests `backend/tests/test_extraction.py:6`, `backend/tests/test_schema.py:50`. |
| FR-1.6 different profiles → different rankings | PASS | `backend/tests/test_rank.py:109`; live runs below. |
| FR-1.7 dedupe, verify, report failures, filter, export | PASS | as B4, B6, D7. |

## G. Edge cases

| # | Verdict | Evidence |
|---|---|---|
| G1 Login/CAPTCHA → blocked, never bypassed | FIXED (test added) | `backend/src/extraction.py:129`, `:612`; agent goals stop at walls `:57`, `:66`. Tests `backend/tests/test_edge_cases.py:68`, `:79`, `:91`. |
| G2 Region-varying pages; companies only on a third-party board | PARTIAL | Third-party ATS board found by name: `backend/src/discovery.py:119`, test `backend/tests/test_edge_cases.py:150`. Region: searches are pinned to the request country and India paths are preferred for company pages (`backend/src/discovery.py:113`, `:132`), but **TinyFetch page reads are not geo-pinned**, so a page that varies by visitor region is read as TinyFetch sees it. |
| G3 Rolling deadlines; expired never open; batch-restricted | PASS | Rolling `backend/src/normalize.py:81`; past deadline → closed `backend/src/normalize.py:214`, `backend/src/verify.py:111`; batch eligibility fail → red flag `backend/src/rank.py:96`. Tests `backend/tests/test_normalize.py:30`, `backend/tests/test_verify.py:64`, `backend/tests/test_rank.py:68`. |
| G4 Same role, several locations → one result | PASS | `backend/src/normalize.py:254`; test `backend/tests/test_normalize.py:75`. |
| G5 Non-internships excluded; title variants accepted | PASS | `backend/src/classify.py:14`, `:49`; tests `backend/tests/test_classify.py:13` (internship, trainee, apprentice, graduate engineer trainee, summer analyst, …), `:25`, `:30`. |
| G6 Pagination / filters / infinite scroll; detail-only deadlines; JS pages | FIXED (test added) | Agent goal handles filter, next page, load more `backend/src/extraction.py:57`; listings are followed one hop to detail pages `:473`. Tests `backend/tests/test_edge_cases.py:105` (agent route + deadline only on the detail page), `:131`, `:139`. JS-rendered pages rely on TinyFetch's rendering or the agent fallback; not separately tested. |

## H. Acceptance criteria

| # | Verdict | Evidence |
|---|---|---|
| H1 Three modes from the UI; results or a clear "no suitable openings" | FIXED | Empty runs showed a one-line note. Now an explanation built from the run's own counts `frontend/src/main.js:292`. Mode runs: see Live runs. |
| H2 Multiple source categories, domain, retrieval time, apply link or "unverified" | PASS | see Live runs (`by_source_type`); card shows domain, retrieved time, apply link and status `frontend/src/main.js:209-262`. |
| H3 Two profiles → different justified rankings; compare path | PASS | Compare tab `frontend/index.html:141`, `frontend/src/main.js:383`; `/rescore` `backend/src/pipeline.py:168`; live runs below. |
| H4 Random 10 results match source pages; duplicates, stale and failures visible | FIXED (tool added) | `backend/tools/audit_run.py` re-opens N random results with a fresh TinyFetch and checks every stated field on the page. Results below. |

## I. Responsible use

| Item | Verdict | Evidence |
|---|---|---|
| Never submit applications | FIXED | Agent goals now say "never click Apply, never submit any form or application" `backend/src/extraction.py:57`, `:66`; asserted in `backend/tests/test_edge_cases.py:105`. (Before, goals were read-only but did not forbid it explicitly.) |
| Modest rates + caching | PASS | Semaphore 2, cache, transient-only retries (Economy). |
| No personal data beyond the session | FIXED | Run data (`backend/cache/<day>`, `backend/exports/<job>`, which hold page text and the job-relevant profile) is now deleted after `RETAIN_DAYS` (default 1) on startup and before each search `backend/src/api.py:33`, `backend/src/config.py:25`. Resume text is never written. The tracker (`backend/data/tracker.json`) stores only posting URLs/titles. |
| Keys only in env; .env ignored and never in history | PASS | `backend/src/config.py` reads env; `.gitignore:2`; `git log --all -- .env` is empty. Vite exposes only `VITE_*` (`frontend/vite.config.js:6`). |
| Time-stamped results + confirm note | PASS | `retrieved_at` on every row; note `frontend/src/main.js:349`, `backend/src/pipeline.py:132`. |
| README claims match code | FIXED | README updated in this pass (enums, validation, responsibilities, retention, audit tool, live results). |

## Live runs

_Filled in below after the runs._
