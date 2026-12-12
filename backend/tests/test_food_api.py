"""Barcode and label flow through the HTTP API, with Open Food Facts and the AI mocked."""
import os

os.environ["FITAPP_DB"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from app import nutrition, openfoodfacts
from app.db import engine, init_db
from app.main import app

OFF_SKYR = {"barcode": "4000000012345", "name": "Skyr", "brand": "Arla", "kcal_100g": 63, "protein_100g": 11,
            "carbs_100g": 4, "fat_100g": 0.2, "serving_g": 150, "source": "import"}


@pytest.fixture()
def client(monkeypatch):
    SQLModel.metadata.drop_all(engine)
    init_db()
    monkeypatch.setattr(openfoodfacts, "lookup", lambda code: None)
    with TestClient(app) as c:
        yield c


def test_barcode_from_open_food_facts_is_saved(client, monkeypatch):
    calls = []
    monkeypatch.setattr(openfoodfacts, "lookup", lambda code: calls.append(code) or dict(OFF_SKYR))
    r = client.get("/api/foods/barcode/4 000000 012345").json()
    assert r["found"] and r["food"]["source"] == "import" and r["food"]["barcode"] == "4000000012345"
    client.get("/api/foods/barcode/4000000012345")
    assert calls == ["4000000012345"]  # second scan is served from the own catalog


def test_unknown_barcode_then_label_then_log(client, monkeypatch):
    assert client.get("/api/foods/barcode/4012345678901").json() == {"found": False, "barcode": "4012345678901"}

    monkeypatch.setattr(nutrition, "read_label", lambda data, mime: nutrition.LabelReading(
        name="Haferflocken", kcal_100g=372, protein_100g=13.5, carbs_100g=58.7, fat_100g=None, confidence=0.6))
    reading = client.post("/api/foods/label", files={"image": ("label.jpg", b"jpegbytes", "image/jpeg")}).json()
    assert reading["kcal_100g"] == 372 and reading["fat_100g"] is None  # unreadable value stays empty
    assert client.get("/api/foods").json() == []  # reading a label saves nothing

    saved = client.post("/api/foods", json={"barcode": "4012345678901", "name": "Haferflocken", "kcal_100g": 372,
                                            "protein_100g": 13.5, "carbs_100g": 58.7, "fat_100g": 7,
                                            "source": "ai_label"})
    assert saved.status_code == 200
    assert client.get("/api/foods/barcode/4012345678901").json()["food"]["source"] == "ai_label"

    entry = client.post("/api/food-log/barcode", json={"day": "2026-12-06", "barcode": "4012345678901", "grams": 50})
    assert entry.status_code == 200 and entry.json()["kcal"] == 186


def test_implausible_open_food_facts_data_asks_for_label(client, monkeypatch):
    monkeypatch.setattr(openfoodfacts, "lookup", lambda code: {**OFF_SKYR, "kcal_100g": -5})
    assert client.get("/api/foods/barcode/4000000012345").json()["found"] is False


def test_label_errors(client, monkeypatch):
    monkeypatch.setattr(nutrition, "read_label", lambda data, mime: None)
    assert client.post("/api/foods/label", files={"image": ("l.jpg", b"x", "image/jpeg")}).status_code == 502
    assert client.post("/api/foods/label", files={"image": ("l.jpg", b"", "image/jpeg")}).status_code == 422
    assert client.post("/api/food-log/barcode", json={"day": "2026-12-06", "barcode": "1", "grams": 50}).status_code == 404


def test_open_food_facts_parsing(monkeypatch):
    class Resp:
        def json(self):
            return {"status": 1, "product": {"product_name": " Quark ", "brands": "Milbona, Lidl", "serving_quantity": "0",
                                             "nutriments": {"energy_100g": 280, "proteins_100g": "12", "fat_100g": -1}}}
    monkeypatch.setattr(openfoodfacts.requests, "get", lambda *a, **kw: Resp())
    food = openfoodfacts.lookup("123")
    assert food["name"] == "Quark" and food["brand"] == "Milbona" and food["kcal_100g"] == 66.9  # kJ converted
    assert food["protein_100g"] == 12 and food["fat_100g"] == 0 and food["serving_g"] is None


def test_meal_estimate_sums_items_in_code_and_is_repeatable(client, monkeypatch):
    calls = []
    item = lambda n, g, k, p, c, f, unit="g", each=1: nutrition.MealItem(
        name=n, amount=g, unit=unit, grams_per_unit=each, state="raw", kcal_100g=k, protein_100g=p, carbs_100g=c, fat_100g=f)

    def fake(text):
        calls.append(text)
        return nutrition.MealBreakdown(name="Hähnchen mit Reis", note="roh gewogen", items=[
            item("Hähnchenbrust", 200, 110, 23, 0, 1.5), item("Gemüse", 300, 25, 1.2, 4, 0.3),
            item("Reis gekocht", 180, 130, 2.7, 28, 0.3), item("Olivenöl", 2, 884, 0, 0, 100, "tbsp", 12)])   # 2 EL = 24 g, multiplied in code
    monkeypatch.setattr(nutrition, "_ask_breakdown", fake)
    nutrition._meal_cache.clear()
    first = client.post("/api/food-log/estimate", json={"text": "200g Hähnchenbrust\n2 EL Olivenöl"}).json()
    assert first["kcal"] == 220 + 75 + 234 + 212 and first["grams"] == 704 and len(first["items"]) == 4
    assert first["protein_g"] == 54 and first["fat_g"] == 28
    again = client.post("/api/food-log/estimate", json={"text": " 200g  hähnchenbrust 2 el olivenöl "}).json()
    assert again == first and len(calls) == 1  # same text is answered from the cache

    # a counted food is pieces x weight of one piece, not "1 g"; a stated weight ignores grams_per_unit
    monkeypatch.setattr(nutrition, "_ask_breakdown", lambda text: nutrition.MealBreakdown(name="Brötchen", note="", items=[
        item("Brötchen", 1, 270, 9, 53, 1.5, "piece", 60), item("Honig", 50, 304, 0, 82, 0, "g", 20)]))
    roll = client.post("/api/food-log/estimate", json={"text": "Ein Brötchen, 50g Honig"}).json()
    assert [i["grams"] for i in roll["items"]] == [60, 50] and roll["items"][0]["kcal"] == 162
    # a stated weight is found in either field: 300 x 1, 1 x 300 and 300 x 300 are all 300 g; 0.5 g stays 0.5 g
    grams = lambda amount, each: item("x", amount, 25, 1, 4, 0, "g", each).grams
    assert [grams(300, 1), grams(1, 300), grams(300, 300), grams(0.5, 1), grams(1, 1)] == [300, 300, 300, 0.5, 1]

    # "10g Olivenöl" came back as 92 g (ml with a wrong density): a single stated weight wins over the model's fields
    oil = lambda unit, amount, each: lambda text: nutrition.MealBreakdown(name="Öl", note="", items=[
        item("Olivenöl", amount, 884, 0, 0, 100, unit, each)])
    for unit, amount, each in [("ml", 10, 9.2), ("ml", 100, 0.92), ("piece", 10, 9.2), ("g", 10, 9.2), ("portion", 1, 92)]:
        monkeypatch.setattr(nutrition, "_ask_breakdown", oil(unit, amount, each)); nutrition._meal_cache.clear()
        r = client.post("/api/food-log/estimate", json={"text": "10g Olivenöl"}).json()
        assert r["grams"] == 10 and r["kcal"] == 88, (unit, r)
    # no weight in grams in the text: the model's fields are used, with the ml density sanity-checked (9.2 -> water)
    monkeypatch.setattr(nutrition, "_ask_breakdown", oil("ml", 10, 9.2)); nutrition._meal_cache.clear()
    assert client.post("/api/food-log/estimate", json={"text": "10 ml Öl"}).json()["grams"] == 10
    # several weights cannot be matched to the items, so the model's grams stand
    monkeypatch.setattr(nutrition, "_ask_breakdown", lambda text: nutrition.MealBreakdown(name="x", note="", items=[
        item("Öl", 10, 884, 0, 0, 100), item("Brot", 50, 250, 8, 49, 3)])); nutrition._meal_cache.clear()
    assert client.post("/api/food-log/estimate", json={"text": "10g Öl, 50g Brot"}).json()["grams"] == 60

    monkeypatch.setattr(nutrition, "_ask_breakdown", lambda text: 1 / 0)
    assert client.post("/api/food-log/estimate", json={"text": "etwas anderes"}).status_code == 502


def test_app_shell_must_be_revalidated(client):
    r = client.get("/app.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    again = client.get("/app.js", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304


def test_amount_of_a_logged_entry_can_be_changed(client):
    e = client.post("/api/food-log", json={"day": "2026-12-06", "name": "Brot", "grams": 42, "kcal": 100, "protein_g": 10,
                                           "carbs_g": 6, "fat_g": 4, "meal": "dinner"}).json()
    r = client.patch(f"/api/food-log/{e['id']}", json={"grams": 84}).json()
    assert (r["grams"], r["kcal"], r["protein_g"], r["carbs_g"], r["fat_g"], r["meal"]) == (84, 200, 20, 12, 8, "dinner")
    r = client.patch(f"/api/food-log/{e['id']}", json={"grams": 21, "meal": "snack"}).json()   # scales from the current values
    assert (r["grams"], r["kcal"], r["meal"]) == (21, 50, "snack")
    assert client.patch(f"/api/food-log/{e['id']}", json={"meal": None}).json()["grams"] == 21   # meal-only keeps the amount
    assert client.patch(f"/api/food-log/{e['id']}", json={"grams": 0}).status_code == 422
    assert client.patch(f"/api/food-log/{e['id']}", json={"grams": None}).status_code == 422
    nog = client.post("/api/food-log", json={"day": "2026-12-06", "name": "Kuchen", "kcal": 300}).json()
    assert client.patch(f"/api/food-log/{nog['id']}", json={"grams": 50}).status_code == 422   # nothing to scale from


def test_meal_is_stored_and_can_be_changed(client):
    base = {"day": "2026-12-06", "name": "Honig", "kcal": 152}
    e = client.post("/api/food-log", json={**base, "meal": "breakfast"}).json()
    assert e["meal"] == "breakfast"
    assert client.patch(f"/api/food-log/{e['id']}", json={"meal": "snack"}).json()["meal"] == "snack"
    assert client.patch(f"/api/food-log/{e['id']}", json={"meal": None}).json()["meal"] is None
    assert client.patch(f"/api/food-log/{e['id']}", json={"meal": "brunch"}).status_code == 422
    assert client.patch("/api/food-log/999", json={"meal": "snack"}).status_code == 404
    client.post("/api/foods", json={"barcode": "1234", "name": "Skyr", "kcal_100g": 63})
    b = client.post("/api/food-log/barcode", json={"day": "2026-12-06", "barcode": "1234", "grams": 150, "meal": "dinner"})
    assert b.json()["meal"] == "dinner"
    assert [f["meal"] for f in client.get("/api/summary?date=2026-12-06").json()["food"]] == [None, "dinner"]


def test_goals_settings(client):
    assert client.get("/api/settings").json() is None
    assert client.get("/api/summary?date=2026-12-06").json()["goals"] is None
    bad = client.put("/api/settings", json={"kcal_target": 2200, "protein_pct": 30, "carbs_pct": 50, "fat_pct": 30})
    assert bad.status_code == 422 and "100" in bad.json()["detail"]
    assert client.put("/api/settings", json={"kcal_target": 0, "protein_pct": 20, "carbs_pct": 50, "fat_pct": 30}).status_code == 422
    g = client.put("/api/settings", json={"kcal_target": 2200, "protein_pct": 20, "carbs_pct": 50, "fat_pct": 30}).json()
    assert (g["protein_g"], g["carbs_g"], g["fat_g"]) == (110, 275, 73)
    g = client.put("/api/settings", json={"kcal_target": 2000, "protein_pct": 30, "carbs_pct": 40, "fat_pct": 30}).json()
    assert (g["protein_g"], g["carbs_g"], g["fat_g"]) == (150, 200, 67)  # saving again replaces the single row
    assert client.get("/api/settings").json() == g
    assert client.get("/api/summary?date=2026-12-06").json()["goals"] == g
    assert g["target_weight_kg"] is None  # optional
    base = {"kcal_target": 2000, "protein_pct": 30, "carbs_pct": 40, "fat_pct": 30}
    assert client.put("/api/settings", json={**base, "target_weight_kg": 78.5}).json()["target_weight_kg"] == 78.5
    assert client.get("/api/summary?date=2026-12-06").json()["goals"]["target_weight_kg"] == 78.5
    assert client.put("/api/settings", json={**base, "target_weight_kg": 5}).status_code == 422
    assert client.put("/api/settings", json={**base, "target_weight_kg": None}).json()["target_weight_kg"] is None


def test_reference_values_can_be_left_out_of_the_prompt(monkeypatch):
    import importlib
    try:
        monkeypatch.setenv("FITAPP_REFERENCE_VALUES", "0")
        assert "Reference values" not in importlib.reload(nutrition).MEAL_PROMPT
        monkeypatch.setenv("FITAPP_REFERENCE_VALUES", "1")
        assert "Hähnchenbrust raw 110" in importlib.reload(nutrition).MEAL_PROMPT
    finally:
        monkeypatch.delenv("FITAPP_REFERENCE_VALUES", raising=False)
        importlib.reload(nutrition)
