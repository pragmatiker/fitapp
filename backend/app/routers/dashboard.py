"""Day summary, trends, Garmin activities and profile."""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from .. import crud, garmin
from ..db import get_session
from ..garmin_cache import fetched_at_utc, load_days
from ..models import FoodLogRead, WorkoutRead

router = APIRouter(tags=["dashboard"])


@router.get("/health")
def health(session: Session = Depends(get_session)):
    """Liveness check for deploy scripts: 200 when the app runs and the database answers."""
    crud.ping(session)
    return {"status": "ok"}


def _fetcher():
    return garmin.fetch_days if garmin.get_api() else None


@router.get("/summary")
def summary(day: date = Query(default_factory=date.today, alias="date"), refresh: bool = False,
            session: Session = Depends(get_session)):
    """One day. refresh=true asks Garmin now instead of waiting for the next regular update."""
    days = min(max((date.today() - day).days + 1, 2), 365)
    rows = load_days(session, _fetcher(), days=days, force=refresh)
    s = crud.day_summaries(session, day, day)[0]
    garmin_row = next((r for r in rows if r.day == day), None)
    return {
        "date": day,
        "intake": {"kcal": s.kcal_in, "protein_g": s.protein_g, "carbs_g": s.carbs_g, "fat_g": s.fat_g},
        "burned": {
            "total": None if s.kcal_garmin is None else s.kcal_garmin + s.kcal_strength,
            "garmin_total": s.kcal_garmin,
            "garmin_active": garmin_row.kcal_active if garmin_row else None,
            "strength": s.kcal_strength,
        },
        "balance": s.balance,
        "goals": crud.get_goals(session),
        "steps": s.steps,
        "weight_kg": s.weight_kg or crud.latest_weight(session),
        "food": [FoodLogRead.model_validate(f) for f in crud.food_log_for_day(session, day)],
        "workouts": [WorkoutRead.model_validate(w) for w in crud.list_workouts(session, day, day)],
        "activities": (garmin_row.activities if garmin_row else None) or [],
        "garmin_synced_at": fetched_at_utc(garmin_row) if garmin_row else None,
    }


@router.get("/trends")
def trends(days: int = Query(30, ge=1, le=365), session: Session = Depends(get_session)):
    load_days(session, _fetcher(), days=days)
    end = date.today()
    rows = crud.day_summaries(session, end - timedelta(days=days - 1), end)
    return [{
        "date": r.day,
        "intake_kcal": r.kcal_in or None,
        "burned_kcal": None if r.kcal_garmin is None else r.kcal_garmin + r.kcal_strength,
        "steps": r.steps,
        "weight_kg": r.weight_kg,
        "balance": r.balance,
    } for r in rows]


@router.get("/outlook")
def outlook(days: int = Query(28, ge=14, le=365), session: Session = Depends(get_session)):
    """Target weight outlook: expected change from the logged balance vs. the trend of the weigh-ins."""
    load_days(session, _fetcher(), days=days + 1)
    return crud.weight_outlook(session, date.today(), days)


@router.get("/garmin/activities")
def activities(days: int = Query(7, ge=1, le=90), session: Session = Depends(get_session)):
    """Activities of the last days, from the same cache as the daily values."""
    return [a for r in load_days(session, _fetcher(), days=days) for a in r.activities or []]


@router.get("/garmin/check")
def garmin_check(days: int = Query(7, ge=1, le=90)):
    """Status and structure (no values) of the Garmin activity, profile and fitness age responses."""
    end = date.today()
    return garmin.check((end - timedelta(days=days - 1)).isoformat(), end.isoformat())


@router.get("/profile")
def profile(session: Session = Depends(get_session)):
    return {**garmin.fetch_profile(), "weight_kg": crud.latest_weight(session),
            "garmin_connected": garmin.get_api() is not None}
