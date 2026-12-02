"""Database models.

v2 is calendar-first: players block the times that don't work for them, and the
DM reads the overlap.

Conventions:
  - Every day is split into the campaign's **time-of-day slots** (``DaySlot``).
    New campaigns start with Morning / Afternoon / Evening / Late; the DM can
    rename them, change their rough spans, add, or remove them. Spans are a
    guide shown on hover, not hard boundaries.
  - Weekdays are **Sunday-first**: 0 = Sunday … 6 = Saturday (the calendar grid
    is Sun–Sat).
  - **Week of month** is the visual row of the Sun–Sat month calendar: if the
    1st is a Tuesday, the 6th–12th are week 2. A month can have six rows.
  - Days are campaign-local calendar dates; the campaign timezone decides what
    "today" is and anchors locked session start times.
  - A player's blocked slots = their ``BlockRule`` matches plus any ``AwayRange``
    days, with any ``CellOverride`` for that exact day + slot taking precedence.
"""

from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class SessionStatus(StrEnum):
    tentative = "tentative"
    locked = "locked"


class Campaign(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    public_id: str = Field(index=True, unique=True)
    admin_key: str
    name: str
    timezone: str  # IANA, e.g. "America/New_York"
    default_session_hours: float = 3.0
    created_at: datetime = Field(default_factory=utcnow)
    last_used_at: datetime | None = None


class DaySlot(SQLModel, table=True):
    """One time-of-day slot in a campaign. ``end_local`` <= ``start_local`` means it runs past midnight."""

    __tablename__ = "day_slot"

    id: int | None = Field(default=None, primary_key=True)
    campaign_id: int = Field(foreign_key="campaign.id", index=True)
    label: str
    start_local: str  # "HH:MM" campaign time
    end_local: str  # "HH:MM" campaign time
    created_at: datetime = Field(default_factory=utcnow)


class Player(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("campaign_id", "token", name="uq_player_campaign_token"),)

    id: int | None = Field(default=None, primary_key=True)
    campaign_id: int = Field(foreign_key="campaign.id", index=True)
    name: str
    token: str = Field(index=True)
    sort_order: int = 0
    # Null until the player saves anything; until then they count as "not responded".
    first_saved_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    last_used_at: datetime | None = None


class BlockRule(SQLModel, table=True):
    """A standing "this never works for me" rule.

    Each dimension is a comma-separated set; an empty string means "any".
    At least one dimension must be non-empty (enforced in the service layer).
    """

    __tablename__ = "block_rule"
    __table_args__ = (UniqueConstraint("player_id", "weekdays", "weeks", "slots", name="uq_rule_player_dims"),)

    id: int | None = Field(default=None, primary_key=True)
    player_id: int = Field(foreign_key="player.id", index=True)
    weekdays: str = ""  # "0,4" = Sundays and Thursdays
    weeks: str = ""  # "2" = second visual week of the month
    slots: str = ""  # DaySlot ids, "3,4"
    created_at: datetime = Field(default_factory=utcnow)


class AwayRange(SQLModel, table=True):
    """ "I'm away": every slot from ``start`` to ``end`` (inclusive) is blocked, like a dated rule."""

    __tablename__ = "away_range"

    id: int | None = Field(default=None, primary_key=True)
    player_id: int = Field(foreign_key="player.id", index=True)
    start: date
    end: date
    note: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class CellOverride(SQLModel, table=True):
    """A one-off answer for a single day + slot that beats the player's rules."""

    __tablename__ = "cell_override"
    __table_args__ = (UniqueConstraint("player_id", "day", "slot_id", name="uq_override_player_day_slot"),)

    id: int | None = Field(default=None, primary_key=True)
    player_id: int = Field(foreign_key="player.id", index=True)
    day: date
    slot_id: int = Field(foreign_key="day_slot.id", index=True)
    blocked: bool
    created_at: datetime = Field(default_factory=utcnow)


class GameSession(SQLModel, table=True):
    """A session the DM has penciled in or locked."""

    __tablename__ = "game_session"
    __table_args__ = (UniqueConstraint("campaign_id", "day", "slot_id", name="uq_session_campaign_day_slot"),)

    id: int | None = Field(default=None, primary_key=True)
    campaign_id: int = Field(foreign_key="campaign.id", index=True)
    day: date
    slot_id: int = Field(foreign_key="day_slot.id", index=True)
    start_local: str  # "HH:MM" in the campaign timezone
    duration_hours: float
    status: SessionStatus = SessionStatus.tentative
    note: str = ""
    created_at: datetime = Field(default_factory=utcnow)
