import os
from datetime import date, datetime, timedelta, timezone

os.environ["FITAPP_DB"] = ":memory:"

import pytest
from sqlmodel import Session, select

from app import crud
from app.db import engine, init_db
from app import garmin_cache
from app.garmin_cache import load_days
from app.models import (FoodItemCreate, FoodItemUpdate, FoodLog, FoodLogCreate, FoodLogFromBarcode, GarminDaily,
                        Intensity, LogSource, Meal, WorkoutCreate, WorkoutExerciseBase, WorkoutRead, WorkoutType)
from sqlmodel import SQLModel


@pytest.fixture()
def session():
    SQLModel.metadata.drop_all(engine)
    init_db()
    garmin_cache.reset_throttle()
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
    assert [(st.reps, st.duration_s) for st in read.exercises[0].sets] == [(8, None)] * 5   # legacy shape expands to sets
    assert [st.duration_s for st in read.exercises[1].sets] == [60]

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


def _fetcher(calls, values=None):
    """Fake garmin.fetch_days: records (start, end) and answers every day of the range."""
    def fetch(start, end):
        calls.append((start, end))
        d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
        base = values or {"steps": 1000, "kcal_total": 2500, "weight_kg": 80.0, "activities": []}
        return True, {(d0 + timedelta(days=i)).isoformat(): dict(base) for i in range((d1 - d0).days + 1)}
    return fetch


def _age(session, rows, today, minutes=0):
    """Pretend each row was fetched on its day + 3 days (so old days are final), at most `minutes` ago."""
    newest = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    for r in rows:
        at = datetime.combine(r.day + timedelta(days=3), datetime.min.time(), tzinfo=timezone.utc)
        r.fetched_at = min(at, newest)
    session.commit()


def test_garmin_cache_fetches_a_range_once_and_only_recent_days_again(session):
    today = date.today()
    calls = []
    rows = load_days(session, _fetcher(calls), days=30, today=today)
    assert len(rows) == 30
    assert calls == [((today - timedelta(days=29)).isoformat(), today.isoformat())]  # one range, not 30 days

    _age(session, rows, today, minutes=20)
    calls.clear()
    load_days(session, _fetcher(calls), days=30, today=today)
    # the days fetched less than 2 days after themselves are not final yet: one range for them
    assert calls == [((today - timedelta(days=1)).isoformat(), today.isoformat())]

    calls.clear()
    load_days(session, None, days=30, today=today)  # Garmin down: serve cache
    assert calls == []


def test_garmin_cache_waits_before_asking_again(session):
    today = date.today()
    calls = []
    load_days(session, _fetcher(calls), days=2, today=today)
    load_days(session, _fetcher(calls), days=2, today=today)
    load_days(session, _fetcher(calls), days=30, today=today)  # wider range: only the missing days
    assert calls == [((today - timedelta(days=1)).isoformat(), today.isoformat()),
                     ((today - timedelta(days=29)).isoformat(), (today - timedelta(days=2)).isoformat())]

    calls.clear()
    load_days(session, _fetcher(calls), days=2, today=today, force=True)  # the refresh button
    assert calls == [((today - timedelta(days=1)).isoformat(), today.isoformat())]


def test_garmin_cache_force_leaves_final_days_alone(session):
    today = date.today()
    rows = load_days(session, _fetcher([]), days=10, today=today)
    _age(session, rows, today)
    calls = []
    load_days(session, _fetcher(calls), days=10, today=today, force=True)
    assert calls == [((today - timedelta(days=1)).isoformat(), today.isoformat())]


def test_garmin_rows_from_before_the_activity_cache_get_their_activities(session):
    today = date.today()
    old_day = today - timedelta(days=9)
    session.add(GarminDaily(day=old_day, kcal_total=2500,  # final, but stored without activities
                            fetched_at=datetime.now(timezone.utc) - timedelta(days=5)))
    session.commit()
    calls = []
    rows = load_days(session, _fetcher(calls), days=10, today=today)
    assert calls[0][0] == old_day.isoformat() and rows[0].activities == []
    calls.clear()
    _age(session, rows, today, minutes=20)
    load_days(session, _fetcher(calls), days=10, today=today)
    assert calls == [((today - timedelta(days=1)).isoformat(), today.isoformat())]


def test_garmin_errors_not_cached_and_not_retried_at_once(session):
    calls = []

    def failing(start, end):
        calls.append((start, end))
        return False, {}

    assert load_days(session, failing, days=3) == []
    assert load_days(session, failing, days=3) == []
    assert len(calls) == 1  # the second load waits instead of hitting Garmin again
    garmin_cache.reset_throttle()
    assert len(load_days(session, _fetcher(calls), days=3)) == 3


def test_garmin_cache_keeps_values_a_failed_part_did_not_deliver(session):
    today = date.today()
    load_days(session, _fetcher([], {"steps": 1, "kcal_total": 2000, "weight_kg": 80.0,
                                     "activities": [{"name": "Lauf"}]}), days=2, today=today)
    # next fetch: weight and activity requests failed, so those keys are missing
    rows = load_days(session, _fetcher([], {"steps": 5, "kcal_total": 2100}), days=2, today=today, force=True)
    assert rows[-1].steps == 5 and rows[-1].weight_kg == 80.0 and rows[-1].activities == [{"name": "Lauf"}]


def test_garmin_day_without_data_is_stored_empty(session):
    today = date.today()
    calls = []

    def nothing(start, end):
        calls.append((start, end))
        return True, {}

    rows = load_days(session, nothing, days=2, today=today)
    assert len(rows) == 2 and rows[0].kcal_total is None
    load_days(session, nothing, days=2, today=today)
    assert len(calls) == 1


def test_day_summary(session):
    d = date(2026, 12, 6)
    session.add(GarminDaily(day=d, kcal_total=2600, steps=9000, weight_kg=80))
    session.commit()
    crud.log_food(session, FoodLogCreate(day=d, name="Lunch", kcal=2000, protein_g=150))
    crud.create_workout(session, WorkoutCreate(day=d, title="WOD", duration_min=30, kcal=200))
    s = crud.day_summaries(session, d - timedelta(days=1), d)
    assert s[0].balance is None and s[1].balance == -800 and s[1].protein_g == 150


def test_watch_recorded_workout_not_counted_twice(session):
    d = date(2026, 12, 6)
    session.add(GarminDaily(day=d, kcal_total=2600))
    session.commit()
    crud.log_food(session, FoodLogCreate(day=d, name="Lunch", kcal=2000))
    w = crud.create_workout(session, WorkoutCreate(day=d, title="WOD", duration_min=30, kcal=200,
                                                   recorded_on_watch=True))
    assert w.kcal == 200 and WorkoutRead.model_validate(w).recorded_on_watch
    s = crud.day_summaries(session, d, d)[0]
    assert s.kcal_strength == 0 and s.balance == -600
    crud.create_workout(session, WorkoutCreate(day=d, title="Skills", duration_min=20, kcal=100))
    assert crud.day_summaries(session, d, d)[0].balance == -700


def test_old_db_gets_new_workout_column(tmp_path):
    from sqlalchemy import inspect
    from app.db import make_engine
    old = make_engine(tmp_path / "old.db")
    with old.begin() as conn:  # the workout table as it was before recorded_on_watch existed
        conn.exec_driver_sql("CREATE TABLE workout (id INTEGER PRIMARY KEY, day DATE NOT NULL, title VARCHAR NOT NULL, "
                             "workout_type VARCHAR NOT NULL, intensity VARCHAR NOT NULL, duration_min FLOAT NOT NULL, "
                             "body_weight_kg FLOAT, note VARCHAR, kcal FLOAT NOT NULL, kcal_is_manual BOOLEAN NOT NULL, "
                             "created_at DATETIME NOT NULL)")
        conn.exec_driver_sql("INSERT INTO workout VALUES (1, '2026-12-05', 'Alt', 'crossfit', 'moderate', 30, 80, "
                             "NULL, 250, 1, '2026-12-05 10:00:00')")
    init_db(old)
    init_db(old)  # running it again must not fail
    assert "recorded_on_watch" in {c["name"] for c in inspect(old).get_columns("workout")}
    with Session(old) as s:
        assert crud.list_workouts(s, date(2026, 12, 1), date(2026, 12, 6))[0].recorded_on_watch is False


def _outlook_data(session, today, kg_per_day, balance, target):
    from app.models import GoalsUpdate
    crud.save_goals(session, GoalsUpdate(kcal_target=2000, protein_pct=30, carbs_pct=40, fat_pct=30, target_weight_kg=target))
    for i in range(1, 29):
        d = today - timedelta(days=i)
        session.add(GarminDaily(day=d, kcal_total=2500, weight_kg=85 - kg_per_day * (28 - i) if i % 2 else None))
        session.add(FoodLog(day=d, name="Tag", kcal=2500 + balance))
    session.commit()


def test_weight_outlook(session):
    today = date(2026, 12, 6)
    assert crud.weight_outlook(session, today)["eta_by_balance"] is None  # nothing there yet: all empty, no error
    assert crud.weight_outlook(session, today)["weight_kg"] is None
    _outlook_data(session, today, kg_per_day=0.05, balance=-750, target=80)
    session.add(FoodLog(day=today, name="Frühstück", kcal=300))  # today is not over and must not count
    session.add(GarminDaily(day=today, kcal_total=900))
    session.commit()
    o = crud.weight_outlook(session, today)
    assert o["avg_balance_kcal"] == -750 and o["balance_days"] == 28
    assert o["expected_kg_per_week"] == -0.7 and o["actual_kg_per_week"] == -0.35
    assert o["weight_kg"] == 83.8 and o["to_go_kg"] == 3.8   # mean of the last week's weigh-ins (83.65, 83.75, 83.85)
    assert o["eta_by_balance"] == today + timedelta(days=38)  # 3.8 kg at 0.7 kg per week
    assert o["eta_by_trend"] == today + timedelta(days=76)
    assert o["actual_pct_per_week"] == -0.42


def test_weight_outlook_wrong_direction_and_thin_data(session):
    today = date(2026, 12, 6)
    _outlook_data(session, today, kg_per_day=-0.05, balance=300, target=80)  # gaining, target is below
    o = crud.weight_outlook(session, today)
    assert o["expected_kg_per_week"] > 0 and o["eta_by_balance"] is None and o["eta_by_trend"] is None
    for r in session.exec(select(FoodLog)).all()[2:]:
        session.delete(r)
    for g in session.exec(select(GarminDaily)).all():
        if g.day < today - timedelta(days=3):
            g.weight_kg = None
    session.commit()
    o = crud.weight_outlook(session, today)  # two logged days, weigh-ins only within three days
    assert o["avg_balance_kcal"] is None and o["balance_days"] == 2 and o["actual_kg_per_week"] is None


def test_old_db_gets_target_weight_column(tmp_path):
    from app.db import make_engine
    old = make_engine(tmp_path / "old.db")
    with old.begin() as conn:  # the settings table as it was before target_weight_kg existed
        conn.exec_driver_sql("CREATE TABLE settings (id INTEGER PRIMARY KEY, kcal_target FLOAT NOT NULL, "
                             "protein_pct FLOAT NOT NULL, carbs_pct FLOAT NOT NULL, fat_pct FLOAT NOT NULL, "
                             "updated_at DATETIME NOT NULL)")
        conn.exec_driver_sql("INSERT INTO settings VALUES (1, 2200, 30, 40, 30, '2026-12-06 10:00:00')")
    init_db(old)
    with Session(old) as s:
        g = crud.get_goals(s)
        assert g.kcal_target == 2200 and g.target_weight_kg is None
