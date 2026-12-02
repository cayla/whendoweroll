""" "I'm away" ranges: block every slot between two dates."""

import re
from datetime import date, timedelta

from app.models import AwayRange
from app.services.availability import AWAY, EXCEPTION, FREE, PlayerAvailability, RuleSpec, describe_away
from app.services.timeutil import today_in
from tests.helpers import HX, create_campaign_via_form

EVE = 3


def test_away_blocks_every_slot_inclusive_and_overrides_still_win():
    avail = PlayerAvailability(away=[(date(2030, 1, 10), date(2030, 1, 12))])
    assert not avail.is_blocked(date(2030, 1, 9), EVE)
    for d in (10, 11, 12):
        for slot in (1, 2, 3, 4, 5):
            assert avail.is_blocked(date(2030, 1, d), slot)
    assert not avail.is_blocked(date(2030, 1, 13), EVE)
    assert avail.state(date(2030, 1, 11), EVE) == AWAY
    # "Away that week, but I can do Tuesday evening."
    avail.overrides[(date(2030, 1, 11), EVE)] = False
    assert not avail.is_blocked(date(2030, 1, 11), EVE)
    assert avail.state(date(2030, 1, 11), EVE) == EXCEPTION
    assert avail.state(date(2030, 1, 9), EVE) == FREE


def test_away_shows_as_away_even_where_a_rule_also_matches():
    avail = PlayerAvailability(
        rules=[RuleSpec.from_values([4], [], [], [EVE])], away=[(date(2030, 1, 10), date(2030, 1, 10))]
    )
    assert avail.state(date(2030, 1, 10), EVE) == AWAY  # Jan 10 2030 is a Thursday


def test_describe_away():
    assert describe_away(AwayRange(player_id=1, start=date(2026, 12, 20), end=date(2027, 1, 2))) == (
        "Away Dec 20 – Jan 2"
    )
    assert describe_away(AwayRange(player_id=1, start=date(2026, 12, 20), end=date(2026, 12, 20), note="Wedding")) == (
        "Away Dec 20 · Wedding"
    )


def _dates(days_from_now, length=1):
    today = today_in("America/New_York")
    first = today + timedelta(days=days_from_now)
    return first.isoformat(), (first + timedelta(days=length - 1)).isoformat()


def test_add_and_cancel_time_away(client):
    c = create_campaign_via_form(client)
    first, last = _dates(2, length=3)
    r = client.post(
        c.player(0) + "/away", data={"away_start": first, "away_end": last, "note": " Beach  week "}, headers=HX
    )
    assert r.status_code == 200
    assert "· Beach week</span>" in r.text
    assert "not responded" not in r.text  # adding time away counts as responding
    assert re.search(rf'value="{first}\|{c.slot("evening")}"[^>]*class="cal-slot s-away', r.text)

    cell = client.get(c.admin + f"/cell?day={first}&slot={c.slot('evening')}").text
    assert "Alice (away)" in cell
    assert "OK that Alice is out" in cell  # the note prefill stays plain

    away_id = re.search(r"/away/(\d+)/delete", r.text).group(1)
    r = client.post(c.player(0) + f"/away/{away_id}/delete", headers=HX)
    assert "Beach week" not in r.text
    assert client.post(c.player(1) + f"/away/{away_id}/delete").status_code == 404  # not Bob's


def test_away_validation(client):
    c = create_campaign_via_form(client)
    later, _ = _dates(10)
    sooner, _ = _dates(5)
    past, _ = _dates(-3)
    far, _ = _dates(400)
    bad = [
        {"away_start": "", "away_end": ""},
        {"away_start": later, "away_end": sooner},  # ends before it starts
        {"away_start": past, "away_end": past},  # already over
        {"away_start": sooner, "away_end": far},  # over a year
    ]
    for form in bad:
        assert client.post(c.player(0) + "/away", data=form).status_code == 400, form
    # A range that started earlier but is still going is fine, and so is a single day.
    assert client.post(c.player(0) + "/away", data={"away_start": past, "away_end": sooner}).status_code == 200
    assert client.post(c.player(0) + "/away", data={"away_start": later, "away_end": later}).status_code == 200


def test_finished_time_away_drops_off_the_list(client, engine):
    from sqlmodel import Session

    c = create_campaign_via_form(client)
    today = today_in("America/New_York")
    with Session(engine) as s:
        s.add(AwayRange(player_id=1, start=today - timedelta(days=9), end=today - timedelta(days=2), note="Old trip"))
        s.commit()
    assert "Old trip" not in client.get(c.player(0)).text


def test_away_form_starts_collapsed(client):
    c = create_campaign_via_form(client)
    page = client.get(c.player(0)).text
    section = page[page.index('aria-labelledby="away-heading"') : page.index('aria-labelledby="grid-heading"')]
    assert '<details class="mt-3' in section
    assert "<details open" not in section
    assert 'name="away_start"' in section.split("<details", 1)[1]  # the form lives inside the toggle
