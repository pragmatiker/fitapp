"""Daily targets (kcal and the macro split) and the keys for Garmin and OpenAI."""
from fastapi import APIRouter, Depends
from sqlmodel import Session

from .. import crud, garmin
from ..db import get_session
from ..models import ApiKeyStatus, ApiKeyUpdate, GoalsRead, GoalsUpdate
from .deps import http_errors

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=GoalsRead | None)
def get(session: Session = Depends(get_session)):
    """The saved targets, or null when none were set yet."""
    return crud.get_goals(session)


@router.put("", response_model=GoalsRead)
def save(data: GoalsUpdate, session: Session = Depends(get_session)):
    with http_errors():
        return crud.save_goals(session, data)


# Keys are write-only: they can be saved, replaced and removed, but no endpoint returns one.
@router.get("/keys", response_model=dict[str, ApiKeyStatus])
def keys(session: Session = Depends(get_session)):
    """For each service: whether a key is set, where it comes from, and its last four characters."""
    return {name: crud.api_key_status(session, name) for name in crud.API_KEY_ENV}


def _changed(name: str, status: ApiKeyStatus) -> ApiKeyStatus:
    if name == "garmin":
        garmin.reset_api()
        status.connected = garmin.get_api() is not None if status.is_set else None
    return status


@router.put("/keys/{name}", response_model=ApiKeyStatus)
def save_key(name: str, data: ApiKeyUpdate, session: Session = Depends(get_session)):
    """Save a key in the app. A Garmin key is tried at once (`connected`); it is kept either way."""
    with http_errors():
        return _changed(name, crud.save_api_key(session, name, data.value))


@router.delete("/keys/{name}", response_model=ApiKeyStatus)
def delete_key(name: str, session: Session = Depends(get_session)):
    """Remove the key saved in the app, which puts the one from the environment back in use."""
    with http_errors():
        return _changed(name, crud.delete_api_key(session, name))
