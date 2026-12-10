#!/usr/bin/env bash
# Starts the Defect Display server on Linux / macOS.
set -e
cd "$(dirname "$0")/backend"
[ -x .venv/bin/python ] || { python3 -m venv .venv && .venv/bin/pip install -r requirements.txt; }
[ -f .env ] || { cp .env.example .env; echo "Edit backend/.env (DATABASE_URL, ANTHROPIC_API_KEY) and run again."; exit 0; }
exec .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
