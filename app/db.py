"""Database engine + session helpers.

One file-backed SQLite database, one engine, short-lived sessions per request.
Point ``WHENDOWEROLL_DB_URL`` at Postgres if this ever needs multiple workers.
"""

import logging
import os
from collections.abc import Iterator

from sqlalchemy import inspect, text
from sqlmodel import Session, SQLModel, create_engine

logger = logging.getLogger(__name__)

DATABASE_URL = os.environ.get(
    "WHENDOWEROLL_DB_URL",
    "sqlite:///./whendoweroll.sqlite3",
)

# check_same_thread=False is required because FastAPI may run handlers in a
# threadpool; SQLite would otherwise reject reuse across threads.
engine = create_engine(
    DATABASE_URL,
    echo=False,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
)

# Every table either layout might have, children first so drops respect foreign keys.
_RESETTABLE_TABLES = (
    "occurrence_opt_out",
    "availability",
    "slot",
    "cell_override",
    "block_rule",
    "game_session",
    "day_slot",
    "player",
    "campaign",
)


def _outdated_layout(eng) -> str | None:
    """Name the old layout this database still has, if any.

    - ``v1``: the slot/consensus model (``slot`` table or ``campaign.admin_secret_hash``).
    - ``v2 draft``: pre-release v2 from before times of day became per-campaign rows
      (``cell_override`` / ``game_session`` have ``slot`` instead of ``slot_id``).
    """
    insp = inspect(eng)
    tables = set(insp.get_table_names())

    def cols(table: str) -> set[str]:
        return {c["name"] for c in insp.get_columns(table)} if table in tables else set()

    if "slot" in tables or "admin_secret_hash" in cols("campaign"):
        return "v1"
    if any("slot" in cols(t) and "slot_id" not in cols(t) for t in ("cell_override", "game_session")):
        return "v2 draft"
    return None


def drop_outdated_schema(eng) -> bool:
    """Drop all app tables if the database has a layout v2 can't use. Returns True if it did.

    Neither old layout is migrated: v1 data was intentionally dropped for v2, and the
    v2 draft layout only ever existed in pre-release builds.
    """
    layout = _outdated_layout(eng)
    if layout is None:
        return False
    tables = set(inspect(eng).get_table_names())
    with eng.begin() as conn:
        for table in _RESETTABLE_TABLES:
            if table in tables:
                conn.execute(text(f'DROP TABLE "{table}"'))
    logger.warning("Dropped %s schema tables; their data is not carried over.", layout)
    return True


def init_db() -> None:
    # Importing models registers them on SQLModel.metadata before create_all.
    from app import models  # noqa: F401

    drop_outdated_schema(engine)
    SQLModel.metadata.create_all(engine)


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
