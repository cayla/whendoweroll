"""DM page: roster, settings, sessions, the slot dialog."""

from datetime import timedelta

from app.services.timeutil import today_in
from tests.helpers import create_campaign_via_form, post_create_campaign


def _future(days=4):
    return (today_in("America/New_York") + timedelta(days=days)).isoformat()


def test_create_redirects_to_dm_page_with_short_plain_links(client):
    c = create_campaign_via_form(client, player_names="Alice\nBob\nCayla")
    assert len(c.public_id) == 10
    assert len(c.admin_key) == 12
    assert len(c.player_tokens) == 3
    assert all(len(t) == 8 for t in c.player_tokens)
    r = client.get(c.admin + "?new=1")
    assert "bookmark it" in r.text
    assert 'id="guide" data-remember-cookie="whendoweroll_guide_' in r.text
    assert f'data-remember-cookie="whendoweroll_guide_{c.public_id}" open>' in r.text


def test_guide_remembers_last_state(client):
    c = create_campaign_via_form(client)
    cookie = f"whendoweroll_guide_{c.public_id}"
    opened = f'data-remember-cookie="{cookie}" open>'
    # Closed once: stays closed, even on the ?new=1 link.
    client.cookies.set(cookie, "closed")
    assert opened not in client.get(c.admin + "?new=1").text
    # Reopened: stays open on plain visits.
    client.cookies.set(cookie, "open")
    assert opened in client.get(c.admin).text
    # Junk values fall back to the default (closed on a plain visit).
    client.cookies.set(cookie, "banana")
    assert opened not in client.get(c.admin).text


def test_guide_is_collapsed_but_available_later(client):
    c = create_campaign_via_form(client)
    r = client.get(c.admin).text
    assert f'data-remember-cookie="whendoweroll_guide_{c.public_id}" >' in r
    assert "Getting started" in r
    assert "bookmark it" not in r
    # Every step links to a section that exists on the page.
    import re

    anchors = re.findall(r'<li><a href="#([\w-]+)">', r)
    for anchor in anchors:
        assert f'id="{anchor}"' in r
    # ...and each of those sections ends with a way back up.
    assert r.count('href="#top">Back to top') == len(anchors)


def test_create_validation(client):
    assert post_create_campaign(client, name="  ").status_code == 400
    assert post_create_campaign(client, timezone="Mars/Olympus").status_code == 400


def test_bad_admin_key_is_404(client):
    c = create_campaign_via_form(client)
    assert client.get(f"/c/{c.public_id}/admin/wrongkey1234").status_code == 404


def test_add_and_remove_player(client):
    c = create_campaign_via_form(client)
    client.post(c.admin + "/players", data={"name": "Dana"})
    page = client.get(c.admin).text
    assert "Dana" in page
    import re

    dana_id = re.findall(r"/players/(\d+)/delete", page)[-1]
    client.post(c.admin + f"/players/{dana_id}/delete")
    assert "Dana" not in client.get(c.admin).text
    assert client.post(c.admin + "/players/99999/delete").status_code == 404


def test_settings(client):
    c = create_campaign_via_form(client)
    client.post(
        c.admin + "/settings",
        data={"name": "Renamed", "timezone": "Europe/London", "default_session_hours": "3.5"},
    )
    page = client.get(c.admin).text
    assert "Renamed" in page
    assert "Europe/London" in page
    bad = client.post(c.admin + "/settings", data={"name": "x", "timezone": "Nope/Nope", "default_session_hours": "3"})
    assert bad.status_code == 400


def test_cell_dialog_lists_who_is_out(client):
    c = create_campaign_via_form(client)
    day = _future()
    client.post(c.player(0) + "/cell", data={"cell": f"{day}|{c.slot('evening')}"})
    r = client.get(c.admin + f"/cell?day={day}&slot={c.slot('evening')}")
    assert r.status_code == 200
    assert "Out:</dt> <dd class=\"inline text-muted\">Alice" in r.text
    assert "Not responded:</dt> <dd class=\"inline text-muted\">Bob" in r.text
    assert "OK that Alice is out" in r.text
    assert 'value="18:00"' in r.text


def test_pencil_lock_and_remove_session(client):
    c = create_campaign_via_form(client)
    day = _future()
    form = {
        "day": day,
        "slot": c.slot("evening"),
        "start_local": "19:30",
        "duration_hours": "3",
        "status": "tentative",
    }
    assert client.post(c.admin + "/sessions", data=form, follow_redirects=False).status_code == 303
    page = client.get(c.admin).text
    assert "Tentative" in page
    assert "7:30 PM" in page

    # Same day + slot updates in place.
    client.post(c.admin + "/sessions", data={**form, "status": "locked"})
    page = client.get(c.admin).text
    assert "Locked in" in page
    assert "Lock in</button>" not in page

    # Prefill remembers the last start time for that slot.
    other = _future(9)
    assert 'value="19:30"' in client.get(c.admin + f"/cell?day={other}&slot={c.slot('evening')}").text

    import re

    sid = re.search(r"/sessions/(\d+)/delete", page).group(1)
    client.post(c.admin + f"/sessions/{sid}/delete")
    assert "Nothing on the calendar yet" in client.get(c.admin).text


def test_session_validation(client):
    c = create_campaign_via_form(client)
    base = {"day": _future(), "slot": c.slot("evening"), "duration_hours": "3", "status": "locked"}
    assert client.post(c.admin + "/sessions", data={**base, "start_local": "25:00"}).status_code == 400
    assert (
        client.post(c.admin + "/sessions", data={**base, "start_local": "19:00", "duration_hours": "40"}).status_code
        == 400
    )
    assert (
        client.post(c.admin + "/sessions", data={**base, "start_local": "19:00", "status": "maybe"}).status_code == 400
    )


def test_blocked_session_is_flagged_for_dm_and_player(client):
    c = create_campaign_via_form(client)
    day = _future()
    client.post(
        c.admin + "/sessions",
        data={
            "day": day,
            "slot": c.slot("evening"),
            "start_local": "19:00",
            "duration_hours": "3",
            "status": "locked",
        },
    )
    client.post(c.player(0) + "/cell", data={"cell": f"{day}|{c.slot('evening')}"})
    assert "Out: Alice" in client.get(c.admin).text
    assert "You've blocked this" in client.get(c.player(0)).text
    assert "You've blocked this" not in client.get(c.player(1)).text


def test_delete_campaign(client):
    c = create_campaign_via_form(client)
    assert client.post(c.admin + "/delete", follow_redirects=False).status_code == 303
    assert client.get(f"/c/{c.public_id}/calendar.ics").status_code == 404
    assert client.get(c.player(0)).status_code == 404


def test_form_errors_render_a_page_with_a_way_back(client):
    c = create_campaign_via_form(client)
    r = client.post(
        c.admin + "/slots",
        data={"label": "Evening", "start_local": "1", "end_local": "2"},
        headers={"referer": "http://testserver" + c.admin + "?start=2030-01-06"},
    )
    assert r.status_code == 400
    assert r.headers["content-type"].startswith("text/html")
    assert "Times must look like 18:00" in r.text
    assert f'href="{c.admin}?start=2030-01-06"' in r.text
    # Missing fields (FastAPI validation) get the same treatment, and a foreign referer is ignored.
    r = client.post(c.admin + "/settings", data={}, headers={"referer": "https://evil.example/x"})
    assert r.status_code == 422
    assert "didn&#39;t make sense" in r.text
    assert 'href="/"' in r.text
    # htmx requests keep JSON so the page can show a toast.
    r = client.post(c.player(0) + "/rules", data={}, headers={"HX-Request": "true"})
    assert r.status_code == 400
    assert r.json()["detail"].startswith("Pick at least one")


def test_calendars_have_skip_links(client):
    c = create_campaign_via_form(client)
    admin = client.get(c.admin).text
    assert 'href="#after-grid" class="skip-link"' in admin
    assert 'id="after-grid"' in admin
    player = client.get(c.player(0)).text
    assert 'href="#after-player-grid" class="skip-link"' in player
    assert 'id="after-player-grid"' in player
