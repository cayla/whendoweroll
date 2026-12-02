"""Block rules, per-cell overrides, and the "is this slot blocked?" answer."""

from dataclasses import dataclass, field
from datetime import date

from sqlmodel import Session, col, select

from app.models import TIME_SLOTS, BlockRule, CellOverride, Player, TimeSlot, utcnow
from app.services.timeutil import sunday_index, week_of_month

WEEKDAY_NAMES = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
WEEKDAY_SHORT = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
WEEKDAYS_MON_FRI = frozenset({1, 2, 3, 4, 5})
WEEKEND = frozenset({0, 6})
MAX_WEEK_OF_MONTH = 6

SLOT_LABEL = {
    TimeSlot.morning: "Morning",
    TimeSlot.afternoon: "Afternoon",
    TimeSlot.evening: "Evening",
    TimeSlot.late: "Late",
}
SLOT_SHORT = {TimeSlot.morning: "AM", TimeSlot.afternoon: "Aft", TimeSlot.evening: "Eve", TimeSlot.late: "Late"}
_SLOT_ADJ = {
    TimeSlot.morning: "morning",
    TimeSlot.afternoon: "afternoon",
    TimeSlot.evening: "evening",
    TimeSlot.late: "late-night",
}
SLOT_PLURAL = {
    TimeSlot.morning: "mornings",
    TimeSlot.afternoon: "afternoons",
    TimeSlot.evening: "evenings",
    TimeSlot.late: "late nights",
}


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


def _csv_slots(raw: str) -> frozenset[TimeSlot]:
    valid = {s.value for s in TimeSlot}
    return frozenset(TimeSlot(p.strip()) for p in (raw or "").split(",") if p.strip() in valid)


@dataclass(frozen=True)
class RuleSpec:
    """One rule's three dimensions; an empty set means "any"."""

    weekdays: frozenset[int] = frozenset()
    weeks: frozenset[int] = frozenset()
    slots: frozenset[TimeSlot] = frozenset()

    @classmethod
    def from_values(cls, weekdays, weeks, slots) -> RuleSpec:
        """Build from loose form values (iterables of str/int), dropping invalid entries."""
        return cls(
            weekdays=_csv_ints(",".join(str(v) for v in weekdays), 0, 6),
            weeks=_csv_ints(",".join(str(v) for v in weeks), 1, MAX_WEEK_OF_MONTH),
            slots=_csv_slots(",".join(str(v) for v in slots)),
        )

    @classmethod
    def from_row(cls, rule: BlockRule) -> RuleSpec:
        return cls(
            weekdays=_csv_ints(rule.weekdays, 0, 6),
            weeks=_csv_ints(rule.weeks, 1, MAX_WEEK_OF_MONTH),
            slots=_csv_slots(rule.slots),
        )

    def to_columns(self) -> dict[str, str]:
        return {
            "weekdays": ",".join(str(d) for d in sorted(self.weekdays)),
            "weeks": ",".join(str(w) for w in sorted(self.weeks)),
            "slots": ",".join(s.value for s in TIME_SLOTS if s in self.slots),
        }

    @property
    def is_empty(self) -> bool:
        return not (self.weekdays or self.weeks or self.slots)

    def matches(self, day: date, slot: TimeSlot) -> bool:
        if self.is_empty:
            return False
        if self.weekdays and sunday_index(day) not in self.weekdays:
            return False
        if self.weeks and week_of_month(day) not in self.weeks:
            return False
        return not (self.slots and slot not in self.slots)

    def describe(self) -> str:
        """Plain-language label, e.g. "No weekday mornings in the 2nd week of the month"."""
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

        ordered_slots = [s for s in TIME_SLOTS if s in self.slots]
        slot_plural = _join([SLOT_PLURAL[s] for s in ordered_slots]) if ordered_slots else ""

        if day_adj and slot_plural:
            head = f"No {day_adj} {slot_plural}"
        elif day_plural:
            head = f"No {day_plural}"
        elif slot_plural:
            head = f"No {slot_plural}"
        else:
            head = "Nothing"

        if self.weeks:
            weeks = [ordinal(w) for w in sorted(self.weeks)]
            noun = "week" if len(weeks) == 1 else "weeks"
            head += f" in the {_join(weeks)} {noun} of the month"
        return head


# Plain-language presets on the player page. Keys are posted as ``preset``.
PRESETS: dict[str, tuple[str, RuleSpec]] = {
    "no-weekdays": ("No weekdays", RuleSpec(weekdays=WEEKDAYS_MON_FRI)),
    "no-weekends": ("No weekends", RuleSpec(weekdays=WEEKEND)),
    "no-weekday-daytime": (
        "No weekday daytime",
        RuleSpec(weekdays=WEEKDAYS_MON_FRI, slots=frozenset({TimeSlot.morning, TimeSlot.afternoon})),
    ),
    "no-mornings": ("No mornings", RuleSpec(slots=frozenset({TimeSlot.morning}))),
    "no-late": ("No late nights", RuleSpec(slots=frozenset({TimeSlot.late}))),
    "no-school-nights-late": (
        "No late school nights",
        RuleSpec(weekdays=frozenset({0, 1, 2, 3, 4}), slots=frozenset({TimeSlot.late})),
    ),
}


# Cell states, from one player's point of view.
FREE = "free"  # nothing blocks it
RULE = "rule"  # blocked by a standing rule
BLOCKED = "blocked"  # blocked by a one-off tap
EXCEPTION = "exception"  # a rule would block it, but the player opened it up


@dataclass
class PlayerAvailability:
    rules: list[RuleSpec] = field(default_factory=list)
    overrides: dict[tuple[date, TimeSlot], bool] = field(default_factory=dict)

    def rule_blocked(self, day: date, slot: TimeSlot) -> bool:
        return any(r.matches(day, slot) for r in self.rules)

    def is_blocked(self, day: date, slot: TimeSlot) -> bool:
        override = self.overrides.get((day, slot))
        if override is not None:
            return override
        return self.rule_blocked(day, slot)

    def state(self, day: date, slot: TimeSlot) -> str:
        override = self.overrides.get((day, slot))
        ruled = self.rule_blocked(day, slot)
        if override is True:
            return RULE if ruled else BLOCKED
        if override is False:
            return EXCEPTION if ruled else FREE
        return RULE if ruled else FREE


def load_availability(session: Session, player_ids: list[int]) -> dict[int, PlayerAvailability]:
    out: dict[int, PlayerAvailability] = {pid: PlayerAvailability() for pid in player_ids}
    if not player_ids:
        return out
    for rule in session.exec(select(BlockRule).where(col(BlockRule.player_id).in_(player_ids))):
        out[rule.player_id].rules.append(RuleSpec.from_row(rule))
    for ov in session.exec(select(CellOverride).where(col(CellOverride.player_id).in_(player_ids))):
        out[ov.player_id].overrides[(ov.day, TimeSlot(ov.slot))] = ov.blocked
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


def toggle_cell(session: Session, player: Player, day: date, slot: TimeSlot) -> bool:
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
            CellOverride.slot == slot,
        )
    ).first()
    if want_blocked == avail.rule_blocked(day, slot):
        if existing is not None:
            session.delete(existing)
    elif existing is not None:
        existing.blocked = want_blocked
        session.add(existing)
    else:
        session.add(CellOverride(player_id=player.id, day=day, slot=slot, blocked=want_blocked))  # type: ignore[arg-type]
    mark_responded(player)
    session.add(player)
    return want_blocked


def delete_player_data(session: Session, player_id: int) -> None:
    for rule in session.exec(select(BlockRule).where(BlockRule.player_id == player_id)):
        session.delete(rule)
    for ov in session.exec(select(CellOverride).where(CellOverride.player_id == player_id)):
        session.delete(ov)
