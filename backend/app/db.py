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
    """Create all tables and add columns that are new since the DB file was made. Call once at app startup (e.g. in the FastAPI lifespan)."""
    from . import models  # noqa: F401  (registers the tables on SQLModel.metadata)

    bind = bind or engine
    SQLModel.metadata.create_all(bind)
    _add_missing_columns(bind)
    _merge_butt_into_hip(bind)
    from . import crud
    with Session(bind) as session:
        crud.migrate_legacy_workout_sets(session)
        crud.rekey_exercises(session)


# Columns added after the first release: (table, column, SQL type and default).
# create_all() never alters an existing table, so these are added by hand on startup.
ADDED_COLUMNS = [
    ("workout", "recorded_on_watch", "BOOLEAN NOT NULL DEFAULT 0"),
    ("settings", "target_weight_kg", "FLOAT"),
    ("garmin_daily", "activities", "JSON"),
    ("garmin_daily", "body_fat_pct", "FLOAT"),
    ("garmin_daily", "muscle_mass_kg", "FLOAT"),
    ("garmin_daily", "body_water_pct", "FLOAT"),
    ("garmin_daily", "resting_hr", "INTEGER"),
    ("garmin_daily", "sleep_s", "INTEGER"),
    ("garmin_daily", "sleep_deep_s", "INTEGER"),
    ("garmin_daily", "sleep_rem_s", "INTEGER"),
    ("garmin_daily", "hrv_ms", "INTEGER"),
    ("garmin_daily", "hrv_status", "VARCHAR"),
    ("garmin_daily", "recovery_ok", "BOOLEAN NOT NULL DEFAULT 0"),
    ("body_measurement", "thigh_cm", "FLOAT"),
    ("workout_exercise", "exercise_id", "INTEGER REFERENCES exercise(id)"),
]


def _add_missing_columns(bind) -> None:
    with bind.begin() as conn:
        for table, column, ddl in ADDED_COLUMNS:
            existing = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
            if column not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _merge_butt_into_hip(bind) -> None:
    """Hips and butt became one measurement (hips at the widest point). Keep old butt values where there is no hip value.

    The butt_cm column stays in old databases (SQLite cannot drop it cheaply) but is no longer used.
    """
    with bind.begin() as conn:
        if "butt_cm" in {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(body_measurement)")}:
            conn.exec_driver_sql("UPDATE body_measurement SET hip_cm = butt_cm WHERE hip_cm IS NULL AND butt_cm IS NOT NULL")
            conn.exec_driver_sql("UPDATE body_measurement SET butt_cm = NULL")


def get_session() -> Iterator[Session]:
    """FastAPI dependency: `session: Session = Depends(get_session)`."""
    with Session(engine) as session:
        yield session
