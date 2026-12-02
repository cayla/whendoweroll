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

# Tables from the v1 slot/consensus model. v2 does not migrate v1 data.
_V1_TABLES = ("occurrence_opt_out", "availability", "slot", "player", "campaign")


def drop_v1_schema(eng) -> bool:
    """Drop v1 tables if this database still has the v1 layout.

    Detected by the v1-only ``slot`` table or the v1 ``campaign.admin_secret_hash``
    column. Returns True when anything was dropped.
    """
    insp = inspect(eng)
    tables = set(insp.get_table_names())
    is_v1 = "slot" in tables
    if not is_v1 and "campaign" in tables:
        is_v1 = "admin_secret_hash" in {c["name"] for c in insp.get_columns("campaign")}
    if not is_v1:
        return False
    with eng.begin() as conn:
        for table in _V1_TABLES:
            if table in tables:
                conn.execute(text(f'DROP TABLE "{table}"'))
    logger.warning("Dropped v1 schema tables; v1 campaigns are not carried into v2.")
    return True


def init_db() -> None:
    # Importing models registers them on SQLModel.metadata before create_all.
    from app import models  # noqa: F401

    drop_v1_schema(engine)
    SQLModel.metadata.create_all(engine)


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
