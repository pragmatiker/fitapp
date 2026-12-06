"""SQLite engine and session handling for the FitApp backend.

The database file defaults to backend/data/fitapp.db and can be overridden with the
FITAPP_DB environment variable (a file path, or ":memory:" for tests).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "fitapp.db"


def make_engine(path: str | os.PathLike | None = None):
    path = str(path or os.environ.get("FITAPP_DB") or DEFAULT_DB)
    if path == ":memory:":
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    else:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()

    return engine


engine = make_engine()


def init_db(bind=None) -> None:
    """Create all tables. Call once at app startup (e.g. in the FastAPI lifespan)."""
    from . import models  # noqa: F401  (registers the tables on SQLModel.metadata)

    SQLModel.metadata.create_all(bind or engine)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: `session: Session = Depends(get_session)`."""
    with Session(engine) as session:
        yield session
