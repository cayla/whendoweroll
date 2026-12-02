"""Block rules, per-cell overrides, and the "is this slot blocked?" answer."""

from dataclasses import dataclass, field
from datetime import date

from sqlmodel import Session, col, select

from app.models import AwayRange, BlockRule, CellOverride, DaySlot, Player, utcnow
from app.services.timeutil import sunday_index, week_of_month

WEEKDAY_NAMES = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
WEEKDAY_SHORT = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
WEEKDAYS_MON_FRI = frozenset({1, 2, 3, 4, 5})
WEEKEND = frozenset({0, 6})
MAX_WEEK_OF_MONTH = 6


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _join(items: list[str], sep: str = " & ") -> str:
    if len(items) <= 2:
        return sep.join(items)
    return ", ".join(items[:-1]) + sep + items[-1]


def _csv_ints(raw: str, lo: int, hi: int) -> frozenset[int]:
    out: set[int] = set()
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit() and lo <= int(part) <= hi:
            out.add(int(part))
    return frozenset(out)


@dataclass(frozen=True)
class RuleSpec:
    """One rule's three dimensions; an empty set means "any"."""

    weekdays: frozenset[int] = frozenset()
    weeks: frozenset[int] = frozenset()
    slots: frozenset[int] = frozenset()  # DaySlot ids

    @classmethod
    def from_values(cls, weekdays, weeks, slots, valid_slot_ids) -> RuleSpec:
        """Build from loose form values (iterables of str/int), dropping invalid entries."""
        slot_ids = _csv_ints(",".join(str(v) for v in slots), 0, 2**31)
        return cls(
            weekdays=_csv_ints(",".join(str(v) for v in weekdays), 0, 6),
            weeks=_csv_ints(",".join(str(v) for v in weeks), 1, MAX_WEEK_OF_MONTH),
            slots=frozenset(slot_ids & set(valid_slot_ids)),
        )

    @classmethod
    def from_row(cls, rule: BlockRule) -> RuleSpec:
        return cls(
            weekdays=_csv_ints(rule.weekdays, 0, 6),
            weeks=_csv_ints(rule.weeks, 1, MAX_WEEK_OF_MONTH),
            slots=_csv_ints(rule.slots, 0, 2**31),
        )

    def to_columns(self) -> dict[str, str]:
        return {
            "weekdays": ",".join(str(d) for d in sorted(self.weekdays)),
            "weeks": ",".join(str(w) for w in sorted(self.weeks)),
            "slots": ",".join(str(s) for s in sorted(self.slots)),
        }

    @property
    def is_empty(self) -> bool:
        return not (self.weekdays or self.weeks or self.slots)

    def matches(self, day: date, slot: int) -> bool:
        if self.is_empty:
            return False
        if self.weekdays and sunday_index(day) not in self.weekdays:
            return False
        if self.weeks and week_of_month(day) not in self.weeks:
            return False
        return not (self.slots and slot not in self.slots)

    def describe(self, slots: list[DaySlot]) -> str:
        """Plain-language label, e.g. "No weekday Morning in the 2nd week of the month".

        ``slots`` is the campaign's slots in display order (for names and ordering).
        """
        day_adj = day_plural = ""
        if self.weekdays == WEEKDAYS_MON_FRI:
            day_adj, day_plural = "weekday", "weekdays"
        elif self.weekdays == WEEKEND:
            day_adj, day_plural = "weekend", "weekends"
        elif len(self.weekdays) == 1:
            (d,) = self.weekdays
            day_adj, day_plural = WEEKDAY_NAMES[d], WEEKDAY_NAMES[d] + "s"
        elif self.weekdays:
            ordered = sorted(self.weekdays)
            day_adj = "/".join(WEEKDAY_SHORT[d] for d in ordered)
            day_plural = _join([WEEKDAY_NAMES[d] + "s" for d in ordered])

        slot_names = _join([s.label for s in slots if s.id in self.slots])

        if day_adj and slot_names:
            head = f"No {day_adj} {slot_names}"
        elif day_plural:
            head = f"No {day_plural}"
        elif slot_names:
            head = f"No {slot_names}"
        else:
            head = "Nothing"

        if self.weeks:
            weeks = [ordinal(w) for w in sorted(self.weeks)]
            noun = "week" if len(weeks) == 1 else "weeks"
            head += f" in the {_join(weeks)} {noun} of the month"
        return head


def presets(slots: list[DaySlot]) -> dict[str, tuple[str, RuleSpec]]:
    """Plain-language quick picks on the player page, keyed by the posted ``preset`` value."""
    out: dict[str, tuple[str, RuleSpec]] = {
        "no-weekdays": ("No weekdays", RuleSpec(weekdays=WEEKDAYS_MON_FRI)),
        "no-weekends": ("No weekends", RuleSpec(weekdays=WEEKEND)),
    }
    for slot in slots:
        out[f"no-slot-{slot.id}"] = (f"No {slot.label}", RuleSpec(slots=frozenset({slot.id})))  # type: ignore[arg-type]
    return out


# Cell states, from one player's point of view.
FREE = "free"  # nothing blocks it
RULE = "rule"  # blocked by a standing rule
BLOCKED = "blocked"  # blocked by a one-off tap
EXCEPTION = "exception"  # a rule or time away would block it, but the player opened it up
AWAY = "away"  # inside one of the player's "I'm away" ranges


@dataclass
class PlayerAvailability:
    rules: list[RuleSpec] = field(default_factory=list)
    overrides: dict[tuple[date, int], bool] = field(default_factory=dict)
    away: list[tuple[date, date]] = field(default_factory=list)  # inclusive (start, end)

    def is_away(self, day: date) -> bool:
        return any(start <= day <= end for start, end in self.away)

    def rule_blocked(self, day: date, slot: int) -> bool:
        """Blocked by standing rules or time away, ignoring one-off overrides."""
        return self.is_away(day) or any(r.matches(day, slot) for r in self.rules)

    def is_blocked(self, day: date, slot: int) -> bool:
        override = self.overrides.get((day, slot))
        if override is not None:
            return override
        return self.rule_blocked(day, slot)

    def state(self, day: date, slot: int) -> str:
        override = self.overrides.get((day, slot))
        ruled = self.rule_blocked(day, slot)
        if override is False:
            return EXCEPTION if ruled else FREE
        if override is True and not ruled:
            return BLOCKED
        if not ruled:
            return FREE
        return AWAY if self.is_away(day) else RULE


def load_availability(session: Session, player_ids: list[int]) -> dict[int, PlayerAvailability]:
    out: dict[int, PlayerAvailability] = {pid: PlayerAvailability() for pid in player_ids}
    if not player_ids:
        return out
    for rule in session.exec(select(BlockRule).where(col(BlockRule.player_id).in_(player_ids))):
        out[rule.player_id].rules.append(RuleSpec.from_row(rule))
    for ov in session.exec(select(CellOverride).where(col(CellOverride.player_id).in_(player_ids))):
        out[ov.player_id].overrides[(ov.day, ov.slot_id)] = ov.blocked
    for away in session.exec(select(AwayRange).where(col(AwayRange.player_id).in_(player_ids))):
        out[away.player_id].away.append((away.start, away.end))
    return out


def mark_responded(player: Player) -> None:
    if player.first_saved_at is None:
        player.first_saved_at = utcnow()


def add_rule(session: Session, player: Player, spec: RuleSpec) -> BlockRule | None:
    """Persist ``spec`` for ``player``; returns None for empty or duplicate rules."""
    if spec.is_empty:
        return None
    cols = spec.to_columns()
    existing = session.exec(
        select(BlockRule).where(
            BlockRule.player_id == player.id,
            BlockRule.weekdays == cols["weekdays"],
            BlockRule.weeks == cols["weeks"],
            BlockRule.slots == cols["slots"],
        )
    ).first()
    mark_responded(player)
    session.add(player)
    if existing is not None:
        return None
    rule = BlockRule(player_id=player.id, **cols)  # type: ignore[arg-type]
    session.add(rule)
    return rule


def toggle_cell(session: Session, player: Player, day: date, slot: int) -> bool:
    """Flip one slot for ``player``; returns the new blocked state.

    An override is only stored when it disagrees with the player's rules, so
    cancelling a rule later never leaves redundant rows behind.
    """
    avail = load_availability(session, [player.id])[player.id]  # type: ignore[index]
    want_blocked = not avail.is_blocked(day, slot)
    existing = session.exec(
        select(CellOverride).where(
            CellOverride.player_id == player.id,
            CellOverride.day == day,
            CellOverride.slot_id == slot,
        )
    ).first()
    if want_blocked == avail.rule_blocked(day, slot):
        if existing is not None:
            session.delete(existing)
    elif existing is not None:
        existing.blocked = want_blocked
        session.add(existing)
    else:
        session.add(CellOverride(player_id=player.id, day=day, slot_id=slot, blocked=want_blocked))  # type: ignore[arg-type]
    mark_responded(player)
    session.add(player)
    return want_blocked


def delete_player_data(session: Session, player_id: int) -> None:
    for rule in session.exec(select(BlockRule).where(BlockRule.player_id == player_id)):
        session.delete(rule)
    for ov in session.exec(select(CellOverride).where(CellOverride.player_id == player_id)):
        session.delete(ov)
    for away in session.exec(select(AwayRange).where(AwayRange.player_id == player_id)):
        session.delete(away)


MAX_AWAY_DAYS = 366
MAX_AWAY_RANGES = 20


class AwayError(ValueError):
    """User-facing validation problem."""


def describe_away(away: AwayRange) -> str:
    """``Away Dec 20 – Jan 2 · Holidays`` (single days read ``Away Dec 20``)."""

    def d(x: date) -> str:
        return x.strftime("%b ") + str(x.day)

    text = f"Away {d(away.start)}" if away.start == away.end else f"Away {d(away.start)} – {d(away.end)}"
    return f"{text} · {away.note}" if away.note else text


def add_away(session: Session, player: Player, start: date, end: date, note: str, today: date) -> AwayRange:
    if end < start:
        raise AwayError("The end date is before the start date")
    if end < today:
        raise AwayError("That range is already over")
    if (end - start).days + 1 > MAX_AWAY_DAYS:
        raise AwayError("Time away can be at most a year at a time")
    current = session.exec(select(AwayRange).where(AwayRange.player_id == player.id, AwayRange.end >= today)).all()
    if len(current) >= MAX_AWAY_RANGES:
        raise AwayError(f"At most {MAX_AWAY_RANGES} upcoming times away")
    away = AwayRange(player_id=player.id, start=start, end=end, note=" ".join(note.split())[:60])  # type: ignore[arg-type]
    session.add(away)
    mark_responded(player)
    session.add(player)
    return away
