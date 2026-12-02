"""v1 schema reset and last-used tracking."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.db import drop_v1_schema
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
    assert drop_v1_schema(eng) is True
    assert inspect(eng).get_table_names() == []


def test_leaves_current_tables_alone(engine):
    assert drop_v1_schema(engine) is False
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
