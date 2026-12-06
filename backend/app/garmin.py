"""Garmin Connect data access, ported from the original getGarminData.py.

Uses the `garmin_personal_api` package. The key is the one saved in the app, else
GARMIN_PERSONAL_API_KEY (see keys.py).
fetch_day() has the shape garmin_cache.load_days() expects.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date
from typing import Any, Callable

from . import keys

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


LOGIN_RETRY_S = 60          # after a failed login, wait this long before asking Garmin again
TOKEN_REFRESH_S = 3600      # log in again when the bearer token (valid 24 h) has less than this left
_lock = threading.Lock()
_api: tuple[str, Any, float] | None = None       # (key, client, token expiry as epoch seconds)
_failed: tuple[str | None, float] | None = None  # (key, time.monotonic() of the failed login)


def get_api():
    """Client for the current Garmin key, or None if Garmin is not configured or the login failed.

    One login per key and token lifetime. A key changed in the app is used on the next call; a
    failed login is retried after LOGIN_RETRY_S instead of staying failed until a restart.
    """
    global _api, _failed, _profile_cache
    if GarminPersonalApiClient is None:
        return None
    key = keys.current("garmin")
    with _lock:
        if _api and _api[0] == key and _api[2] - time.time() > TOKEN_REFRESH_S:
            return _api[1]
        if _failed and _failed[0] == key and time.monotonic() - _failed[1] < LOGIN_RETRY_S:
            return None
        if _api and _api[0] != key:
            _profile_cache = None  # the age belongs to the account of the old key
        _api = None
        try:
            api_key = key or resolve_api_key()  # no key in app or environment: Garmin's default key file
            with PersonalApiAuthenticator() as authenticator:
                token = authenticator.obtain_token(api_key)
            _api, _failed = (key, GarminPersonalApiClient(token.access_token), token.expires_at), None
            return _api[1]
        except Exception as e:
            # the client's errors carry status and URL, never the key
            log.warning("Garmin login failed: %s", e)
            _failed = (key, time.monotonic())
            return None


def reset_api() -> None:
    """Forget the client, a failed login and the cached age, so the next call logs in afresh."""
    global _api, _failed, _profile_cache
    with _lock:
        _api = _failed = _profile_cache = None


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


# --- Activities and age -----------------------------------------------------
# Paths and query parameters follow Garmin's own client (garmin_personal_api.client).
# The activity list is confirmed with real data. Garmin's OpenAPI document (Swagger docs) defines
# FitnessAgeDTO.chronologicalAge as "the user's actual age"; it is nullable.
# GET /api/garmin/check shows the real structure of the answers without any values.
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"
PROFILE_PATH = "/userprofile-service/userprofile/settings"
FITNESS_AGE_PATH = "/fitnessage-service/fitnessage/v2"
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


def _find(data: Any, names: tuple[str, ...], depth: int = 4) -> Any:
    """First non-empty scalar stored under one of `names` (case-insensitive), searched breadth-first."""
    wanted = {n.lower() for n in names}
    level = [data]
    for _ in range(depth):
        nxt: list[Any] = []
        for node in level:
            if isinstance(node, dict):
                for k, v in node.items():
                    if str(k).lower() in wanted and v not in (None, "") and not isinstance(v, (dict, list)):
                        return v
                nxt.extend(v for v in node.values() if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                nxt.extend(v for v in node[:5] if isinstance(v, (dict, list)))
        level = nxt
    return None


def parse_fitness_age(resp: Any) -> int | None:
    """Calendar age from the fitness age response (it reports it next to the fitness age).

    Garmin documents the answer as a list of objects. Without a birth date in the Garmin
    account there is no usable age, and `invalidReason` says why (e.g. USER_EMPTY_AGE).
    """
    age = _find(resp, ("chronologicalAge",))
    return int(age) if isinstance(age, (int, float)) and 0 < age < 130 else None


def fetch_profile() -> dict:
    """Age from Garmin. A successful answer is kept for a day.

    The profile settings endpoint has no birth date or age (confirmed with a real response:
    only units, locale and time zone), so the age comes from the fitness age endpoint.
    """
    global _profile_cache
    if _profile_cache and time.monotonic() - _profile_cache[0] < PROFILE_TTL_S:
        return _profile_cache[1]
    api = get_api()
    if not api:
        return {}
    ok, resp = safe_api_call(api.get, f"{FITNESS_AGE_PATH}/{date.today().isoformat()}")
    age = parse_fitness_age(resp) if ok else None
    if age is None:
        log.info("age not available from fitness age: %s",
                 resp if not ok else _find(resp, ("invalidReason",)) or "no chronologicalAge")
        return {}
    _profile_cache = (time.monotonic(), {"age": age})
    return _profile_cache[1]


def _shape(resp: Any, depth: int = 3) -> Any:
    """Structure of a response: field names and value types only, never values."""
    if isinstance(resp, dict):
        if depth == 0:
            return "dict"
        return {str(k): _shape(v, depth - 1) for k, v in sorted(resp.items(), key=lambda kv: str(kv[0]))}
    if isinstance(resp, list):
        first = _shape(resp[0], depth - 1) if resp and depth else None
        return {"list_of": len(resp), "first": first}
    return type(resp).__name__


def check(start: str, end: str) -> dict:
    """Call the activity, profile and fitness age endpoints once and report status and structure.

    Meant for verifying the endpoints with a real key. The output has field names and value
    types but no values, so it is safe to share.
    """
    api = get_api()
    if not api:
        return {"connected": False}

    def call(path: str, params: dict | None = None) -> tuple[dict, Any]:
        ok, resp = safe_api_call(api.get, path, params=params)
        if not ok:
            return {"ok": False, "http_status": resp["http_status"]}, None
        return {"ok": True, "shape": _shape(resp)}, resp

    out: dict[str, Any] = {"connected": True}
    out["activities"], resp = call(ACTIVITIES_PATH, {"start": 0, "limit": 20, "startDate": start, "endDate": end})
    if out["activities"]["ok"]:
        parsed = parse_activities(resp)
        # which of our fields came out filled for the first activity
        out["activities"]["fields_found"] = sorted(k for k, v in parsed[0].items() if v) if parsed else []
    out["profile"], _ = call(PROFILE_PATH)
    out["fitness_age"], resp = call(f"{FITNESS_AGE_PATH}/{end}")
    if out["fitness_age"]["ok"]:
        out["fitness_age"]["age_found"] = parse_fitness_age(resp) is not None
        out["fitness_age"]["invalid_reason"] = _find(resp, ("invalidReason",))  # a status code, not a value
    return out
