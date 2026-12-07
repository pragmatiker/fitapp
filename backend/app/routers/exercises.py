"""Exercise library and per-exercise progression."""
from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from .. import crud
from ..db import get_session
from ..models import ExerciseMerge, ExerciseRead, ExerciseUpdate
from .deps import http_errors

router = APIRouter(prefix="/exercises", tags=["exercises"])


@router.get("", response_model=list[ExerciseRead])
def search(q: str = "", limit: int = Query(default=500, ge=1, le=1000), session: Session = Depends(get_session)):
    """Autocomplete for the exercise field: names containing q, spelling variants folded together."""
    return crud.search_exercises(session, q, limit)


@router.get("/overview")
def overview(session: Session = Depends(get_session)):
    """Every exercise that was logged: last session, best value and trend, newest first."""
    return crud.exercise_overview(session)


@router.get("/resolve", response_model=ExerciseRead | None)
def resolve(name: str, session: Session = Depends(get_session)):
    """The exercise a typed name stands for (spelling variants, abbreviations and aliases), or null."""
    return crud.resolve_exercise(session, name)


@router.post("/{exercise_id}/merge", response_model=ExerciseRead)
def merge(exercise_id: int, data: ExerciseMerge, session: Session = Depends(get_session)):
    """Fold this exercise into another one; its workouts move over and its name becomes an alias."""
    with http_errors():
        return crud.merge_exercises(session, exercise_id, data.into_id)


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
