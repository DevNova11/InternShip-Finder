"""FastAPI backend.

POST /search                      -> NDJSON stream of pipeline events
POST /rescore                     -> re-score a finished session for other prefs / another profile (no TinyFish calls)
GET  /exports/{session}/{kind}    -> csv | json | ics
GET  /modes                       -> explanation of each search mode
GET/POST /tracker                 -> application tracker (saved / applied / interview), stored in data/tracker.json
"""
from __future__ import annotations

import json
import re
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from . import config
from .pipeline import rescore, run_search
from .profile import MODES, Preferences, SearchRequest, StudentProfile

app = FastAPI(title="Internship Finder")
TRACKER = config.ROOT / "data" / "tracker.json"
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@app.get("/health")
def health():
    return {"ok": True, "llm": bool(config.gemini_key())}


@app.get("/modes")
def modes():
    return MODES


@app.post("/search")
async def search(req: SearchRequest):
    async def stream():
        async for ev in run_search(req):
            yield json.dumps(ev, default=str) + "\n"
    return StreamingResponse(stream(), media_type="application/x-ndjson")


class RescoreRequest(BaseModel):
    session_id: str
    profile: StudentProfile
    prefs: Preferences = Preferences()
    mode: str = "hybrid"


@app.post("/rescore")
async def rescore_endpoint(r: RescoreRequest):
    if not SESSION_RE.match(r.session_id):
        raise HTTPException(400, "bad session id")
    try:
        return await rescore(r.session_id, r.profile, r.prefs, r.mode)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.get("/exports/{session_id}/{kind}")
def download(session_id: str, kind: Literal["csv", "json", "ics"]):
    if not SESSION_RE.match(session_id):
        raise HTTPException(400, "bad session id")
    name = {"csv": "internships.csv", "json": "internships.json", "ics": "deadlines.ics"}[kind]
    path = config.EXPORT_DIR / session_id / name
    if not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(path, filename=name)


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
