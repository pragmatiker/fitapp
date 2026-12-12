"""Garmin Connect data access, ported from the original getGarminData.py.

Uses the `garmin_personal_api` package. The key is the one saved in the app, else
GARMIN_PERSONAL_API_KEY (see keys.py).
fetch_days() has the shape garmin_cache.load_days() expects.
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


def _kg(raw: float | None) -> float | None:
    if raw is None:
        return None
    return round(raw / 1000 if raw > 1000 else raw, 2)


DAILY_PATH = "/usersummary-service/v2/dailysummaries"
WEIGHT_RANGE_PATH = "/weight-service/weight/range"


def parse_daily(resp: Any) -> dict[str, dict]:
    """Daily totals per calendarDate from a dailysummaries answer ({data: [one entry per day]})."""
    items = resp.get("data") if isinstance(resp, dict) else resp
    if isinstance(items, dict):
        items = [items]
    out: dict[str, dict] = {}
    for day in items if isinstance(items, list) else []:
        if not isinstance(day, dict) or not day.get("calendarDate"):
            continue
        movement = day.get("movement") or {}
        if isinstance(movement, str):
            try:
                movement = json.loads(movement)
            except ValueError:
                movement = {}
        steps = (movement or {}).get("steps") or {}
        cal = day.get("calories") or {}
        out[str(day["calendarDate"])[:10]] = {
            "steps": steps.get("value"),
            "kcal_total": cal.get("burnedTotal"),
            "kcal_active": cal.get("burnedActive"),
            "kcal_bmr": cal.get("burnedResting"),
            "resting_hr": _int_or_none((day.get("heartRate") or {}).get("restingValue")
                                       if isinstance(day.get("heartRate"), dict) else None),
        }
    return out


def _int_or_none(v: Any) -> int | None:
    return round(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def parse_sleep(resp: Any) -> dict[str, dict]:
    """Sleep per calendar date from a dailySleepSummariesByDate answer (a list of DailySleepDTO)."""
    out = {}
    for x in _items(resp) or []:
        d, secs = str(x.get("calendarDate") or "")[:10], x.get("sleepTimeSeconds")
        if d and isinstance(secs, (int, float)) and secs > 0:
            out[d] = {"sleep_s": round(secs), "sleep_deep_s": _int_or_none(x.get("deepSleepSeconds")),
                      "sleep_rem_s": _int_or_none(x.get("remSleepSeconds"))}
    return out


def parse_hrv(resp: Any) -> dict[str, dict]:
    """Overnight HRV per calendar date from an HrvDailySummaryDTO ({hrvSummaries: [...]})."""
    items = resp.get("hrvSummaries") if isinstance(resp, dict) else None
    out = {}
    for x in items if isinstance(items, list) else []:
        d = str((x or {}).get("calendarDate") or "")[:10]
        v = _int_or_none(x.get("lastNightAvg"))
        if d and v:
            status = x.get("status")
            out[d] = {"hrv_ms": v, "hrv_status": status if isinstance(status, str) else None}
    return out


def parse_weights(resp: Any, days: list[str]) -> dict[str, float | None]:
    """Weight per day from a weight range answer.

    A day without a measurement gets the last earlier one (starting from previousDateWeight),
    so "today" shows the current weight even when the scale was not used today.
    """
    if not isinstance(resp, dict):
        return {}
    measured: dict[str, float] = {}
    for item in resp.get("dailyWeightSummaries") or []:
        if not isinstance(item, dict):
            continue
        latest = item.get("latestWeight") or {}
        day = item.get("summaryDate") or latest.get("calendarDate")
        if day and latest.get("weight"):
            measured[str(day)[:10]] = _kg(latest["weight"])
    last = _kg((resp.get("previousDateWeight") or {}).get("weight") or None)
    out: dict[str, float | None] = {}
    for d in sorted(days):
        last = measured.get(d, last)
        out[d] = last
    return out


def parse_composition(resp: Any) -> dict[str, dict]:
    """Body composition per day from a weight range answer, only for days whose weigh-in carried it.

    A scale without body analysis (or a manual weight) has no bodyFat / muscleMass / bodyWater,
    so such days are left out. Values are not carried forward: a body fat of last week is not today's.
    Muscle mass comes like the weight (grams or kilograms); body fat and water are percent.
    """
    out: dict[str, dict] = {}
    if not isinstance(resp, dict):
        return out
    for item in resp.get("dailyWeightSummaries") or []:
        if not isinstance(item, dict):
            continue
        latest = item.get("latestWeight") or {}
        day = item.get("summaryDate") or latest.get("calendarDate")
        fat, muscle, water = (latest.get(k) for k in ("bodyFat", "muscleMass", "bodyWater"))
        vals = {"body_fat_pct": round(fat, 1) if fat else None,
                "muscle_mass_kg": _kg(muscle) if muscle else None,
                "body_water_pct": round(water, 1) if water else None}
        if day and any(v is not None for v in vals.values()):
            out[str(day)[:10]] = vals
    return out


SLEEP_PATH = "/sleep-service/sleep/dailySleepSummariesByDate"   # per Garmin's OpenAPI doc, not yet seen live
HRV_RANGE_PATH = "/hrv-service/hrv/daily"
RECOVERY_DAYS = 31   # the sleep endpoint takes at most 31 days


def fetch_days(start: str, end: str) -> tuple[bool, dict[str, dict]]:
    """Garmin values for every day from start to end (inclusive), in five requests in total (the last two, sleep and HRV, cover at most 31 days).

    One request each for the daily summaries, the weights and the activities of the whole
    range. Returns (ok, {day: values}); ok is False when the daily summary request failed.
    values has steps, kcal_total, kcal_active, kcal_bmr, and weight_kg / body composition / activities only when
    their request worked, so a failed one does not wipe what is already stored.
    """
    api = get_api()
    if not api:
        return False, {}
    ok, resp = safe_api_call(api.get, DAILY_PATH, params={"startDate": start, "endDate": end})
    if not ok:
        log.info("daily summaries not available: %s", resp)
        return False, {}
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    days = [date.fromordinal(o).isoformat() for o in range(d0.toordinal(), d1.toordinal() + 1)]
    empty = {"steps": None, "kcal_total": None, "kcal_active": None, "kcal_bmr": None, "resting_hr": None}
    daily = parse_daily(resp)
    out = {d: dict(daily.get(d, empty)) for d in days}

    ok, resp = safe_api_call(api.get, f"{WEIGHT_RANGE_PATH}/{start}/{end}")
    if ok and isinstance(resp, dict):
        for d, kg in parse_weights(resp, days).items():
            out[d]["weight_kg"] = kg
        comp = parse_composition(resp)
        for d in days:  # None on days without a body analysis, so a stale value does not stay
            out[d].update(comp.get(d) or {"body_fat_pct": None, "muscle_mass_kg": None, "body_water_pct": None})
    else:
        log.info("weight range not available: %s", resp if not ok else type(resp).__name__)

    ok, resp = safe_api_call(api.get, ACTIVITIES_PATH,
                             params={"start": 0, "limit": ACTIVITY_LIMIT, "startDate": start, "endDate": end})
    if ok and _items(resp) is not None:
        for d in days:
            out[d]["activities"] = []
        for a in parse_activities(resp):
            d = str(a.get("start") or "")[:10]
            if d in out:
                out[d]["activities"].append(a)
    else:
        log.info("activity list not available: %s", resp if not ok else type(resp).__name__)

    # Recovery data: sleep (max 31 days per request) and overnight HRV, for the last RECOVERY_DAYS of the range.
    rec_days = days[-RECOVERY_DAYS:]
    ok, resp = safe_api_call(api.get, SLEEP_PATH, params={"startDate": rec_days[0], "endDate": rec_days[-1]})
    if ok and _items(resp) is not None:
        sleep = parse_sleep(resp)
        for d in rec_days:   # None on days without sleep data, so a stale value does not stay
            out[d].update(sleep.get(d) or {"sleep_s": None, "sleep_deep_s": None, "sleep_rem_s": None})
    else:
        log.info("sleep not available: %s", resp if not ok else type(resp).__name__)
    sleep_ok = ok and _items(resp) is not None
    ok, resp = safe_api_call(api.get, f"{HRV_RANGE_PATH}/{rec_days[0]}/{rec_days[-1]}")
    if ok and isinstance(resp, dict):
        hrv = parse_hrv(resp)
        for d in rec_days:
            out[d].update(hrv.get(d) or {"hrv_ms": None, "hrv_status": None})
        if sleep_ok:
            for d in rec_days:
                out[d]["recovery_ok"] = True
    else:
        log.info("hrv not available: %s", resp if not ok else type(resp).__name__)
    return True, out


# --- Activities and age -----------------------------------------------------
# Paths and query parameters follow Garmin's own client (garmin_personal_api.client).
# The activity list is confirmed with real data. Garmin's OpenAPI document (Swagger docs) defines
# FitnessAgeDTO.chronologicalAge as "the user's actual age"; it is nullable.
# GET /api/garmin/check shows the real structure of the answers without any values.
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"
PROFILE_PATH = "/userprofile-service/userprofile/settings"
FITNESS_AGE_PATH = "/fitnessage-service/fitnessage/v2"
ACTIVITY_LIMIT = 200  # per range request; a month of training stays far below this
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
    out["sleep"], resp = call(SLEEP_PATH, {"startDate": start, "endDate": end})
    if out["sleep"]["ok"]:
        out["sleep"]["days_parsed"] = len(parse_sleep(resp))
    out["hrv"], resp = call(f"{HRV_RANGE_PATH}/{start}/{end}")
    if out["hrv"]["ok"]:
        out["hrv"]["days_parsed"] = len(parse_hrv(resp))
    out["profile"], _ = call(PROFILE_PATH)
    out["fitness_age"], resp = call(f"{FITNESS_AGE_PATH}/{end}")
    if out["fitness_age"]["ok"]:
        out["fitness_age"]["age_found"] = parse_fitness_age(resp) is not None
        out["fitness_age"]["invalid_reason"] = _find(resp, ("invalidReason",))  # a status code, not a value
    return out
