"""Exercise library and per-exercise progression."""
from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from .. import crud
from ..db import get_session
from ..models import ExerciseRead, ExerciseUpdate
from .deps import http_errors

router = APIRouter(prefix="/exercises", tags=["exercises"])


@router.get("", response_model=list[ExerciseRead])
def search(q: str = "", limit: int = Query(default=500, ge=1, le=1000), session: Session = Depends(get_session)):
    """Autocomplete for the exercise field: names containing q, spelling variants folded together."""
    return crud.search_exercises(session, q, limit)


@router.get("/{exercise_id}/progress")
def progress(exercise_id: int, days: int | None = Query(default=None, ge=1), session: Session = Depends(get_session)):
    """Sessions, records (estimated 1RM, rep maxima, reps by weight, longest hold), monthly totals and the last session."""
    with http_errors():
        return crud.exercise_progress(session, exercise_id, days)


@router.patch("/{exercise_id}", response_model=ExerciseRead)
def update(exercise_id: int, data: ExerciseUpdate, session: Session = Depends(get_session)):
    """Rename an exercise or change what counts as progress."""
    with http_errors():
        return crud.update_exercise(session, exercise_id, data)
