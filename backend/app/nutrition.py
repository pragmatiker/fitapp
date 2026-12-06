"""AI helpers: estimate a typed meal, and read a nutrition label photo.

Uses OpenAI (OPENAI_API_KEY), as in the original prototype.
"""
from __future__ import annotations

import base64
import logging
import os

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)
MODEL = os.getenv("FITAPP_AI_MODEL", "gpt-4o-mini")

_client = None


def _openai():
    global _client
    if _client is None:
        from openai import OpenAI
        _client = OpenAI()
    return _client


class MealEstimate(BaseModel):
    name: str = Field(description="Short name of the meal")
    kcal: int = Field(description="Total calories in kcal")
    protein_g: int
    carbs_g: int
    fat_g: int
    note: str = Field(description="One-sentence explanation of the estimate")


class LabelReading(BaseModel):
    name: str = Field(description="Product name, as printed, or a short description")
    brand: str | None = None
    # None = not readable on the photo. The app leaves the field empty for the user instead of showing a guess.
    kcal_100g: float | None = Field(None, description="Energy per 100 g (or 100 ml) in kcal")
    protein_100g: float | None = None
    carbs_100g: float | None = None
    sugar_100g: float | None = None
    fat_100g: float | None = None
    sat_fat_100g: float | None = None
    fiber_100g: float | None = None
    salt_100g: float | None = None
    serving_g: float | None = Field(None, description="Serving or package size in grams, if printed")
    confidence: float = Field(description="0 to 1, how clearly the label could be read")


def estimate_meal(text: str) -> MealEstimate | None:
    try:
        r = _openai().beta.chat.completions.parse(
            model=MODEL,
            messages=[
                {"role": "system", "content": "You are a precise nutritionist. Estimate realistic portion sizes and "
                 "compute calories, protein, carbs and fat for the described meal. The user may write German. "
                 "Answer the name and note in the user's language."},
                {"role": "user", "content": text},
            ],
            response_format=MealEstimate,
        )
        return r.choices[0].message.parsed
    except Exception as e:
        log.warning("meal estimate failed: %s", e)
        return None


def read_label(image: bytes, mime: str = "image/jpeg") -> LabelReading | None:
    """Extract per-100g values from a photo of a nutrition facts label."""
    b64 = base64.b64encode(image).decode()
    try:
        r = _openai().beta.chat.completions.parse(
            model=MODEL,
            messages=[
                {"role": "system", "content": "Read the nutrition label in the photo. Return values per 100 g "
                 "(or 100 ml). If only per-serving values are printed, convert using the serving size. "
                 "kJ must be converted to kcal (divide by 4.184) only if no kcal value is printed. "
                 "Decimal commas (German labels: 3,5 g) are decimal points. "
                 "Do not guess values that are not visible: return null for them and lower the confidence. "
                 "If the photo shows no nutrition label at all, return null for all values and confidence 0."},
                {"role": "user", "content": [
                    {"type": "text", "text": "Nutrition label:"},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ]},
            ],
            response_format=LabelReading,
        )
        return r.choices[0].message.parsed
    except Exception as e:
        log.warning("label reading failed: %s", e)
        return None
