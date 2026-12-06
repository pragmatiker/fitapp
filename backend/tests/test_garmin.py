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


def test_profile_age_nested_or_flat():
    today = date(2026, 12, 6)
    assert garmin.parse_profile({"userData": {"birthDate": "1985-12-07", "height": 180}}, today)["age"] == 40
    assert garmin.parse_profile({"birthDate": "1985-12-06T00:00:00"}, today)["age"] == 41
    assert garmin.parse_profile({"userData": {"birthDate": None}}, today)["age"] is None
    assert garmin.parse_profile(["odd"], today) == {}


def test_profile_cached_only_when_it_has_an_age(fake):
    api = fake({garmin.PROFILE_PATH: {"userData": {}}})
    garmin.fetch_profile(); garmin.fetch_profile()
    assert len(api.calls) == 2
    api.responses[garmin.PROFILE_PATH] = {"userData": {"birthDate": "1985-01-01"}}
    garmin.fetch_profile(); garmin.fetch_profile()
    assert len(api.calls) == 3


def test_check_reports_structure_without_values(fake):
    fake({garmin.ACTIVITIES_PATH: [ACTIVITY], garmin.PROFILE_PATH: RuntimeError("boom")})
    out = garmin.check("2026-12-01", "2026-12-06")
    assert out["activities"]["count"] == 1 and "calories" in out["activities"]["item_keys"]
    assert "kcal" in out["activities"]["fields_found"]
    assert out["profile"] == {"ok": False, "http_status": None}
    assert "Lauf" not in str(out)
