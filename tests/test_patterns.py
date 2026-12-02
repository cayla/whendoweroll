"""Pattern hints and the DM heat-map counts."""

from datetime import UTC, date, datetime

from app.models import Player, TimeSlot
from app.services.availability import PlayerAvailability, RuleSpec
from app.services.grid import dm_grid, suggest_patterns

TODAY = date(2026, 12, 6)  # a Sunday


def _p(pid, name, responded=True):
    return Player(
        id=pid, campaign_id=1, name=name, token=f"t{pid}", first_saved_at=datetime.now(UTC) if responded else None
    )


def test_patterns_need_two_responders():
    players = [_p(1, "A"), _p(2, "B", responded=False)]
    avail = {1: PlayerAvailability(), 2: PlayerAvailability()}
    assert suggest_patterns(players, avail, TODAY) == []


def test_patterns_rank_everyone_free_first():
    players = [_p(1, "A"), _p(2, "B"), _p(3, "C", responded=False)]
    no_weekday_day = RuleSpec.from_values([0, 1, 2, 3, 4, 5, 6], [], ["morning", "afternoon", "late"])
    only_tue = RuleSpec.from_values([0, 1, 3, 4, 5, 6], [], ["evening"])
    avail = {
        1: PlayerAvailability(rules=[no_weekday_day, only_tue]),
        2: PlayerAvailability(rules=[no_weekday_day], overrides={(date(2026, 12, 8), TimeSlot.evening): True}),
        3: PlayerAvailability(rules=[RuleSpec.from_values([], [], ["evening"])]),  # ignored: not responded
    }
    patterns = suggest_patterns(players, avail, TODAY)
    assert len(patterns) == 1
    p = patterns[0]
    assert p.label == "Tuesday evenings"
    assert (p.everyone, p.one_out, p.weeks) == (5, 6, 6)


def test_dm_grid_counts_and_conflicts():
    players = [_p(1, "A"), _p(2, "B"), _p(3, "C", responded=False)]
    avail = {
        1: PlayerAvailability(rules=[RuleSpec.from_values([2], [], [])]),
        2: PlayerAvailability(),
        3: PlayerAvailability(),
    }
    weeks = dm_grid(TODAY, TODAY, players, avail, {})
    tuesday = weeks[0][2]
    assert tuesday.day == date(2026, 12, 8)
    evening = tuesday.slots[2]
    assert (evening.free_count, evening.responded, evening.out_names, evening.level) == (1, 2, ["A"], 2)
    assert weeks[0][3].slots[2].level == 4
    assert len(weeks) == 6
    assert all(len(w) == 7 for w in weeks)
