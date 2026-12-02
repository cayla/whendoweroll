"""Penciled-in and locked game sessions."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from app.models import Campaign, DaySlot, GameSession, SessionStatus
from app.services.timeutil import format_clock, parse_hhmm

MIN_HOURS = 0.5
MAX_HOURS = 16.0
MAX_DAYS_AHEAD = 730  # sessions can be scheduled up to ~two years out


def check_session_day(day: date, today: date) -> None:
    """Raise ``ValueError`` unless ``day`` is today through ``MAX_DAYS_AHEAD`` days out."""
    if day < today:
        raise ValueError("That day has already passed")
    if day > today + timedelta(days=MAX_DAYS_AHEAD):
        raise ValueError("Sessions can be scheduled up to two years ahead")


def suggested_start(session: Session, campaign: Campaign, slot: DaySlot) -> str:
    """Prefill: the DM's most recent start time in this slot, else the slot's own start."""
    last = session.exec(
        select(GameSession)
        .where(GameSession.campaign_id == campaign.id, GameSession.slot_id == slot.id)
        .order_by(col(GameSession.created_at).desc())
    ).first()
    return last.start_local if last else slot.start_local


def sessions_in_range(
    session: Session, campaign: Campaign, start: date, end: date
) -> dict[tuple[date, int], GameSession]:
    rows = session.exec(
        select(GameSession).where(
            GameSession.campaign_id == campaign.id,
            GameSession.day >= start,
            GameSession.day <= end,
        )
    ).all()
    return {(r.day, r.slot_id): r for r in rows}


def upcoming_sessions(
    session: Session, campaign: Campaign, today: date, limit: int | None = None
) -> list[GameSession]:
    stmt = (
        select(GameSession)
        .where(GameSession.campaign_id == campaign.id, GameSession.day >= today)
        .order_by(col(GameSession.day), col(GameSession.start_local))
    )
    if limit:
        stmt = stmt.limit(limit)
    return list(session.exec(stmt).all())


def upsert_session(
    session: Session,
    campaign: Campaign,
    *,
    day: date,
    slot: DaySlot,
    start_local: str,
    duration_hours: float,
    status: SessionStatus,
    note: str,
) -> GameSession:
    hm = parse_hhmm(start_local)
    if hm is None:
        raise ValueError("Start time must look like 19:00")
    if not (MIN_HOURS <= duration_hours <= MAX_HOURS):
        raise ValueError(f"Length must be between {MIN_HOURS:g} and {MAX_HOURS:g} hours")
    existing = session.exec(
        select(GameSession).where(
            GameSession.campaign_id == campaign.id,
            GameSession.day == day,
            GameSession.slot_id == slot.id,
        )
    ).first()
    gs = existing or GameSession(campaign_id=campaign.id, day=day, slot_id=slot.id, start_local="", duration_hours=0)  # type: ignore[arg-type]
    gs.start_local = f"{hm[0]:02d}:{hm[1]:02d}"
    gs.duration_hours = duration_hours
    gs.status = status
    gs.note = note.strip()[:200]
    session.add(gs)
    return gs


def session_start(gs: GameSession, tz_name: str) -> datetime:
    hm = parse_hhmm(gs.start_local) or (0, 0)
    return datetime.combine(gs.day, time(hm[0], hm[1]), tzinfo=ZoneInfo(tz_name))


def session_end(gs: GameSession, tz_name: str) -> datetime:
    return session_start(gs, tz_name) + timedelta(hours=gs.duration_hours)


def describe_day(day: date) -> str:
    return day.strftime("%a %b ") + str(day.day)


def describe_session(gs: GameSession, campaign_tz: str, viewer_tz: str | None = None) -> str:
    """``Tue Dec 9, 7 PM (evening)``, plus the viewer's local clock when zones differ."""
    start = session_start(gs, campaign_tz)
    text = f"{describe_day(gs.day)}, {format_clock(start.hour, start.minute)}"
    if viewer_tz and viewer_tz != campaign_tz:
        local = start.astimezone(ZoneInfo(viewer_tz))
        if local.utcoffset() != start.utcoffset():
            when = format_clock(local.hour, local.minute)
            if local.date() != start.date():
                when = f"{describe_day(local.date())}, {when}"
            text += f" ({when} your time)"
    return text
