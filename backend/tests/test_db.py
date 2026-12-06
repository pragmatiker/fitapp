import os
from datetime import date, datetime, timedelta, timezone

os.environ["FITAPP_DB"] = ":memory:"

import pytest
from sqlmodel import Session

from app import crud
from app.db import engine, init_db
from app.garmin_cache import load_days
from app.models import (FoodItemCreate, FoodItemUpdate, FoodLog, FoodLogCreate, FoodLogFromBarcode, GarminDaily,
                        Intensity, LogSource, Meal, WorkoutCreate, WorkoutExerciseBase, WorkoutRead, WorkoutType)
from sqlmodel import SQLModel


@pytest.fixture()
def session():
    SQLModel.metadata.drop_all(engine)
    init_db()
    with Session(engine) as s:
        yield s


def skyr(**kw):
    return FoodItemCreate(barcode="4 000000 012345", name="Skyr", brand="Arla", kcal_100g=63,
                          protein_100g=11, carbs_100g=4, fat_100g=0.2, serving_g=150, **kw)


def test_catalog_upsert_and_barcode_log(session):
    item = crud.upsert_food(session, skyr())
    assert item.barcode == "4000000012345"
    again = crud.upsert_food(session, skyr(source="ai_label"))
    assert again.id == item.id and again.source == "ai_label"
    assert crud.get_food_by_barcode(session, "4000000012345").name == "Skyr"

    e = crud.log_food_from_barcode(session, FoodLogFromBarcode(day=date(2026, 12, 6), barcode="4000000012345",
                                                               grams=250, meal=Meal.breakfast))
    assert (e.kcal, e.protein_g, e.source, e.food_item_id) == (158, 27.5, LogSource.catalog, item.id)

    crud.update_food(session, item.id, FoodItemUpdate(kcal_100g=70))
    session.refresh(e)
    assert e.kcal == 158  # history not rewritten

    crud.delete_food(session, item.id)
    session.expire_all()
    assert session.get(FoodLog, e.id).food_item_id is None


def test_unknown_barcode(session):
    with pytest.raises(crud.NotFound):
        crud.log_food_from_barcode(session, FoodLogFromBarcode(day=date.today(), barcode="1", grams=10))


def test_search(session):
    crud.upsert_food(session, skyr())
    assert len(crud.search_foods(session, "arla")) == 1
    assert len(crud.search_foods(session, "nope")) == 0


def test_workout_estimate_and_cascade(session):
    w = crud.create_workout(session, WorkoutCreate(
        day=date(2026, 12, 6), title="Push/Pull", duration_min=60, body_weight_kg=80,
        workout_type=WorkoutType.calisthenics, intensity=Intensity.vigorous,
        exercises=[WorkoutExerciseBase(exercise="Pull-up", sets=5, reps=8),
                   WorkoutExerciseBase(exercise="Plank", duration_s=60)]))
    assert w.kcal == 640 and not w.kcal_is_manual
    read = WorkoutRead.model_validate(w)
    assert [x.exercise for x in read.exercises] == ["Pull-up", "Plank"]

    m = crud.create_workout(session, WorkoutCreate(day=date(2026, 12, 6), title="WOD", duration_min=20, kcal=300))
    assert m.kcal == 300 and m.kcal_is_manual

    crud.delete_workout(session, w.id)
    from app.models import WorkoutExercise
    from sqlmodel import select
    assert session.exec(select(WorkoutExercise)).all() == []


def test_workout_uses_garmin_weight(session):
    with pytest.raises(ValueError):
        crud.create_workout(session, WorkoutCreate(day=date.today(), title="x", duration_min=30))
    session.add(GarminDaily(day=date.today(), weight_kg=75))
    session.commit()
    w = crud.create_workout(session, WorkoutCreate(day=date.today(), title="x", duration_min=60,
                                                   workout_type=WorkoutType.crossfit))
    assert w.body_weight_kg == 75 and w.kcal == 450


def test_garmin_cache_only_refetches_recent_days(session):
    today = date(2026, 12, 6)
    calls = []

    def fetch(day):
        calls.append(day)
        return True, {"steps": 1000, "kcal_total": 2500, "weight_kg": 80.0}

    rows = load_days(session, fetch, days=30, today=today)
    assert len(rows) == 30 and len(calls) == 30

    # pretend the first load happened on each day itself + 3 days, i.e. old days are final
    for r in rows:
        r.fetched_at = datetime.combine(min(r.day + timedelta(days=3), today), datetime.min.time(), tzinfo=timezone.utc)
    session.commit()
    calls.clear()
    load_days(session, fetch, days=30, today=today)
    assert sorted(calls) == ["2026-12-05", "2026-12-06"]  # only yesterday + today

    calls.clear()
    load_days(session, None, days=30, today=today)  # Garmin down: serve cache
    assert calls == []


def test_garmin_errors_not_cached(session):
    rows = load_days(session, lambda d: (False, {}), days=3, today=date(2026, 12, 6))
    assert rows == []


def test_day_summary(session):
    d = date(2026, 12, 6)
    session.add(GarminDaily(day=d, kcal_total=2600, steps=9000, weight_kg=80))
    session.commit()
    crud.log_food(session, FoodLogCreate(day=d, name="Lunch", kcal=2000, protein_g=150))
    crud.create_workout(session, WorkoutCreate(day=d, title="WOD", duration_min=30, kcal=200))
    s = crud.day_summaries(session, d - timedelta(days=1), d)
    assert s[0].balance is None and s[1].balance == -800 and s[1].protein_g == 150
