"""Stage 2: find where internships are posted.

broad     -> TinySearch for live listings (job platforms, careers pages, ATS postings).
companies -> each target company's ATS board or careers page (name or URL given).
hybrid    -> both, merged.
Search results are only leads: no field is ever taken from a snippet.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlparse

from .ats import ATS_SEARCH_DOMAINS, AtsRef, detect_ats
from .client import SourceError, TinyFishClient
from .models import domain_of, name_matches, source_type_of
from .profile import SearchRequest, generate_queries

SOCIAL = ("youtube.com,reddit.com,quora.com,facebook.com,instagram.com,x.com,twitter.com,medium.com,"
          "wikipedia.org,pinterest.com,tiktok.com,t.me,telegram.me,whatsapp.com")
SKIP_PATH = re.compile(r"/(posts|pulse|feed|blog|news|article|articles|stories|login|signup|register)(/|$)", re.I)
MAX_BROAD_PAGES = 20

Emit = Callable[..., None]


@dataclass
class Source:
    kind: str                     # "ats" | "page"
    via: str                      # why we looked here (query or company)
    url: str | None = None
    ats: AtsRef | None = None
    company: str | None = None    # target company name (companies mode)

    @property
    def key(self) -> str:
        if self.kind == "ats":
            return f"ats:{self.ats.board_key}:{self.ats.job_id or '*'}"
        return f"page:{self.url}"


def source_from_url(url: str, via: str, company: str | None = None) -> Source:
    ref = detect_ats(url)
    if ref:
        return Source(kind="ats", via=via, ats=ref, url=url, company=company)
    return Source(kind="page", via=via, url=url, company=company)


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


async def _search(client: TinyFishClient, q: str, params: dict, emit: Emit, via: str) -> list[dict]:
    try:
        data = await client.search(q, **params)
        n = len(data.get("results", []))
        emit("progress", stage="discovery", message=f"search '{q}': {n} results")
        return data.get("results", [])
    except SourceError as e:
        emit("source_error", stage="discovery", source=f"search: {q}", category="search", reason=str(e))
        return []


def _usable(url: str) -> bool:
    if not url or not url.startswith("http"):
        return False
    d = domain_of(url)
    if any(d == s or d.endswith("." + s) for s in SOCIAL.split(",")):
        return False
    return not SKIP_PATH.search(urlparse(url).path)


DISCOVERY_PLATFORMS = ["internshala.com", "wellfound.com", "linkedin.com", "unstop.com"]


async def discover_broad(client: TinyFishClient, req: SearchRequest, emit: Emit) -> list[Source]:
    """6-10 generated queries across ATS domains, employer careers pages and job platforms."""
    queries = generate_queries(req.profile, req.prefs, req.country,
                               ats_domains=ATS_SEARCH_DOMAINS, platform_domains=DISCOVERY_PLATFORMS)
    for q, prm in queries:  # keep social sites out of open-web queries
        if "include_domains" not in prm:
            prm.setdefault("exclude_domains", SOCIAL)
    emit("progress", stage="discovery", message=f"broad: {len(queries)} searches", queries=[q for q, _ in queries])
    results = await asyncio.gather(*(_search(client, q, prm, emit, q) for q, prm in queries))

    sources: dict[str, Source] = {}
    pages = 0
    for (q, _), hits in zip(queries, results):
        for r in hits:
            url = r.get("url", "")
            if not _usable(url):
                continue
            s = source_from_url(url, f"search: {q}")
            if s.kind == "page":
                if s.key in sources or pages >= MAX_BROAD_PAGES:
                    continue
                pages += 1
            sources.setdefault(s.key, s)
    return list(sources.values())


async def _discover_company(client: TinyFishClient, entry: str, req: SearchRequest, emit: Emit) -> list[Source]:
    via = f"company: {entry}"
    if entry.startswith(("http://", "https://")):
        name = domain_of(entry).split(".")[0]
        return [source_from_url(entry, via, company=None)]
    name = entry
    q1 = f"{name} careers internship"
    q2 = f"{name} intern"
    r1, r2 = await asyncio.gather(
        _search(client, q1, {"location": req.country}, emit, via),
        _search(client, q2, {"include_domains": ",".join(ATS_SEARCH_DOMAINS)}, emit, via))
    out: dict[str, Source] = {}
    for r in r2 + r1:
        url = r.get("url", "")
        ref = detect_ats(url) if url else None
        if ref and name_matches(name, ref.token):
            board = AtsRef(ref.provider, ref.token, None, ref.host, ref.site)  # whole board in companies mode
            s = Source(kind="ats", via=via, ats=board, url=url, company=name)
            out.setdefault(s.key, s)
    pages = []
    for r in r1:
        url = r.get("url", "")
        if not _usable(url) or detect_ats(url) or source_type_of(url) == "job platform":
            continue
        label = domain_of(url).split(".")
        if not any(name_matches(name, part) for part in label[:-1]):
            continue  # not the company's own site
        careerish = bool(re.search(r"career|job|intern|join|opening|position|vacanc", url + (r.get("title") or ""), re.I))
        regional = bool(re.search(rf"/{req.country.lower()}(/|-)|india", url, re.I)) if req.country == "IN" else False
        pages.append((careerish, regional, url))
    pages.sort(reverse=True)
    for careerish, _, url in pages[:2]:
        if careerish:
            s = Source(kind="page", via=via, url=url, company=name)
            out.setdefault(s.key, s)
    if not out:
        emit("source_error", stage="discovery", source=via, category="not found",
             reason="no careers page or ATS board found in search results")
    return list(out.values())


async def discover_companies(client: TinyFishClient, req: SearchRequest, emit: Emit) -> list[Source]:
    emit("progress", stage="discovery", message=f"companies: {len(req.companies)} targets")
    groups = await asyncio.gather(*(_discover_company(client, c, req, emit) for c in req.companies))
    return [s for g in groups for s in g]


async def discover(client: TinyFishClient, req: SearchRequest, emit: Emit) -> list[Source]:
    tasks = []
    if req.mode in ("broad", "hybrid"):
        tasks.append(discover_broad(client, req, emit))
    if req.mode in ("companies", "hybrid"):
        if req.companies:
            tasks.append(discover_companies(client, req, emit))
        else:
            emit("progress", stage="discovery", message="no target companies given; running the broad half only")
    groups = await asyncio.gather(*tasks)
    merged: dict[str, Source] = {}
    for g in groups:
        for s in g:
            merged.setdefault(s.key, s)
    out = list(merged.values())
    n_ats = sum(s.kind == "ats" for s in out)
    emit("progress", stage="discovery", message=f"{len(out)} sources: {n_ats} ATS, {len(out) - n_ats} pages")
    return out
