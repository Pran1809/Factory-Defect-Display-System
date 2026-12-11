"""Vercel entry point: the FastAPI app as one Python function (vercel.json sends every /api/... request here).

Vercel's Python runtime imports this file and serves the module-level ASGI application named `app` with uvicorn
(lifespan on). It is the same FastAPI instance the app uses on this PC - no second app, no copied routes.

If startup ever raised here, Vercel's runtime would stop the server and every request would fail with the
misleading "ImportError: cannot import name 'vc_handler' from 'vercel_runtime.vc_init'". On Vercel the startup
steps therefore log their problems instead, and /api/health reports them (see app/main.py).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.main import app  # noqa: E402

__all__ = ["app"]
