"""Coach numbers, proposals and the apply endpoint through the HTTP API, with the AI mocked."""
import os

os.environ["FITAPP_DB"] = ":memory:"

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel

from app import coach, garmin
from app.db import engine, init_db
from app.main import app
from app.models import FoodLog, GarminDaily


@pytest.fixture()
def client(monkeypatch):
    SQLModel.metadata.drop_all(engine)
    init_db()
    coach._cache.clear()
    monkeypatch.setattr(garmin, "get_api", lambda: None)
    monkeypatch.setattr(coach, "phrase", lambda facts: None)
    with TestClient(app) as c:
        yield c


def seed(weight_per_day: float, intake: int, burn: int = 2500, days: int = 21):
    today = date.today()
    with Session(engine) as s:
        for i in range(1, days + 1):
            d = today - timedelta(days=i)
            s.add(GarminDaily(day=d, kcal_total=burn, steps=8000, weight_kg=90 + weight_per_day * (days - i)))
            s.add(FoodLog(day=d, name="Tag", kcal=intake))
        s.commit()


def goals(client, kcal=2100, target=80):
    client.put("/api/settings", json={"kcal_target": kcal, "protein_pct": 30, "carbs_pct": 40, "fat_pct": 30,
                                      "target_weight_kg": target})


def test_not_enough_data(client):
    r = client.get("/api/coach").json()
    assert r["facts"]["status"] == "not_enough_data" and not r["ai"]
    assert r["text"]["headline"]


def test_plateau_estimates_real_burn_and_proposes_lower_target(client):
    seed(0, intake=2100)           # flat weight although Garmin says -400 kcal/day
    goals(client)
    f = client.get("/api/coach").json()["facts"]
    assert f["status"] == "plateau"
    assert f["avg_balance_kcal"] == -400
    assert f["real_burn_kcal"] == 2100 and f["garmin_vs_real_kcal"] == 400
    p = f["proposal"]
    assert p["current_kcal_target"] == 2100 and COACH_MIN <= p["kcal_target"] < 2100


COACH_MIN = coach.MIN_KCAL


def test_on_track_has_no_proposal(client):
    seed(-0.07, intake=2000)       # about -0.5 kg/week, matches the logged deficit
    goals(client, kcal=2000)
    f = client.get("/api/coach").json()["facts"]
    assert f["status"] == "on_track" and f["proposal"] is None


def test_too_fast_proposes_more_food(client):
    seed(-0.2, intake=1500)        # -1.4 kg/week at 90 kg
    goals(client, kcal=1500)
    f = client.get("/api/coach").json()["facts"]
    assert f["status"] == "too_fast"
    assert f["proposal"]["kcal_target"] > 1500


def test_proposal_never_below_minimum(client):
    seed(0, intake=1300, burn=1600)
    goals(client, kcal=1300)
    p = client.get("/api/coach").json()["facts"]["proposal"]
    assert p is None or p["kcal_target"] >= coach.MIN_KCAL


def test_ai_text_is_used_and_only_numbers_are_sent(client, monkeypatch):
    seen = []

    def fake(facts):
        seen.append(facts)
        return coach.CoachText(headline="H", details="D", suggestion="S")
    monkeypatch.setattr(coach, "phrase", fake)
    seed(0, intake=2100)
    goals(client)
    r = client.get("/api/coach").json()
    assert r["ai"] and r["text"]["headline"] == "H"
    assert all(isinstance(v, (int, float, str, type(None), dict)) for v in seen[0].values())


def test_apply_keeps_split_and_target_weight(client):
    assert client.post("/api/coach/apply", json={"kcal_target": 1900}).status_code == 422  # no goals yet
    goals(client)
    r = client.post("/api/coach/apply", json={"kcal_target": 1900}).json()
    assert r["kcal_target"] == 1900 and r["protein_pct"] == 30 and r["target_weight_kg"] == 80
    assert client.post("/api/coach/apply", json={"kcal_target": 300}).status_code == 422
