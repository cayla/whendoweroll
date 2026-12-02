"""v1 schema reset and last-used tracking."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.db import drop_outdated_schema, init_db
from app.deps import touch
from app.models import Campaign
from tests.helpers import create_campaign_via_form


def _engine():
    return create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)


def test_drops_v1_tables():
    eng = _engine()
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE campaign (id INTEGER PRIMARY KEY, admin_secret_hash TEXT)"))
        conn.execute(text("CREATE TABLE slot (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE availability (id INTEGER PRIMARY KEY)"))
    assert drop_outdated_schema(eng) is True
    assert inspect(eng).get_table_names() == []


def test_drops_v2_draft_tables_and_recreates(monkeypatch):
    """Pre-release v2 databases had a ``slot`` column instead of ``slot_id`` (the reported 500)."""
    from app import db as db_module

    eng = _engine()
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE campaign (id INTEGER PRIMARY KEY, admin_key TEXT)"))
        conn.execute(text("CREATE TABLE player (id INTEGER PRIMARY KEY, campaign_id INTEGER)"))
        conn.execute(text("CREATE TABLE block_rule (id INTEGER PRIMARY KEY, player_id INTEGER, slots TEXT)"))
        conn.execute(text("CREATE TABLE cell_override (id INTEGER PRIMARY KEY, player_id INTEGER, slot TEXT)"))
        conn.execute(text("CREATE TABLE game_session (id INTEGER PRIMARY KEY, campaign_id INTEGER, slot TEXT)"))
    monkeypatch.setattr(db_module, "engine", eng)
    init_db()
    insp = inspect(eng)
    assert "slot_id" in {c["name"] for c in insp.get_columns("cell_override")}
    assert "slot_id" in {c["name"] for c in insp.get_columns("game_session")}
    assert "day_slot" in insp.get_table_names()


def test_leaves_current_tables_alone(engine):
    assert drop_outdated_schema(engine) is False
    assert "day_slot" in inspect(engine).get_table_names()


def test_touch_is_throttled():
    c = Campaign(public_id="x", admin_key="y", name="n", timezone="UTC")
    assert touch(c) is True
    first = c.last_used_at
    assert touch(c) is False
    assert c.last_used_at == first
    c.last_used_at = datetime.now(UTC) - timedelta(hours=2)
    assert touch(c) is True


def test_player_visit_sets_last_seen(client):
    c = create_campaign_via_form(client)
    assert "seen never" in client.get(c.admin).text
    client.get(c.player(0))
    assert "seen within the hour" in client.get(c.admin).text
