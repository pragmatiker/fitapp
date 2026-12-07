import os
from datetime import date

os.environ["FITAPP_DB"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel

from app import crud
from app.db import engine, init_db
from app.main import app


@pytest.fixture()
def client():
    SQLModel.metadata.drop_all(engine)
    init_db()
    with TestClient(app) as c:
        yield c


def log(client, day, exercises, title="Training"):
    r = client.post("/api/workouts", json={"day": day, "title": title, "duration_min": 45, "kcal": 100, "exercises": exercises})
    assert r.status_code == 200, r.text
    return r.json()


def test_key_folds_spelling_variants():
    assert crud.exercise_key("Back Squats") == crud.exercise_key(" back  squat ") == "back squat"
    assert crud.exercise_key("Shoulder Press") == "shoulder press"
    assert crud.exercise_key("Push-ups") == "push up"
    with pytest.raises(ValueError):
        crud.exercise_key("  ")


def test_sets_are_stored_and_exercise_is_reused(client):
    w = log(client, "2026-12-01", [{"exercise": "Deadlifts", "sets": [{"reps": 10, "weight_kg": 115}, {"reps": 8, "weight_kg": 115}]}])
    ex = w["exercises"][0]
    assert [(s["reps"], s["weight_kg"]) for s in ex["sets"]] == [(10, 115), (8, 115)]
    log(client, "2026-12-05", [{"exercise": "deadlift", "sets": [{"reps": 5, "weight_kg": 130}]}])
    found = client.get("/api/exercises", params={"q": "dead"}).json()
    assert len(found) == 1 and found[0]["name"] == "Deadlifts" and found[0]["kind"] == "weight_reps"


def test_kind_is_guessed_and_changeable(client):
    w = log(client, "2026-12-01", [
        {"exercise": "Assisted Pull-up", "sets": [{"reps": 7, "weight_kg": -10}]},
        {"exercise": "Hollow Hold", "sets": [{"duration_s": 30}]},
        {"exercise": "Dips", "sets": [{"reps": 10, "weight_kg": 20}]}])
    kinds = {e["exercise"]: client.get("/api/exercises", params={"q": e["exercise"]}).json()[0] for e in w["exercises"]}
    assert [k["kind"] for k in kinds.values()] == ["max_reps", "time", "weight_reps"]
    dips = kinds["Dips"]
    assert client.patch(f"/api/exercises/{dips['id']}", json={"kind": "max_reps"}).json()["kind"] == "max_reps"
    assert client.patch(f"/api/exercises/{dips['id']}", json={"name": "Ring Dips"}).json()["name"] == "Ring Dips"
    other = kinds["Hollow Hold"]
    assert client.patch(f"/api/exercises/{other['id']}", json={"name": "ring dip"}).status_code == 422
    assert client.patch("/api/exercises/999", json={"kind": "time"}).status_code == 404


def test_weight_progress_records(client):
    log(client, "2026-11-01", [{"exercise": "Deadlift", "sets": [{"reps": 10, "weight_kg": 110}, {"reps": 10, "weight_kg": 110}]}])
    log(client, "2026-12-01", [{"exercise": "Deadlift", "sets": [{"reps": 5, "weight_kg": 130}, {"reps": 1, "weight_kg": 150}]}])
    eid = client.get("/api/exercises").json()[0]["id"]
    p = client.get(f"/api/exercises/{eid}/progress").json()
    assert [s["day"] for s in p["sessions"]] == ["2026-11-01", "2026-12-01"]
    assert p["sessions"][0]["tonnage"] == 2200 and p["sessions"][1]["tonnage"] == 800
    assert p["records"]["est_1rm"] == 151.7                       # 130 x (1 + 5/30) beats one rep at 150, which counts as 150
    assert p["records"]["rep_max"]["5"] == 130 and p["records"]["rep_max"]["10"] == 110 and p["records"]["rep_max"]["1"] == 150
    assert p["sessions"][0]["best_1rm"] == 146.7                  # 110 x (1 + 10/30)
    assert p["last"]["day"] == "2026-12-01"
    assert [m["month"] for m in p["monthly"]] == ["2026-11", "2026-12"]


def test_progress_range_limits_sessions_not_records(client):
    log(client, "2020-01-01", [{"exercise": "Back Squat", "sets": [{"reps": 5, "weight_kg": 200}]}])
    log(client, date.today().isoformat(), [{"exercise": "Back Squat", "sets": [{"reps": 5, "weight_kg": 100}]}])
    eid = client.get("/api/exercises").json()[0]["id"]
    p = client.get(f"/api/exercises/{eid}/progress", params={"days": 30}).json()
    assert len(p["sessions"]) == 1 and p["records"]["rep_max"]["5"] == 200


def test_bodyweight_and_hold_progress(client):
    log(client, "2026-12-01", [{"exercise": "Assisted Pull-up", "sets": [{"reps": 7, "weight_kg": -10}, {"reps": 8, "weight_kg": -10}]},
                               {"exercise": "Plank", "sets": [{"duration_s": 60}, {"duration_s": 75}]}])
    ids = {e["name"]: e["id"] for e in client.get("/api/exercises").json()}
    pu = client.get(f"/api/exercises/{ids['Assisted Pull-up']}/progress").json()
    assert pu["records"]["reps_by_weight"] == [{"weight_kg": -10, "reps": 8}] and pu["records"]["est_1rm"] is None
    assert pu["sessions"][0]["tonnage"] == 0
    pl = client.get(f"/api/exercises/{ids['Plank']}/progress").json()
    assert pl["records"]["longest_s"] == 75


def test_legacy_rows_are_migrated(client):
    from sqlalchemy import text
    with Session(engine) as s:
        for col_sql in ("sets INTEGER", "reps INTEGER", "added_weight_kg FLOAT", "duration_s INTEGER"):
            s.execute(text(f"ALTER TABLE workout_exercise ADD COLUMN {col_sql}"))
        s.execute(text("INSERT INTO workout (id, day, title, workout_type, intensity, duration_min, recorded_on_watch, kcal, kcal_is_manual, created_at) "
                       "VALUES (1, '2026-12-01', 'Alt', 'calisthenics', 'moderate', 30, 0, 100, 1, '2026-12-01 10:00:00')"))
        s.execute(text("INSERT INTO workout_exercise (id, workout_id, position, exercise, sets, reps, added_weight_kg) "
                       "VALUES (1, 1, 0, 'Dips', 3, 10, -20)"))
        s.execute(text("INSERT INTO workout_exercise (id, workout_id, position, exercise) VALUES (2, 1, 1, 'Plank')"))
        s.commit()
        crud.migrate_legacy_workout_sets(s)
        crud.migrate_legacy_workout_sets(s)    # second run changes nothing
    w = client.get("/api/workouts", params={"start": "2026-12-01", "end": "2026-12-01"}).json()[0]
    dips, plank = w["exercises"]
    assert [(x["reps"], x["weight_kg"]) for x in dips["sets"]] == [(10, -20)] * 3 and dips["exercise_id"]
    assert plank["sets"] == [] and plank["exercise_id"]
    assert client.get("/api/exercises", params={"q": "dips"}).json()[0]["kind"] == "max_reps"


def test_abbreviations_and_hyphens_fold():
    from app.crud import exercise_key as k
    assert k("Single Leg RDL") == k("single leg romanian deadlift") == "single leg romanian deadlift"
    assert k("DB Bench Press") == k("Dumbbell Bench Press")
    assert k("Toes-to-Bars") == k("T2B") == "toes to bar"
    assert k("Pull-ups") == k("pull up")


def test_resolve_and_merge_leave_an_alias(client):
    log(client, "2026-12-01", [{"exercise": "Pushup", "sets": [{"reps": 20}]}])
    log(client, "2026-12-02", [{"exercise": "Push-up", "sets": [{"reps": 25}]}])
    ids = {e["name"]: e["id"] for e in client.get("/api/exercises").json()}
    assert set(ids) == {"Pushup", "Push-up"}
    assert client.post(f"/api/exercises/{ids['Pushup']}/merge", json={"into_id": ids["Pushup"]}).status_code == 422
    assert client.post("/api/exercises/999/merge", json={"into_id": ids["Push-up"]}).status_code == 404
    merged = client.post(f"/api/exercises/{ids['Pushup']}/merge", json={"into_id": ids["Push-up"]}).json()
    assert merged["name"] == "Push-up" and [a["name"] for a in merged["aliases"]] == ["Pushup"]
    assert len(client.get("/api/exercises").json()) == 1
    assert client.get("/api/exercises/resolve", params={"name": "pushups"}).json()["id"] == ids["Push-up"]
    assert client.get("/api/exercises/resolve", params={"name": "nothing like it"}).json() is None
    log(client, "2026-12-03", [{"exercise": "Pushup", "sets": [{"reps": 30}]}])       # alias, no new exercise
    p = client.get(f"/api/exercises/{ids['Push-up']}/progress").json()
    assert len(p["sessions"]) == 3 and len(client.get("/api/exercises").json()) == 1
    assert client.get("/api/exercises", params={"q": "pushup"}).json()[0]["id"] == ids["Push-up"]


def test_overview_and_trend(client):
    for day, reps in (("2026-11-01", 5), ("2026-11-08", 5), ("2026-11-15", 8), ("2026-11-22", 8)):
        log(client, day, [{"exercise": "Pull-up", "sets": [{"reps": reps}]}])
    log(client, "2026-11-23", [{"exercise": "Plank", "sets": [{"duration_s": 60}]}])
    o = client.get("/api/exercises/overview").json()
    assert [x["name"] for x in o] == ["Plank", "Pull-up"]
    pu = o[1]
    assert pu["trend"] == "up" and pu["best"] == 8 and pu["last"]["day"] == "2026-11-22" and pu["sessions"] == 4
    assert o[0]["trend"] is None and o[0]["best"] == 60


def test_rekey_merges_exercises_that_now_share_a_key(client):
    from sqlalchemy import text
    log(client, "2026-12-01", [{"exercise": "Pull-up", "sets": [{"reps": 5}]}])
    with Session(engine) as s:
        s.execute(text("UPDATE exercise SET key = 'pull-up'"))         # key as the old function wrote it
        s.commit()
        crud.rekey_exercises(s)
    assert client.get("/api/exercises/resolve", params={"name": "pull up"}).json()["name"] == "Pull-up"


def test_workout_detail_flags_records_at_the_time(client):
    log(client, "2026-11-01", [{"exercise": "Deadlift", "sets": [{"reps": 5, "weight_kg": 100}]}])
    w = log(client, "2026-12-01", [{"exercise": "Deadlift", "sets": [
        {"reps": 5, "weight_kg": 100}, {"reps": 5, "weight_kg": 110}, {"reps": 5, "weight_kg": 105}]},
        {"exercise": "Assisted Pull-up", "sets": [{"reps": 6, "weight_kg": -10}]}])
    d = client.get(f"/api/workouts/{w['id']}").json()
    dl, pu = d["exercises"]
    assert [s["pr"] for s in dl["sets"]] == [False, True, False]     # 100 equals the old best, 110 beats it, 105 does not beat 110
    assert dl["sets"][1]["est_1rm"] == 128.3 and dl["kind"] == "weight_reps"
    assert pu["sets"][0]["pr"] is False and pu["kind"] == "max_reps"   # first time: nothing to beat
    later = log(client, "2026-12-02", [{"exercise": "Deadlift", "sets": [{"reps": 5, "weight_kg": 108}]}])
    assert client.get(f"/api/workouts/{later['id']}").json()["exercises"][0]["sets"][0]["pr"] is False   # 110 was logged before
    first = client.get(f"/api/workouts/{client.get('/api/workouts', params={'start': '2026-11-01', 'end': '2026-11-01'}).json()[0]['id']}").json()
    assert first["exercises"][0]["sets"][0]["pr"] is False
    assert client.get("/api/workouts/999").status_code == 404


def test_update_workout_replaces_everything(client):
    w = client.post("/api/workouts", json={"day": "2026-12-01", "title": "Alt", "duration_min": 60, "body_weight_kg": 80,
                                           "workout_type": "calisthenics", "intensity": "moderate",
                                           "exercises": [{"exercise": "Dips", "sets": [{"reps": 10}] * 3}]}).json()
    assert w["kcal"] == 304 and not w["kcal_is_manual"]               # 3.8 x 80 kg x 1 h
    r = client.put(f"/api/workouts/{w['id']}", json={"day": "2026-12-02", "title": "Neu", "duration_min": 30, "workout_type": "calisthenics",
                                                     "intensity": "vigorous", "exercises": [{"exercise": "dips", "sets": [{"reps": 12}]},
                                                                                           {"exercise": "Plank", "sets": [{"duration_s": 60}]}]})
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["id"] == w["id"] and new["day"] == "2026-12-02" and new["title"] == "Neu" and new["kcal"] == 320   # 8 x 80 kg x 0.5 h, weight kept
    assert [e["exercise"] for e in new["exercises"]] == ["Dips", "Plank"] and [len(e["sets"]) for e in new["exercises"]] == [1, 1]
    assert len(client.get("/api/workouts", params={"start": "2026-12-01", "end": "2026-12-02"}).json()) == 1
    typed = client.put(f"/api/workouts/{w['id']}", json={"day": "2026-12-02", "title": "Neu", "duration_min": 30, "kcal": 111}).json()
    assert typed["kcal"] == 111 and typed["kcal_is_manual"] and typed["exercises"] == []
    assert client.put("/api/workouts/999", json={"day": "2026-12-02", "title": "x", "duration_min": 30, "kcal": 1}).status_code == 404
    from sqlmodel import select
    from app.models import WorkoutSet
    with Session(engine) as s:
        assert s.exec(select(WorkoutSet)).all() == []                    # old sets are gone with their exercises
