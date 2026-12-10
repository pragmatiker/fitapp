"""AI coach: analysis with wording, and applying a proposed target."""
from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlmodel import Session

from .. import coach, crud
from ..db import get_session
from ..garmin_cache import load_days
from ..models import GoalsRead, GoalsUpdate
from .dashboard import _fetcher
from .deps import http_errors

router = APIRouter(prefix="/coach", tags=["coach"])


class ApplyTarget(BaseModel):
    kcal_target: int = Field(ge=coach.TARGET_MIN, le=coach.TARGET_MAX)


@router.get("")
def get(session: Session = Depends(get_session)):
    """Numbers from the last weeks plus a short text. The text is from the model, or from templates (ai=false)."""
    load_days(session, _fetcher(), days=coach.WINDOW_DAYS + 1)
    facts = coach.analyze(session, date.today())
    text = coach.phrase(facts) if facts["status"] != "not_enough_data" else None
    return {"facts": facts, "ai": text is not None, "text": text or coach.fallback_text(facts)}


@router.post("/apply", response_model=GoalsRead)
def apply(data: ApplyTarget, session: Session = Depends(get_session)):
    """Set the daily kcal target; the macro split and the target weight stay as they are."""
    goals = crud.get_goals(session)
    with http_errors():
        if goals is None:
            raise ValueError("set your targets in Settings first")
        return crud.save_goals(session, GoalsUpdate(
            kcal_target=data.kcal_target, protein_pct=goals.protein_pct, carbs_pct=goals.carbs_pct,
            fat_pct=goals.fat_pct, target_weight_kg=goals.target_weight_kg))
