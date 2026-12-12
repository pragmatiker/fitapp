"""AI helpers: estimate a typed meal, and read a nutrition label photo.

Uses OpenAI. The key is the one saved in the app, else OPENAI_API_KEY (see keys.py).
"""
from __future__ import annotations

import base64
import logging
import os
import re
from typing import Literal

from pydantic import BaseModel, Field

from . import keys

log = logging.getLogger(__name__)
MODEL = os.getenv("FITAPP_AI_MODEL", "gpt-4o-mini")
# FITAPP_REFERENCE_VALUES=0 leaves the reference table out of the meal prompt, to see what the model knows by itself.
REFERENCE_VALUES = os.getenv("FITAPP_REFERENCE_VALUES", "1").strip().lower() not in ("0", "false", "off", "no")

_client: tuple[str | None, object] | None = None  # (key it was built with, client)


def _openai():
    """OpenAI client for the current key; rebuilt when the key was changed in the app."""
    global _client
    key = keys.current("openai")
    if _client is None or _client[0] != key:
        from openai import OpenAI
        _client = (key, OpenAI(api_key=key))  # raises without a key; the callers turn that into None
    return _client[1]


class MealItem(BaseModel):
    name: str = Field(description="Ingredient, in the user's language")
    # Amount and unit are asked for separately and multiplied in code. With a single "grams" field the model
    # copied counts into it: "Ein Brötchen" came back as 1 g.
    amount: float = Field(description="The number the user wrote for this ingredient: 300 for '300g', 2 for "
                                      "'2 Eier', 1 for 'ein/eine/a'; 1 if none")
    unit: Literal["g", "ml", "piece", "tbsp", "tsp", "portion"] = Field(
        description="What the amount counts. 'g' or 'ml' only if the user wrote a weight or volume; a counted food "
                    "(Brötchen, Ei, Scheibe, Apfel, Glas, Dose) is 'piece'; no amount at all is 'portion'")
    grams_per_unit: float = Field(description="Realistic weight in grams of ONE such unit; 1 for 'g'")
    # Decided before the numbers, so the values that follow can be matched to it: the model wrote "ist roh" in the
    # note and still used the cooked values for "200g Hähnchenbrust roh".
    state: Literal["raw", "cooked", "as_is"] = Field(
        description="State of the food the weight refers to. 'raw' if the user wrote roh/raw or gave no state for "
                    "meat, fish, rice, pasta, vegetables; 'cooked' only if the user wrote gekocht/gebraten/cooked/"
                    "gegart; 'as_is' for foods that are eaten as they are (bread, honey, oil, dairy, fruit)")
    kcal_100g: float = Field(description="Typical food-table value per 100 g for exactly this state")
    protein_100g: float
    carbs_100g: float
    fat_100g: float

    @property
    def grams(self) -> float:
        if self.unit == "ml":   # grams_per_unit is a density here; anything outside food range is a slip, treat as water
            return self.amount * (self.grams_per_unit if 0.5 <= self.grams_per_unit <= 1.5 else 1)
        if self.unit != "g":
            return self.amount * self.grams_per_unit
        # A stated weight is used as written. The model sometimes puts it into grams_per_unit with amount 1
        # ("300g Gemüse (...)" came back as 1 x 300), so take it from there in that case.
        return self.grams_per_unit if self.amount <= 1 < self.grams_per_unit else self.amount


class MealBreakdown(BaseModel):
    """What the AI returns: ingredients with per-100g table values. No totals, those are computed in code."""
    name: str = Field(description="Short name of the meal")
    items: list[MealItem]
    note: str = Field(description="One sentence on the assumptions made (raw/cooked, portion sizes)")


class MealItemEstimate(BaseModel):
    name: str
    grams: float
    kcal: int
    protein_g: float
    carbs_g: float
    fat_g: float


class MealEstimate(BaseModel):
    name: str
    grams: int
    kcal: int
    protein_g: int
    carbs_g: int
    fat_g: int
    note: str
    items: list[MealItemEstimate] = []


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


_REFERENCE_VALUES_TEXT = (
    "- Reference values per 100 g (kcal, protein, carbs, fat); use exactly these for these foods and states:\n"
    "  Hähnchenbrust raw 110, 23, 0, 1.5; cooked 165, 31, 0, 3.6.\n"
    "  Reis (weiß) raw 350, 7, 77, 0.6; cooked 130, 2.7, 28, 0.3.\n"
    "  Nudeln raw 355, 12.5, 72, 1.5; cooked 150, 5.5, 30, 1.\n"
    "  Kartoffeln raw 70, 2, 15, 0.1; cooked 77, 2, 17, 0.1.\n"
)

MEAL_PROMPT = (
    "You are a precise nutritionist. Split the described meal into its ingredients. For each ingredient give the "
    "amount, its unit, the weight of one unit in grams, and typical food-composition-table values per 100 g "
    "(kcal, protein, carbs, fat). Do NOT compute totals or multiply amount by weight.\n"
    "Rules, so that the same text always gives the same answer:\n"
    "- A weight the user states is used exactly, never changed: amount as written, unit 'g', grams_per_unit 1.\n"
    "- A number without a weight unit is a COUNT, never grams: 'Ein Brötchen' is amount 1, unit 'piece', "
    "grams_per_unit 60; '2 Eier' is amount 2, unit 'piece', grams_per_unit 60; '1 Scheibe Käse' is amount 1, "
    "unit 'piece', grams_per_unit 25. Use the typical weight of one piece of that food.\n"
    "- ml: grams_per_unit is the density (1 for water, milk, juice; 0.92 for oil).\n"
    "- A stated weight refers to the food as described: 'gekocht'/'cooked' means cooked weight and cooked values. "
    "Without such a word, meat, fish, rice, pasta and vegetables are raw weight with raw values. Set 'state' first and "
    "then use the per 100 g values of that state.\n"
    "- A group with one weight, e.g. '300g Gemüse (Tomate, Zucchini)', is ONE item with the average values of the "
    "mix: amount 300, unit 'g', grams_per_unit 1.\n"
    "- Spoons: unit 'tbsp' (EL) with grams_per_unit 12 for oil or butter and 15 for other foods; unit 'tsp' (TL) "
    "with 4 for oil and 5 for other foods.\n"
    "- Without any amount: amount 1, unit 'portion', grams_per_unit = one standard adult portion; say so in the note.\n"
    "- Do not add ingredients the user did not mention.\n"
    "The user may write German. Answer names and note in the user's language."
)
if REFERENCE_VALUES:   # the table goes right after the raw/cooked rule, where the model reads it with the state
    MEAL_PROMPT = MEAL_PROMPT.replace("then use the per 100 g values of that state.\n", "then use the per 100 g values of that state.\n" + _REFERENCE_VALUES_TEXT, 1)


def totals(b: MealBreakdown) -> MealEstimate:
    """Sum grams x per-100g values in code: language models are unreliable at arithmetic."""
    items = [MealItemEstimate(name=i.name, grams=round(i.grams, 1), kcal=round(i.grams * i.kcal_100g / 100),
                              protein_g=round(i.grams * i.protein_100g / 100, 1),
                              carbs_g=round(i.grams * i.carbs_100g / 100, 1),
                              fat_g=round(i.grams * i.fat_100g / 100, 1)) for i in b.items if i.grams > 0]
    return MealEstimate(name=b.name, note=b.note, items=items, grams=round(sum(i.grams for i in items)),
                        kcal=sum(i.kcal for i in items), protein_g=round(sum(i.protein_g for i in items)),
                        carbs_g=round(sum(i.carbs_g for i in items)), fat_g=round(sum(i.fat_g for i in items)))


def _ask_breakdown(text: str) -> MealBreakdown:
    kwargs = dict(model=MODEL, response_format=MealBreakdown,
                  messages=[{"role": "system", "content": MEAL_PROMPT}, {"role": "user", "content": text}])
    try:
        # temperature 0 + fixed seed: as repeatable as the API allows
        r = _openai().beta.chat.completions.parse(**kwargs, temperature=0, seed=1)
    except Exception as e:
        if getattr(e, "status_code", None) != 400:
            raise
        r = _openai().beta.chat.completions.parse(**kwargs)  # models that reject temperature/seed
    return r.choices[0].message.parsed


_STATED_G = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(?:g|gr|gramm?)\b", re.I)


def _with_stated_weight(text: str, b: MealBreakdown) -> MealBreakdown:
    """One ingredient and one weight in grams in the text ("10g Olivenöl"): the weight is the user's, not the model's.

    The model got "10g Olivenöl" wrong as 92 g (unit/density fields mixed up), and the prompt rules alone do not
    prevent that. With several ingredients the weights cannot be matched safely, so those are left to the model.
    """
    stated = _STATED_G.findall(text)
    if len(b.items) == 1 and len(stated) == 1:
        b.items[0].amount, b.items[0].unit, b.items[0].grams_per_unit = float(stated[0].replace(",", ".")), "g", 1
    return b


_meal_cache: dict[str, MealEstimate] = {}


def estimate_meal(text: str) -> MealEstimate | None:
    """Estimate a typed meal. The same text (ignoring case and spacing) gives the same result until restart."""
    key = " ".join(text.lower().split())
    if key in _meal_cache:
        return _meal_cache[key]
    try:
        breakdown = _ask_breakdown(text)
        log.info("meal breakdown for %r (model %s, reference values %s): %s", text, MODEL,
                 "on" if REFERENCE_VALUES else "off", [(i.name, i.amount, i.unit, i.grams_per_unit, i.state, i.kcal_100g, i.protein_100g, i.carbs_100g, i.fat_100g) for i in breakdown.items])
        est = totals(_with_stated_weight(text, breakdown))
    except Exception as e:
        log.warning("meal estimate failed: %s", e)
        return None
    if not est.items:
        return None
    if len(_meal_cache) >= 500:
        _meal_cache.clear()
    _meal_cache[key] = est
    return est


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
