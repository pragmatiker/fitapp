"""The Verlauf range picker asks /trends and /outlook for 7, 28, 90 and 365 days."""
import os

os.environ["FITAPP_DB"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from app.db import engine, init_db
from app.main import app


@pytest.fixture()
def client():
    SQLModel.metadata.drop_all(engine)
    init_db()
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("days", [7, 28, 90, 365])
def test_trends_returns_one_row_per_day(client, days):
    r = client.get(f"/api/trends?days={days}")
    assert r.status_code == 200
    assert len(r.json()) == days


@pytest.mark.parametrize("days", [14, 28, 365])
def test_outlook_accepts_the_ranges(client, days):
    r = client.get(f"/api/outlook?days={days}")
    assert r.status_code == 200
    assert r.json()["days"] == days


def test_ranges_out_of_bounds_are_rejected(client):
    assert client.get("/api/trends?days=0").status_code == 422
    assert client.get("/api/trends?days=366").status_code == 422
    assert client.get("/api/outlook?days=366").status_code == 422
