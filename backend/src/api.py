"""FastAPI backend.

POST /search                       -> starts a search job and streams its events as Server-Sent Events.
                                      The first event is {"type": "job", "job_id": ...}. The job keeps running if
                                      the client disconnects; re-attach with GET /jobs/{job_id}/events.
GET  /jobs/{job_id}/events?after=N -> SSE stream of the job's events from index N (re-attach / catch up)
GET  /results/{job_id}             -> job status, progress log, failed sources and (when done) ranked rows + meta
GET  /export/{job_id}?format=csv|json|ics
POST /rescore                      -> re-score a finished job for other prefs / another profile (no TinyFish calls)
GET  /modes                        -> explanation of each search mode
GET/POST /tracker                  -> application tracker, stored in data/tracker.json
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from . import config
from .pipeline import new_session_id, rescore, run_search
from .profile import MODES, Preferences, SearchRequest, StudentProfile

def prune_old_runs(now: float | None = None) -> list[str]:
    """Delete cache/<day> and exports/<job> folders older than RETAIN_DAYS. Only direct children of those two
    folders are touched. Returns the names removed."""
    cutoff = (now or time.time()) - config.RETAIN_DAYS * 86400
    removed = []
    for base in (config.CACHE_DIR, config.EXPORT_DIR):
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if child.is_dir() and child.stat().st_mtime < cutoff and child.name not in JOBS:
                shutil.rmtree(child, ignore_errors=True)
                removed.append(f"{base.name}/{child.name}")
    return removed


@asynccontextmanager
async def lifespan(_app):
    prune_old_runs()
    yield


app = FastAPI(title="Internship Finder", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["GET", "POST"],
                   allow_headers=["Content-Type"])

TRACKER = config.ROOT / "data" / "tracker.json"
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_JOBS_IN_MEMORY = 50
EXPORT_FILES = {"csv": ("internships.csv", "text/csv"), "json": ("internships.json", "application/json"),
                "ics": ("deadlines.ics", "text/calendar")}


# ------------------------------------------------------------------ jobs
@dataclass
class Job:
    id: str
    status: Literal["running", "done", "failed"] = "running"
    events: list[dict] = field(default_factory=list)
    result: dict | None = None
    error: str | None = None
    changed: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task | None = None

    async def add(self, ev: dict) -> None:
        async with self.changed:
            self.events.append(ev)
            self.changed.notify_all()

    async def finish(self, status: str) -> None:
        async with self.changed:
            self.status = status
            self.changed.notify_all()


JOBS: dict[str, Job] = {}


def _check_id(job_id: str) -> None:
    if not SESSION_RE.match(job_id):
        raise HTTPException(400, "bad job id")


def _evict() -> None:
    done = [j for j in JOBS.values() if j.status != "running"]
    for j in done[: max(0, len(JOBS) - MAX_JOBS_IN_MEMORY)]:
        JOBS.pop(j.id, None)


async def _drive(job: Job, req: SearchRequest) -> None:
    status = "failed"
    try:
        async for ev in run_search(req):
            if ev["type"] == "result":
                job.result = {k: ev[k] for k in ("rows", "meta", "exports")}
                rows_path = config.EXPORT_DIR / job.id / "rows.json"  # lets /results survive a server restart
                rows_path.parent.mkdir(parents=True, exist_ok=True)
                rows_path.write_text(json.dumps(ev["rows"], default=str, ensure_ascii=False), encoding="utf-8")
                status = "done"
            elif ev["type"] == "fatal":
                job.error = ev.get("message")
            await job.add(ev)
    except Exception as e:  # never leave a job stuck in "running"
        job.error = f"{type(e).__name__}: {e}"
        await job.add({"type": "fatal", "message": job.error})
    finally:
        await job.finish(status)
        await job.add({"type": "end", "job_id": job.id, "status": status})


def _sse(ev: dict, idx: int) -> str:
    return f"id: {idx}\ndata: {json.dumps(ev, default=str, ensure_ascii=False)}\n\n"


async def _tail(job: Job, after: int = 0):
    i = after
    while True:
        async with job.changed:
            await job.changed.wait_for(lambda: len(job.events) > i)  # every job ends with an "end" event
            batch = job.events[i:]
        for ev in batch:
            yield _sse(ev, i)
            i += 1
            if ev["type"] == "end":
                return


SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@app.post("/search")
async def search(req: SearchRequest):
    job_id = req.session_id or new_session_id()
    req = req.model_copy(update={"session_id": job_id})
    if job_id in JOBS and JOBS[job_id].status == "running":
        raise HTTPException(409, "a search with this id is already running")
    job = JOBS[job_id] = Job(job_id)
    _evict()
    prune_old_runs()
    await job.add({"type": "job", "job_id": job_id})
    job.task = asyncio.create_task(_drive(job, req))
    return StreamingResponse(_tail(job), media_type="text/event-stream", headers=SSE_HEADERS)


@app.get("/jobs/{job_id}/events")
async def job_events(job_id: str, after: int = Query(0, ge=0)):
    _check_id(job_id)
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "job not in memory (server restarted?); use GET /results/{job_id}")
    return StreamingResponse(_tail(job, after), media_type="text/event-stream", headers=SSE_HEADERS)


@app.get("/results/{job_id}")
def results(job_id: str):
    _check_id(job_id)
    job = JOBS.get(job_id)
    if job:
        errors = [e for e in job.events if e["type"] == "source_error"]
        progress = [e for e in job.events if e["type"] == "progress"]
        budget = next((e for e in reversed(job.events) if e["type"] == "budget"), None)
        partial = next((e["rows"] for e in reversed(job.events) if e["type"] == "partial"), [])
        out = {"job_id": job_id, "status": job.status, "error": job.error, "progress": progress,
               "source_errors": errors, "budget": budget, "events": len(job.events)}
        if job.result:
            out.update(rows=job.result["rows"], meta=job.result["meta"], partial=False)
        else:
            out.update(rows=partial, meta=None, partial=bool(partial))
        return out
    # Not in memory: a job finished before a server restart.
    d = config.EXPORT_DIR / job_id
    if not (d / "internships.json").exists():
        raise HTTPException(404, "unknown job")
    meta = json.loads((d / "internships.json").read_text(encoding="utf-8"))["meta"]
    rows_path = d / "rows.json"
    rows = json.loads(rows_path.read_text(encoding="utf-8")) if rows_path.exists() else []
    return {"job_id": job_id, "status": "done", "error": None, "progress": [], "partial": False,
            "source_errors": meta.get("source_errors", []), "budget": meta.get("budget"), "rows": rows, "meta": meta}


@app.get("/export/{job_id}")
def export_file(job_id: str, format: Literal["csv", "json", "ics"] = "csv"):
    _check_id(job_id)
    name, mime = EXPORT_FILES[format]
    path = config.EXPORT_DIR / job_id / name
    if not path.exists():
        raise HTTPException(404, "export not ready" if job_id in JOBS else "unknown job")
    return FileResponse(path, media_type=mime, filename=f"internships-{job_id}.{format}")


# ------------------------------------------------------------------ misc
@app.get("/health")
def health():
    return {"ok": True, "llm": bool(config.gemini_key())}


@app.get("/modes")
def modes():
    return MODES


class RescoreRequest(BaseModel):
    session_id: str
    profile: StudentProfile
    prefs: Preferences = Preferences()
    mode: str = "hybrid"


@app.post("/rescore")
async def rescore_endpoint(r: RescoreRequest):
    _check_id(r.session_id)
    try:
        return await rescore(r.session_id, r.profile, r.prefs, r.mode)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


class TrackItem(BaseModel):
    apply_url: str
    company: str = ""
    role_title: str = ""
    status: Literal["saved", "applied", "interview", "offer", "rejected", "removed"]


def _load_tracker() -> dict:
    try:
        return json.loads(TRACKER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@app.get("/tracker")
def get_tracker():
    return _load_tracker()


@app.post("/tracker")
def set_tracker(item: TrackItem):
    data = _load_tracker()
    if item.status == "removed":
        data.pop(item.apply_url, None)
    else:
        data[item.apply_url] = item.model_dump()
    TRACKER.parent.mkdir(exist_ok=True)
    TRACKER.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data
