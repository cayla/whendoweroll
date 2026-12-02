"""Public status page and calendar feed."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.services.timeutil import today_in
from tests.helpers import create_campaign_via_form


def _add_session(client, c, days, status, start="19:00"):
    day = (today_in("America/New_York") + timedelta(days=days)).isoformat()
    client.post(
        c.admin + "/sessions",
        data={"day": day, "slot": c.slot("evening"), "start_local": start, "duration_hours": "3", "status": status},
    )
    return day


def test_public_status_states(client):
    c = create_campaign_via_form(client)
    assert "Up in the air" in client.get(f"/c/{c.public_id}").text
    _add_session(client, c, 5, "tentative")
    assert "Tentatively" in client.get(f"/c/{c.public_id}").text
    _add_session(client, c, 2, "locked")
    r = client.get(f"/c/{c.public_id}")
    assert "Locked in &middot;" in r.text
    assert "After that" in r.text


def test_header_picker_auto_vs_manual(client):
    """The server sends only the current choice; the browser fills in the full zone list."""
    c = create_campaign_via_form(client)
    client.cookies.set("whendoweroll_viewer_tz", "Europe/Berlin")
    page = client.get(f"/c/{c.public_id}").text
    assert 'data-auto-option data-keep selected>Auto &middot; Berlin' in page
    picker = page[page.index('id="viewer-tz-select"') : page.index("</select>", page.index('id="viewer-tz-select"'))]
    assert picker.count("<option") == 1
    client.cookies.set("whendoweroll_viewer_tz_mode", "manual")
    page = client.get(f"/c/{c.public_id}").text
    assert 'data-auto-option data-keep >Auto</option>' in page
    assert '<option value="Europe/Berlin" selected>Berlin</option>' in page


def test_public_shows_viewer_local_time(client):
    c = create_campaign_via_form(client)
    _add_session(client, c, 3, "locked", start="19:00")
    client.cookies.set("whendoweroll_viewer_tz", "America/Los_Angeles")
    assert "(4 PM your time)" in client.get(f"/c/{c.public_id}").text


def test_ics_feed(client):
    c = create_campaign_via_form(client, name="Gazebo")
    empty = client.get(f"/c/{c.public_id}/calendar.ics")
    assert empty.headers["content-type"].startswith("text/calendar")
    assert "STATUS:CANCELLED" in empty.text  # placeholder only

    day = _add_session(client, c, 3, "tentative")
    _add_session(client, c, 10, "locked")
    body = client.get(f"/c/{c.public_id}/calendar.ics").text
    assert "SUMMARY:Gazebo (tentative)" in body
    assert "STATUS:TENTATIVE" in body
    assert "STATUS:CONFIRMED" in body
    assert "placeholder" not in body
    start = datetime.combine(date.fromisoformat(day), time(19, 0), tzinfo=ZoneInfo("America/New_York"))
    assert f"DTSTART:{start.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}" in body


def test_ics_keeps_recent_past_sessions(client, engine):
    from sqlmodel import Session

    from app.models import GameSession, SessionStatus

    c = create_campaign_via_form(client, name="Gazebo")
    today = today_in("America/New_York")
    with Session(engine) as s:
        for days_ago, note in ((10, "recent"), (200, "ancient")):
            s.add(
                GameSession(
                    campaign_id=1,
                    day=today - timedelta(days=days_ago),
                    slot_id=c.slot("evening"),
                    start_local="19:00",
                    duration_hours=3,
                    status=SessionStatus.locked,
                    note=note,
                )
            )
        s.commit()
    body = client.get(f"/c/{c.public_id}/calendar.ics").text
    assert "DESCRIPTION:recent" in body
    assert "ancient" not in body
    # The public page still only shows what's coming up.
    assert "Up in the air" in client.get(f"/c/{c.public_id}").text


def test_viewer_timezone_override(client):
    r = client.post("/viewer-timezone", data={"timezone": "Europe/Berlin", "next": "/c/x"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/c/x"
    cookies = r.headers.get_list("set-cookie")
    assert any(c.startswith("whendoweroll_viewer_tz=Europe%2FBerlin;") for c in cookies)
    assert any(c.startswith("whendoweroll_viewer_tz_mode=manual;") for c in cookies)
    auto = client.post("/viewer-timezone", data={"timezone": "auto", "next": "/c/x"}, follow_redirects=False)
    assert auto.status_code == 303
    assert all("Max-Age=0" in c for c in auto.headers.get_list("set-cookie"))
    r = client.post(
        "/viewer-timezone", data={"timezone": "Europe/Berlin", "next": "//evil.example"}, follow_redirects=False
    )
    assert r.headers["location"] == "/"
    assert client.post("/viewer-timezone", data={"timezone": "Nope"}).status_code == 400
