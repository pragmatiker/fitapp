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
