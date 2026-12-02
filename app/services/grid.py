"""View-models for the Sun–Sat calendar grid (player + DM) and pattern hints."""

from dataclasses import dataclass, field
from datetime import date, timedelta

from app.models import DaySlot, GameSession, Player
from app.services.availability import FREE, WEEKDAY_NAMES, PlayerAvailability
from app.services.slots import span_text
from app.services.timeutil import sunday_index

GRID_WEEKS = 6


@dataclass
class SlotCell:
    day: date
    slot: DaySlot
    span: str = ""  # e.g. "6-10 PM EST", for hover text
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


@dataclass(frozen=True)
class GridContext:
    """What every grid needs besides availability."""

    start: date
    today: date
    slots: list[DaySlot]
    campaign_tz: str
    viewer_tz: str | None


def grid_days(start: date, weeks: int = GRID_WEEKS) -> list[list[date]]:
    return [[start + timedelta(days=w * 7 + d) for d in range(7)] for w in range(weeks)]


def _level(free: int, total: int) -> int:
    if total == 0:
        return 0
    if free == total:
        return 4
    return min(3, max(0, round(3 * free / total)))


def _build(ctx: GridContext, make_cell) -> list[list[DayCell]]:
    weeks: list[list[DayCell]] = []
    for row in grid_days(ctx.start):
        cells = []
        for day in row:
            slot_cells = []
            for slot in ctx.slots:
                cell = make_cell(day, slot)
                cell.span = span_text(slot, day, ctx.campaign_tz, ctx.viewer_tz)
                slot_cells.append(cell)
            cells.append(DayCell(day=day, is_past=day < ctx.today, is_today=day == ctx.today, slots=slot_cells))
        weeks.append(cells)
    return weeks


def player_cell(day: date, slot: DaySlot, avail: PlayerAvailability, gs: GameSession | None) -> SlotCell:
    return SlotCell(
        day=day,
        slot=slot,
        session=gs,
        state=avail.state(day, slot.id),  # type: ignore[arg-type]
        conflict=gs is not None and avail.is_blocked(day, slot.id),  # type: ignore[arg-type]
    )


def player_grid(
    ctx: GridContext,
    avail: PlayerAvailability,
    sessions: dict[tuple[date, int], GameSession],
) -> list[list[DayCell]]:
    return _build(ctx, lambda day, slot: player_cell(day, slot, avail, sessions.get((day, slot.id))))


def dm_grid(
    ctx: GridContext,
    players: list[Player],
    avail: dict[int, PlayerAvailability],
    sessions: dict[tuple[date, int], GameSession],
) -> list[list[DayCell]]:
    responded = [p for p in players if p.first_saved_at is not None]

    def make(day: date, slot: DaySlot) -> SlotCell:
        out = [p.name for p in responded if avail[p.id].is_blocked(day, slot.id)]  # type: ignore[index,arg-type]
        free = len(responded) - len(out)
        gs = sessions.get((day, slot.id))  # type: ignore[arg-type]
        return SlotCell(
            day=day,
            slot=slot,
            session=gs,
            free_count=free,
            responded=len(responded),
            out_names=out,
            level=_level(free, len(responded)) if responded else None,
            conflict=gs is not None and bool(out),
        )

    return _build(ctx, make)


@dataclass(frozen=True)
class Pattern:
    weekday: int
    slot: DaySlot
    everyone: int  # weeks where every responder is free
    one_out: int  # weeks with at most one responder out
    weeks: int

    @property
    def label(self) -> str:
        return f"{WEEKDAY_NAMES[self.weekday]} {self.slot.label}"


def suggest_patterns(
    players: list[Player],
    avail: dict[int, PlayerAvailability],
    slots: list[DaySlot],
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
    order = {s.id: i for i, s in enumerate(slots)}
    found: list[Pattern] = []
    for offset in range(7):
        first = today + timedelta(days=offset)
        days = [first + timedelta(weeks=w) for w in range(weeks)]
        for slot in slots:
            everyone = one_out = 0
            for day in days:
                missing = sum(1 for p in responded if avail[p.id].is_blocked(day, slot.id))  # type: ignore[index,arg-type]
                everyone += missing == 0
                one_out += missing <= 1
            if everyone * 2 >= weeks:
                found.append(Pattern(sunday_index(first), slot, everyone, one_out, weeks))
    found.sort(key=lambda p: (-p.everyone, -p.one_out, p.weekday, order[p.slot.id]))
    return found[:limit]
