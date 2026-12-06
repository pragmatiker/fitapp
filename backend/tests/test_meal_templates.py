"""Meal templates through the HTTP API: save a meal, log it again, change it, delete it."""
import os

os.environ["FITAPP_DB"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from app.db import engine, init_db
from app.main import app

DAY, NEXT = "2026-12-06", "2026-12-07"


@pytest.fixture()
def client():
    SQLModel.metadata.drop_all(engine)
    init_db()
    with TestClient(app) as c:
        c.post("/api/foods", json={"barcode": "4000000000017", "name": "Haferflocken", "kcal_100g": 372,
                                   "protein_100g": 13.5, "carbs_100g": 58.7, "fat_100g": 7})
        c.post("/api/food-log/barcode", json={"day": DAY, "barcode": "4000000000017", "grams": 80, "meal": "breakfast"})
        c.post("/api/food-log", json={"day": DAY, "name": "Quark", "grams": 250, "kcal": 168, "protein_g": 30,
                                      "meal": "breakfast"})
        c.post("/api/food-log", json={"day": DAY, "name": "Reis", "kcal": 195, "meal": "lunch"})
        yield c


def save(client, **kw):
    return client.post("/api/meal-templates", json={"name": "Standard-Frühstück", "day": DAY, "meal": "breakfast", **kw})


def test_save_meal_and_log_it_again(client):
    t = save(client, name="  Standard-Frühstück ").json()
    assert t["name"] == "Standard-Frühstück" and t["meal"] == "breakfast"
    assert [(i["name"], i["grams"], i["kcal"]) for i in t["items"]] == [("Haferflocken", 80, 298), ("Quark", 250, 168)]

    logged = client.post(f"/api/meal-templates/{t['id']}/log", json={"day": NEXT, "meal": "dinner", "eaten_at": "19:30"})
    assert logged.status_code == 200
    entries = client.get("/api/food-log", params={"day": NEXT}).json()
    assert [e["id"] for e in entries] == [e["id"] for e in logged.json()]
    assert [(e["name"], e["meal"], e["kcal"], e["source"]) for e in entries] == [
        ("Haferflocken", "dinner", 298, "catalog"), ("Quark", "dinner", 168, "manual")]
    assert entries[0]["food_item_id"] is not None and entries[1]["protein_g"] == 30


def test_template_is_a_copy(client):
    t = save(client).json()
    for e in client.get("/api/food-log", params={"day": DAY}).json():   # clearing the day leaves the template alone
        client.delete(f"/api/food-log/{e['id']}")
    food = client.get("/api/foods").json()[0]
    client.delete(f"/api/foods/{food['id']}")                           # and so does deleting the catalog item
    assert [i["kcal"] for i in client.get("/api/meal-templates").json()[0]["items"]] == [298, 168]

    entries = client.post(f"/api/meal-templates/{t['id']}/log", json={"day": NEXT, "meal": "breakfast"}).json()
    client.delete(f"/api/food-log/{entries[0]['id']}")                  # changing the logged day leaves it alone too
    client.delete(f"/api/meal-templates/{t['id']}")                     # deleting the template keeps the history
    assert client.get("/api/meal-templates").json() == []
    assert [e["name"] for e in client.get("/api/food-log", params={"day": NEXT}).json()] == ["Quark"]


def test_rename_and_errors(client):
    t = save(client).json()
    assert client.patch(f"/api/meal-templates/{t['id']}", json={"name": "Müsli"}).json()["name"] == "Müsli"
    assert client.patch(f"/api/meal-templates/{t['id']}", json={"name": "  "}).status_code == 422
    assert save(client, name=" ").status_code == 422
    assert save(client, meal="snack").status_code == 422            # nothing logged for that meal
    assert client.patch("/api/meal-templates/99", json={"name": "x"}).status_code == 404
    assert client.delete("/api/meal-templates/99").status_code == 404
    assert client.post("/api/meal-templates/99/log", json={"day": DAY}).status_code == 404
