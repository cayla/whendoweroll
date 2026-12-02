"""Per-request view helpers: viewer timezone cookie and grid paging."""

from datetime import date, timedelta
from urllib.parse import quote, unquote

from fastapi import Request
from fastapi.responses import Response

from app.services.grid import GRID_WEEKS
from app.services.timeutil import is_valid_timezone, week_start

VIEWER_TZ_COOKIE = "whendoweroll_viewer_tz"
# "manual" when the viewer picked a zone by hand; otherwise the browser's zone is kept in sync by page JS.
VIEWER_TZ_MODE_COOKIE = "whendoweroll_viewer_tz_mode"
AUTO = "auto"
_COOKIE_MAX_AGE = 400 * 24 * 3600
_MAX_PAGES_AHEAD = 18  # ~2 years of 6-week pages


def viewer_timezone(request: Request) -> str | None:
    """The viewer's timezone from the cookie (set by browser detection or by hand)."""
    raw = request.cookies.get(VIEWER_TZ_COOKIE)
    if not raw:
        return None
    tz = unquote(raw).strip().strip('"')
    return tz if is_valid_timezone(tz) else None


def viewer_timezone_is_manual(request: Request) -> bool:
    return request.cookies.get(VIEWER_TZ_MODE_COOKIE) == "manual"


def set_viewer_timezone(response: Response, tz: str) -> None:
    """Pin the viewer's timezone (a manual pick that browser detection won't overwrite)."""
    opts = {"max_age": _COOKIE_MAX_AGE, "path": "/", "samesite": "lax", "httponly": False}
    # URL-encode so the "/" doesn't make Starlette wrap the value in quotes.
    response.set_cookie(VIEWER_TZ_COOKIE, quote(tz, safe=""), **opts)
    response.set_cookie(VIEWER_TZ_MODE_COOKIE, "manual", **opts)


def use_browser_timezone(response: Response) -> None:
    """Back to auto: forget the manual pick; page JS re-detects the browser's zone."""
    response.delete_cookie(VIEWER_TZ_COOKIE, path="/")
    response.delete_cookie(VIEWER_TZ_MODE_COOKIE, path="/")


def safe_next(raw: str | None, fallback: str = "/") -> str:
    """Only allow same-site absolute paths as redirect targets."""
    if raw and raw.startswith("/") and not raw.startswith("//") and "\\" not in raw:
        return raw
    return fallback


def grid_start(raw: str | None, today: date) -> date:
    """First Sunday of the visible grid: the requested week, never before this week."""
    this_week = week_start(today)
    try:
        requested = week_start(date.fromisoformat(raw)) if raw else this_week
    except ValueError:
        requested = this_week
    latest = this_week + timedelta(weeks=GRID_WEEKS * _MAX_PAGES_AHEAD)
    return min(max(requested, this_week), latest)


def paging(start: date, today: date) -> dict:
    this_week = week_start(today)
    return {
        "start": start,
        "end": start + timedelta(weeks=GRID_WEEKS) - timedelta(days=1),
        "prev": start - timedelta(weeks=GRID_WEEKS) if start > this_week else None,
        "next": start + timedelta(weeks=GRID_WEEKS),
        "is_current": start == this_week,
    }
