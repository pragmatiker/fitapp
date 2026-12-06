"""Garmin Connect data access, ported from the original getGarminData.py.

Uses the `garmin_personal_api` package and the GARMIN_PERSONAL_API_KEY it resolves.
fetch_day() has the shape garmin_cache.load_days() expects.
"""
from __future__ import annotations

import json
import logging
from datetime import date
from functools import lru_cache
from typing import Any, Callable

log = logging.getLogger(__name__)

try:
    from garmin_personal_api import (
        GarminPersonalApiClient,
        PersonalApiAuthenticator,
        resolve_api_key,
    )
except ImportError:  # lets the rest of the app run without Garmin installed
    GarminPersonalApiClient = None  # type: ignore[assignment]


def safe_api_call(api_method: Callable, *args, **kwargs) -> tuple[bool, Any]:
    try:
        return True, api_method(*args, **kwargs)
    except Exception as e:  # HTTPError and friends
        status = getattr(getattr(e, "response", None), "status_code", None)
        return False, {"http_status": status, "message": str(e)}


@lru_cache(maxsize=1)
def get_api():
    """Authenticate once per process. Returns None if Garmin is not configured."""
    if GarminPersonalApiClient is None:
        log.warning("garmin_personal_api not installed, Garmin data disabled")
        return None
    try:
        api_key = resolve_api_key()
        with PersonalApiAuthenticator() as authenticator:
            token_info = authenticator.obtain_token(api_key)
        return GarminPersonalApiClient(token_info.access_token)
    except Exception as e:
        log.warning("Garmin login failed: %s", e)
        return None


def reset_api() -> None:
    """Drop the cached client, e.g. after the token expired."""
    get_api.cache_clear()


def _first(data: Any) -> dict:
    if isinstance(data, list):
        return data[0] if data and isinstance(data[0], dict) else {}
    if isinstance(data, dict) and "data" in data:
        return _first(data["data"])
    return data if isinstance(data, dict) else {}


def _kg(raw: float | None) -> float | None:
    if raw is None:
        return None
    return round(raw / 1000 if raw > 1000 else raw, 2)


def fetch_weight(day_str: str) -> dict | None:
    """Weight entry for a day, falling back to the last earlier measurement."""
    api = get_api()
    if not api:
        return None
    ok, body = safe_api_call(api.get, f"/weight-service/weight/all/{day_str}/{day_str}")
    entry = _first(body) if ok else {}
    if not entry.get("weight"):
        ok, rng = safe_api_call(api.get, f"/weight-service/weight/range/{day_str}/{day_str}")
        entry = (rng or {}).get("previousDateWeight") or {} if ok and isinstance(rng, dict) else {}
    if not entry.get("weight"):
        return None
    bmi, fat = entry.get("bmi"), entry.get("bodyFat")
    return {
        "weight_kg": _kg(entry["weight"]),
        "bmi": round(bmi, 1) if bmi is not None else None,
        "body_fat_pct": round(fat, 1) if fat is not None else None,
        "muscle_mass_kg": _kg(entry.get("muscleMass")),
        "measured_at": entry.get("calendarDate", day_str),
    }


def fetch_day(day_str: str) -> tuple[bool, dict]:
    """Daily totals for one day: steps, kcal_total, kcal_active, kcal_bmr, weight_kg (+ extras)."""
    api = get_api()
    if not api:
        return False, {"message": "Garmin not configured"}
    ok, resp = safe_api_call(
        api.get, f"/usersummary-service/v2/dailysummaries?startDate={day_str}&endDate={day_str}"
    )
    if not ok:
        return False, resp
    day = _first(resp)
    movement = day.get("movement", {})
    if isinstance(movement, str):
        try:
            movement = json.loads(movement)
        except ValueError:
            movement = {}
    steps = (movement or {}).get("steps", {}) or {}
    cal = day.get("calories", {}) or {}
    weight = fetch_weight(day_str)
    return True, {
        "date": day_str,
        "steps": steps.get("value", 0) or 0,
        "distance_km": round((steps.get("distanceInMeters", 0) or 0) / 1000, 2),
        "kcal_total": cal.get("burnedTotal", 0) or 0,
        "kcal_active": cal.get("burnedActive", 0) or 0,
        "kcal_bmr": cal.get("burnedResting", 0) or 0,
        "resting_hr": (day.get("heartRate") or {}).get("restingValue"),
        "weight_kg": weight["weight_kg"] if weight else None,
    }


# --- Not yet verified against the Personal API (see README) -----------------

def fetch_activities(start: str, end: str, limit: int = 50) -> list[dict]:
    """Cardio/other activities between two dates. Endpoint unverified for the Personal API."""
    api = get_api()
    if not api:
        return []
    ok, resp = safe_api_call(
        api.get,
        f"/activitylist-service/activities/search/activities?startDate={start}&endDate={end}&limit={limit}",
    )
    if not ok or not isinstance(resp, list):
        log.info("activity list not available: %s", resp)
        return []
    out = []
    for a in resp:
        out.append({
            "garmin_id": a.get("activityId"),
            "name": a.get("activityName"),
            "type": (a.get("activityType") or {}).get("typeKey"),
            "start": a.get("startTimeLocal"),
            "duration_min": round((a.get("duration") or 0) / 60, 1),
            "distance_km": round((a.get("distance") or 0) / 1000, 2),
            "kcal": a.get("calories"),
            "avg_hr": a.get("averageHR"),
        })
    return out


def fetch_profile() -> dict:
    """Birth date / age from user settings. Endpoint unverified for the Personal API."""
    api = get_api()
    if not api:
        return {}
    ok, resp = safe_api_call(api.get, "/userprofile-service/userprofile/user-settings")
    if not ok or not isinstance(resp, dict):
        return {}
    data = resp.get("userData") or {}
    birth = data.get("birthDate")
    age = None
    if birth:
        b = date.fromisoformat(birth[:10])
        t = date.today()
        age = t.year - b.year - ((t.month, t.day) < (b.month, b.day))
    return {"birth_date": birth, "age": age, "height_cm": data.get("height"), "gender": data.get("gender")}
