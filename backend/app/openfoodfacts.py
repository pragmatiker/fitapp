"""Barcode lookup in Open Food Facts (free, no key)."""
from __future__ import annotations

import requests

URL = "https://world.openfoodfacts.org/api/v2/product/{code}.json"
FIELDS = "product_name,product_name_de,brands,nutriments,serving_quantity"
HEADERS = {"User-Agent": "FitApp/0.1 (personal use)"}


def _num(v):
    try:
        f = float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
    return f if f is not None and 0 <= f < 10_000 else None  # crowd-sourced data: drop negative / absurd / NaN


def lookup(barcode: str) -> dict | None:
    """Per-100g values for a barcode in FoodItemCreate shape, or None if unknown or incomplete."""
    try:
        data = requests.get(URL.format(code=barcode), params={"fields": FIELDS}, headers=HEADERS, timeout=8).json()
    except Exception:
        return None
    if data.get("status") != 1:
        return None
    p = data.get("product") or {}
    n = p.get("nutriments") or {}
    kcal = _num(n.get("energy-kcal_100g"))
    if kcal is None and _num(n.get("energy_100g")) is not None:
        kcal = round(_num(n["energy_100g"]) / 4.184, 1)  # kJ -> kcal
    if kcal is None:
        return None
    serving = _num(p.get("serving_quantity"))
    return {
        "barcode": barcode,
        "name": (p.get("product_name_de") or p.get("product_name") or "").strip() or "Unbekanntes Produkt",
        "brand": (p.get("brands") or "").split(",")[0].strip() or None,
        "kcal_100g": kcal,
        "protein_100g": _num(n.get("proteins_100g")) or 0,
        "carbs_100g": _num(n.get("carbohydrates_100g")) or 0,
        "fat_100g": _num(n.get("fat_100g")) or 0,
        "sugar_100g": _num(n.get("sugars_100g")),
        "sat_fat_100g": _num(n.get("saturated-fat_100g")),
        "fiber_100g": _num(n.get("fiber_100g")),
        "salt_100g": _num(n.get("salt_100g")),
        "serving_g": serving if serving and serving > 0 else None,
        "source": "import",
    }
