"""Stage 3: open every detail page, extract fields, classify, follow job platforms to the employer.

1. ATS sources -> public JSON feeds (Greenhouse, Lever, Ashby, Workday list API, SmartRecruiters).
   If a Workday board's API refuses, TinyAgent lists the internships instead (within budget).
2. Pages -> TinyFetch. Listing pages: internship links are followed one hop. A listing with no followable
   links (content behind clicks / pagination, custom careers sites) goes to TinyAgent (within budget).
3. Login walls and CAPTCHAs are reported as blocked, never bypassed. Pages TinyFetch reports as
   bot-protected get one TinyAgent run with the stealth browser profile; if it meets a login or CAPTCHA it
   stops and the page is reported as blocked.
4. Job-platform postings are followed through to the employer's ATS / careers page (links on the page,
   then a targeted TinySearch). The platform URL stays in all_source_urls.
5. enrich(): Gemini returns every field as {value, snippet}. A value is kept only if its snippet occurs
   verbatim in the page text (and the value occurs in the snippet); otherwise the field is "not stated".
   Without an LLM key, regex heuristics are used (they only ever copy text from the page).
6. classify(): internship classifier with stated reasons; ambiguous cases get an LLM tiebreak.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Callable
from urllib.parse import urlparse

from rapidfuzz import fuzz

from . import config
from .ats import AtsRef, detect_ats, load_board
from .classify import INTERN_WORDS, SELF_RE, classify, is_intern_title, tiebreak
from .client import SourceError, TinyFishClient
from .discovery import Source, name_matches
from .llm import LLM
from .models import Posting, canonical_url, domain_of, source_type_of
from .normalize import parse_duration_months
from .profile import SearchRequest
from .skills import canonical_skill, skills_in_text

Emit = Callable[..., None]

CUT_HEADINGS = re.compile(
    r"^#{1,4}\s*(similar (openings|jobs|internships)|people also viewed|other open roles|related jobs|"
    r"more jobs|similar searches|explore top content|recommended jobs|you may also like)\b", re.I | re.M)
LISTING_TITLE = re.compile(
    r"(\b\d[\d,]*\+?\s+[^|\n]{0,60}?\b(jobs|internships|openings|vacancies|vacancy|roles)\b)|"
    r"\b(jobs|internships|vacancies|openings) in\b|\(\d+\s+open roles?\)|\bopen roles\b|"
    r"^(jobs|internships|careers|open positions|job openings|current openings|search results)\b", re.I)
LISTING_PATH = re.compile(r"/(jobs|internships|careers|openings|positions|vacancies|search|join-us)(/|$|\?)", re.I)
DETAIL_HINT = re.compile(r"(intern|trainee|apprentice|graduate|co-?op|summer)", re.I)
SKIP_LINK = re.compile(r"/(posts|pulse|feed|blog|news|login|signup|register|share)(/|$)|mailto:|javascript:", re.I)
CAREERISH = re.compile(r"career|job|apply|opening|position|vacanc|intern|recruit", re.I)
CAPTCHA_RE = re.compile(r"verify (that )?you are (a )?human|are you a robot|captcha|security check|unusual traffic", re.I)
LOGIN_RE = re.compile(r"(sign|log) ?in to (view|continue|apply|see)|please (sign|log) ?in|login required", re.I)
INTERN_ANY = re.compile(rf"\b({INTERN_WORDS})\b", re.I)
FOLLOW_PER_PAGE = 6
FOLLOW_TOTAL = 25

AGENT_LIST_GOAL = (
    "This page lists jobs. Filter or scan it for INTERNSHIP-type roles (intern, trainee, apprentice, co-op, "
    "summer analyst, graduate engineer trainee). If there is a search box or filter, use it with 'intern'. "
    "If there is a 'next page' or 'load more' control, use it at most 2 times. Never click Apply, never submit "
    "any form or application, never create an account. If a login wall or CAPTCHA "
    'appears, stop immediately and respond {"blocked": "login"} or {"blocked": "captcha"}; never try to get past '
    'it. Otherwise respond with JSON only: {"listings": [{"role_title": exact title, "location": text or null, '
    '"url": absolute URL of that listing}]}'
)
AGENT_DETAIL_GOAL = (
    "Read the job posting on this page. Never click Apply, never submit any form or application. "
    "If a login wall or CAPTCHA appears, stop immediately and respond "
    '{"blocked": "login"} or {"blocked": "captcha"}; never try to get past it. Otherwise respond with JSON '
    'only: {"title": page heading, "text": the full visible text of the job posting, verbatim}'
)

FIELD_SYSTEM = (
    "You extract facts from ONE job posting page. For every field return {\"value\": ..., \"snippet\": ...} where "
    "snippet is an EXACT substring copied from the page text that states the value. If the page does not state "
    "a field, return {\"value\": null, \"snippet\": null}. Never infer: a deadline is never derived from a posted "
    "date; a stipend is never estimated. Copy role_title, location, duration, stipend, eligibility and deadline "
    "verbatim. Respond with JSON only."
)
FIELD_SCHEMA = """{
 "role_title": F, "company": F, "location": F,
 "work_mode": F (value one of remote|hybrid|onsite),
 "duration": F, "stipend": F,
 "eligibility": F (who may apply, exact wording),
 "eligibility_parsed": {"batch_years": [int], "degrees": [str], "branches": [str]},
 "deadline": F, "rolling_deadline": F (value true if applications are reviewed on a rolling basis),
 "posted_date": F,
 "skills": [{"name": str, "required": bool (false if 'nice to have'/'preferred'/'bonus'), "snippet": str}],
 "responsibilities": [str] (up to 8 lines copied EXACTLY from the page describing what the person will do),
 "employment_type": F, "years_experience_required": F (value int),
 "employer_url": one URL from LINKS that is this same job on the employer's own careers site or ATS, or null,
 "blocked": "login"|"captcha"|null
}  where F = {"value": ..., "snippet": ...}"""


# ---------------------------------------------------------------- helpers

def main_text(text: str) -> str:
    m = CUT_HEADINGS.search(text or "")
    return (text[: m.start()] if m else text or "").strip()


def _norm(s: str) -> str:
    s = re.sub(r"[*_`#>\[\]()|]", " ", str(s or ""))
    s = s.replace("–", "-").replace("—", "-").replace(" ", " ").replace("’", "'")
    return " ".join(s.lower().split())


def grounded(value, text: str) -> bool:
    """True if `value` occurs (whitespace/markdown-insensitive) in `text`."""
    if value is None or isinstance(value, (dict, list)):
        return False
    v = _norm(value)
    return bool(v) and v in _norm(text)


def accept(field, page_text: str, *, value_in_snippet: bool = True):
    """Return the field's value if its snippet is on the page (and the value is in the snippet), else None."""
    if not isinstance(field, dict):
        return None
    v, snip = field.get("value"), field.get("snippet")
    if v in (None, "", []) or not snip or not grounded(snip, page_text):
        return None
    if value_in_snippet and isinstance(v, str) and not grounded(v, snip):
        return None
    return v


def blocked_reason(page: dict) -> str | None:
    text = page.get("text") if isinstance(page.get("text"), str) else ""
    head = (page.get("title") or "") + "\n" + text[:1500]
    if len(text) < 2500 and CAPTCHA_RE.search(head):
        return "captcha"
    if len(text) < 2500 and LOGIN_RE.search(head):
        return "login"
    return None


def looks_like_listing(page: dict) -> bool:
    og = ((page.get("page_metadata") or {}).get("og") or {}).get("title") or ""
    title = (page.get("title") or "") + " " + og
    url = page.get("final_url") or page.get("url") or ""
    return bool(LISTING_TITLE.search(title)) or (
        bool(LISTING_PATH.search(urlparse(url).path + "/")) and not is_intern_title(title))


def detail_links(page: dict) -> list[str]:
    base = page.get("final_url") or page.get("url") or ""
    root = ".".join(domain_of(base).split(".")[-2:])
    out = []
    for link in page.get("links") or []:
        if not link.startswith("http") or SKIP_LINK.search(link) or canonical_url(link) == canonical_url(base):
            continue
        if not DETAIL_HINT.search(urlparse(link).path):
            continue
        if not (domain_of(link).endswith(root) or detect_ats(link)):
            continue
        if link not in out:
            out.append(link)
    return out


def title_similar(a: str, b: str) -> bool:
    return fuzz.token_set_ratio(_norm(a), _norm(b)) >= 85


def _clean_company(c: str | None) -> str | None:
    if not c:
        return None
    c = re.split(r"\s+[•|·]\s+|\s+[–—]\s+", c)[0]
    c = re.sub(r"\s+(job board|careers?|jobs|hiring)$", "", c.strip(), flags=re.I)
    return c.strip() or None


def clean_title(t: str | None) -> str:
    """Drop markdown / bullet residue and a leading 'Title:' label; the wording itself is kept as posted."""
    t = re.sub(r"^[\s*#>\-\u2022]+", "", t or "")
    t = re.sub(r"^(?:job\s+|role\s+|position\s+)?title\s*:\s*", "", t, flags=re.I)
    return t.replace("**", "").strip()


def _split_title(title: str) -> tuple[str, str | None]:
    t = " ".join((title or "").split())
    m = re.match(r"^(?P<role>.+?) at (?P<company>.+?)(?: [—–-] .+)?(?: \| .+)?$", t)
    if m:
        return m.group("role").strip(), _clean_company(m.group("company"))
    m = re.match(r"^(?P<company>.+?) (?:Internship|is hiring)\b.*?:\s*(?P<role>.+)$", t)
    if m:
        return m.group("role").strip(), m.group("company").strip()
    m = re.match(r"^(?P<company>[^|:]{2,60}?) is hiring (?:for )?(?:an? )?(?P<role>.+?)(?: \| .+)?$", t, re.I)
    if m:
        return m.group("role").strip(), m.group("company").strip()
    return re.split(r"\s+[|•]\s+|\s+[–—]\s+", t)[0].strip(), None


def page_to_posting(page: dict, via: str, retrieved_at: str | None, company_hint: str | None = None,
                    from_target: bool = False) -> Posting | None:
    """Detail page -> raw Posting, or None if nothing on it suggests an internship."""
    url = page.get("final_url") or page.get("url")
    og = (page.get("page_metadata") or {}).get("og") or {}
    title = og.get("title") or page.get("title") or ""
    text = page.get("text") if isinstance(page.get("text"), str) else ""
    main = main_text(text)
    role, company = _split_title(title)
    h = re.search(r"^#{1,3}\s+(.+)$", main, re.M)
    if h and (not role or (is_intern_title(h.group(1)) and not is_intern_title(role))):
        role = h.group(1).strip()
    role = clean_title(role)
    if not role or not (is_intern_title(role) or is_intern_title(title) or SELF_RE.search(main) or INTERN_ANY.search(main[:3000])):
        return None
    st = source_type_of(url, company or company_hint)
    if not company and st == "official career site":
        company = company_hint or og.get("site_name")
    if st == "official career site" and not company:
        st = "job platform"  # cannot tie this domain to an employer: treat it as a third-party page
    p = Posting(company=company or company_hint, role_title=role, apply_url=url, source_url=url, source_type=st,
                all_source_urls=[url], description=main[:12000], discovered_via=[via],
                extraction_method="heuristic", from_target=from_target)
    if retrieved_at:
        p.retrieved_at = retrieved_at
    p._links = page.get("links") or []
    p._published = page.get("published_date")
    return p


# ---------------------------------------------------------------- heuristic field extraction

LABEL_RE = re.compile(
    r"^\W*(?P<label>location|locations|work mode|workplace( type)?|mode|pay|stipend|salary|base pay range|"
    r"compensation|duration|internship duration|apply by|deadline|last date(?: to apply)?|application deadline|"
    r"apply before|posted|posted on|added|date posted|company|eligibility|who can apply|batch|"
    r"employment type)\W*[:\-]?\s*(?P<value>.*)$", re.I)
MONEY_RE = re.compile(r"(₹|\bINR\b|\bRs\.?|\$|\bUSD\b|€|£)\s?\d[\d,.]*\s*[kK]?(\s*(/|per)\s*\w+)?"
                      r"(\s*[-–to]+\s*(₹|\bINR\b|\bRs\.?|\$)?\s?\d[\d,.]*\s*[kK]?(\s*(/|per)\s*\w+)?)?")
DURATION_RE = re.compile(r"\b\d{1,2}\s*(?:-|–|to)?\s*\d{0,2}\s*(?:months?|weeks?)\b", re.I)
AGO_RE = re.compile(r"\b(\d+\+?\s+(minute|hour|day|week|month)s?\s+ago|posted today|posted yesterday)\b", re.I)
BATCH_RE = re.compile(r"\b(?:batch(?:es)?|class|graduating|graduates?|passing[- ]out|pass[- ]?outs?|graduation(?: year)?)"
                      r"\D{0,20}((?:20\d{2})(?:\s*(?:/|,|&|and|or|-)\s*20\d{2})*)", re.I)
DEGREE_RE = re.compile(r"\b(b\.?\s?tech|b\.?e\b|b\.?sc|bca|m\.?\s?tech|m\.?sc|mca|mba|ph\.?d|bachelor'?s|master'?s|"
                       r"undergraduate|postgraduate)\b", re.I)
BRANCH_RE = re.compile(r"\b(computer science|cse|information technology|\bit\b|electronics|ece|eee|electrical|mechanical|"
                       r"civil|chemical|data science|mathematics|statistics)\b", re.I)
ROLLING_RE = re.compile(r"\brolling (basis|admissions?|applications?|deadline)\b", re.I)
MODE_RE = re.compile(r"\b(remote|work from home|wfh|hybrid|on-?site|in[- ]office|in person)\b", re.I)
NICE_RE = re.compile(r"(nice to have|preferred|bonus|good to have|plus\b|desirable)", re.I)


def _mode_word(text: str | None) -> str | None:
    m = MODE_RE.search(text or "")
    if not m:
        return None
    w = m.group(1).lower()
    return "remote" if w in ("remote", "work from home", "wfh") else "hybrid" if w == "hybrid" else "onsite"


def parse_eligibility(text: str | None) -> dict:
    t = text or ""
    years = sorted({int(y) for m in BATCH_RE.finditer(t) for y in re.findall(r"20\d{2}", m.group(1))})
    degrees = list(dict.fromkeys(m.group(0) for m in DEGREE_RE.finditer(t)))
    branches = list(dict.fromkeys(m.group(0) for m in BRANCH_RE.finditer(t)))
    return {"batch_years": years, "degrees": degrees, "branches": branches}


NOT_GIVEN = re.compile(r"^(not (specified|disclosed|mentioned|available|stated)|n/?a|-+|tbd|none)$", re.I)
_MONEY_LABELS = {"pay", "stipend", "salary", "base pay range", "compensation"}
_DATE_LABELS = {"apply by", "deadline", "last date", "last date to apply", "application deadline", "apply before",
                "posted", "posted on", "added", "date posted"}


def _valid_label_value(label: str, value: str) -> bool:
    """Reject navigation words and placeholders picked up after a bare label."""
    if NOT_GIVEN.match(value.strip(" .")):
        return False
    if label in _MONEY_LABELS:
        return bool(MONEY_RE.search(value) or re.search(r"\d|unpaid|performance", value, re.I))
    if label in _DATE_LABELS:
        return bool(re.search(r"\d|today|yesterday|ago|rolling", value, re.I))
    if label in ("duration", "internship duration"):
        return bool(re.search(r"\d", value))
    return len(value) <= 200


RESP_HEAD_RE = re.compile(
    r"^(?:#+\s*|\*\*\s*)?(?:key\s+|your\s+|main\s+|primary\s+)?(responsibilities|duties|what (?:you(?:'|’)ll|you will) "
    r"(?:do|be doing|work on)|about the role|the role|role (?:overview|description)|day[- ]to[- ]day|"
    r"in this role,? you will|as an? intern,? you will)\b", re.I)
BULLET_RE = re.compile(r"^\s*(?:[-*•·▪●]|\d+[.)])\s+(.+)$")
HEADING_RE = re.compile(r"^(#+\s|\*\*[^*]{2,80}\*\*:?$|[A-Z][^.!?]{2,60}:$)")


def extract_responsibilities(text: str | None, limit: int = 8) -> list[str]:
    """Bullet lines (verbatim, marker stripped) under a responsibilities-type heading. Nothing is paraphrased."""
    out: list[str] = []
    in_section = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        plain = line.replace("**", "").strip()
        if RESP_HEAD_RE.match(line) or RESP_HEAD_RE.match(plain):
            if out:
                break
            in_section = True
            continue
        if not in_section:
            continue
        m = BULLET_RE.match(line)
        if m:
            item = m.group(1).replace("**", "").strip()
            if 8 <= len(item) <= 400:
                out.append(item)
            if len(out) >= limit:
                break
        elif HEADING_RE.match(line) or (out and len(line) < 80):
            break  # next section
    return out


def heuristic_fields(p: Posting) -> dict:
    """Regex extraction; every value is copied from the page text."""
    text = p.description or ""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    f: dict[str, str] = {}
    for i, line in enumerate(lines[:200]):
        m = LABEL_RE.match(line.replace("**", ""))
        if not m:
            continue
        label, value = m.group("label").lower(), m.group("value").strip(" *:")
        if not value and i + 1 < len(lines):
            value = lines[i + 1].strip(" *#-")
        if value and _valid_label_value(label, value):
            f.setdefault(label, value[:300])

    def first(*ks):
        return next((f[k] for k in ks if f.get(k)), None)

    # required vs nice-to-have: skills on lines (or under headings) mentioning "preferred / nice to have"
    req, nice, in_nice = set(), set(), False
    for line in lines:
        if re.match(r"^#+\s|^\*\*.+\*\*$", line):
            in_nice = bool(NICE_RE.search(line))
        found = skills_in_text(line)
        (nice if (in_nice or NICE_RE.search(line)) else req).update(found)
    money, dur, ago = MONEY_RE.search(text), DURATION_RE.search(text), AGO_RE.search(text[:2000])
    elig = first("eligibility", "who can apply", "batch")
    return {
        "location": first("location", "locations"),
        "work_mode": _mode_word(first("work mode", "workplace", "workplace type", "mode")),
        "duration": first("duration", "internship duration") or (dur.group(0) if dur else None),
        "stipend": first("stipend", "pay", "salary", "base pay range", "compensation") or (money.group(0) if money else None),
        "eligibility": elig,
        "eligibility_parsed": parse_eligibility(elig or text),
        "deadline": first("apply by", "deadline", "last date", "last date to apply", "application deadline", "apply before"),
        "rolling_deadline": bool(ROLLING_RE.search(text)),
        "posted_date": first("posted", "posted on", "added", "date posted") or (ago.group(1) if ago else None),
        "skills_required": sorted(req), "skills_nice": sorted(nice - req),
        "responsibilities": extract_responsibilities(text),
        "company": first("company"),
        "employment_type": first("employment type"),
    }


# ---------------------------------------------------------------- the extractor

class Extractor:
    def __init__(self, client: TinyFishClient, llm: LLM, req: SearchRequest, emit: Emit):
        self.client, self.llm, self.req, self.emit = client, llm, req, emit
        self.postings: list[Posting] = []
        self.boards_done: set[str] = set()
        self.agent_budget = min(req.max_agent_runs, config.MAX_AGENT_RUNS) if req.allow_agent else 0
        self.dropped: list[dict] = []
        self.llm_used = 0
        self.board_counts: dict[str, int] = {}

    # -- reporting
    def fail(self, source: str, reason: str, category: str = "error"):
        """category: blocked | captcha | login | timeout | parse error | not found | skipped | error"""
        self.emit("source_error", stage="extraction", source=source, category=category, reason=reason)

    def _fail_code(self, url: str, err: dict):
        code = err.get("error", "error")
        cat = {"login_required": "login", "bot_blocked": "blocked", "timeout": "timeout",
               "page_not_found": "not found", "empty_content": "parse error"}.get(code, "error")
        self.fail(url, f"TinyFetch: {code}" + (f" (HTTP {err['status']})" if err.get("status") else "")
                  + (" - not bypassed" if cat in ("login", "blocked") else ""), cat)

    def drop(self, p: Posting, reason: str):
        self.dropped.append({"company": p.company, "role_title": p.role_title, "url": p.source_url, "reason": reason})

    # -- entry
    async def run(self, sources: list[Source]) -> list[Posting]:
        ats = [s for s in sources if s.kind == "ats"]
        pages = [s for s in sources if s.kind == "page"]
        await asyncio.gather(self.boards(ats), self.pages(pages))
        await self.fill_missing_details()
        self.emit("progress", stage="extraction", message=f"{len(self.postings)} candidate postings collected")
        return self.postings

    # -- ATS feeds
    async def boards(self, sources: list[Source]):
        whole = {s.ats.board_key for s in sources if not s.ats.job_id}
        todo = [s for s in sources if not s.ats.job_id or s.ats.board_key not in whole]

        async def one(s: Source):
            key = f"{s.ats.board_key}:{s.ats.job_id or '*'}"
            if key in self.boards_done or (s.ats.job_id and f"{s.ats.board_key}:*" in self.boards_done):
                return
            self.boards_done.add(key)
            label = f"{s.ats.provider} board '{s.ats.token}'"
            try:
                found = await load_board(self.client, s.ats, s.company, s.via)
            except SourceError as e:
                if s.ats.provider == "workday" and e.status in (401, 403, 404, 422):
                    await self.agent_listing_pages([Source("page", s.via, s.url or f"https://{s.ats.host}/{s.ats.site}",
                                                           company=s.company)])
                    return
                cat = "not found" if e.status == 404 else "blocked" if e.status in (401, 403) else (
                    "timeout" if e.code == "timeout" else "error")
                self.fail(label, "board not found (404)" if e.status == 404 else str(e), cat)
                return
            for p in found:
                p.from_target = p.from_target or bool(s.company)
            self.postings.extend(found)
            self.emit("progress", stage="extraction", message=f"{label}: {len(found)} internship postings")
        await asyncio.gather(*(one(s) for s in todo))

    # -- TinyFetch
    async def fetch_pages(self, urls: list[str]) -> list[tuple[dict | None, dict | None, str | None]]:
        out: list = []

        async def batch(chunk):
            try:
                data = await self.client.fetch(chunk, links=True, iframe_links=True, page_metadata=True)
            except SourceError as e:
                for u in chunk:
                    self.fail(u, f"TinyFetch request failed: {e}", "timeout" if e.code == "timeout" else "error")
                return
            at = data.get("_retrieved_at")
            out.extend((r, None, at) for r in data["results"])
            out.extend((None, e, at) for e in data["errors"])
        await asyncio.gather(*(batch(urls[i:i + 10]) for i in range(0, len(urls), 10)))
        return out

    async def pages(self, sources: list[Source]):
        if not sources:
            return
        by_url = {s.url: s for s in sources}
        self.emit("progress", stage="extraction", message=f"TinyFetch: {len(by_url)} pages")
        follow: dict[str, Source] = {}
        agent_lists: list[Source] = []
        stealth: list[Source] = []
        details: list[tuple[dict, Source, str | None]] = []
        new_boards: list[Source] = []

        for res, err, at in await self.fetch_pages(list(by_url)):
            if err:
                url = err.get("url", "?")
                if err.get("error") == "bot_blocked":
                    stealth.append(by_url.get(url) or Source("page", "?", url))
                else:
                    self._fail_code(url, err)
                continue
            src = by_url.get(res.get("url")) or by_url.get(res.get("final_url")) or Source("page", "?", res.get("url"))
            if (why := blocked_reason(res)):
                self.fail(src.url, f"{why} wall on page - not bypassed", why)
                continue
            final = res.get("final_url") or src.url
            board_found = False
            if source_type_of(final) == "official career site":
                for link in (res.get("iframe_links") or []) + (res.get("links") or []):
                    ref = detect_ats(link)
                    if ref and (not src.company or name_matches(src.company, ref.token) or not ref.job_id):
                        board = AtsRef(ref.provider, ref.token, None, ref.host, ref.site)
                        new_boards.append(Source("ats", src.via, link, board, src.company))
                        board_found = True
            if not looks_like_listing(res):
                details.append((res, src, at))
                continue
            links = detail_links(res)[:FOLLOW_PER_PAGE]
            for l in links:
                if detect_ats(l):
                    new_boards.append(Source("ats", src.via, l, detect_ats(l), src.company))
                elif len(follow) < FOLLOW_TOTAL:
                    follow.setdefault(l, src)
            if not links and not board_found:
                agent_lists.append(src)

        tasks = [self.boards(new_boards), self.handle_details(details)]
        if follow:
            self.emit("progress", stage="extraction", message=f"following {len(follow)} internship links from listing pages")
            tasks.append(self.follow(follow))
        if agent_lists:
            tasks.append(self.agent_listing_pages(agent_lists))
        if stealth:
            tasks.append(self.stealth_pages(stealth))
        await asyncio.gather(*tasks)

    async def follow(self, follow: dict[str, Source]):
        details = []
        for res, err, at in await self.fetch_pages(list(follow)):
            if err:
                self._fail_code(err.get("url", "?"), err)
                continue
            src = follow.get(res.get("url")) or Source("page", "?", res.get("url"))
            if (why := blocked_reason(res)):
                self.fail(res.get("url"), f"{why} wall on page - not bypassed", why)
                continue
            details.append((res, src, at))
        await self.handle_details(details)

    async def handle_details(self, details: list[tuple[dict, Source, str | None]]):
        platform = []
        for res, src, at in details:
            if looks_like_listing(res):  # a listing reached through a link: report, don't treat as a posting
                self.dropped.append({"company": src.company, "role_title": res.get("title"),
                                     "url": res.get("final_url") or res.get("url"),
                                     "reason": "listing page reached via a link (only one hop is followed)"})
                continue
            p = page_to_posting(res, src.via, at, src.company, from_target=bool(src.company))
            if not p:
                self.dropped.append({"company": src.company, "role_title": res.get("title"),
                                     "url": res.get("final_url") or res.get("url"),
                                     "reason": "page has no internship wording"})
                continue
            (platform if p.source_type == "job platform" else self.postings).append(p)
        if platform:
            await self.follow_through(platform)

    # -- job platform -> employer
    async def follow_through(self, platform: list[Posting]):
        self.emit("progress", stage="extraction",
                  message=f"following {len(platform)} job-platform postings through to the employer")
        await self.enrich(platform, label="platform pages")  # company, title and employer link first

        async def one(p: Posting):
            employer = await self._find_employer(p)
            if employer:
                for e in employer:
                    e.all_source_urls = list(dict.fromkeys(e.all_source_urls + p.all_source_urls))
                    e.discovered_via = list(dict.fromkeys(e.discovered_via + p.discovered_via))
                    e.from_target = e.from_target or p.from_target
                self.postings.extend(employer)
            else:
                self.postings.append(p)
        await asyncio.gather(*(one(p) for p in platform if not p._dropped))

    async def _find_employer(self, p: Posting) -> list[Posting] | None:
        cands: list[str] = [p._employer_url] if p._employer_url else []
        for link in p._links:
            ref = detect_ats(link)
            if ref and ref.job_id:
                cands.append(link)
            elif (p.company and source_type_of(link) == "official career site" and CAREERISH.search(link)
                  and any(name_matches(p.company, part) for part in domain_of(link).split(".")[:-1])):
                cands.append(link)
        if not cands and p.company:
            try:
                res = await self.client.search(f"{p.company} {p.role_title}", location=self.req.country)
                for r in res.get("results", [])[:8]:
                    u = r.get("url", "")
                    ref = detect_ats(u)
                    if ref and ref.job_id and name_matches(p.company, ref.token):
                        cands.append(u)
                    elif (source_type_of(u) == "official career site" and CAREERISH.search(u)
                          and any(name_matches(p.company, part) for part in domain_of(u).split(".")[:-1])):
                        cands.append(u)
            except SourceError as e:
                self.fail(f"follow-through search: {p.company} {p.role_title}", str(e),
                          "timeout" if e.code == "timeout" else "error")
        via = p.discovered_via[0] if p.discovered_via else "follow-through"
        for url in list(dict.fromkeys(cands))[:3]:
            ref = detect_ats(url)
            if ref and ref.job_id:
                try:
                    found = await load_board(self.client, ref, p.company, via)
                except SourceError:
                    found = []
                found = [f for f in found if title_similar(f.role_title, p.role_title)]
                if found:
                    return found
                continue
            for res, err, at in await self.fetch_pages([url]):
                if res and not blocked_reason(res):
                    e = page_to_posting(res, via, at, p.company)
                    if e and title_similar(e.role_title, p.role_title):
                        return [e]
        return None

    # -- TinyAgent (hard-capped per search)
    def _take_agent(self, n: int, what: str) -> int:
        k = min(n, self.agent_budget)
        self.agent_budget -= k
        if n > k:
            self.emit("progress", stage="extraction", message=f"{n - k} {what} need TinyAgent but the per-search cap "
                      f"is used up" + ("" if self.req.allow_agent else " (agent disabled)"))
        return k

    async def agent_listing_pages(self, srcs: list[Source]):
        k = self._take_agent(len(srcs), "listing pages")
        for s in srcs[k:]:
            self.fail(s.url, "listing needs clicks/pagination; TinyAgent cap reached or disabled", "skipped")

        async def one(s: Source):
            self.emit("progress", stage="extraction", message=f"TinyAgent (listing): {s.url}")
            try:
                r = _as_json(await self.client.agent_run(s.url, AGENT_LIST_GOAL, on_progress=lambda st: self.emit(
                    "progress", stage="extraction", message=f"TinyAgent {s.url}: {st}")))
            except SourceError as e:
                self.fail(s.url, f"TinyAgent: {e}", "timeout" if e.code == "timeout" else "error")
                return
            if isinstance(r, dict) and r.get("blocked"):
                self.fail(s.url, f"{r['blocked']} wall - agent stopped, not bypassed", str(r["blocked"]))
                return
            items = r.get("listings") if isinstance(r, dict) else r
            urls = {}
            for it in items if isinstance(items, list) else []:
                if isinstance(it, dict) and is_intern_title(it.get("role_title")) and str(it.get("url", "")).startswith("http"):
                    urls[it["url"]] = s
            self.emit("progress", stage="extraction", message=f"TinyAgent {s.url}: {len(urls)} internship links")
            boards = [Source("ats", s.via, u, detect_ats(u), s.company) for u in urls if detect_ats(u)]
            pages = {u: src for u, src in list(urls.items())[:FOLLOW_TOTAL] if not detect_ats(u)}
            await asyncio.gather(self.boards(boards), self.follow(pages) if pages else asyncio.sleep(0))
        await asyncio.gather(*(one(s) for s in srcs[:k]))

    async def stealth_pages(self, srcs: list[Source]):
        k = self._take_agent(len(srcs), "bot-protected pages")
        for s in srcs[k:]:
            self.fail(s.url, "bot protection; stealth TinyAgent cap reached or disabled", "blocked")

        async def one(s: Source):
            self.emit("progress", stage="extraction", message=f"TinyAgent (stealth profile): {s.url}")
            try:
                r = _as_json(await self.client.agent_run(s.url, AGENT_DETAIL_GOAL, stealth=True))
            except SourceError as e:
                self.fail(s.url, f"bot protection; stealth TinyAgent failed: {e}", "blocked")
                return
            if not isinstance(r, dict) or r.get("blocked") or not r.get("text"):
                why = (r or {}).get("blocked") if isinstance(r, dict) else None
                self.fail(s.url, f"{why or 'no content'} - stealth agent stopped, not bypassed", why or "blocked")
                return
            page = {"url": s.url, "final_url": s.url, "title": r.get("title") or "", "text": r["text"]}
            p = page_to_posting(page, s.via, None, s.company, from_target=bool(s.company))
            if p:
                p.extraction_method = "agent"
                if p.source_type == "job platform":
                    await self.follow_through([p])
                else:
                    self.postings.append(p)
        await asyncio.gather(*(one(s) for s in srcs[:k]))

    # -- detail text for ATS postings without feed text (Workday)
    async def fill_missing_details(self):
        need = [p for p in self.postings if not p.description]
        if not need:
            return
        self.emit("progress", stage="extraction", message=f"opening {len(need)} ATS detail pages without feed text")
        by_url = {p.source_url: p for p in need}
        for res, err, at in await self.fetch_pages(list(by_url)):
            if err:
                p = by_url.get(err.get("url"))
                if p:
                    p.status_detail = f"detail page: {err.get('error')}"
                continue
            p = by_url.get(res.get("url")) or by_url.get(res.get("final_url"))
            if p and isinstance(res.get("text"), str):
                if (why := blocked_reason(res)):
                    self.fail(p.source_url, f"{why} wall on detail page - not bypassed", why)
                    continue
                p.description = main_text(res["text"])[:12000]
                p._links = res.get("links") or []
                heading = re.search(r"^#{1,3}\s+(.+)$", p.description, re.M)
                page_title = (heading.group(1) if heading else None) or res.get("title") or ""
                if p.snippets.get("title_from") == "url" and is_intern_title(page_title):
                    p.role_title = page_title.strip()  # the title exactly as posted on the detail page
                    p.snippets.pop("title_from", None)
                if at:
                    p.retrieved_at = at

    # -- field extraction
    async def enrich(self, postings: list[Posting], label: str = "postings"):
        """LLM extraction for up to MAX_LLM_POSTINGS postings, regex for the rest (reported)."""
        postings = [p for p in postings if not p._enriched]
        for p in postings:
            p._enriched = True
        budget = max(0, config.MAX_LLM_POSTINGS - self.llm_used) if self.llm.available else 0
        llm_set, rest = postings[:budget], postings[budget:]
        self.llm_used += len(llm_set)
        if self.llm.available and rest:
            self.emit("progress", stage="extraction",
                      message=f"{len(rest)} {label} beyond the LLM cap ({config.MAX_LLM_POSTINGS}) use regex extraction")

        async def via_llm(p: Posting):
            try:
                await self._llm_fields(p)
            except SourceError as e:
                self.fail(p.source_url, f"LLM extraction failed ({e}); regex used",
                          "parse error" if e.code == "bad_json" else "timeout" if e.code == "timeout" else "error")
                self._apply(p, heuristic_fields(p), "heuristic")
        await asyncio.gather(*(via_llm(p) for p in llm_set))
        for p in rest:
            self._apply(p, heuristic_fields(p), "heuristic")

    async def _llm_fields(self, p: Posting):
        text = p.description or ""
        links = [l for l in p._links if l.startswith("http") and (
            detect_ats(l) or (source_type_of(l) == "official career site" and CAREERISH.search(l)))][:40]
        prompt = (f"URL: {p.source_url}\nLISTED TITLE: {p.role_title}\nCOMPANY FROM SOURCE: {p.company}\n"
                  f"LINKS: {json.dumps(links)}\n\nSchema: {FIELD_SCHEMA}\n\nPAGE TEXT:\n{text[:12000]}")
        out = await self.llm.json(FIELD_SYSTEM, prompt)
        if not isinstance(out, dict):
            raise SourceError("LLM returned non-object", code="bad_json")
        if out.get("blocked") in ("login", "captcha"):
            self.fail(p.source_url, f"{out['blocked']} wall detected on page - not bypassed", out["blocked"])
            p._dropped = True
            return
        page = f"{p.role_title}\n{p.company or ''}\n{text}"
        clean: dict = {}
        misses = 0
        snippets: dict[str, str] = {}
        for k in ("role_title", "location", "duration", "stipend", "eligibility", "deadline", "posted_date", "employment_type"):
            fld = out.get(k)
            v = accept(fld, page)
            if v:
                clean[k] = str(v).strip()
                snippets[k] = fld["snippet"]
            elif isinstance(fld, dict) and fld.get("value"):
                misses += 1
        if (c := accept(out.get("company"), page)):
            clean["company"] = c
        wm = accept(out.get("work_mode"), page, value_in_snippet=False)
        clean["work_mode"] = wm if wm in ("remote", "hybrid", "onsite") else None
        rd = out.get("rolling_deadline")
        clean["rolling_deadline"] = bool(accept(rd, page, value_in_snippet=False)) and bool(ROLLING_RE.search(text) or "rolling" in text.lower())
        yoe = accept(out.get("years_experience_required"), page, value_in_snippet=False)
        req, nice = [], []
        for s in out.get("skills") or []:
            if isinstance(s, dict) and s.get("name") and (grounded(s.get("snippet"), text) or grounded(s["name"], text)):
                (req if s.get("required", True) else nice).append(canonical_skill(s["name"]))
        clean["skills_required"], clean["skills_nice"] = req, [n for n in nice if n not in req]
        clean["responsibilities"] = [r.strip() for r in out.get("responsibilities") or []
                                     if isinstance(r, str) and r.strip() and grounded(r, text)][:8] \
            or extract_responsibilities(text)
        ep = out.get("eligibility_parsed") or {}
        elig_text = clean.get("eligibility") or ""
        clean["eligibility_parsed"] = {
            "batch_years": [int(y) for y in ep.get("batch_years") or [] if str(y).isdigit() and str(y) in text],
            "degrees": [d for d in ep.get("degrees") or [] if isinstance(d, str) and grounded(d, elig_text or text)],
            "branches": [b for b in ep.get("branches") or [] if isinstance(b, str) and grounded(b, elig_text or text)],
        }
        emp = out.get("employer_url")
        if isinstance(emp, str) and emp in links:
            p._employer_url = emp
        p.grounding_misses = misses
        p.snippets.update(snippets)
        if isinstance(yoe, int):
            p.snippets["years_experience_required"] = str(yoe)
        self._apply(p, clean, "llm")

    def _apply(self, p: Posting, f: dict, method: str):
        if f.get("role_title") and method == "llm" and p.extraction_method != "ats_feed":
            p.role_title = clean_title(f["role_title"]) or p.role_title
        for k in ("company", "location", "work_mode", "duration", "stipend", "eligibility", "deadline", "posted_date"):
            if f.get(k) and not getattr(p, k):
                setattr(p, k, f[k])
        if f.get("rolling_deadline") and not p.deadline:
            p.deadline = "rolling"
        p.skills_required = list(dict.fromkeys(p.skills_required + (f.get("skills_required") or [])))
        p.skills_nice = list(dict.fromkeys(p.skills_nice + [s for s in f.get("skills_nice") or [] if s not in p.skills_required]))
        if f.get("responsibilities") and not p.responsibilities:
            p.responsibilities = list(f["responsibilities"])
        ep = f.get("eligibility_parsed") or {}
        p.batch_years = ep.get("batch_years") or p.batch_years
        p.degrees = ep.get("degrees") or p.degrees
        p.branches = ep.get("branches") or p.branches
        if f.get("employment_type"):
            p.snippets.setdefault("employment_type", f["employment_type"])
        if not p.posted_date and p._published:
            p.posted_date = p._published
        if p.extraction_method == "agent":
            return
        if method == "llm" or p.extraction_method != "ats_feed":
            p.extraction_method = method if p.extraction_method != "ats_feed" else "ats_feed+llm"

    # -- internship classification
    async def classify_all(self, postings: list[Posting]) -> list[Posting]:
        kept = []
        for p in postings:
            if p._dropped:
                continue
            text = f"{p.snippets.get('employment_type', '')}\n{p.description or ''}"
            v = classify(p.role_title, text, parse_duration_months(p.duration))
            if v.ambiguous:
                try:
                    tb = await tiebreak(self.llm, p.role_title, p.description or "")
                except SourceError:
                    tb = None
                v = tb or v
            p.classifier_reason = v.reason + (" (kept; no LLM for tiebreak)" if v.ambiguous and v.keep else "")
            if v.keep:
                kept.append(p)
            else:
                self.drop(p, v.reason)
        return kept


def _as_json(r):
    if isinstance(r, str):
        try:
            return json.loads(re.search(r"\{.*\}|\[.*\]", r, re.S).group(0))
        except (AttributeError, ValueError):
            return None
    return r
