"""Regressions for bugs found in the pre-ship review."""

import json
import re
from datetime import date, timedelta

from sqlmodel import Session, select

from app.models import BlockRule, GameSession, SessionStatus
from app.services.timeutil import today_in
from tests.helpers import create_campaign_via_form

TZ = "America/New_York"


def _rules(engine):
    with Session(engine) as s:
        return sorted((r.weekdays, r.weeks, r.slots) for r in s.exec(select(BlockRule)))


def test_removing_a_slot_never_widens_a_rule(client, engine):
    """ "No Monday Evening" must not turn into "No Mondays" when Evening is removed."""
    c = create_campaign_via_form(client)
    client.post(c.player(0) + "/rules", data={"weekdays": ["1"], "slots": [c.slot("evening")]})
    assert client.post(c.admin + f"/slots/{c.slot('evening')}/delete", follow_redirects=False).status_code == 303
    assert _rules(engine) == []


def test_removing_a_slot_that_makes_rules_identical_does_not_crash(client, engine):
    c = create_campaign_via_form(client)
    ev, night = c.slot("evening"), c.slot("night")
    client.post(c.player(0) + "/rules", data={"weekdays": ["1"], "slots": [ev, night]})
    client.post(c.player(0) + "/rules", data={"weekdays": ["1"], "slots": [night]})
    assert client.post(c.admin + f"/slots/{ev}/delete", follow_redirects=False).status_code == 303
    assert _rules(engine) == [("1", "", str(night))]


def test_removing_a_slot_keeps_past_sessions_for_the_feed(client, engine):
    c = create_campaign_via_form(client, name="Gazebo")
    past = today_in(TZ) - timedelta(days=7)
    with Session(engine) as s:
        s.add(
            GameSession(
                campaign_id=1,
                day=past,
                slot_id=c.slot("late day"),
                start_local="16:00",
                duration_hours=3,
                status=SessionStatus.locked,
                note="kept",
            )
        )
        s.commit()
    assert client.post(c.admin + f"/slots/{c.slot('late day')}/delete", follow_redirects=False).status_code == 303
    with Session(engine) as s:
        (gs,) = s.exec(select(GameSession)).all()
        assert gs.slot_id == c.slot("afternoon")  # nearest remaining slot to 4 PM
    assert "DESCRIPTION:kept" in client.get(f"/c/{c.public_id}/calendar.ics").text


def test_players_with_the_same_name_are_counted_separately(client):
    c = create_campaign_via_form(client, player_names="Sam\nSam\nAl")
    day = (today_in(TZ) + timedelta(days=3)).isoformat()
    client.post(c.player(0) + "/cell", data={"cell": f"{day}|{c.slot('evening')}"})
    client.post(c.player(1) + "/done")
    client.post(c.player(2) + "/done")
    r = client.get(c.admin + f"/cell?day={day}&slot={c.slot('evening')}").text
    assert 'Free:</dt> <dd class="inline text-muted">Sam, Al' in r
    assert 'Out:</dt> <dd class="inline text-muted">Sam' in r


def test_session_dates_are_range_checked(client):
    c = create_campaign_via_form(client)
    base = {"slot": c.slot("evening"), "start_local": "19:00", "duration_hours": "3", "status": "locked"}
    today = today_in(TZ)
    for bad in (date(9999, 12, 31), today - timedelta(days=1), today + timedelta(days=800)):
        r = client.post(c.admin + "/sessions", data={**base, "day": bad.isoformat()})
        assert r.status_code == 400, bad
    assert client.get(f"/c/{c.public_id}/calendar.ics").status_code == 200


def _restore(client, payload):
    return client.post(
        "/import",
        files={"backup": ("b.json", json.dumps(payload).encode(), "application/json")},
        follow_redirects=False,
    )


def _backup(**extra):
    payload = {
        "format": "whendoweroll-campaign",
        "version": 2,
        "campaign": {"name": "x", "timezone": "UTC"},
        "players": [{"name": "A"}],
    }
    payload.update(extra)
    return payload


def test_restore_rejects_junk_with_a_400_not_a_500(client):
    later = (today_in("UTC") + timedelta(days=10)).isoformat()
    junk = [
        _backup(players=[{"name": "A", "rules": 5}]),
        _backup(players=[{"name": "A", "rules": [{"weekdays": 3}]}]),
        _backup(players=[{"name": "A", "away": [{"start": later, "end": "nope"}]}]),
        _backup(sessions=[{"day": "9999-12-31", "slot": "Evening"}]),
        _backup(slots="lots"),
    ]
    for payload in junk:
        assert _restore(client, payload).status_code == 400, payload


def test_restore_clamps_bad_session_lengths(client):
    later = (today_in("UTC") + timedelta(days=10)).isoformat()
    for hours in (1e12, -5, "3"):
        r = _restore(client, _backup(sessions=[{"day": later, "slot": "Evening", "duration_hours": hours}]))
        assert r.status_code == 303, hours
        public_id = r.headers["location"].split("/")[2]
        feed = client.get(f"/c/{public_id}/calendar.ics")
        assert feed.status_code == 200
        start = next(line for line in feed.text.splitlines() if line.startswith("DTSTART:"))
        end = next(line for line in feed.text.splitlines() if line.startswith("DTEND:"))
        assert end[6:] > start[8:]  # falls back to the campaign default (3 hours)


def test_restore_skips_repeated_rules(client):
    r = _restore(client, _backup(players=[{"name": "A", "rules": [{"weekdays": [1, 2]}, {"weekdays": [2, 1, 9]}]}]))
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    public_id = r.headers["location"].split("/")[2]
    player = re.search(rf"/c/{public_id}/p/\w+", page).group(0)
    assert client.get(player).text.count('aria-label="Cancel rule: ') == 1  # one rule, not two
