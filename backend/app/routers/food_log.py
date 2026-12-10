"""What was eaten."""
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session

from .. import crud, nutrition
from ..db import get_session
from ..models import FoodLogCreate, FoodLogFromBarcode, FoodLogRead, FoodLogUpdate
from .deps import http_errors

router = APIRouter(prefix="/food-log", tags=["food log"])


class MealText(BaseModel):
    text: str


@router.get("", response_model=list[FoodLogRead])
def for_day(day: date, session: Session = Depends(get_session)):
    return crud.food_log_for_day(session, day)


@router.post("", response_model=FoodLogRead)
def log(data: FoodLogCreate, session: Session = Depends(get_session)):
    """Manual or AI-estimated entry with explicit macros."""
    with http_errors():
        return crud.log_food(session, data)


@router.post("/barcode", response_model=FoodLogRead)
def log_barcode(data: FoodLogFromBarcode, session: Session = Depends(get_session)):
    with http_errors():
        return crud.log_food_from_barcode(session, data)


@router.post("/estimate", response_model=nutrition.MealEstimate)
def estimate(body: MealText):
    """AI estimate of a typed meal. Not saved: the app posts it to /food-log after the user confirms."""
    est = nutrition.estimate_meal(body.text)
    if est is None:
        raise HTTPException(502, "AI unavailable (OPENAI_API_KEY missing?)")
    return est


@router.patch("/{entry_id}", response_model=FoodLogRead)
def update(entry_id: int, data: FoodLogUpdate, session: Session = Depends(get_session)):
    """Move an entry to another meal and/or change its amount (kcal and macros scale with it)."""
    with http_errors():
        return crud.update_food_log(session, entry_id, data)


@router.delete("/{entry_id}", status_code=204)
def delete(entry_id: int, session: Session = Depends(get_session)):
    with http_errors():
        crud.delete_food_log(session, entry_id)
