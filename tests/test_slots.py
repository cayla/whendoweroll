"""Configurable times of day: defaults, editing, removal, and span text."""

from datetime import date, timedelta

from sqlmodel import select

from app.models import BlockRule, CellOverride, DaySlot
from app.services.slots import span_text
from app.services.timeutil import today_in
from tests.helpers import create_campaign_via_form, slots_on_page

WINTER = date(2026, 12, 8)
SUMMER = date(2026, 7, 7)


def _slot(start, end, label="Evening"):
    return DaySlot(id=1, campaign_id=1, label=label, start_local=start, end_local=end)


def test_span_text_formats_and_tz():
    tz = "America/New_York"
    assert span_text(_slot("18:00", "22:00"), WINTER, tz) == "6–10 PM EST"
    assert span_text(_slot("18:00", "22:00"), SUMMER, tz) == "6–10 PM EDT"
    assert span_text(_slot("09:00", "12:00"), WINTER, tz) == "9 AM–noon EST"
    assert span_text(_slot("22:00", "00:00"), WINTER, tz) == "10 PM–midnight EST"
    assert span_text(_slot("11:30", "13:00"), WINTER, tz) == "11:30 AM–1 PM EST"
    assert span_text(_slot("18:00", "22:00"), WINTER, tz, "Europe/London") == "6–10 PM EST (11 PM–3 AM GMT your time)"
    # Same offset as the campaign: no "your time" suffix.
    assert span_text(_slot("18:00", "22:00"), WINTER, tz, "America/Toronto") == "6–10 PM EST"


def test_new_campaign_gets_default_slots(client):
    c = create_campaign_via_form(client)
    assert list(c.slots) == ["morning", "afternoon", "late afternoon", "evening", "late"]
    page = client.get(c.admin).text
    assert 'value="09:00"' in page
    assert 'value="22:00"' in page
    assert 'value="15:00"' in page
    assert (
        'name="default_session_hours" type="number" step="0.5" min="0.5" max="16.0"\n               value="3.0"'
        in page
    )


def test_hover_titles_include_span_and_tz(client):
    c = create_campaign_via_form(client)
    page = client.get(c.player(0)).text
    assert "· Evening · 6–10 PM E" in page  # EST or EDT depending on today's date
    admin = client.get(c.admin).text
    assert "· Late · 10 PM–midnight E" in admin
    assert "no responses yet" in admin


def test_add_edit_and_validate_slots(client):
    c = create_campaign_via_form(client)
    bad = [
        {"label": "", "start_local": "10:00", "end_local": "11:00"},
        {"label": "Evening", "start_local": "10:00", "end_local": "11:00"},  # duplicate name
        {"label": "Same", "start_local": "10:00", "end_local": "10:00"},
        {"label": "Bad", "start_local": "25:00", "end_local": "11:00"},
        {"label": "x" * 21, "start_local": "10:00", "end_local": "11:00"},
    ]
    for form in bad:  # checked while under the cap, so each fails for its own reason
        assert client.post(c.admin + "/slots", data=form).status_code == 400, form

    r = client.post(c.admin + "/slots", data={"label": "Brunch", "start_local": "10:30", "end_local": "13:00"})
    assert r.status_code == 200  # followed redirect
    slots = slots_on_page(client.get(c.admin).text)
    # Sorted by start time, so Brunch lands between Morning and Afternoon.
    assert list(slots) == ["morning", "brunch", "afternoon", "late afternoon", "evening", "late"]

    # Six is the cap.
    r = client.post(c.admin + "/slots", data={"label": "Seven", "start_local": "07:00", "end_local": "08:00"})
    assert r.status_code == 400
    assert "At most 6" in r.text

    client.post(
        c.admin + f"/slots/{slots['late']}", data={"label": "Way late", "start_local": "23:00", "end_local": "02:00"}
    )
    page = client.get(c.player(0)).text
    assert "Way late" in page
    assert "11 PM–2 AM" in page


def test_remove_slot_cleans_up_player_data(client, engine):
    c = create_campaign_via_form(client)
    day = (today_in("America/New_York") + timedelta(days=3)).isoformat()
    morning, evening = c.slot("morning"), c.slot("evening")
    client.post(c.player(0) + "/rules", data={"slots": [morning]})  # only morning: deleted with it
    client.post(c.player(0) + "/rules", data={"weekdays": ["4"], "slots": [morning, evening]})  # trimmed
    client.post(c.player(0) + "/cell", data={"cell": f"{day}|{morning}"})

    r = client.post(c.admin + f"/slots/{morning}/delete", follow_redirects=False)
    assert r.status_code == 303
    assert "morning" not in slots_on_page(client.get(c.admin).text)

    from sqlmodel import Session

    with Session(engine) as s:
        rules = s.exec(select(BlockRule)).all()
        assert [(rule.weekdays, rule.slots) for rule in rules] == [("4", str(evening))]
        assert s.exec(select(CellOverride)).all() == []
    assert "No Thursday Evening" in client.get(c.player(0)).text


def test_remove_slot_refused_with_upcoming_session_or_last_slot(client):
    c = create_campaign_via_form(client)
    day = (today_in("America/New_York") + timedelta(days=3)).isoformat()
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
    r = client.post(c.admin + f"/slots/{c.slot('evening')}/delete")
    assert r.status_code == 400
    assert "Remove that session first" in r.text

    for label in ("morning", "afternoon", "late afternoon", "late"):
        assert client.post(c.admin + f"/slots/{c.slot(label)}/delete").status_code == 200
    assert client.get(c.admin).status_code == 200


def test_slot_ids_are_scoped_to_campaign(client):
    a = create_campaign_via_form(client)
    b = create_campaign_via_form(client)
    day = (today_in("America/New_York") + timedelta(days=3)).isoformat()
    other = b.slot("evening")
    assert client.post(a.player(0) + "/cell", data={"cell": f"{day}|{other}"}).status_code == 400
    assert client.get(a.admin + f"/cell?day={day}&slot={other}").status_code == 400
    assert client.post(a.admin + f"/slots/{other}/delete").status_code == 404
