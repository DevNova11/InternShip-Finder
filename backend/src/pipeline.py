"""Runs the stages and streams events.

Event types: progress, source_error, budget, partial (results so far), result (final), fatal.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from collections import Counter
from datetime import date, datetime, timezone
from typing import AsyncIterator

from . import config
from .client import DiskCache, SourceError, TinyFishClient
from .discovery import discover
from .export import export, to_result
from .extraction import Extractor
from .llm import LLM
from .models import MODE_OUT, Posting, domain_of
from .normalize import normalize_all
from .profile import Preferences, SearchRequest, StudentProfile, build_profile
from .rank import rank
from .verify import confidence, verify


def new_session_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def extras(p: Posting) -> dict:
    """Per-row UI data that is not part of the exported schema."""
    return {
        "label": p.label, "priority": p.priority, "from_target": p.from_target, "components": p.components,
        "max_components": p.max_components, "why_not_higher": p.why_not_higher, "red_flags": p.red_flags,
        "below_prefs": p.below_prefs, "discovered_via": p.discovered_via, "classifier_reason": p.classifier_reason,
        "extraction_method": p.extraction_method, "match_method": p.match_method, "status_detail": p.status_detail,
        "stipend_inr_month": p.stipend_inr_month, "duration_months": p.duration_months, "locations": p.locations,
        "posted_iso": p.posted_iso, "snippets": p.snippets, "grounding_misses": p.grounding_misses,
        "skills_nice": p.skills_nice, "responsibilities": p.responsibilities,
        "source_domain": domain_of(p.source_url),
        "source_domains": list(dict.fromkeys(domain_of(u) for u in [p.source_url] + p.all_source_urls)),
    }


def rows(postings: list[Posting], mode: str) -> list[dict]:
    return [{"result": to_result(p, mode).model_dump(), "extra": extras(p)} for p in postings]


def coverage(postings: list[Posting], errors: list[dict]) -> dict:
    return {
        "by_source_type": dict(Counter(p.source_type for p in postings)),
        "by_status": dict(Counter(p.status for p in postings)),
        "by_extraction": dict(Counter(p.extraction_method for p in postings)),
        "failures_by_category": dict(Counter(e.get("category", "error") for e in errors)),
    }


async def skill_gap(client: TinyFishClient, ranked: list[Posting], emit) -> list[dict]:
    """Top 5 missing skills across the top 10 matches, each with one free learning resource found by search."""
    top = [p for p in ranked if p.status != "closed"][:10]
    freq = Counter(s for p in top for s in p.missing_skills)
    out = []

    async def one(skill: str, n: int):
        link = title = None
        try:
            res = await client.search(f"free {skill} course for beginners")
            hit = next((r for r in res.get("results", []) if r.get("url")), None)
            if hit:
                link, title = hit["url"], hit.get("title")
        except SourceError as e:
            emit("source_error", stage="skill gap", source=f"resource search: {skill}", category="error", reason=str(e))
        out.append({"skill": skill, "missing_in": n, "of_top": len(top), "resource_title": title, "resource_url": link})
    await asyncio.gather(*(one(s, n) for s, n in freq.most_common(5)))
    return sorted(out, key=lambda x: -x["missing_in"])


async def _run(req: SearchRequest, emit) -> dict:
    session_id = req.session_id or new_session_id()
    errors: list[dict] = []

    def emit_tracked(type_: str, **kw):
        if type_ == "source_error":
            errors.append(kw)
        emit(type_, **kw)

    client = TinyFishClient(session_id)
    llm = LLM(DiskCache(session_id))
    today = date.today()

    def budget():
        emit("budget", **client.stats, llm_calls=llm.calls, agent_cap=min(req.max_agent_runs, config.MAX_AGENT_RUNS))

    try:
        emit("progress", stage="1 profile", message=f"session {session_id}, mode {req.mode}, LLM {llm.label}",
             session_id=session_id)
        profile, notes = await build_profile(req, llm)
        req = req.model_copy(update={"profile": profile, "resume_text": None, "about_text": None})
        emit("progress", stage="1 profile", message="; ".join(notes) or "profile from form fields",
             profile=profile.model_dump())

        sources = await discover(client, req, emit_tracked)
        budget()

        ex = Extractor(client, llm, req, emit_tracked)
        raw = await ex.run(sources)
        raw.sort(key=lambda p: (not p.from_target, p.source_type == "job platform"))
        await ex.enrich(raw)
        kept = await ex.classify_all(raw)
        emit("progress", stage="3 extraction", message=f"{len(kept)} internships kept, {len(ex.dropped)} dropped with reasons")
        budget()

        postings = normalize_all(kept, today)
        emit("progress", stage="4 normalize", message=f"{len(kept)} postings -> {len(postings)} after merging duplicates")
        emit("partial", stage="4 normalize", rows=rows(postings, req.mode))

        ranked, rank_info = await rank(postings, req.profile, req.prefs, llm, today)
        emit("progress", stage="5 rank", message=f"scored with {rank_info['method']}")
        emit("partial", stage="5 rank", rows=rows(ranked, req.mode))

        ranked = await verify(client, ranked, emit_tracked, today)
        ranked.sort(key=lambda p: (p.status == "closed", -(p.priority or 0), -(p.match_score or 0)))
        budget()

        gaps = await skill_gap(client, ranked, emit_tracked)
        meta = {
            "session_id": session_id, "search_mode": MODE_OUT[req.mode], "generated_at": datetime.now(timezone.utc).isoformat(),
            "llm": llm.label, "ranking": rank_info["method"], "profile": req.profile.model_dump(),
            "prefs": req.prefs.model_dump(), "companies": req.companies, "budget": {**client.stats, "llm_calls": llm.calls},
            "coverage": coverage(ranked, errors), "source_errors": errors, "dropped": ex.dropped,
            "skill_gap": gaps, "note": "Results are time-stamped (retrieved_at) and should be confirmed on the official page.",
        }
        paths = export(ranked, req.mode, session_id, meta)
        emit("progress", stage="8 export", message=f"wrote {paths['csv']}, {paths['json']}, {paths['ics']}")
        budget()
        return {"session_id": session_id, "rows": rows(ranked, req.mode), "meta": meta, "exports": paths}
    finally:
        await client.aclose()
        await llm.aclose()


async def run_search(req: SearchRequest) -> AsyncIterator[dict]:
    queue: asyncio.Queue = asyncio.Queue()

    def emit(type_: str, **kw):
        queue.put_nowait({"type": type_, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **kw})

    async def work():
        try:
            emit("result", **await _run(req, emit))
        except (SourceError, RuntimeError, ValueError) as e:
            emit("fatal", message=str(e))
        except Exception as e:  # report, never leak a traceback to the UI
            emit("fatal", message=f"{type(e).__name__}: {e}")
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(work())
    try:
        while (ev := await queue.get()) is not None:
            yield ev
    finally:
        if not task.done():
            task.cancel()


async def rescore(session_id: str, profile: StudentProfile, prefs: Preferences, mode: str) -> dict:
    """Re-score a finished session's postings for another profile / preferences. No TinyFish calls."""
    path = config.EXPORT_DIR / session_id / "postings.json"
    if not path.exists():
        raise FileNotFoundError(f"no saved postings for session {session_id}")
    postings = [Posting(**d) for d in json.loads(path.read_text(encoding="utf-8"))]
    from .skills import expand_roles
    if not profile.role_family:
        profile = profile.model_copy(update={"role_family": expand_roles(profile.roles)})
    llm = LLM(DiskCache(session_id))
    try:
        ranked, info = await rank(postings, profile, prefs, llm, date.today())
    finally:
        await llm.aclose()
    for p in ranked:
        verified = p.status in ("open", "closed") and not (p.status_detail or "").startswith("not re-checked")
        p.confidence = confidence(p, verified)
    ranked.sort(key=lambda p: (p.status == "closed", -(p.priority or 0), -(p.match_score or 0)))
    return {"rows": rows(ranked, mode), "ranking": info["method"]}
