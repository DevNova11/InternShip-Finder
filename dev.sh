#!/usr/bin/env bash
# Starts the backend (port 8000) and the frontend (port 5173). Ctrl+C stops both.
set -euo pipefail
cd "$(dirname "$0")"
PY=.venv/bin/python; [ -x "$PY" ] || PY=.venv/Scripts/python.exe
[ -x "$PY" ] || { echo "No .venv found. See README > Setup."; exit 1; }
[ -d frontend/node_modules ] || (cd frontend && npm install)
(cd backend && "../$PY" -m uvicorn src.api:app --port 8000) &
BACK=$!
trap 'kill $BACK 2>/dev/null' EXIT
cd frontend && npm run dev
