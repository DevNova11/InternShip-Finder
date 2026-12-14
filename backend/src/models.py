"""Records shared by the stages.

Posting -> internal working record (carries page text for grounding; never exported whole).
Result  -> the exact output schema.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

NOT_STATED = "not stated"
# Exported enums (hackathon output schema). Internal request modes are broad|companies|hybrid.
SearchModeOut = Literal["discover", "target-company", "hybrid"]
WorkModeOut = Literal["on-site", "hybrid", "remote", "not stated"]  # "not stated" when the page doesn't say
MODE_OUT = {"broad": "discover", "companies": "target-company", "hybrid": "hybrid"}
WORK_MODE_OUT = {"onsite": "on-site", "on-site": "on-site", "hybrid": "hybrid", "remote": "remote"}
ISO_DEADLINE = r"^(\d{4}-\d{2}-\d{2}|rolling|not stated)$"
SourceType = Literal["official career site", "employer-linked ATS", "job platform"]

ATS_HOST_RE = re.compile(
    r"(greenhouse\.io|lever\.co|ashbyhq\.com|myworkdayjobs\.com|myworkdaysite\.com|smartrecruiters\.com)$")
# Job platforms are used for discovery only (they are platforms, not employers).
JOB_PLATFORMS = (
    "linkedin.com", "indeed.com", "naukri.com", "internshala.com", "glassdoor.com", "glassdoor.co.in",
    "wellfound.com", "unstop.com", "foundit.in", "instahyre.com", "cutshort.io", "letsintern.in",
    "hirastra.com", "talent.com", "simplyhired.com", "ziprecruiter.com", "monster.com", "shine.com",
    "apna.co", "hirist.tech", "timesjobs.com", "freshersworld.com", "zeroxp.careers", "jobright.ai",
    "builtin.com", "handshake.com", "joinhandshake.com", "ycombinator.com", "workatastartup.com",
)
_TRACKING = re.compile(r"^(utm_.*|trk|trackingid|refid|ref|src|source|lipi|position|pagenum|gh_src|lever-source.*)$", re.I)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def domain_of(url: str) -> str:
    host = urlparse(url).netloc.lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def canonical_url(url: str) -> str:
    """Drop tracking params, fragments and regional sub-domains of platforms (in.linkedin.com -> linkedin.com)."""
    u = urlparse(url.strip())
    host = u.netloc.lower()
    host = re.sub(r"^(www\.|[a-z]{2}\.)(?=linkedin\.com$|indeed\.com$|glassdoor\.com$)", "", host)
    host = host[4:] if host.startswith("www.") else host
    q = urlencode([(k, v) for k, v in parse_qsl(u.query) if not _TRACKING.match(k)])
    return urlunparse(("https", host, u.path.rstrip("/") or "/", "", q, ""))


def name_matches(name: str, candidate: str) -> bool:
    """Does an ATS token / domain label plausibly belong to this company name?"""
    from difflib import SequenceMatcher
    a = re.sub(r"[^a-z0-9]", "", name.lower())
    a2 = re.sub(r"(pvtltd|privatelimited|limited|ltd|inc|llc|llp|technologies|technology|labs|group|careers)$", "", a)
    b = re.sub(r"[^a-z0-9]", "", candidate.lower())
    if not a or not b:
        return False
    for x in {a, a2} - {""}:
        if x in b or (len(b) >= 4 and b in x) or SequenceMatcher(None, x, b).ratio() >= 0.8:
            return True
    return False


def source_type_of(url: str, company: str | None = None) -> SourceType:
    """Domain rules. A non-ATS, non-platform domain counts as the official careers site only if it
    belongs to the company (when the company is known); otherwise it is treated as a job platform."""
    d = domain_of(url)
    if ATS_HOST_RE.search(d):
        return "employer-linked ATS"
    if any(d == p or d.endswith("." + p) for p in JOB_PLATFORMS):
        return "job platform"
    if company and not any(name_matches(company, part) for part in d.split(".") if len(part) > 2):
        return "job platform"
    return "official career site"


class Posting(BaseModel):
    company: str | None = None
    role_title: str
    location: str | None = None
    work_mode: str | None = None
    duration: str | None = None
    stipend: str | None = None
    eligibility: str | None = None
    skills_required: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)  # verbatim lines from the page
    deadline: str | None = None          # raw text; normalize.py makes it ISO | rolling | not stated
    posted_date: str | None = None
    apply_url: str
    source_url: str                      # the detail page the fields were read from
    source_type: SourceType
    all_source_urls: list[str] = Field(default_factory=list)
    retrieved_at: str = Field(default_factory=now_iso)
    description: str | None = None       # detail text used for extraction and matching
    extraction_method: str = "heuristic"  # ats_feed | llm | heuristic | agent
    grounding_misses: int = 0            # quoted fields the LLM gave that were not on the page
    discovered_via: list[str] = Field(default_factory=list)  # queries / companies that led here
    batch_years: list[int] = Field(default_factory=list)
    skills_nice: list[str] = Field(default_factory=list)          # nice-to-have (required ones are skills_required)
    degrees: list[str] = Field(default_factory=list)              # parsed from eligibility wording
    branches: list[str] = Field(default_factory=list)
    snippets: dict[str, str] = Field(default_factory=dict)        # field -> exact source snippet
    classifier_reason: str | None = None
    from_target: bool = False                                     # came from one of the user's companies

    # normalize.py
    locations: list[str] = Field(default_factory=list)
    stipend_inr_month: int | None = None
    stipend_unpaid: bool = False
    duration_months: float | None = None
    posted_iso: str | None = None

    # rank.py
    match_score: int | None = None
    components: dict[str, float] = Field(default_factory=dict)    # score breakdown
    max_components: dict[str, float] = Field(default_factory=dict)
    red_flags: list[str] = Field(default_factory=list)
    why_not_higher: list[str] = Field(default_factory=list)
    below_prefs: list[str] = Field(default_factory=list)
    label: str | None = None
    priority: float | None = None
    confidence: float | None = None
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    explanation: str | None = None
    match_method: str | None = None

    # verify.py
    status: str = "unverified"
    status_detail: str | None = None

    # working state, never exported
    _links: list[str] = PrivateAttr(default_factory=list)
    _published: str | None = PrivateAttr(default=None)
    _employer_url: str | None = PrivateAttr(default=None)
    _dropped: bool = PrivateAttr(default=False)
    _enriched: bool = PrivateAttr(default=False)
    _notes: dict = PrivateAttr(default_factory=dict)


class MatchRationale(BaseModel):
    matched_skills: list[str]
    missing_skills: list[str]
    explanation: str


class Result(BaseModel):
    """The exact output schema. Every exported row is validated against this model."""
    model_config = ConfigDict(extra="forbid")

    search_mode: SearchModeOut
    company: str = Field(min_length=1)
    role_title: str = Field(min_length=1)
    source_type: SourceType
    source_url: str = Field(pattern=r"^https?://")
    location: str = Field(min_length=1)
    work_mode: WorkModeOut
    duration: str = Field(min_length=1)
    stipend: str = Field(min_length=1)
    eligibility: str = Field(min_length=1)
    skills_required: list[str]
    deadline: str = Field(pattern=ISO_DEADLINE)
    apply_url: str = Field(pattern=r"^https?://")
    preferred_source: str = Field(pattern=r"^https?://")
    all_source_urls: list[str] = Field(min_length=1)
    retrieved_at: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}T")
    match_score: int = Field(ge=0, le=100)
    match_rationale: MatchRationale
    status: Literal["open", "closed", "unverified"]
    confidence: float = Field(ge=0, le=1)  # 0.4 authority + 0.3 verified + 0.2 field completeness + 0.1 freshness
