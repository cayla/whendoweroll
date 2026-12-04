"""FastAPI application entrypoint."""

from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import settings as settings_module
from app import super_admin_auth
from app.db import init_db
from app.middleware.static_cache import StaticCacheControlMiddleware
from app.paths import STATIC_DIR
from app.routes import admin, calendar, health, index, player, super_admin
from app.templates_setup import templates


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    super_admin_auth.bootstrap()
    yield
    super_admin_auth.reset_super_admin_auth()
    settings_module.reset_runtime_settings()


app = FastAPI(title="When Do We Roll", lifespan=lifespan)
app.add_middleware(StaticCacheControlMiddleware)
# Pages are repetitive grid markup and shrink ~10x; Fly's proxy doesn't compress for us.
app.add_middleware(GZipMiddleware, minimum_size=1024)


@app.exception_handler(404)
async def not_found_page(request: Request, _exc: StarletteHTTPException) -> object:
    """HTML error page for unknown routes (links use normal navigation)."""
    return templates.TemplateResponse(
        request,
        "404.html",
        {},
        status_code=404,
    )


def _back_url(request: Request) -> str:
    """Where "Go back" should point: the same-site page the form was on, else home."""
    ref = urlsplit(request.headers.get("referer", ""))
    if ref.netloc and ref.netloc == request.url.netloc and ref.path.startswith("/"):
        return ref.path + (f"?{ref.query}" if ref.query else "")
    return "/"


def _form_error(request: Request, message: str, status_code: int) -> object:
    """Readable error for a rejected form. htmx requests get JSON; page-helpers.js shows it as a toast."""
    if request.headers.get("HX-Request"):
        return JSONResponse({"detail": message}, status_code=status_code)
    return templates.TemplateResponse(
        request, "error.html", {"message": message, "back_url": _back_url(request)}, status_code=status_code
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_page(request: Request, exc: StarletteHTTPException) -> object:
    if exc.status_code == 404:
        return await not_found_page(request, exc)
    if 400 <= exc.status_code < 500:
        return _form_error(request, str(exc.detail), exc.status_code)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error_page(request: Request, _exc: RequestValidationError) -> object:
    return _form_error(request, "Some of that form was missing or didn't make sense. Check it and try again.", 422)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(health.router)
app.include_router(index.router)
app.include_router(calendar.router)
app.include_router(admin.router)
app.include_router(player.router)
app.include_router(super_admin.router)
