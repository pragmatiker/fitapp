"""Body data: tape measurements (entered by hand) and body composition (from a Garmin scale)."""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from .. import crud, garmin
from ..db import get_session
from ..garmin_cache import load_days
from ..models import BodyMeasurementRead, BodyMeasurementSave
from .deps import http_errors

router = APIRouter(tags=["body"])


@router.get("/measurements", response_model=list[BodyMeasurementRead])
def measurements(session: Session = Depends(get_session)):
    """Every day with a measurement, newest first."""
    return crud.list_measurements(session)


@router.get("/measurements/summary")
def measurement_summary(session: Session = Depends(get_session)):
    """Last value and change to the one before, per site."""
    return crud.measurement_summary(session)


@router.post("/measurements", response_model=BodyMeasurementRead | None)
def save_measurement(data: BodyMeasurementSave, session: Session = Depends(get_session)):
    """Save the sites sent for a day; a site sent as null is cleared. Null in the answer: nothing left that day."""
    with http_errors():
        return crud.save_measurement(session, data)


@router.get("/body-composition")
def body_composition(days: int = Query(28, ge=1, le=365), session: Session = Depends(get_session)):
    """Body fat, muscle mass and body water from the Garmin scale for days that have them (empty without such a scale)."""
    load_days(session, garmin.fetch_days if garmin.get_api() else None, days=days)
    end = date.today()
    return [{"date": r.day, "body_fat_pct": r.body_fat_pct, "muscle_mass_kg": r.muscle_mass_kg,
             "body_water_pct": r.body_water_pct}
            for r in crud.body_composition(session, end - timedelta(days=days - 1), end)]
