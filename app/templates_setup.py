"""Single Jinja2 environment shared by all route modules."""

from datetime import datetime
from functools import cache
from zoneinfo import available_timezones

from fastapi.templating import Jinja2Templates

from app.models import TIME_SLOTS
from app.paths import TEMPLATES_DIR
from app.services.availability import SLOT_LABEL, SLOT_SHORT, WEEKDAY_SHORT, ordinal
from app.services.sessions import describe_day
from app.services.timeutil import ensure_utc, format_clock
from app.static_version import static_asset_version
from app.viewing import viewer_timezone_is_manual

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.globals.update(
    static_version=static_asset_version(),
    TIME_SLOTS=TIME_SLOTS,
    SLOT_LABEL=SLOT_LABEL,
    SLOT_SHORT=SLOT_SHORT,
    WEEKDAY_SHORT=WEEKDAY_SHORT,
    ordinal=ordinal,
)


def _format_datetime_12h(value: datetime) -> str:
    v = ensure_utc(value)
    return v.strftime("%Y-%m-%d ") + format_clock(v.hour, v.minute)


def _relative(value: datetime | None) -> str:
    """Coarse "how long ago" for last-seen labels."""
    if value is None:
        return "never"
    seconds = (datetime.now(ensure_utc(value).tzinfo) - ensure_utc(value)).total_seconds()
    if seconds < 3600:
        return "within the hour"
    if seconds < 86400:
        h = int(seconds // 3600)
        return f"{h} hour{'s' if h != 1 else ''} ago"
    d = int(seconds // 86400)
    return f"{d} day{'s' if d != 1 else ''} ago"


def _pretty_tz(tz_name: str) -> str:
    return tz_name.replace("_", " ") if tz_name else tz_name


templates.env.filters["datetime_12h"] = _format_datetime_12h
templates.env.filters["relative"] = _relative
templates.env.filters["pretty_tz"] = _pretty_tz
templates.env.filters["day_label"] = describe_day

COMMON_TIMEZONES: list[str] = sorted(
    tz
    for tz in available_timezones()
    if ("/" in tz and not tz.startswith(("Etc/", "SystemV/", "US/", "Canada/"))) or tz == "UTC"
)


@cache
def timezone_groups() -> list[tuple[str, list[tuple[str, str]]]]:
    """Zones grouped by region for compact pickers: ("America", [("America/New_York", "New York"), ...])."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for tz in COMMON_TIMEZONES:
        region, _, city = tz.partition("/")
        groups.setdefault(region if city else "Other", []).append((tz, _pretty_tz(city or tz).replace("/", " / ")))
    return list(groups.items())


templates.env.globals["timezone_groups"] = timezone_groups
templates.env.globals["viewer_timezone_is_manual"] = viewer_timezone_is_manual


def timezone_select_options() -> list[tuple[str, str]]:
    """(IANA value, display label) pairs for HTML ``<select>`` options."""
    return [(tz, _pretty_tz(tz)) for tz in COMMON_TIMEZONES]
