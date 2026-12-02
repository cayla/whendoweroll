"""Player page: presets, custom rules, cancelling rules, tapping cells."""

import re
from datetime import timedelta

from app.services.timeutil import today_in
from tests.helpers import HX, create_campaign_via_form


def test_player_page_and_bad_token(client):
    c = create_campaign_via_form(client)
    r = client.get(c.player(0))
    assert r.status_code == 200
    assert "Hi, Alice" in r.text
    assert "not responded" in r.text
    assert client.get(f"/c/{c.public_id}/p/nope1234").status_code == 404
    assert client.get(f"/c/wrongcampaign/p/{c.player_tokens[0]}").status_code == 404


def test_preset_and_cancel_rule(client):
    c = create_campaign_via_form(client)
    r = client.post(c.player(0) + "/rules", data={"preset": "no-weekdays"}, headers=HX)
    assert r.status_code == 200
    assert 'id="planner"' in r.text
    assert "No weekdays" in r.text
    assert "not responded" not in r.text

    rule_id = re.search(r"/rules/(\d+)/delete", r.text).group(1)
    r = client.post(c.player(0) + f"/rules/{rule_id}/delete", headers=HX)
    assert r.status_code == 200
    assert "No weekdays" not in r.text.split("Quick picks")[0]


def test_custom_rule_and_validation(client):
    c = create_campaign_via_form(client)
    r = client.post(
        c.player(0) + "/rules",
        data={"weekdays": ["4"], "weeks": ["2"], "slots": [c.slot("evening")]},
        headers=HX,
    )
    assert "No Thursday Evening in the 2nd week of the month" in r.text
    assert client.post(c.player(0) + "/rules", data={}).status_code == 400
    assert client.post(c.player(0) + "/rules", data={"preset": "bogus"}).status_code == 400
    # All four times of day with nothing else would block everything: rejected.
    r = client.post(c.player(0) + "/rules", data={"slots": list(c.slots.values())})
    assert r.status_code == 400
    assert "block every time on every day" in r.text


def test_cell_toggle_without_htmx_redirects(client):
    c = create_campaign_via_form(client)
    day = today_in("America/New_York") + timedelta(days=3)
    r = client.post(
        c.player(0) + "/cell", data={"cell": f"{day.isoformat()}|{c.slot('evening')}"}, follow_redirects=False
    )
    assert r.status_code == 303
    page = client.get(c.player(0))
    assert re.search(rf'value="{day.isoformat()}\|{c.slot("evening")}"[^>]*class="cal-slot s-blocked', page.text)


def test_cell_rejects_past_and_junk(client):
    c = create_campaign_via_form(client)
    past = today_in("America/New_York") - timedelta(days=1)
    assert (
        client.post(c.player(0) + "/cell", data={"cell": f"{past.isoformat()}|{c.slot('evening')}"}).status_code == 400
    )
    assert client.post(c.player(0) + "/cell", data={"cell": "2030-01-01|99999"}).status_code == 400
    assert client.post(c.player(0) + "/cell", data={"cell": "garbage"}).status_code == 400


def test_free_whenever_marks_responded(client):
    c = create_campaign_via_form(client)
    r = client.post(c.player(0) + "/done", headers=HX)
    assert r.status_code == 200
    assert "not responded" not in r.text
    admin = client.get(c.admin)
    assert "1 of 2 players responded" in admin.text


def test_paging_never_goes_before_this_week(client):
    c = create_campaign_via_form(client)
    r = client.get(c.player(0) + "?start=2001-01-01")
    assert r.status_code == 200
    assert "Earlier" not in r.text
    r = client.get(c.player(0) + "?start=not-a-date")
    assert r.status_code == 200


def test_htmx_tap_returns_only_that_slot(client):
    c = create_campaign_via_form(client)
    day = (today_in("America/New_York") + timedelta(days=3)).isoformat()
    cell = f"{day}|{c.slot('evening')}"

    first = client.post(c.player(0) + "/cell", data={"cell": cell}, headers=HX)
    assert first.status_code == 200
    assert first.text.count("<button") == 1
    assert 'class="cal-slot s-blocked' in first.text
    assert 'hx-target="this"' in first.text
    assert len(first.content) < 2000
    # First answer ever: the "not responded" banner is removed out-of-band.
    assert '<div id="not-responded" hx-swap-oob="delete">' in first.text

    second = client.post(c.player(0) + "/cell", data={"cell": cell}, headers=HX)
    assert 'class="cal-slot s-free' in second.text
    assert 'hx-swap-oob="delete"' not in second.text  # banner is already gone
    assert '<section id="on-calendar"' in second.text  # the "On the calendar" list refreshes too


def test_pages_are_gzipped(client):
    c = create_campaign_via_form(client)
    r = client.get(c.player(0), headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"


def test_active_quick_picks_are_hidden_until_cancelled(client):
    c = create_campaign_via_form(client)
    r = client.post(c.player(0) + "/rules", data={"preset": "no-weekdays"}, headers=HX)
    assert 'value="no-weekdays"' not in r.text
    assert 'value="no-weekends"' in r.text
    rule_id = re.search(r"/rules/(\d+)/delete", r.text).group(1)
    r = client.post(c.player(0) + f"/rules/{rule_id}/delete", headers=HX)
    assert 'value="no-weekdays"' in r.text
