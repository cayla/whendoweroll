"""A campaign's time-of-day slots: defaults, editing, ordering, and span text."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from sqlmodel import Session, col, select

from app.models import BlockRule, Campaign, CellOverride, DaySlot, GameSession, Player
from app.services.timeutil import format_clock, parse_hhmm

DEFAULT_SLOTS: tuple[tuple[str, str, str], ...] = (
    ("Morning", "09:00", "12:00"),
    ("Afternoon", "12:00", "15:00"),
    ("Late day", "15:00", "18:00"),
    ("Evening", "18:00", "22:00"),
    ("Night", "22:00", "00:00"),
)
MAX_SLOTS = 6
MAX_LABEL = 20
# Slots starting before this hour sort after the evening ones ("1 AM" is late night, not early morning).
_DAY_ROLLOVER_HOUR = 5


class SlotError(ValueError):
    """User-facing validation problem."""


def _minutes(hhmm: str) -> int:
    hm = parse_hhmm(hhmm) or (0, 0)
    return hm[0] * 60 + hm[1]


def sort_key(slot: DaySlot) -> tuple[int, int]:
    start = _minutes(slot.start_local)
    if start < _DAY_ROLLOVER_HOUR * 60:
        start += 24 * 60
    return start, slot.id or 0


def campaign_slots(session: Session, campaign: Campaign) -> list[DaySlot]:
    rows = session.exec(select(DaySlot).where(DaySlot.campaign_id == campaign.id)).all()
    return sorted(rows, key=sort_key)


def _clean(label: str, start: str, end: str) -> tuple[str, str, str]:
    label = " ".join((label or "").split())
    if not label:
        raise SlotError("Give the time of day a name")
    if len(label) > MAX_LABEL:
        raise SlotError(f"Names must be {MAX_LABEL} characters or fewer")
    s, e = parse_hhmm(start), parse_hhmm(end)
    if s is None or e is None:
        raise SlotError("Times must look like 18:00")
    if s == e:
        raise SlotError("Start and end can't be the same")
    return label, f"{s[0]:02d}:{s[1]:02d}", f"{e[0]:02d}:{e[1]:02d}"


def _check_unique(existing: list[DaySlot], label: str, skip_id: int | None = None) -> None:
    if any(s.label.lower() == label.lower() and s.id != skip_id for s in existing):
        raise SlotError(f"There's already a time of day called {label}")


def create_default_slots(session: Session, campaign: Campaign) -> list[DaySlot]:
    rows = [
        DaySlot(campaign_id=campaign.id, label=label, start_local=start, end_local=end)  # type: ignore[arg-type]
        for label, start, end in DEFAULT_SLOTS
    ]
    session.add_all(rows)
    session.flush()
    return rows


def add_slot(session: Session, campaign: Campaign, label: str, start: str, end: str) -> DaySlot:
    existing = campaign_slots(session, campaign)
    if len(existing) >= MAX_SLOTS:
        raise SlotError(f"At most {MAX_SLOTS} times of day")
    label, start, end = _clean(label, start, end)
    _check_unique(existing, label)
    slot = DaySlot(campaign_id=campaign.id, label=label, start_local=start, end_local=end)  # type: ignore[arg-type]
    session.add(slot)
    session.flush()
    return slot


def get_slot(session: Session, campaign: Campaign, slot_id: int) -> DaySlot | None:
    slot = session.get(DaySlot, slot_id)
    return slot if slot is not None and slot.campaign_id == campaign.id else None


def update_slot(session: Session, campaign: Campaign, slot: DaySlot, label: str, start: str, end: str) -> None:
    label, start, end = _clean(label, start, end)
    _check_unique(campaign_slots(session, campaign), label, skip_id=slot.id)
    slot.label, slot.start_local, slot.end_local = label, start, end
    session.add(slot)


def _closest_slot(slots: list[DaySlot], hhmm: str) -> DaySlot:
    """The slot whose span holds ``hhmm``, else the one whose start or end is nearest (around the clock)."""
    t = _minutes(hhmm)
    for sl in slots:
        start, end = _minutes(sl.start_local), _minutes(sl.end_local)
        inside = start <= t < end if start < end else (t >= start or t < end)
        if inside:
            return sl

    def gap(a: int, b: int) -> int:
        d = abs(a - b)
        return min(d, 24 * 60 - d)

    def distance(sl: DaySlot) -> int:
        return min(gap(_minutes(sl.start_local), t), gap(_minutes(sl.end_local), t))

    return min(slots, key=distance)


def remove_slot(session: Session, campaign: Campaign, slot: DaySlot, today: date) -> None:
    """Delete a slot and clean up everything that points at it.

    - Refused for the last remaining slot, or while an upcoming session sits in it.
    - Past sessions move to the remaining slot that fits their start time, so the
      calendar feed's history survives.
    - One-off blocks for the slot are deleted.
    - Rules drop the slot. A rule that named only this slot is deleted rather than
      left with no times of day (which would mean *all* of them), and a rule that
      would end up identical to another of that player's rules is deleted too.
    """
    remaining = [sl for sl in campaign_slots(session, campaign) if sl.id != slot.id]
    if not remaining:
        raise SlotError("A campaign needs at least one time of day")
    upcoming = session.exec(
        select(GameSession)
        .where(GameSession.slot_id == slot.id, GameSession.day >= today)
        .order_by(col(GameSession.day))
    ).first()
    if upcoming is not None:
        raise SlotError(
            f"{slot.label} has a session on {upcoming.day.strftime('%a %b')} {upcoming.day.day}. "
            "Remove that session first."
        )

    taken = {
        (gs.day, gs.slot_id) for gs in session.exec(select(GameSession).where(GameSession.campaign_id == campaign.id))
    }
    for gs in session.exec(select(GameSession).where(GameSession.slot_id == slot.id)):
        target = _closest_slot(remaining, gs.start_local)
        if (gs.day, target.id) in taken:
            session.delete(gs)  # that day + slot already has a session; keep the one already there
            continue
        taken.add((gs.day, target.id))
        gs.slot_id = target.id  # type: ignore[assignment]
        session.add(gs)

    for ov in session.exec(select(CellOverride).where(CellOverride.slot_id == slot.id)):
        session.delete(ov)

    player_ids = select(Player.id).where(Player.campaign_id == campaign.id)
    rules = list(session.exec(select(BlockRule).where(col(BlockRule.player_id).in_(player_ids))))
    dims = {r.id: (r.player_id, r.weekdays, r.weeks, r.slots) for r in rules}
    for rule in rules:
        ids = [p for p in rule.slots.split(",") if p]
        if str(slot.id) not in ids:
            continue
        ids.remove(str(slot.id))
        new_dims = (rule.player_id, rule.weekdays, rule.weeks, ",".join(ids))
        if not ids or new_dims in {d for rid, d in dims.items() if rid != rule.id}:
            session.delete(rule)
            dims.pop(rule.id)
        else:
            rule.slots = new_dims[3]
            dims[rule.id] = new_dims  # type: ignore[index]
            session.add(rule)
    session.flush()
    session.delete(slot)


# --- display -----------------------------------------------------------------


def _clock(h: int, m: int) -> str:
    if (h, m) == (0, 0):
        return "midnight"
    if (h, m) == (12, 0):
        return "noon"
    return format_clock(h, m)


def _range(start: datetime, end: datetime) -> str:
    a, b = _clock(start.hour, start.minute), _clock(end.hour, end.minute)
    # "6-10 PM" rather than "6 PM-10 PM" when both ends share AM/PM.
    if a[-2:] in ("AM", "PM") and a[-2:] == b[-2:]:
        a = a[:-3]
    return f"{a}–{b}"


def _bounds(slot: DaySlot, day: date, tz_name: str) -> tuple[datetime, datetime]:
    tz = ZoneInfo(tz_name)
    s = parse_hhmm(slot.start_local) or (0, 0)
    e = parse_hhmm(slot.end_local) or (0, 0)
    return datetime.combine(day, time(*s), tzinfo=tz), datetime.combine(day, time(*e), tzinfo=tz)


def span_text(slot: DaySlot, day: date, campaign_tz: str, viewer_tz: str | None = None) -> str:
    """``6–10 PM EST``, plus ``(11 PM–3 AM GMT your time)`` when the viewer's zone differs."""
    start, end = _bounds(slot, day, campaign_tz)
    text = f"{_range(start, end)} {start.strftime('%Z')}"
    if viewer_tz and viewer_tz != campaign_tz:
        vz = ZoneInfo(viewer_tz)
        ls, le = start.astimezone(vz), end.astimezone(vz)
        if ls.utcoffset() != start.utcoffset():
            text += f" ({_range(ls, le)} {ls.strftime('%Z')} your time)"
    return text
