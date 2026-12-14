"""Employer-linked ATS boards: Greenhouse, Lever, Ashby, Workday, SmartRecruiters.

detect_ats(url) -> AtsRef (board, plus the job id when the URL is a single posting).
load_board(...)  -> internship Postings from the board's public JSON feed.
Workday's public detail endpoint is closed, so Workday postings carry no description here;
the extraction stage opens their public job page with TinyFetch.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from .classify import is_intern_title
from .client import SourceError, TinyFishClient
from .models import Posting, now_iso

ATS_SEARCH_DOMAINS = [
    "boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com",
    "myworkdayjobs.com", "jobs.smartrecruiters.com",
]

def is_internship(title: str | None) -> bool:
    """Title-level filter for ATS feeds (full classification happens after extraction)."""
    return is_intern_title(title)


@dataclass(frozen=True)
class AtsRef:
    provider: str
    token: str
    job_id: str | None = None
    host: str | None = None   # workday host
    site: str | None = None   # workday site

    @property
    def board_key(self) -> str:
        return f"{self.provider}:{self.host or ''}:{self.token}:{self.site or ''}"


_RESERVED = {"embed", "v1", "api", "jobs", "job", "careers", ""}
_LOCALE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")


def detect_ats(url: str) -> AtsRef | None:
    try:
        u = urlparse(url)
    except ValueError:
        return None
    host = u.netloc.lower()
    parts = [p for p in u.path.split("/") if p]
    if host.endswith("greenhouse.io"):
        qs = parse_qs(u.query)
        if "for" in qs:
            return AtsRef("greenhouse", qs["for"][0].lower(), qs.get("token", [None])[0])
        if host.startswith("boards-api.") and len(parts) >= 3 and parts[:2] == ["v1", "boards"]:
            return AtsRef("greenhouse", parts[2].lower(), parts[4] if len(parts) > 4 else None)
        if parts and parts[0].lower() not in _RESERVED:
            job = parts[2] if len(parts) >= 3 and parts[1] == "jobs" and parts[2].isdigit() else None
            return AtsRef("greenhouse", parts[0].lower(), job)
    if host in ("jobs.lever.co", "jobs.eu.lever.co") and parts:
        return AtsRef("lever", parts[0].lower(), parts[1] if len(parts) > 1 else None)
    if host == "jobs.ashbyhq.com" and parts and parts[0].lower() not in _RESERVED:
        return AtsRef("ashby", parts[0].lower(), parts[1] if len(parts) > 1 else None)
    if host.endswith(".myworkdayjobs.com") or host.endswith(".myworkdaysite.com"):
        tenant = host.split(".")[0]
        if parts[:2] == ["wday", "cxs"] and len(parts) >= 4:
            site, rest = parts[3], parts[4:]
        else:
            p = parts[1:] if parts and _LOCALE.match(parts[0]) else parts
            if not p:
                return None
            site, rest = p[0], p[1:]
        job = "/" + "/".join(rest) if rest[:1] == ["job"] and len(rest) >= 2 else None
        return AtsRef("workday", tenant, job, host=host, site=site)
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and parts:
        job = parts[1].split("-")[0] if len(parts) > 1 and parts[1].split("-")[0].isdigit() else None
        return AtsRef("smartrecruiters", parts[0], job)
    return None


def strip_html(text: str | None, limit: int = 8000) -> str | None:
    if not text:
        return None
    text = html.unescape(html.unescape(text))
    text = re.sub(r"<(br|/p|/li|/h\d|/div)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<li[^>]*>", "\n- ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text[:limit]


def _pretty(token: str) -> str:
    return re.sub(r"[-_]+", " ", token).title()


def _ms_to_iso(ms) -> str | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _p(**kw) -> Posting:
    url = kw["source_url"]
    kw.setdefault("apply_url", url)
    kw.setdefault("source_type", "employer-linked ATS")
    kw.setdefault("all_source_urls", [url])
    kw.setdefault("extraction_method", "ats_feed")
    kw.setdefault("retrieved_at", now_iso())
    return Posting(**kw)


async def load_board(client: TinyFishClient, ref: AtsRef, company_hint: str | None = None,
                     via: str | None = None) -> list[Posting]:
    """Internship postings from one board. If `ref.job_id` is set, only that posting
    (plus same-title postings in other locations, which normalize.py merges)."""
    fn = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby,
          "workday": _workday, "smartrecruiters": _smartrecruiters}.get(ref.provider)
    if not fn:
        raise SourceError(f"unknown ATS {ref.provider}", code="unknown_ats")
    postings = await fn(client, ref, company_hint)
    if ref.job_id:
        hit = [p for p in postings if ref.job_id in p.source_url]
        titles = {p.role_title.lower() for p in hit}
        postings = [p for p in postings if p.role_title.lower() in titles]
    for p in postings:
        p.discovered_via = [via] if via else [f"{ref.provider} board {ref.token}"]
    return postings


async def _greenhouse(client, ref, company_hint) -> list[Posting]:
    data = await client.get_json(f"https://boards-api.greenhouse.io/v1/boards/{ref.token}/jobs", {"content": "true"})
    out = []
    for j in data.get("jobs", []):
        if not is_internship(j.get("title")):
            continue
        url = j.get("absolute_url") or ""
        out.append(_p(
            company=re.sub(r"\s+(job board|careers|jobs)$", "", j.get("company_name") or "", flags=re.I)
            or company_hint or _pretty(ref.token),
            role_title=j["title"], location=(j.get("location") or {}).get("name"),
            deadline=j.get("application_deadline"), posted_date=j.get("first_published") or j.get("updated_at"),
            source_url=url, description=strip_html(j.get("content")),
            # Greenhouse absolute_url can live on the employer's own domain
            source_type="employer-linked ATS"))
    return out


async def _lever(client, ref, company_hint) -> list[Posting]:
    data = await client.get_json(f"https://api.lever.co/v0/postings/{ref.token}", {"mode": "json"})
    out = []
    for j in data if isinstance(data, list) else []:
        if not is_internship(j.get("text")):
            continue
        cats = j.get("categories") or {}
        sal = j.get("salaryRange") or {}
        stipend = None
        if sal.get("min") or sal.get("max"):
            per = re.sub(r"^per-|-(salary|wage)$", "", str(sal.get("interval") or "")).replace("-", " ")
            stipend = f"{sal.get('currency', '')} {sal.get('min', '')}-{sal.get('max', '')}{' per ' + per if per else ''}".strip()
        lists = "\n".join(f"{l.get('text', '')}\n{strip_html(l.get('content')) or ''}" for l in j.get("lists") or [])
        desc = "\n".join(x for x in [j.get("descriptionPlain"), lists, j.get("additionalPlain")] if x)
        out.append(_p(
            company=company_hint or _pretty(ref.token), role_title=j["text"],
            location=cats.get("location") or ", ".join(cats.get("allLocations") or []) or None,
            work_mode=j.get("workplaceType") if j.get("workplaceType") not in (None, "unspecified") else None,
            stipend=stipend, posted_date=_ms_to_iso(j.get("createdAt")),
            source_url=j.get("hostedUrl"), apply_url=j.get("applyUrl") or j.get("hostedUrl"),
            description=desc[:8000] or None))
    return out


async def _ashby(client, ref, company_hint) -> list[Posting]:
    data = await client.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{ref.token}",
                                 {"includeCompensation": "true"})
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        if not (is_internship(j.get("title")) or j.get("employmentType") == "Intern"):
            continue
        locs = [j.get("location")] + [s.get("location") for s in j.get("secondaryLocations") or [] if isinstance(s, dict)]
        out.append(_p(
            company=company_hint or _pretty(ref.token), role_title=j["title"],
            location="; ".join(l for l in locs if l) or None,
            work_mode=(j.get("workplaceType") or "").lower() or ("remote" if j.get("isRemote") else None),
            stipend=(j.get("compensation") or {}).get("compensationTierSummary"),
            posted_date=j.get("publishedAt"), source_url=j.get("jobUrl"),
            apply_url=j.get("applyUrl") or j.get("jobUrl"), description=(j.get("descriptionPlain") or "")[:8000] or None))
    return out


async def _workday(client, ref, company_hint) -> list[Posting]:
    api = f"https://{ref.host}/wday/cxs/{ref.token}/{ref.site}/jobs"
    out, offset = [], 0
    while offset < 100:
        data = await client.get_json(api, body={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": "intern"})
        jobs = data.get("jobPostings") or []
        for j in jobs:
            if not is_internship(j.get("title")) or not j.get("externalPath"):
                continue
            url = f"https://{ref.host}/{ref.site}{j['externalPath']}"
            out.append(_p(company=company_hint or _pretty(ref.token), role_title=j["title"],
                          location=j.get("locationsText"), posted_date=j.get("postedOn"), source_url=url,
                          description=None))
        offset += 20
        if len(jobs) < 20 or offset >= (data.get("total") or 0):
            break
    if ref.job_id and not any(ref.job_id in p.source_url for p in out):
        # the posting from the URL was not in the keyword search; open it directly
        url = f"https://{ref.host}/{ref.site}{ref.job_id}"
        title = re.sub(r"_[A-Z0-9-]+$", "", ref.job_id.rsplit("/", 1)[-1]).replace("---", " - ").replace("-", " ")
        if is_internship(title):
            out.append(_p(company=company_hint or _pretty(ref.token), role_title=title, source_url=url, description=None,
                          snippets={"title_from": "url"}))  # replaced by the page title once the page is read
    return out


async def _smartrecruiters(client, ref, company_hint) -> list[Posting]:
    base = f"https://api.smartrecruiters.com/v1/companies/{ref.token}/postings"
    data = await client.get_json(base, {"q": "intern", "limit": 100})
    out = []
    for j in data.get("content") or []:
        if not is_internship(j.get("name")):
            continue
        try:
            d = await client.get_json(f"{base}/{j['id']}")
        except SourceError:
            d = {}
        sections = ((d.get("jobAd") or {}).get("sections") or {})
        desc = "\n".join(strip_html(s.get("text")) or "" for s in sections.values() if isinstance(s, dict))
        loc = j.get("location") or {}
        comp = d.get("compensation") or {}
        stipend = (f"{comp.get('currency', '')} {comp.get('min', '')}-{comp.get('max', '')} {comp.get('period', '')}".strip()
                   if comp.get("min") or comp.get("max") else None)
        url = d.get("postingUrl") or f"https://jobs.smartrecruiters.com/{ref.token}/{j['id']}"
        out.append(_p(
            company=(j.get("company") or {}).get("name") or company_hint or ref.token, role_title=j["name"],
            location=loc.get("fullLocation"),
            work_mode="remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else None,
            stipend=stipend, posted_date=j.get("releasedDate"), source_url=url,
            apply_url=d.get("applyUrl") or url, description=desc[:8000] or None))
    return out
