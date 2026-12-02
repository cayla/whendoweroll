"""Small date/time helpers shared across services."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def ensure_utc(value: datetime) -> datetime:
    """Return an aware UTC instant (SQLite often drops tzinfo on read)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def is_valid_timezone(name: str) -> bool:
    if not name or len(name) > 120:
        return False
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return False
    return True


def today_in(tz_name: str) -> date:
    return datetime.now(ZoneInfo(tz_name)).date()


def sunday_index(day: date) -> int:
    """0 = Sunday … 6 = Saturday."""
    return (day.weekday() + 1) % 7


def week_start(day: date) -> date:
    """The Sunday on or before ``day``."""
    return day - timedelta(days=sunday_index(day))


def week_of_month(day: date) -> int:
    """Visual row (1-based) of ``day`` in a Sun–Sat month calendar."""
    first_offset = sunday_index(day.replace(day=1))
    return (day.day - 1 + first_offset) // 7 + 1


def parse_hhmm(value: str) -> tuple[int, int] | None:
    raw = (value or "").strip()
    try:
        h_s, m_s = raw.split(":", 1)
        h, m = int(h_s), int(m_s[:2])
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h, m


def format_clock(h: int, m: int) -> str:
    """12-hour clock: ``7 PM``, ``7:30 PM``."""
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12} {suffix}" if m == 0 else f"{h12}:{m:02d} {suffix}"
