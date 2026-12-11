"""FastAPI application entry point. Run: uvicorn app.main:app --host 0.0.0.0 --port 8000"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .bootstrap import ensure_initial_admin, run_migrations
from .config import get_settings, ConfigurationError, on_vercel
from .routers import auth, complaints, media, parts, public
from .services.realtime import hub

settings = get_settings()
logging.basicConfig(level=settings.log_level.upper(),
                    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    hub.loop = asyncio.get_running_loop()
    if on_vercel():
        try:
            settings.resolved_secret_key()
        except ConfigurationError as e:  # the message names the setting, never a value
            log.error("%s", e)
    if settings.storage_mode == "local":
        if os.environ.get("VERCEL"):
            log.error("Photos and videos are set to be stored on local disk, which is NOT kept on Vercel. "
                      "Set SUPABASE_URL and SUPABASE_SECRET_KEY in the Vercel project's environment variables.")
        settings.upload_path.mkdir(parents=True, exist_ok=True)
    log.info("photos and videos are stored in: %s", "Supabase bucket '%s'" % settings.supabase_bucket
             if settings.storage_mode == "supabase" else settings.upload_path)
    if settings.auto_migrate:
        run_migrations()
    ensure_initial_admin()
    if not settings.ai_translation_enabled:
        log.warning("AI translation is DISABLED (AI_TRANSLATION_ENABLED=false): no Anthropic requests will be made. "
                    "Hindi and Tamil can still be typed, saved and approved manually.")
    elif not settings.anthropic_api_key:
        log.warning("ANTHROPIC_API_KEY is not set: AI translation is unavailable until it is added. "
                    "Hindi and Tamil can still be typed, saved and approved manually.")
    log.info("ready - display at /display, admin at /admin")
    yield


app = FastAPI(title="Defect Display", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")

if settings.cors_list:
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_list, allow_credentials=True,
                       allow_methods=["GET", "POST", "PUT", "DELETE"],
                       allow_headers=["Content-Type", "X-Requested-With"])


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    return response


@app.exception_handler(ConfigurationError)
async def configuration_error(request: Request, exc: ConfigurationError):
    log.error("%s", exc)
    return JSONResponse({"code": "server_misconfigured", "message": str(exc)}, status_code=503)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
    return JSONResponse(detail, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    fields = {}
    for e in exc.errors():
        loc = [str(x) for x in e.get("loc", []) if x not in ("body", "query", "path")]
        msg = e.get("msg", "Invalid value").removeprefix("Value error, ")
        fields[".".join(loc) or "form"] = msg
    first = next(iter(fields.values()), "Invalid input")
    return JSONResponse({"code": "validation_error", "message": first, "fields": fields}, status_code=422)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"code": "server_error", "message": "Something went wrong on the server."}, status_code=500)


app.include_router(auth.router)
app.include_router(complaints.router)
app.include_router(parts.router)
app.include_router(media.router)
app.include_router(public.router)


# Any /api path that no route handles (for any HTTP method) gets a clear JSON 404.
# Without this, an unknown POST falls through to the SPA route below and returns a bare
# "405 Method Not Allowed", which hides that the server is older than the frontend.
@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
               include_in_schema=False)
async def api_route_not_found(path: str, request: Request):
    return JSONResponse(
        {"code": "not_found", "message": (
            f"The server has no route for {request.method} /api/{path}. The running server may be an older "
            "version than the web page: stop it and start it again with RUN-APPLICATION.bat.")},
        status_code=404)


@app.get("/docs", include_in_schema=False)
async def docs_redirect():
    """Convenience: /docs opens the interactive API documentation."""
    return RedirectResponse("/api/docs")

# Serve the built React app (frontend/dist) with client-side routing fallback.
dist = settings.frontend_path
if (dist / "index.html").exists():
    if (dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path.startswith(("api/", "ws/")):
            raise HTTPException(404)
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and dist.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})
else:
    log.warning("frontend/dist not found - API only. Build the frontend with 'npm run build'.")
