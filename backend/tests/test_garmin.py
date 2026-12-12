"""Parsing of Garmin activity and profile responses, with a fake client instead of the network."""
import os
from datetime import date

os.environ["FITAPP_DB"] = ":memory:"

import pytest

from app import garmin

ACTIVITY = {"activityId": 1, "activityName": "Lauf", "activityType": {"typeKey": "running"},
            "startTimeLocal": "2026-12-06 07:00:00", "duration": 1800.0, "distance": 5000.0,
            "calories": 400, "averageHR": 150}


class FakeApi:
    def __init__(self, responses):
        self.responses, self.calls = responses, []

    def get(self, path, params=None):
        self.calls.append((path, params))
        r = self.responses[path]
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture()
def fake(monkeypatch):
    def install(responses):
        api = FakeApi(responses)
        monkeypatch.setattr(garmin, "get_api", lambda: api)
        monkeypatch.setattr(garmin, "_profile_cache", None)
        return api
    return install


@pytest.mark.parametrize("wrap", [lambda x: x, lambda x: {"data": x}, lambda x: {"activities": x}])
def test_activities_list_or_wrapped(fake, wrap):
    api = fake({garmin.ACTIVITIES_PATH: wrap([ACTIVITY])})
    out = garmin.fetch_activities("2026-12-06", "2026-12-06")
    assert out == [{"garmin_id": 1, "name": "Lauf", "type": "running", "start": "2026-12-06 07:00:00",
                    "duration_min": 30.0, "distance_km": 5.0, "kcal": 400, "avg_hr": 150}]
    assert api.calls[0][1] == {"start": 0, "limit": 50, "startDate": "2026-12-06", "endDate": "2026-12-06"}


def test_activities_error_or_odd_shape_is_empty(fake):
    fake({garmin.ACTIVITIES_PATH: RuntimeError("403")})
    assert garmin.fetch_activities("2026-12-06", "2026-12-06") == []
    fake({garmin.ACTIVITIES_PATH: {"message": "nope"}})
    assert garmin.fetch_activities("2026-12-06", "2026-12-06") == []


FITNESS_TODAY = f"{garmin.FITNESS_AGE_PATH}/{date.today().isoformat()}"


def test_age_from_fitness_age_is_cached(fake):
    api = fake({FITNESS_TODAY: {"chronologicalAge": 41, "fitnessAge": 35.2}})
    assert garmin.fetch_profile() == {"age": 41}
    garmin.fetch_profile()
    assert len(api.calls) == 1
    assert garmin.parse_fitness_age({"data": [{"chronologicalAge": 41.0}]}) == 41
    assert garmin.parse_fitness_age([{"chronologicalAge": 41, "fitnessAge": 35.2, "invalidReason": None}]) == 41


def test_no_age_set_in_garmin(fake):
    resp = [{"chronologicalAge": 0, "fitnessAge": 0, "invalidReason": "USER_EMPTY_AGE"}]
    assert garmin.parse_fitness_age(resp) is None
    assert garmin.parse_fitness_age([{"chronologicalAge": None, "invalidReason": "USER_EMPTY_AGE"}]) is None
    assert garmin.parse_fitness_age([]) is None
    fake({garmin.ACTIVITIES_PATH: [], garmin.PROFILE_PATH: {}, f"{garmin.FITNESS_AGE_PATH}/2026-12-06": resp})
    out = garmin.check("2026-12-01", "2026-12-06")["fitness_age"]
    assert out["age_found"] is False and out["invalid_reason"] == "USER_EMPTY_AGE"


def test_no_age_is_not_cached(fake):
    api = fake({FITNESS_TODAY: RuntimeError("403")})
    assert garmin.fetch_profile() == {}
    api.responses[FITNESS_TODAY] = {"fitnessAge": None}
    assert garmin.fetch_profile() == {}
    assert len(api.calls) == 2


def test_check_reports_structure_without_values(fake):
    fake({garmin.ACTIVITIES_PATH: [ACTIVITY], garmin.PROFILE_PATH: RuntimeError("boom"),
          f"{garmin.FITNESS_AGE_PATH}/2026-12-06": {"chronologicalAge": 41, "components": {"bmi": {"value": 27.5}}}})
    out = garmin.check("2026-12-01", "2026-12-06")
    assert out["activities"]["shape"]["list_of"] == 1 and out["activities"]["shape"]["first"]["calories"] == "int"
    assert "kcal" in out["activities"]["fields_found"]
    assert out["profile"] == {"ok": False, "http_status": None}
    assert out["fitness_age"]["age_found"] and out["fitness_age"]["shape"]["components"] == {"bmi": {"value": "float"}}
    assert "Lauf" not in str(out) and "41" not in str(out) and "27.5" not in str(out)


# --- daily values for a range ------------------------------------------------
def _daily(day, steps, total):
    return {"calendarDate": day, "movement": {"steps": {"value": steps, "distanceInMeters": 800}},
            "calories": {"burnedTotal": total, "burnedActive": 500, "burnedResting": total - 500},
            "heartRate": {"restingValue": 51}}


def test_fetch_days_uses_five_requests_for_a_range(fake):
    weight_path = f"{garmin.WEIGHT_RANGE_PATH}/2026-12-04/2026-12-06"
    api = fake({
        garmin.DAILY_PATH: {"data": [_daily("2026-12-04", 9000, 2600), _daily("2026-12-06", 4000, 2100)]},
        weight_path: {"previousDateWeight": {"calendarDate": "2026-12-01", "weight": 81000},
                      "dailyWeightSummaries": [{"summaryDate": "2026-12-05", "latestWeight": {"weight": 80500}}]},
        garmin.ACTIVITIES_PATH: [ACTIVITY],
        garmin.SLEEP_PATH: [{"calendarDate": "2026-12-05", "sleepTimeSeconds": 25200, "deepSleepSeconds": 5400}],
        f"{garmin.HRV_RANGE_PATH}/2026-12-04/2026-12-06": {"hrvSummaries": [
            {"calendarDate": "2026-12-05", "lastNightAvg": 62, "status": "BALANCED"}]},
    })
    ok, days = garmin.fetch_days("2026-12-04", "2026-12-06")
    assert ok and len(api.calls) == 5
    assert days["2026-12-05"]["sleep_s"] == 25200 and days["2026-12-05"]["sleep_deep_s"] == 5400
    assert days["2026-12-05"]["hrv_ms"] == 62 and days["2026-12-05"]["hrv_status"] == "BALANCED"
    assert days["2026-12-05"]["recovery_ok"] and days["2026-12-04"]["sleep_s"] is None
    assert days["2026-12-04"]["resting_hr"] == 51
    assert api.calls[0] == (garmin.DAILY_PATH, {"startDate": "2026-12-04", "endDate": "2026-12-06"})
    assert days["2026-12-04"]["steps"] == 9000 and days["2026-12-04"]["kcal_total"] == 2600
    assert days["2026-12-05"]["kcal_total"] is None  # Garmin had no entry for this day
    # weight: last earlier measurement until a new one, then carried forward
    assert [days[d]["weight_kg"] for d in sorted(days)] == [81.0, 80.5, 80.5]
    assert [a["name"] for a in days["2026-12-06"]["activities"]] == ["Lauf"] and days["2026-12-04"]["activities"] == []


def test_fetch_days_movement_as_json_string(fake):
    day = _daily("2026-12-06", 0, 2000)
    day["movement"] = '{"steps": {"value": 1234}}'
    fake({garmin.DAILY_PATH: {"data": [day]}, f"{garmin.WEIGHT_RANGE_PATH}/2026-12-06/2026-12-06": {},
          garmin.ACTIVITIES_PATH: []})
    assert garmin.fetch_days("2026-12-06", "2026-12-06")[1]["2026-12-06"]["steps"] == 1234


def test_fetch_days_failed_parts_leave_keys_out(fake):
    fake({garmin.DAILY_PATH: {"data": [_daily("2026-12-06", 100, 2000)]},
          f"{garmin.WEIGHT_RANGE_PATH}/2026-12-06/2026-12-06": RuntimeError("boom"),
          garmin.ACTIVITIES_PATH: RuntimeError("boom")})
    ok, days = garmin.fetch_days("2026-12-06", "2026-12-06")
    assert ok and "weight_kg" not in days["2026-12-06"] and "activities" not in days["2026-12-06"]
    # sleep and HRV requests failed too (not in the fake): nothing is claimed about them
    assert "sleep_s" not in days["2026-12-06"] and "hrv_ms" not in days["2026-12-06"]
    assert not days["2026-12-06"].get("recovery_ok")


def test_fetch_days_summary_failure(fake):
    api = fake({garmin.DAILY_PATH: RuntimeError("boom")})
    assert garmin.fetch_days("2026-12-06", "2026-12-06") == (False, {})
    assert len(api.calls) == 1


def test_fetch_days_body_composition_only_on_measured_days(fake):
    fake({garmin.DAILY_PATH: {"data": [_daily("2026-12-04", 100, 2000)]},
          f"{garmin.WEIGHT_RANGE_PATH}/2026-12-04/2026-12-05": {
              "dailyWeightSummaries": [
                  {"summaryDate": "2026-12-04", "latestWeight": {"weight": 80000, "bodyFat": 17.84,
                                                                 "muscleMass": 34200, "bodyWater": 56.0}},
                  {"summaryDate": "2026-12-05", "latestWeight": {"weight": 79800}}]},  # manual weight, no analysis
          garmin.ACTIVITIES_PATH: []})
    ok, days = garmin.fetch_days("2026-12-04", "2026-12-05")
    assert days["2026-12-04"]["body_fat_pct"] == 17.8 and days["2026-12-04"]["muscle_mass_kg"] == 34.2
    assert days["2026-12-04"]["body_water_pct"] == 56.0
    assert days["2026-12-05"]["weight_kg"] == 79.8 and days["2026-12-05"]["body_fat_pct"] is None
