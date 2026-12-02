"""Rule matching, descriptions, week-of-month math, and override semantics."""

from datetime import date

import pytest
from sqlmodel import select

from app.models import CellOverride, TimeSlot
from app.services.availability import (
    BLOCKED,
    EXCEPTION,
    FREE,
    RULE,
    PlayerAvailability,
    RuleSpec,
    add_rule,
    load_availability,
    toggle_cell,
)
from app.services.campaign_io import create_campaign
from app.services.timeutil import sunday_index, week_of_month, week_start

E = TimeSlot.evening
M = TimeSlot.morning


@pytest.mark.parametrize(
    ("day", "week"),
    [
        # Dec 2026: the 1st is a Tuesday, so the 6th-12th is week 2.
        (date(2026, 12, 1), 1),
        (date(2026, 12, 5), 1),
        (date(2026, 12, 6), 2),
        (date(2026, 12, 12), 2),
        (date(2026, 12, 13), 3),
        (date(2026, 12, 31), 5),
        # Aug 2026 starts on a Saturday: the 1st alone is week 1, and the 30th-31st are week 6.
        (date(2026, 8, 1), 1),
        (date(2026, 8, 2), 2),
        (date(2026, 8, 31), 6),
        # Feb 2026 starts on a Sunday: exactly four rows.
        (date(2026, 2, 1), 1),
        (date(2026, 2, 28), 4),
    ],
)
def test_week_of_month_follows_sun_sat_rows(day, week):
    assert week_of_month(day) == week


def test_sunday_first_helpers():
    assert sunday_index(date(2026, 12, 6)) == 0  # Sunday
    assert sunday_index(date(2026, 12, 12)) == 6  # Saturday
    assert week_start(date(2026, 12, 10)) == date(2026, 12, 6)
    assert week_start(date(2026, 12, 6)) == date(2026, 12, 6)


def test_rule_matching_dimensions():
    thursday_evening_week2 = RuleSpec.from_values(["4"], ["2"], ["evening"])
    assert thursday_evening_week2.matches(date(2026, 12, 10), E)
    assert not thursday_evening_week2.matches(date(2026, 12, 10), M)
    assert not thursday_evening_week2.matches(date(2026, 12, 17), E)  # week 3
    assert not thursday_evening_week2.matches(date(2026, 12, 11), E)  # Friday

    weekdays = RuleSpec.from_values(["1", "2", "3", "4", "5"], [], [])
    assert weekdays.matches(date(2026, 12, 7), M)
    assert not weekdays.matches(date(2026, 12, 6), M)

    assert RuleSpec().is_empty
    assert not RuleSpec().matches(date(2026, 12, 7), M)


def test_from_values_drops_junk():
    spec = RuleSpec.from_values(["9", "x", "3"], ["0", "7", "2"], ["brunch", "late"])
    assert spec.weekdays == {3}
    assert spec.weeks == {2}
    assert spec.slots == {TimeSlot.late}


@pytest.mark.parametrize(
    ("spec", "text"),
    [
        (RuleSpec.from_values([1, 2, 3, 4, 5], [], []), "No weekdays"),
        (RuleSpec.from_values([0, 6], [], []), "No weekends"),
        (RuleSpec.from_values([4], [], []), "No Thursdays"),
        (RuleSpec.from_values([], [], ["morning"]), "No mornings"),
        (RuleSpec.from_values([1, 2, 3, 4, 5], [], ["morning", "afternoon"]), "No weekday mornings & afternoons"),
        (RuleSpec.from_values([4], [2], ["evening"]), "No Thursday evenings in the 2nd week of the month"),
        (RuleSpec.from_values([], [2], []), "Nothing in the 2nd week of the month"),
        (RuleSpec.from_values([1, 4], [1, 3], []), "No Mondays & Thursdays in the 1st & 3rd weeks of the month"),
        (RuleSpec.from_values([1, 4], [], ["late"]), "No Mon/Thu late nights"),
    ],
)
def test_describe(spec, text):
    assert spec.describe() == text


def test_state_precedence():
    avail = PlayerAvailability(
        rules=[RuleSpec.from_values([4], [], [])],
        overrides={(date(2026, 12, 10), E): False, (date(2026, 12, 9), E): True},
    )
    assert avail.state(date(2026, 12, 10), M) == RULE
    assert avail.state(date(2026, 12, 10), E) == EXCEPTION
    assert not avail.is_blocked(date(2026, 12, 10), E)
    assert avail.state(date(2026, 12, 9), E) == BLOCKED
    assert avail.state(date(2026, 12, 8), E) == FREE


def _player(session):
    campaign = create_campaign(session, name="C", timezone="UTC", player_names=["Ann"])
    session.commit()
    from app.deps import ordered_players

    return ordered_players(session, campaign)[0]


def _overrides(session, player):
    return session.exec(select(CellOverride).where(CellOverride.player_id == player.id)).all()


def test_toggle_only_stores_disagreements(session):
    player = _player(session)
    day = date(2030, 1, 3)  # Thursday

    assert toggle_cell(session, player, day, E) is True
    session.commit()
    assert [o.blocked for o in _overrides(session, player)] == [True]
    assert player.first_saved_at is not None

    assert toggle_cell(session, player, day, E) is False
    session.commit()
    assert _overrides(session, player) == []

    add_rule(session, player, RuleSpec.from_values([4], [], []))
    session.commit()
    # "I said no Thursdays, but I could play this Thursday."
    assert toggle_cell(session, player, day, E) is False
    session.commit()
    assert [o.blocked for o in _overrides(session, player)] == [False]
    avail = load_availability(session, [player.id])[player.id]
    assert not avail.is_blocked(day, E)
    assert avail.is_blocked(day, M)


def test_add_rule_ignores_empty_and_duplicates(session):
    player = _player(session)
    assert add_rule(session, player, RuleSpec()) is None
    assert add_rule(session, player, RuleSpec.from_values([4], [], [])) is not None
    session.commit()
    assert add_rule(session, player, RuleSpec.from_values([4], [], [])) is None
