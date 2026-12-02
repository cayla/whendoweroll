"""JSON backup round-trip."""

import json
from datetime import timedelta

from app.services.timeutil import today_in
from tests.helpers import create_campaign_via_form


def _restore(client, payload):
    return client.post(
        "/import",
        files={"backup": ("backup.json", json.dumps(payload).encode(), "application/json")},
        follow_redirects=False,
    )


def test_round_trip(client):
    c = create_campaign_via_form(client, name="Gazebo", player_names="Alice\nBob")
    day = (today_in("America/New_York") + timedelta(days=3)).isoformat()
    client.post(c.player(0) + "/rules", data={"weekdays": ["4"], "weeks": ["2"], "slots": [c.slot("evening")]})
    client.post(c.player(0) + "/cell", data={"cell": f"{day}|{c.slot('morning')}"})
    client.post(c.player(1) + "/away", data={"away_start": day, "away_end": day, "note": "Wedding"})
    client.post(
        c.admin + "/sessions",
        data={
            "day": day,
            "slot": c.slot("evening"),
            "start_local": "19:00",
            "duration_hours": "3",
            "status": "locked",
            "note": "hi",
        },
    )
    exported = client.get(c.admin + "/export.json")
    assert exported.status_code == 200
    assert "attachment" in exported.headers["content-disposition"]
    data = exported.json()
    assert data["version"] == 2
    assert c.admin_key not in exported.text
    assert all(t not in exported.text for t in c.player_tokens)
    alice = data["players"][0]
    assert data["slots"][0] == {"label": "Morning", "start": "09:00", "end": "12:00"}
    assert alice["rules"] == [{"weekdays": [4], "weeks": [2], "slots": ["Evening"]}]
    assert alice["overrides"] == [{"day": day, "slot": "Morning", "blocked": True}]
    assert data["players"][1]["away"] == [{"start": day, "end": day, "note": "Wedding"}]

    r = _restore(client, data)
    assert r.status_code == 303
    assert "restored=1" in r.headers["location"]
    new_admin = r.headers["location"].split("?")[0]
    assert new_admin != c.admin
    again = client.get(new_admin + "/export.json").json()
    for key in ("campaign", "slots", "players", "sessions"):
        assert again[key] == data[key]

    # The original campaign is untouched.
    assert client.get(c.admin).status_code == 200


def test_restore_rejects_unknown_slot_names(client):
    payload = {
        "format": "whendoweroll-campaign",
        "version": 2,
        "campaign": {"name": "x", "timezone": "UTC"},
        "slots": [{"label": "Night", "start": "19:00", "end": "23:00"}],
        "players": [{"name": "A", "overrides": [{"day": "2030-01-01", "slot": "Morning", "blocked": True}]}],
    }
    assert _restore(client, payload).status_code == 400
    payload["players"][0]["overrides"][0]["slot"] = "night"
    assert _restore(client, payload).status_code == 303


def test_rejects_junk_and_v1(client):
    assert _restore(client, {"hello": "world"}).status_code == 400
    assert _restore(client, {"format": "whendoweroll-campaign", "version": 1}).status_code == 400
    r = client.post("/import", files={"backup": ("b.json", b"not json", "application/json")})
    assert r.status_code == 400
    bad_tz = {
        "format": "whendoweroll-campaign",
        "version": 2,
        "campaign": {"name": "x", "timezone": "No/Where"},
        "players": [],
    }
    assert _restore(client, bad_tz).status_code == 400


def test_checked_in_sample_backup_restores(client):
    """README points people at this file; keep it importable."""
    from pathlib import Path

    sample = Path(__file__).resolve().parent.parent / "test-campaign-export.json"
    r = client.post(
        "/import",
        files={"backup": ("sample.json", sample.read_bytes(), "application/json")},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    page = client.get(r.headers["location"]).text
    assert "Trouble with the Gazebo" in page
    assert "4 of 5 players responded" in page
