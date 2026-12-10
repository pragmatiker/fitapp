"""Body measurements and body composition through the HTTP API."""
import os

os.environ["FITAPP_DB"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel

from app import garmin
from app.db import engine, init_db
from app.main import app
from app.models import GarminDaily


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(garmin, "get_api", lambda: None)
    SQLModel.metadata.drop_all(engine)
    init_db()
    with TestClient(app) as c:
        yield c


def save(client, day, **kw):
    return client.post("/api/measurements", json={"day": day, **kw})


def test_save_upsert_and_summary(client):
    assert save(client, "2026-11-28", waist_cm=86.5, chest_cm=101, thigh_cm=58).status_code == 200
    save(client, "2026-12-10", waist_cm=84, hip_cm=98, thigh_cm=57.5)
    save(client, "2026-12-10", chest_cm=101.5)  # same day: adds a site, keeps the others
    rows = client.get("/api/measurements").json()
    assert [r["day"] for r in rows] == ["2026-12-10", "2026-11-28"]
    assert (rows[0]["waist_cm"], rows[0]["hip_cm"], rows[0]["chest_cm"]) == (84, 98, 101.5)
    s = client.get("/api/measurements/summary").json()["sites"]
    assert s["waist_cm"]["value"] == 84 and s["waist_cm"]["change"] == -2.5
    assert s["chest_cm"]["change"] == 0.5 and s["hip_cm"]["change"] is None
    assert s["thigh_cm"]["value"] == 57.5 and s["thigh_cm"]["change"] == -0.5


def test_null_clears_a_site_and_empty_day_is_removed(client):
    save(client, "2026-12-10", waist_cm=84, hip_cm=98)
    assert save(client, "2026-12-10", waist_cm=None).json()["hip_cm"] == 98
    assert client.get("/api/measurements").json()[0]["waist_cm"] is None
    assert save(client, "2026-12-10", hip_cm=None).json() is None
    assert client.get("/api/measurements").json() == []


def test_validation(client):
    assert save(client, "2026-12-10").status_code == 422          # nothing sent
    assert save(client, "2026-12-10", waist_cm=8.4).status_code == 422  # typo, not centimetres


def test_body_composition_empty_without_scale_and_filled_from_cache(client):
    from datetime import date
    assert client.get("/api/body-composition?days=28").json() == []
    with Session(engine) as s:
        s.add(GarminDaily(day=date.today(), weight_kg=80, body_fat_pct=17.8, muscle_mass_kg=34.2))
        s.commit()
    r = client.get("/api/body-composition?days=28").json()
    assert len(r) == 1 and r[0]["body_fat_pct"] == 17.8 and r[0]["body_water_pct"] is None


def test_old_butt_values_move_to_hip(client):
    with engine.begin() as c:
        c.exec_driver_sql("ALTER TABLE body_measurement ADD COLUMN butt_cm FLOAT")
        c.exec_driver_sql("INSERT INTO body_measurement (day, butt_cm) VALUES ('2026-12-01', 99)")
        c.exec_driver_sql("INSERT INTO body_measurement (day, hip_cm, butt_cm) VALUES ('2026-12-02', 98, 100)")
    init_db()
    rows = {r["day"]: r["hip_cm"] for r in client.get("/api/measurements").json()}
    assert rows == {"2026-12-01": 99, "2026-12-02": 98}
