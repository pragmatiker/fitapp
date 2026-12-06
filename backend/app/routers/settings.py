"""Daily targets: kcal and the macro split."""
from fastapi import APIRouter, Depends
from sqlmodel import Session

from .. import crud
from ..db import get_session
from ..models import GoalsRead, GoalsUpdate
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
