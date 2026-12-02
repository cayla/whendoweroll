"""View-models for the Sun–Sat calendar grid (player + DM) and pattern hints."""

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.models import TIME_SLOTS, GameSession, Player, TimeSlot
from app.services.availability import FREE, SLOT_PLURAL, WEEKDAY_NAMES, PlayerAvailability
from app.services.timeutil import sunday_index

GRID_WEEKS = 6


@dataclass
class SlotCell:
    day: date
    slot: TimeSlot
    session: GameSession | None = None
    # Player view
    state: str = FREE
    # DM view
    free_count: int = 0
    responded: int = 0
    out_names: list[str] = field(default_factory=list)
    level: int | None = None  # 0 (nobody free) … 4 (everyone free); None = no responses
    # Either view: a session sits on a slot someone has blocked
    conflict: bool = False


@dataclass
class DayCell:
    day: date
    is_past: bool
    is_today: bool
    slots: list[SlotCell]

    @property
    def label(self) -> str:
        if self.day.day == 1:
            return self.day.strftime("%b ") + "1"
        return str(self.day.day)


def grid_days(start: date, weeks: int = GRID_WEEKS) -> list[list[date]]:
    return [[start + timedelta(days=w * 7 + d) for d in range(7)] for w in range(weeks)]


def _level(free: int, total: int) -> int:
    if total == 0:
        return 0
    if free == total:
        return 4
    return min(3, max(0, round(3 * free / total)))


def player_grid(
    start: date,
    today: date,
    avail: PlayerAvailability,
    sessions: dict[tuple[date, TimeSlot], GameSession],
) -> list[list[DayCell]]:
    weeks: list[list[DayCell]] = []
    for row in grid_days(start):
        cells: list[DayCell] = []
        for day in row:
            slots = []
            for slot in TIME_SLOTS:
                gs = sessions.get((day, slot))
                slots.append(
                    SlotCell(
                        day=day,
                        slot=slot,
                        session=gs,
                        state=avail.state(day, slot),
                        conflict=gs is not None and avail.is_blocked(day, slot),
                    )
                )
            cells.append(DayCell(day=day, is_past=day < today, is_today=day == today, slots=slots))
        weeks.append(cells)
    return weeks


def dm_grid(
    start: date,
    today: date,
    players: list[Player],
    avail: dict[int, PlayerAvailability],
    sessions: dict[tuple[date, TimeSlot], GameSession],
) -> list[list[DayCell]]:
    responded = [p for p in players if p.first_saved_at is not None]
    weeks: list[list[DayCell]] = []
    for row in grid_days(start):
        cells: list[DayCell] = []
        for day in row:
            slots = []
            for slot in TIME_SLOTS:
                out = [p.name for p in responded if avail[p.id].is_blocked(day, slot)]  # type: ignore[index]
                free = len(responded) - len(out)
                gs = sessions.get((day, slot))
                slots.append(
                    SlotCell(
                        day=day,
                        slot=slot,
                        session=gs,
                        free_count=free,
                        responded=len(responded),
                        out_names=out,
                        level=_level(free, len(responded)) if responded else None,
                        conflict=gs is not None and bool(out),
                    )
                )
            cells.append(DayCell(day=day, is_past=day < today, is_today=day == today, slots=slots))
        weeks.append(cells)
    return weeks


@dataclass(frozen=True)
class Pattern:
    weekday: int
    slot: TimeSlot
    everyone: int  # weeks where every responder is free
    one_out: int  # weeks with at most one responder out
    weeks: int

    @property
    def label(self) -> str:
        return f"{WEEKDAY_NAMES[self.weekday]} {SLOT_PLURAL[self.slot]}"


def suggest_patterns(
    players: list[Player],
    avail: dict[int, PlayerAvailability],
    today: date,
    *,
    weeks: int = GRID_WEEKS,
    limit: int = 3,
) -> list[Pattern]:
    """Weekday + slot combos that keep working over the next ``weeks`` weeks.

    Only counts players who have responded. Needs at least two of them, and a
    combo must have everyone free in at least half the weeks to be suggested.
    """
    responded = [p for p in players if p.first_saved_at is not None]
    if len(responded) < 2:
        return []
    found: list[Pattern] = []
    for offset in range(7):
        first = today + timedelta(days=offset)
        days = [first + timedelta(weeks=w) for w in range(weeks)]
        for slot in TIME_SLOTS:
            everyone = one_out = 0
            for day in days:
                missing = sum(1 for p in responded if avail[p.id].is_blocked(day, slot))  # type: ignore[index]
                everyone += missing == 0
                one_out += missing <= 1
            if everyone * 2 >= weeks:
                found.append(Pattern(sunday_index(first), slot, everyone, one_out, weeks))
    found.sort(key=lambda p: (-p.everyone, -p.one_out, p.weekday, TIME_SLOTS.index(p.slot)))
    return found[:limit]
