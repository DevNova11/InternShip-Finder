"""Stage 7: verification and confidence.

Re-fetches (live, ttl=0) the apply URLs of the top VERIFY_TOP_N results:
  open       = page loaded + an apply button / form / link is present + no closed wording
  closed     = closed wording ("no longer accepting", "position filled", "expired"...), HTTP 404/410,
               or a redirect away from the posting to a job list
  unverified = blocked, login, timeout, or loaded without any apply control
A deadline in the past is closed regardless. Results outside the top N stay "unverified (not re-checked)".

confidence = 0.4 authority + 0.3 verified + 0.2 field completeness + 0.1 freshness   (0-1)
"""
from __future__ import annotations

import asyncio
import re
from datetime import date
from typing import Callable
from urllib.parse import urlparse

from . import config
from .client import SourceError, TinyFishClient
from .models import Posting

CLOSED_RE = re.compile(
    r"no longer accepting applications|no longer (available|open|active|accepting)|position (has been|is) (filled|closed)|"
    r"(job|posting|position|internship|role|opening|vacancy) (is |has been )?(closed|expired|filled|removed)|"
    r"applications? (are |is )?(now )?closed|this job (has )?expired|job not found|"
    r"the page you are looking for (doesn.t|does not) exist|couldn.t find (that|this) job|"
    r"job you are looking for is no longer|this requisition is no longer", re.I)
APPLY_TEXT_RE = re.compile(
    r"\b(apply now|apply for this (job|position|role|internship)|apply here|apply online|apply on company (site|website)|"
    r"easy apply|submit (your )?application|start (your )?application|apply manually|apply with|"
    r"i'?m interested|apply to this job)\b|^\W*apply\W*$", re.I | re.M)
APPLY_LINK_RE = re.compile(r"/apply\b|/application\b|apply\?|applyurl|jobs/apply|oga=true", re.I)
BLOCK_RE = re.compile(r"captcha|verify you are human|are you a robot|(sign|log) ?in to (view|continue|apply)", re.I)
AUTH_WEIGHT = {"official career site": 1.0, "employer-linked ATS": 0.8, "job platform": 0.4}
COMPLETENESS_FIELDS = ("location", "work_mode", "duration", "stipend", "eligibility", "deadline", "skills_required")


def classify_page(apply_url: str, result: dict | None, error: dict | None) -> tuple[str, str]:
    """(status, detail) for one re-fetched URL."""
    if error:
        code = error.get("error", "error")
        if code == "page_not_found":
            return "closed", f"HTTP {error.get('status', 404)}"
        return "unverified", code + (f" (HTTP {error['status']})" if error.get("status") else "")
    if result is None:
        return "unverified", "no response"
    final = result.get("final_url") or apply_url
    text = result.get("text") if isinstance(result.get("text"), str) else ""
    if "error=true" in final:
        return "closed", "redirected to the job list (posting removed)"
    o, f = urlparse(apply_url), urlparse(final)
    if f.netloc == o.netloc and o.path.rstrip("/").count("/") >= 2 and \
            f.path.rstrip("/").count("/") < o.path.rstrip("/").count("/") - 1:
        return "closed", "redirected to the job list"
    m = CLOSED_RE.search(text[:8000]) or CLOSED_RE.search(result.get("title") or "")
    if m:
        return "closed", f"page says '{m.group(0)}'"
    if len(text) < 2500 and BLOCK_RE.search(text):
        return "unverified", "blocked (login / captcha) - not bypassed"
    has_apply = bool(APPLY_TEXT_RE.search(text)) or any(APPLY_LINK_RE.search(l) for l in result.get("links") or [])
    if not has_apply:
        return "unverified", "page loaded but no apply button or form found"
    return "open", "page loaded with an apply control"


def completeness(p: Posting) -> float:
    return sum(1 for f in COMPLETENESS_FIELDS if getattr(p, f)) / len(COMPLETENESS_FIELDS)


def confidence(p: Posting, verified: bool) -> float:
    fresh = (p.components.get("freshness", 2.5) / 5) if p.components else 0.5
    return round(0.4 * AUTH_WEIGHT[p.source_type] + 0.3 * (1.0 if verified else 0.0)
                 + 0.2 * completeness(p) + 0.1 * fresh, 2)


async def verify(client: TinyFishClient, ranked: list[Posting], emit: Callable[..., None],
                 today: date | None = None, top_n: int | None = None) -> list[Posting]:
    today = today or date.today()
    top_n = config.VERIFY_TOP_N if top_n is None else top_n
    checked: dict[str, tuple[str, str]] = {}
    targets = []
    for p in ranked[:top_n]:
        if p.deadline and p.deadline != "rolling" and p.deadline < today.isoformat():
            continue
        targets.append(p.apply_url)
    urls = list(dict.fromkeys(targets))

    async def batch(chunk: list[str]):
        try:
            data = await client.fetch(chunk, ttl=0, links=True, cache_tag="verify")
        except SourceError as e:
            emit("source_error", stage="verify", source=f"{len(chunk)} apply links", category=
                 "timeout" if e.code == "timeout" else "error", reason=str(e))
            for u in chunk:
                checked[u] = ("unverified", f"re-check failed: {e.code}")
            return
        res = {r.get("url"): r for r in data["results"]}
        errs = {e.get("url"): e for e in data["errors"]}
        for u in chunk:
            checked[u] = classify_page(u, res.get(u), errs.get(u))
        emit("progress", stage="verify", message=f"re-checked {len(checked)}/{len(urls)} apply links")

    await asyncio.gather(*(batch(urls[i:i + 10]) for i in range(0, len(urls), 10)))
    out = []
    for i, p in enumerate(ranked):
        q = p.model_copy()
        q._notes = p._notes
        if q.deadline and q.deadline != "rolling" and q.deadline < today.isoformat():
            q.status, q.status_detail, verified = "closed", f"deadline {q.deadline} has passed", True
        elif q.apply_url in checked:
            q.status, q.status_detail = checked[q.apply_url]
            verified = q.status in ("open", "closed")
        else:
            q.status = "unverified"
            q.status_detail = q.status_detail or f"not re-checked (outside the top {top_n})"
            verified = False
        q.confidence = confidence(q, verified)
        out.append(q)
    return out
