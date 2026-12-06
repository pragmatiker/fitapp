"""Garmin Connect data access, ported from the original getGarminData.py.

Uses the `garmin_personal_api` package and the GARMIN_PERSONAL_API_KEY it resolves.
fetch_day() has the shape garmin_cache.load_days() expects.
"""
from __future__ import annotations

import json
import logging
import time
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


# --- Activities and profile -------------------------------------------------
# Paths and query parameters follow Garmin's own client (garmin_personal_api.client:
# search_activities, get_user_profile_settings). The response field names are the ones the
# Garmin Connect web app uses and are not yet confirmed with a real Personal API response;
# GET /api/garmin/check shows the real shape without any values.
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"
PROFILE_PATH = "/userprofile-service/userprofile/settings"
PROFILE_TTL_S = 24 * 3600
_profile_cache: tuple[float, dict] | None = None


def _items(resp: Any) -> list[dict] | None:
    """The list inside a response that is either a bare list or an object wrapping one."""
    if isinstance(resp, dict):
        resp = next((resp[k] for k in ("data", "activities", "activityList") if isinstance(resp.get(k), list)), None)
    if not isinstance(resp, list):
        return None
    return [x for x in resp if isinstance(x, dict)]


def parse_activities(resp: Any) -> list[dict]:
    out = []
    for a in _items(resp) or []:
        type_ = a.get("activityType")
        out.append({
            "garmin_id": a.get("activityId"),
            "name": a.get("activityName"),
            "type": type_.get("typeKey") if isinstance(type_, dict) else type_,
            "start": a.get("startTimeLocal"),
            "duration_min": round((a.get("duration") or 0) / 60, 1),
            "distance_km": round((a.get("distance") or 0) / 1000, 2),
            "kcal": a.get("calories"),
            "avg_hr": a.get("averageHR"),
        })
    return out


def fetch_activities(start: str, end: str, limit: int = 50) -> list[dict]:
    """Cardio/other activities recorded between two dates (inclusive)."""
    api = get_api()
    if not api:
        return []
    ok, resp = safe_api_call(api.get, ACTIVITIES_PATH,
                             params={"start": 0, "limit": limit, "startDate": start, "endDate": end})
    if not ok or _items(resp) is None:
        log.info("activity list not available: %s", resp if not ok else type(resp).__name__)
        return []
    return parse_activities(resp)


def parse_profile(resp: Any, today: date | None = None) -> dict:
    """Birth date, age, height and gender from the profile settings response."""
    if not isinstance(resp, dict):
        return {}
    data = resp.get("userData") if isinstance(resp.get("userData"), dict) else resp
    birth, age = data.get("birthDate"), None
    try:
        b = date.fromisoformat(str(birth)[:10])
        t = today or date.today()
        age = t.year - b.year - ((t.month, t.day) < (b.month, b.day))
    except ValueError:
        birth = None
    return {"birth_date": birth, "age": age, "height_cm": data.get("height"), "gender": data.get("gender")}


def fetch_profile() -> dict:
    """Profile from Garmin. A successful answer is kept for a day, since it hardly ever changes."""
    global _profile_cache
    if _profile_cache and time.monotonic() - _profile_cache[0] < PROFILE_TTL_S:
        return _profile_cache[1]
    api = get_api()
    if not api:
        return {}
    ok, resp = safe_api_call(api.get, PROFILE_PATH)
    if not ok:
        log.info("profile not available: %s", resp)
        return {}
    profile = parse_profile(resp)
    if profile.get("age") is not None:
        _profile_cache = (time.monotonic(), profile)
    return profile


def _shape(resp: Any) -> dict:
    """Structure of a response (types and field names only, never values)."""
    items = _items(resp)
    shape: dict[str, Any] = {"type": type(resp).__name__}
    if isinstance(resp, dict):
        shape["keys"] = sorted(resp)
        if isinstance(resp.get("userData"), dict):
            shape["userData_keys"] = sorted(resp["userData"])
    if items is not None:
        shape["count"] = len(items)
        if items:
            shape["item_keys"] = sorted(items[0])
    return shape


def check(start: str, end: str) -> dict:
    """Call the activity and profile endpoints once and report status and structure, without values.

    Meant for verifying the endpoints with a real key: the output is safe to share.
    """
    api = get_api()
    if not api:
        return {"connected": False}
    out: dict[str, Any] = {"connected": True}
    ok, resp = safe_api_call(api.get, ACTIVITIES_PATH,
                             params={"start": 0, "limit": 20, "startDate": start, "endDate": end})
    out["activities"] = {"ok": True, **_shape(resp)} if ok else {"ok": False, "http_status": resp["http_status"]}
    if ok:
        parsed = parse_activities(resp)
        # which of our fields came out filled for the first activity
        out["activities"]["fields_found"] = sorted(k for k, v in parsed[0].items() if v) if parsed else []
    ok, resp = safe_api_call(api.get, PROFILE_PATH)
    out["profile"] = {"ok": True, **_shape(resp)} if ok else {"ok": False, "http_status": resp["http_status"]}
    if ok:
        out["profile"]["fields_found"] = sorted(k for k, v in parse_profile(resp).items() if v is not None)
    return out
