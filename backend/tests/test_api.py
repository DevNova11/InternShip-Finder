"""Job API: POST /search streams SSE, GET /results and GET /export serve the finished job.

The pipeline is replaced by a stub that emits a fixed event sequence, so no network calls happen and no
posting data is invented: the stub's rows are empty and the export files contain only what the stub writes.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from src import api, config


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXPORT_DIR", tmp_path)
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")  # pruning must never touch the real cache

    async def fake_run_search(req):
        sid = req.session_id
        yield {"type": "progress", "stage": "1 profile", "message": "ok", "session_id": sid}
        yield {"type": "source_error", "stage": "discovery", "source": "https://blocked.invalid/jobs",
               "category": "blocked", "reason": "login wall"}
        d = tmp_path / sid
        d.mkdir()
        meta = {"session_id": sid, "source_errors": [{"source": "https://blocked.invalid/jobs"}]}
        (d / "internships.json").write_text(json.dumps({"meta": meta, "results": []}), encoding="utf-8")
        (d / "internships.csv").write_text("company\n", encoding="utf-8")
        yield {"type": "result", "session_id": sid, "rows": [], "meta": meta, "exports": {}}

    monkeypatch.setattr(api, "run_search", fake_run_search)
    api.JOBS.clear()
    with TestClient(api.app) as c:
        yield c


def sse_events(text: str) -> list[dict]:
    return [json.loads(line[5:].strip()) for line in text.splitlines() if line.startswith("data:")]


BODY = {"profile": {"roles": ["SDE intern"], "skills": ["Python"]}, "mode": "broad"}


def test_search_streams_job_then_events_then_end(client):
    r = client.post("/search", json=BODY)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = sse_events(r.text)
    assert [e["type"] for e in evs] == ["job", "progress", "source_error", "result", "end"]
    assert evs[-1]["status"] == "done"
    job_id = evs[0]["job_id"]

    res = client.get(f"/results/{job_id}").json()
    assert res["status"] == "done" and res["rows"] == [] and len(res["source_errors"]) == 1

    exp = client.get(f"/export/{job_id}", params={"format": "csv"})
    assert exp.status_code == 200 and exp.text.startswith("company")
    assert client.get(f"/export/{job_id}", params={"format": "ics"}).status_code == 404  # stub wrote none


def test_results_survive_restart_from_disk(client):
    job_id = sse_events(client.post("/search", json=BODY).text)[0]["job_id"]
    api.JOBS.clear()  # simulate a server restart
    res = client.get(f"/results/{job_id}").json()
    assert res["status"] == "done" and res["meta"]["session_id"] == job_id


def test_bad_ids_and_validation(client):
    assert client.get("/results/..%2Fsecret").status_code in (400, 404)
    assert client.get("/results/nope").status_code == 404
    assert client.get("/export/x", params={"format": "exe"}).status_code == 422
    assert client.post("/search", json={"profile": {"roles": []}}).status_code == 422


def test_cors_allows_frontend_dev_origin(client):
    r = client.options("/search", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST",
                                           "Access-Control-Request-Headers": "content-type"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"
