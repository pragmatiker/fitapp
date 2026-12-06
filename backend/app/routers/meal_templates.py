"""Meal templates: a saved group of foods that is logged in one step."""
from fastapi import APIRouter, Depends
from sqlmodel import Session

from .. import crud
from ..db import get_session
from ..models import FoodLogRead, MealTemplateFromDay, MealTemplateLog, MealTemplateRead, MealTemplateUpdate
from .deps import http_errors

router = APIRouter(prefix="/meal-templates", tags=["meal templates"])


@router.get("", response_model=list[MealTemplateRead])
def all_templates(session: Session = Depends(get_session)):
    return crud.list_meal_templates(session)


@router.post("", response_model=MealTemplateRead)
def create(data: MealTemplateFromDay, session: Session = Depends(get_session)):
    """Save the entries of one meal of a day as a template."""
    with http_errors():
        return crud.create_meal_template(session, data)


@router.patch("/{template_id}", response_model=MealTemplateRead)
def rename(template_id: int, data: MealTemplateUpdate, session: Session = Depends(get_session)):
    with http_errors():
        return crud.rename_meal_template(session, template_id, data.name)


@router.delete("/{template_id}", status_code=204)
def delete(template_id: int, session: Session = Depends(get_session)):
    with http_errors():
        crud.delete_meal_template(session, template_id)


@router.post("/{template_id}/log", response_model=list[FoodLogRead])
def log(template_id: int, data: MealTemplateLog, session: Session = Depends(get_session)):
    """Add every food of the template to the day as its own food log entry."""
    with http_errors():
        return crud.log_meal_template(session, template_id, data)
