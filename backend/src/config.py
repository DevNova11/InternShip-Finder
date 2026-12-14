"""Settings. The API key is read from .env and never logged."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent  # backend/
REPO_ROOT = ROOT.parent
load_dotenv(REPO_ROOT / ".env")  # the one .env lives at the repo root
load_dotenv(ROOT / ".env")  # optional backend-only override; never overrides values already set

SEARCH_URL = "https://api.search.tinyfish.ai"
FETCH_URL = "https://api.fetch.tinyfish.ai"
AGENT_BASE = "https://agent.tinyfish.ai/v1"

TASK_TIMEOUT_S = float(os.getenv("TASK_TIMEOUT_S", "60"))
MAX_CONCURRENCY = int(os.getenv("MAX_CONCURRENCY", "2"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "2"))

CACHE_DIR = ROOT / "cache"
EXPORT_DIR = ROOT / "exports"
# Run data (fetched pages, exports with the job-relevant profile) is deleted after this many days.
RETAIN_DAYS = float(os.getenv("RETAIN_DAYS", "1"))

# Origins allowed to call the API from a browser (comma separated). Default: the Vite dev server.
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]


def api_key() -> str:
    key = os.getenv("TINYFISH_API_KEY", "").strip()
    if not key:
        raise RuntimeError("TINYFISH_API_KEY is not set. Add it to .env (see README).")
    return key

# LLM (Gemini). Without GEMINI_API_KEY the app falls back to heuristics and says so in the UI.
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")
EMBED_MATCH_THRESHOLD = float(os.getenv("EMBED_MATCH_THRESHOLD", "0.75"))
MAX_AGENT_RUNS = int(os.getenv("MAX_AGENT_RUNS", "5"))  # hard cap per search
VERIFY_TOP_N = int(os.getenv("VERIFY_TOP_N", "20"))
LLM_CONCURRENCY = int(os.getenv("LLM_CONCURRENCY", "2"))
MAX_LLM_POSTINGS = int(os.getenv("MAX_LLM_POSTINGS", "60"))


def gemini_key() -> str | None:
    return os.getenv("GEMINI_API_KEY", "").strip() or None
