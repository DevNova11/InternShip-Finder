"""TinyFish REST client (Search, Fetch, Agent) plus plain JSON GETs for ATS feeds.

Every call:
- goes through one semaphore, so at most MAX_CONCURRENCY tasks run at once
  (an Agent run holds its slot for the whole run, including polling);
- is bounded by TASK_TIMEOUT_S;
- is retried at most twice, only on transient failures (5xx, timeouts, network errors);
- is cached to disk under cache/<YYYY-MM-DD>/ (request + day), so same-day re-runs replay it.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from . import config

TRANSIENT_STATUS = {500, 502, 503, 504}  # retry 5xx / timeouts / network errors only, x2
SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class SourceError(Exception):
    """A call failed. `code` is a short machine-readable reason."""

    def __init__(self, message: str, *, code: str = "error", status: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status


class DiskCache:
    """On-disk cache keyed by request + day: cache/<YYYY-MM-DD>/<kind>-<hash>.json.
    Re-runs on the same day (e.g. after changing preferences) replay instead of re-fetching."""

    def __init__(self, session_id: str, day: str | None = None):
        if not SESSION_RE.match(session_id):
            raise ValueError("invalid session id")
        from datetime import date
        self.session_id = session_id
        self.dir: Path = config.CACHE_DIR / (day or date.today().isoformat())
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, kind: str, payload: Any) -> Path:
        blob = json.dumps(payload, sort_keys=True, default=str).encode()
        return self.dir / f"{kind}-{hashlib.sha256(blob).hexdigest()[:24]}.json"

    def get(self, kind: str, payload: Any) -> Any | None:
        p = self._path(kind, payload)
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))["data"]
            except (OSError, ValueError, KeyError):
                return None
        return None

    def put(self, kind: str, payload: Any, data: Any) -> None:
        p = self._path(kind, payload)
        p.write_text(json.dumps({"request": payload, "data": data}, default=str), encoding="utf-8")


def _error_info(resp: httpx.Response) -> tuple[str, str, dict]:
    try:
        body = resp.json()
        err = body.get("error") or {}
        if isinstance(err, dict):
            return str(err.get("code") or resp.status_code), str(err.get("message") or ""), err.get("details") or {}
        return str(resp.status_code), str(err), {}
    except ValueError:
        text = re.sub(r"<[^>]+>|\s+", " ", resp.text)
        text = "" if "{" in text[:300] else text  # drop CSS / HTML noise
        return str(resp.status_code), ("rate limited by the site" if resp.status_code == 429 else text[:120].strip()), {}


class TinyFishClient:
    def __init__(self, session_id: str, *, concurrency: int = config.MAX_CONCURRENCY,
                 timeout: float = config.TASK_TIMEOUT_S, max_retries: int = config.MAX_RETRIES):
        self.session_id = session_id
        self.cache = DiskCache(session_id)
        self.slots = asyncio.Semaphore(concurrency)
        self.timeout = timeout
        self.max_retries = max_retries
        self._key = config.api_key()
        self.http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            headers={"User-Agent": "internship-finder/0.1"},
        )
        self.stats = {"search": 0, "fetch_requests": 0, "fetch_urls": 0, "agent_runs": 0, "ats_json": 0, "cache_hits": 0}

    async def aclose(self) -> None:
        await self.http.aclose()

    # ---- low level -------------------------------------------------------

    async def _send(self, method: str, url: str, *, auth: bool, **kw) -> httpx.Response:
        headers = {"X-API-Key": self._key} if auth else {}
        attempt = 0
        while True:
            try:
                resp = await asyncio.wait_for(
                    self.http.request(method, url, headers=headers, **kw), self.timeout)
            except (asyncio.TimeoutError, httpx.TimeoutException):
                if attempt < self.max_retries:
                    attempt += 1
                    await asyncio.sleep(1.5 * 2 ** attempt)
                    continue
                raise SourceError(f"timed out after {self.timeout:.0f}s ({attempt + 1} attempts)", code="timeout")
            except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError) as e:
                if attempt < self.max_retries:
                    attempt += 1
                    await asyncio.sleep(1.5 * 2 ** attempt)
                    continue
                raise SourceError(f"network error ({type(e).__name__})", code="network")
            if resp.status_code < 400:
                return resp
            code, msg, details = _error_info(resp)
            if resp.status_code in TRANSIENT_STATUS and attempt < self.max_retries:
                attempt += 1
                try:
                    delay = float(resp.headers.get("Retry-After", ""))
                except ValueError:
                    delay = 1.5 * 2 ** attempt
                await asyncio.sleep(min(delay, 20))
                continue
            raise SourceError(f"HTTP {resp.status_code} {code}: {msg}".strip(), code=code, status=resp.status_code)

    async def _request(self, method: str, url: str, *, auth: bool = True, **kw) -> httpx.Response:
        async with self.slots:
            return await self._send(method, url, auth=auth, **kw)

    # ---- TinySearch ------------------------------------------------------

    async def search(self, query: str, **params: Any) -> dict:
        payload = {"query": query, **{k: v for k, v in params.items() if v is not None}}
        if (hit := self.cache.get("search", payload)) is not None:
            self.stats["cache_hits"] += 1
            return hit
        resp = await self._request("GET", config.SEARCH_URL, params=payload)
        data = resp.json()
        self.stats["search"] += 1
        self.cache.put("search", payload, data)
        return data

    # ---- TinyFetch -------------------------------------------------------

    async def fetch(self, urls: list[str], *, links: bool = False, iframe_links: bool = False,
                    page_metadata: bool = False, ttl: int | None = None, fmt: str = "markdown",
                    cache_tag: str = "fetch") -> dict:
        """Fetch up to 10 URLs in one request. Returns {"results": [...], "errors": [...]}."""
        if not 1 <= len(urls) <= 10:
            raise ValueError("fetch takes 1-10 URLs")
        payload: dict[str, Any] = {
            "urls": urls, "format": fmt, "links": links, "iframe_links": iframe_links,
            "page_metadata": page_metadata,
            "per_url_timeout_ms": int(max(5, self.timeout - 5) * 1000),
        }
        if ttl is not None:
            payload["ttl"] = ttl
        if (hit := self.cache.get(cache_tag, payload)) is not None:
            self.stats["cache_hits"] += 1
            return hit
        resp = await self._request("POST", config.FETCH_URL, json=payload)
        data = resp.json()
        data.setdefault("results", [])
        data.setdefault("errors", [])
        data["_retrieved_at"] = _now()
        self.stats["fetch_requests"] += 1
        self.stats["fetch_urls"] += len(urls)
        self.cache.put(cache_tag, payload, data)
        return data

    # ---- plain JSON (public ATS feeds) -----------------------------------

    async def get_json(self, url: str, params: dict | None = None, body: dict | None = None) -> Any:
        """GET (or POST when `body` is given) a public JSON endpoint such as an ATS feed."""
        payload = {"url": url, "params": params or {}, "body": body}
        if (hit := self.cache.get("http", payload)) is not None:
            self.stats["cache_hits"] += 1
            return hit
        if body is None:
            resp = await self._request("GET", url, auth=False, params=params)
        else:
            resp = await self._request("POST", url, auth=False, params=params, json=body)
        data = resp.json()
        self.stats["ats_json"] += 1
        self.cache.put("http", payload, data)
        return data

    # ---- TinyAgent -------------------------------------------------------

    async def agent_run(self, url: str, goal: str, on_progress=None, stealth: bool = False) -> Any:
        """Start an async run, poll until it ends, cancel it on timeout. Returns `result`.
        `stealth` selects TinyFish's stealth browser profile for bot-protected sites."""
        payload = {"url": url, "goal": goal, "browser_profile": "stealth" if stealth else "lite"}
        if (hit := self.cache.get("agent", payload)) is not None:
            self.stats["cache_hits"] += 1
            return hit
        async with self.slots:
            deadline = time.monotonic() + self.timeout
            start = await self._send("POST", f"{config.AGENT_BASE}/automation/run-async", auth=True, json=payload)
            body = start.json()
            run_id = body.get("run_id")
            if not run_id:
                code, msg, _ = (str((body.get("error") or {}).get("code", "error")),
                                str((body.get("error") or {}).get("message", "no run_id")), None)
                raise SourceError(f"agent did not start: {code} {msg}", code=code)
            self.stats["agent_runs"] += 1
            last = None
            while True:
                if time.monotonic() >= deadline:
                    try:
                        await self._send("POST", f"{config.AGENT_BASE}/runs/{run_id}/cancel", auth=True)
                    except SourceError:
                        pass
                    raise SourceError(f"agent run exceeded {self.timeout:.0f}s and was cancelled", code="timeout")
                await asyncio.sleep(3)
                run = (await self._send("GET", f"{config.AGENT_BASE}/runs/{run_id}", auth=True)).json()
                status = run.get("status")
                if on_progress and status != last:
                    on_progress(status)
                    last = status
                if status == "COMPLETED":
                    result = run.get("result")
                    self.cache.put("agent", payload, result)
                    return result
                if status in ("FAILED", "CANCELLED"):
                    err = run.get("error") or {}
                    raise SourceError(f"agent {status.lower()}: {err.get('code', '')} {err.get('message', '')}".strip(),
                                      code=str(err.get("code") or status))
