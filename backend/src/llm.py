"""Gemini JSON calls (generateContent). Bounded concurrency, 60 s timeout, transient retries.

Responses are cached per session like every other call, except when `cache=False`
(used for resume text, which must never be written to disk).
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx

from . import config
from .client import DiskCache, SourceError

TRANSIENT = {500, 502, 503, 504}  # retry 5xx / timeouts only


class LLM:
    def __init__(self, cache: DiskCache):
        self.key = config.gemini_key()
        self.model = config.GEMINI_MODEL
        self.cache = cache
        self.sem = asyncio.Semaphore(config.LLM_CONCURRENCY)
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(config.TASK_TIMEOUT_S))
        self.calls = 0

    @property
    def available(self) -> bool:
        return bool(self.key)

    @property
    def label(self) -> str:
        return f"gemini:{self.model}" if self.key else "none (heuristic fallback)"

    async def aclose(self):
        await self.http.aclose()

    async def json(self, system: str, prompt: str, *, cache: bool = True) -> Any:
        if not self.key:
            raise SourceError("no GEMINI_API_KEY set", code="no_llm")
        payload = {"model": self.model, "system": system, "prompt": prompt}
        if cache and (hit := self.cache.get("llm", payload)) is not None:
            return hit
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
        url = config.GEMINI_URL.format(model=self.model)
        for attempt in range(config.MAX_RETRIES + 1):
            try:
                async with self.sem:
                    resp = await asyncio.wait_for(
                        self.http.post(url, json=body, headers={"x-goog-api-key": self.key}), config.TASK_TIMEOUT_S)
            except (asyncio.TimeoutError, httpx.TimeoutException):
                if attempt < config.MAX_RETRIES:
                    await asyncio.sleep(2 * 2 ** attempt)
                    continue
                raise SourceError(f"LLM timed out after {config.TASK_TIMEOUT_S:.0f}s", code="timeout")
            except httpx.TransportError as e:
                if attempt < config.MAX_RETRIES:
                    await asyncio.sleep(2 * 2 ** attempt)
                    continue
                raise SourceError(f"LLM network error ({type(e).__name__})", code="network")
            if resp.status_code in TRANSIENT and attempt < config.MAX_RETRIES:
                await asyncio.sleep(2 * 2 ** attempt)
                continue
            if resp.status_code >= 400:
                try:
                    msg = resp.json().get("error", {}).get("message", "")[:200]
                except ValueError:
                    msg = resp.text[:200]
                raise SourceError(f"LLM HTTP {resp.status_code}: {msg}", code=str(resp.status_code))
            break
        self.calls += 1
        data = resp.json()
        parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        try:
            out = json.loads(text)
        except ValueError:
            m = re.search(r"\{.*\}|\[.*\]", text, re.S)
            if not m:
                raise SourceError("LLM returned no JSON", code="bad_json")
            out = json.loads(m.group(0))
        if cache:
            self.cache.put("llm", payload, out)
        return out

    async def embed(self, texts: list[str]) -> list[list[float]] | None:
        """Embeddings for short strings (skill names). None if no key or the call fails."""
        if not self.key or not texts:
            return None
        payload = {"model": config.GEMINI_EMBED_MODEL, "texts": texts}
        if (hit := self.cache.get("embed", payload)) is not None:
            return hit
        model = f"models/{config.GEMINI_EMBED_MODEL}"
        body = {"requests": [{"model": model, "content": {"parts": [{"text": t}]},
                              "embedContentConfig": {"taskType": "SEMANTIC_SIMILARITY", "outputDimensionality": 256}}
                             for t in texts]}
        url = f"https://generativelanguage.googleapis.com/v1beta/{model}:batchEmbedContents"
        for attempt in range(config.MAX_RETRIES + 1):
            try:
                async with self.sem:
                    resp = await asyncio.wait_for(
                        self.http.post(url, json=body, headers={"x-goog-api-key": self.key}), config.TASK_TIMEOUT_S)
            except (asyncio.TimeoutError, httpx.TransportError):
                if attempt < config.MAX_RETRIES:
                    await asyncio.sleep(2 * 2 ** attempt)
                    continue
                return None
            if resp.status_code >= 500 and attempt < config.MAX_RETRIES:
                await asyncio.sleep(2 * 2 ** attempt)
                continue
            break
        if resp.status_code >= 400:
            return None
        vecs = [e.get("values") or [] for e in resp.json().get("embeddings", [])]
        if len(vecs) != len(texts):
            return None
        self.cache.put("embed", payload, vecs)
        return vecs
