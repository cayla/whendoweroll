"""Double taps: two requests racing to insert the same row must not 500."""

from datetime import date

from sqlmodel import Session, SQLModel, create_engine, select

from app.db import commit_with_retry
from app.deps import ordered_players
from app.models import CellOverride, Player
from app.services.availability import toggle_cell
from app.services.campaign_io import create_campaign
from app.services.slots import campaign_slots

DAY = date(2030, 1, 3)


def test_losing_insert_is_redone_as_an_update(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'race.sqlite3'}")
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        campaign = create_campaign(s, name="C", timezone="UTC", player_names=["Ann"])
        s.commit()
        player_id = ordered_players(s, campaign)[0].id
        slot_id = campaign_slots(s, campaign)[0].id

    with Session(eng) as first, Session(eng) as second:
        p1, p2 = first.get_one(Player, player_id), second.get_one(Player, player_id)
        calls = 0

        def first_tap() -> bool:
            nonlocal calls
            calls += 1
            blocked = toggle_cell(first, p1, DAY, slot_id)
            if calls == 1:
                # The second tap read "free" too, and commits its insert before ours lands.
                toggle_cell(second, p2, DAY, slot_id)
                second.commit()
            return blocked

        # Our insert collides; the retry sees the other tap's row and flips it back.
        assert commit_with_retry(first, first_tap) is False
        assert calls == 2

    with Session(eng) as s:
        assert s.exec(select(CellOverride)).all() == []  # two taps = back to free
