"""Application entry point: `uvicorn app.main:app`."""

from __future__ import annotations

import logging
import logging.handlers
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .api import auth, jobs, plugins, system, workspace
from .config import PROJECT_ROOT, get_settings
from .db import init_db
from .mongo import mirror
from .security import redact
from .workflow.engine import worker

DIST = PROJECT_ROOT / "frontend" / "dist"


class _Redacted(logging.Formatter):
    """Last line of defence against a credential reaching a log. Works on the finished text, tracebacks included."""

    def __init__(self, inner: logging.Formatter):
        super().__init__()
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        return redact(self._inner.format(record))


def _logging() -> None:
    folder = get_settings().data_dir / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    to_file = logging.handlers.RotatingFileHandler(
        folder / "career-agent.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    to_file.setFormatter(_Redacted(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")))
    for console in logging.getLogger("uvicorn").handlers:
        if not isinstance(console.formatter, _Redacted):
            console.setFormatter(_Redacted(console.formatter or logging.Formatter()))
    root = logging.getLogger("career")
    root.setLevel(logging.INFO)
    if not root.handlers:
        root.addHandler(to_file)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines include full request URLs


@asynccontextmanager
async def lifespan(_: FastAPI):
    _logging()
    init_db()
    mirror.prepare(bool(get_settings().mongodb_uri))
    worker.start()
    yield
    worker.stop()


app = FastAPI(
    title="Career Agent", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=get_settings().host_list)

_CSP = (
    "default-src 'self'; img-src 'self' data: https://media.licdn.com; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; frame-src 'self'; object-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'"
)


@app.middleware("http")
async def protect(request: Request, call_next):
    """Cross-site request protection plus security headers."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        same = origin is None or urlsplit(origin).netloc == request.headers.get("host")
        # A custom header cannot be sent cross-site without a CORS preflight, which this app never grants.
        if not same or request.headers.get("x-requested-with") != "career-agent":
            return JSONResponse({"detail": "Request blocked."}, 403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if not request.url.path.startswith("/api/docs"):
        response.headers["Content-Security-Policy"] = _CSP
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0]
    field = ".".join(str(x) for x in first["loc"][1:])
    message = first["msg"].removeprefix("Value error, ")
    return JSONResponse(
        {"detail": f"{field}: {message}" if field and "Value error" not in first["msg"] else message}, 422
    )


@app.exception_handler(Exception)
async def crashed(request: Request, exc: Exception) -> JSONResponse:
    logging.getLogger("career.api").error("%s %s failed", request.method, request.url.path, exc_info=exc)
    return JSONResponse({"detail": "Something went wrong on the server. Details are in the log."}, 500)


for module in (auth, workspace, jobs, plugins, system):
    app.include_router(module.router)


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str):
    """Serve the built dashboard, and index.html for its client-side routes."""
    if path.startswith("api/"):
        return JSONResponse({"detail": "Not found."}, 404)
    if not DIST.exists():
        return JSONResponse({"detail": "The dashboard has not been built. Run scripts/build-frontend.ps1."}, 503)
    target = (DIST / path).resolve()
    if path and target.is_relative_to(DIST.resolve()) and target.is_file():
        return FileResponse(
            target,
            headers={"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") else None,
        )
    return FileResponse(Path(DIST) / "index.html", headers={"Cache-Control": "no-cache"})
