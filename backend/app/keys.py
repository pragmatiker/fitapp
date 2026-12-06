"""The API key to use right now, for the modules that talk to Garmin and OpenAI.

Read from the database on every call (one primary-key lookup), so a key changed in the app
is picked up at once, in every worker process, without a restart.
"""
from __future__ import annotations

import logging
import os

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from . import crud, db

log = logging.getLogger(__name__)


def current(name: str) -> str | None:
    """Key saved in the app, else the environment variable, else None."""
    try:
        with Session(db.engine) as session:
            return crud.resolve_api_key(session, name)[0]
    except SQLAlchemyError as e:  # e.g. tables not created yet: behave as before the app could store keys
        log.warning("could not read the %s key from the database (%s), using the environment", name, type(e).__name__)
        return (os.environ.get(crud.API_KEY_ENV[name]) or "").strip() or None
