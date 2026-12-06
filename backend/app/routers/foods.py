"""Food catalog: barcode lookup, label photo reading, search."""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlmodel import Session

from .. import crud, nutrition, openfoodfacts
from ..db import get_session
from ..models import FoodItemCreate, FoodItemRead, FoodItemUpdate
from .deps import http_errors

router = APIRouter(prefix="/foods", tags=["foods"])


@router.get("/barcode/{barcode}")
def by_barcode(barcode: str, session: Session = Depends(get_session)):
    """Own catalog first, then Open Food Facts (saved for next time). found=false means: take a label photo."""
    item = crud.get_food_by_barcode(session, barcode)
    if item is None:
        off = openfoodfacts.lookup(crud.normalize_barcode(barcode))
        if off:
            item = crud.upsert_food(session, FoodItemCreate(**off))
    if item is None:
        return {"found": False, "barcode": crud.normalize_barcode(barcode)}
    return {"found": True, "food": FoodItemRead.model_validate(item)}


@router.post("/label")
async def read_label(image: UploadFile = File(...)):
    """Read a nutrition label photo with AI. Returns values for the user to check; nothing is saved yet."""
    data = await image.read()
    if len(data) > 10_000_000:
        raise HTTPException(413, "image too large")
    reading = nutrition.read_label(data, image.content_type or "image/jpeg")
    if reading is None:
        raise HTTPException(502, "label could not be read (AI unavailable or OPENAI_API_KEY missing)")
    return reading


@router.post("", response_model=FoodItemRead)
def save_food(data: FoodItemCreate, session: Session = Depends(get_session)):
    with http_errors():
        return crud.upsert_food(session, data)


@router.get("", response_model=list[FoodItemRead])
def search(q: str = "", session: Session = Depends(get_session)):
    return crud.search_foods(session, q)


@router.patch("/{food_id}", response_model=FoodItemRead)
def update(food_id: int, data: FoodItemUpdate, session: Session = Depends(get_session)):
    with http_errors():
        return crud.update_food(session, food_id, data)


@router.delete("/{food_id}", status_code=204)
def delete(food_id: int, session: Session = Depends(get_session)):
    with http_errors():
        crud.delete_food(session, food_id)
