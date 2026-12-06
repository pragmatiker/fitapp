"""Strength / calisthenics / CrossFit sessions."""
from datetime import date, timedelta

from fastapi import APIRouter, Depends
from sqlmodel import Session

from .. import crud
from ..db import get_session
from ..models import WorkoutCreate, WorkoutRead
from .deps import http_errors

router = APIRouter(prefix="/workouts", tags=["workouts"])


@router.post("", response_model=WorkoutRead)
def create(data: WorkoutCreate, session: Session = Depends(get_session)):
    """kcal is estimated from MET x body weight x time unless given."""
    with http_errors():
        return crud.create_workout(session, data)


@router.get("", response_model=list[WorkoutRead])
def list_(start: date | None = None, end: date | None = None, session: Session = Depends(get_session)):
    end = end or date.today()
    return crud.list_workouts(session, start or end - timedelta(days=30), end)


@router.delete("/{workout_id}", status_code=204)
def delete(workout_id: int, session: Session = Depends(get_session)):
    with http_errors():
        crud.delete_workout(session, workout_id)
