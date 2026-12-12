"""Persistence helpers used by the API routers. All functions take an open Session and commit."""

from __future__ import annotations

import os
import zlib
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import text
from sqlmodel import Session, col, func, or_, select

from .models import (
    ApiKey,
    ApiKeyStatus,
    BodyMeasurement,
    BodyMeasurementSave,
    DaySummary,
    Exercise,
    ExerciseAlias,
    ExerciseKind,
    ExerciseUpdate,
    FoodItem,
    FoodItemCreate,
    FoodItemUpdate,
    FoodLog,
    FoodLogCreate,
    FoodLogFromBarcode,
    FoodLogUpdate,
    GarminDaily,
    GoalsRead,
    GoalsUpdate,
    MEASUREMENT_SITES,
    Intensity,
    LogSource,
    MealTemplate,
    MealTemplateFromDay,
    MealTemplateItem,
    MealTemplateLog,
    Settings,
    Workout,
    WorkoutCreate,
    WorkoutDetail,
    WorkoutExercise,
    WorkoutExerciseDetail,
    WorkoutSet,
    WorkoutSetDetail,
    WorkoutType,
    utcnow,
)


def ping(session: Session) -> None:
    """Raise if the database cannot answer a trivial query (used by /api/health)."""
    session.exec(text("SELECT 1"))


class NotFound(LookupError):
    """Raised when a referenced row doesn't exist. Routers can map it to HTTP 404."""


# --------------------------------------------------------------------------- food catalog
def normalize_barcode(barcode: str) -> str:
    return "".join(ch for ch in barcode if ch.isdigit()) or barcode.strip()


def get_food_by_barcode(session: Session, barcode: str) -> FoodItem | None:
    return session.exec(select(FoodItem).where(FoodItem.barcode == normalize_barcode(barcode))).first()


def upsert_food(session: Session, data: FoodItemCreate) -> FoodItem:
    """Insert a catalog item, or update the existing one with the same barcode."""
    values = data.model_dump()
    values["barcode"] = normalize_barcode(values["barcode"])
    item = get_food_by_barcode(session, values["barcode"])
    if item is None:
        item = FoodItem(**values)
    else:
        item.sqlmodel_update(values)
        item.updated_at = utcnow()
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


def update_food(session: Session, food_id: int, data: FoodItemUpdate) -> FoodItem:
    item = session.get(FoodItem, food_id)
    if item is None:
        raise NotFound(f"food item {food_id}")
    item.sqlmodel_update(data.model_dump(exclude_unset=True))
    item.updated_at = utcnow()
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


def search_foods(session: Session, q: str = "", limit: int = 50) -> list[FoodItem]:
    stmt = select(FoodItem).order_by(FoodItem.name).limit(limit)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(col(FoodItem.name).ilike(like), col(FoodItem.brand).ilike(like),
                              col(FoodItem.barcode).like(like)))
    return list(session.exec(stmt))


def delete_food(session: Session, food_id: int) -> None:
    item = session.get(FoodItem, food_id)
    if item is None:
        raise NotFound(f"food item {food_id}")
    session.delete(item)  # existing log entries keep their macros, food_item_id becomes NULL
    session.commit()


# --------------------------------------------------------------------------- food log
def log_food(session: Session, data: FoodLogCreate) -> FoodLog:
    entry = FoodLog(**data.model_dump())
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


def log_food_from_barcode(session: Session, data: FoodLogFromBarcode) -> FoodLog:
    item = get_food_by_barcode(session, data.barcode)
    if item is None:
        raise NotFound(f"barcode {data.barcode}")
    f = data.grams / 100.0
    entry = FoodLog(
        day=data.day, eaten_at=data.eaten_at, meal=data.meal, note=data.note,
        name=item.name if not item.brand else f"{item.name} ({item.brand})",
        grams=data.grams, food_item_id=item.id, source=LogSource.catalog,
        kcal=round(item.kcal_100g * f), protein_g=round(item.protein_100g * f, 1),
        carbs_g=round(item.carbs_100g * f, 1), fat_g=round(item.fat_100g * f, 1),
    )
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


def food_log_for_day(session: Session, day: date) -> list[FoodLog]:
    return list(session.exec(select(FoodLog).where(FoodLog.day == day).order_by(FoodLog.eaten_at, FoodLog.id)))


def update_food_log(session: Session, entry_id: int, data: FoodLogUpdate) -> FoodLog:
    entry = session.get(FoodLog, entry_id)
    if entry is None:
        raise NotFound(f"food log {entry_id}")
    sent = data.model_dump(exclude_unset=True)
    if "grams" in sent:
        if data.grams is None:
            raise ValueError("grams must be a number")
        if not entry.grams:
            raise ValueError("this entry has no amount to change")
        factor = data.grams / entry.grams   # kcal and macros were copied at log time, so they scale with the amount
        for field in ("kcal", "protein_g", "carbs_g", "fat_g"):
            setattr(entry, field, round(getattr(entry, field) * factor, 2))
        entry.grams = data.grams
    if "meal" in sent:
        entry.meal = data.meal
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


def delete_food_log(session: Session, entry_id: int) -> None:
    entry = session.get(FoodLog, entry_id)
    if entry is None:
        raise NotFound(f"food log {entry_id}")
    session.delete(entry)
    session.commit()


# --------------------------------------------------------------------------- meal templates
# Template items are copies, like food_log rows: editing the day afterwards or a catalog item never changes a template,
# and logging a template makes ordinary food_log rows that can be changed or deleted one by one.
ITEM_FIELDS = ("name", "grams", "kcal", "protein_g", "carbs_g", "fat_g", "food_item_id", "source")


def _template_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ValueError("template name is empty")
    return name


def _template(session: Session, template_id: int) -> MealTemplate:
    template = session.get(MealTemplate, template_id)
    if template is None:
        raise NotFound(f"meal template {template_id}")
    return template


def list_meal_templates(session: Session) -> list[MealTemplate]:
    return list(session.exec(select(MealTemplate).order_by(func.lower(MealTemplate.name), MealTemplate.id)))


def create_meal_template(session: Session, data: MealTemplateFromDay) -> MealTemplate:
    name = _template_name(data.name)
    entries = [e for e in food_log_for_day(session, data.day) if e.meal == data.meal]
    if not entries:
        raise ValueError("nothing logged for this meal")
    template = MealTemplate(name=name, meal=data.meal)
    template.items = [MealTemplateItem(position=i, **{k: getattr(e, k) for k in ITEM_FIELDS})
                      for i, e in enumerate(entries)]
    session.add(template)
    session.commit()
    session.refresh(template)
    return template


def rename_meal_template(session: Session, template_id: int, name: str) -> MealTemplate:
    template = _template(session, template_id)
    template.name = _template_name(name)
    session.add(template)
    session.commit()
    session.refresh(template)
    return template


def delete_meal_template(session: Session, template_id: int) -> None:
    session.delete(_template(session, template_id))
    session.commit()


def log_meal_template(session: Session, template_id: int, data: MealTemplateLog) -> list[FoodLog]:
    template = _template(session, template_id)
    entries = [FoodLog(day=data.day, meal=data.meal, eaten_at=data.eaten_at, **{k: getattr(i, k) for k in ITEM_FIELDS})
               for i in template.items]
    session.add_all(entries)
    session.commit()
    for e in entries:
        session.refresh(e)
    return entries


# --------------------------------------------------------------------------- body measurements
def save_measurement(session: Session, data: BodyMeasurementSave) -> BodyMeasurement | None:
    """Store the sent sites for a day (one row per day). Returns None when the day has no value left."""
    sent = [k for k in MEASUREMENT_SITES if k in data.model_fields_set]
    if not sent:
        raise ValueError("no measurement sent")
    row = session.exec(select(BodyMeasurement).where(BodyMeasurement.day == data.day)).first() \
        or BodyMeasurement(day=data.day)
    for k in sent:
        setattr(row, k, getattr(data, k))
    if all(getattr(row, k) is None for k in MEASUREMENT_SITES):
        if row.id is not None:
            session.delete(row)
            session.commit()
        return None
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def list_measurements(session: Session) -> list[BodyMeasurement]:
    """All days with a measurement, newest first."""
    return list(session.exec(select(BodyMeasurement).order_by(col(BodyMeasurement.day).desc())))


def measurement_summary(session: Session, today: date | None = None) -> dict:
    """Per site: the last value, the day it was measured, the change to the value measured before it, and the count."""
    today = today or date.today()
    rows = list_measurements(session)
    sites = {}
    for k in MEASUREMENT_SITES:
        have = [(r.day, getattr(r, k)) for r in rows if getattr(r, k) is not None]
        if not have:
            sites[k] = None
            continue
        (d, v), prev = have[0], (have[1][1] if len(have) > 1 else None)
        sites[k] = {"day": d, "value": v, "change": round(v - prev, 1) if prev is not None else None, "count": len(have)}
    last = max((s["day"] for s in sites.values() if s), default=None)
    return {"sites": sites, "last_day": last, "days_ago": (today - last).days if last else None}


def body_composition(session: Session, start: date, end: date) -> list[GarminDaily]:
    """Days in the range that have body composition values from the Garmin cache, oldest first."""
    return list(session.exec(select(GarminDaily).where(
        GarminDaily.day >= start, GarminDaily.day <= end,
        or_(col(GarminDaily.body_fat_pct).is_not(None), col(GarminDaily.muscle_mass_kg).is_not(None),
            col(GarminDaily.body_water_pct).is_not(None))).order_by(GarminDaily.day)))


# --------------------------------------------------------------------------- workouts
def garmin_days(session: Session, start: date, end: date) -> list[GarminDaily]:
    """Cached Garmin rows in [start, end], oldest first (recovery data for the coach)."""
    return list(session.exec(select(GarminDaily).where(GarminDaily.day >= start, GarminDaily.day <= end)
                             .order_by(GarminDaily.day)))


def latest_weight(session: Session) -> float | None:
    return session.exec(
        select(GarminDaily.weight_kg).where(col(GarminDaily.weight_kg).is_not(None)).order_by(col(GarminDaily.day).desc())
    ).first()


def _build_exercises(session: Session, data: WorkoutCreate) -> list[WorkoutExercise]:
    out = []
    for i, ex in enumerate(data.exercises):
        exercise = get_or_create_exercise(session, ex.exercise, ex.kind, ex.sets)
        out.append(WorkoutExercise(
            exercise=exercise.name, exercise_id=exercise.id, note=ex.note, position=i,
            sets=[WorkoutSet(**st.model_dump(), position=j) for j, st in enumerate(ex.sets)]))
    return out


def create_workout(session: Session, data: WorkoutCreate) -> Workout:
    """Save a workout with its exercises and sets. No kcal is stored: only the watch counts as burned."""
    workout = Workout(**data.model_dump(exclude={"exercises"}))
    workout.exercises = _build_exercises(session, data)
    session.add(workout)
    session.commit()
    session.refresh(workout)
    return workout


def update_workout(session: Session, workout_id: int, data: WorkoutCreate) -> Workout:
    """Replace a workout with corrected values: same row and id, new fields, exercises and sets."""
    workout = session.get(Workout, workout_id)
    if workout is None:
        raise NotFound(f"workout {workout_id}")
    for key, value in data.model_dump(exclude={"exercises"}).items():
        setattr(workout, key, value)
    workout.exercises = _build_exercises(session, data)    # old rows go with delete-orphan
    session.commit()
    session.refresh(workout)
    return workout


def get_workout(session: Session, workout_id: int) -> Workout:
    workout = session.get(Workout, workout_id)
    if workout is None:
        raise NotFound(f"workout {workout_id}")
    return workout


def _is_record(kind: ExerciseKind, rec: dict, reps: int | None, weight: float | None, duration: int | None) -> bool:
    """Does this set beat the records in `rec` (shape of exercise_progress()["records"])? Never without history."""
    if kind == ExerciseKind.time:
        return rec["longest_s"] is not None and bool(duration) and duration > rec["longest_s"]
    if not reps:
        return False
    if kind == ExerciseKind.weight_reps:
        e = estimated_1rm(reps, weight)
        return (e is not None and rec["est_1rm"] is not None
                and (round(e, 1) > rec["est_1rm"] or (reps <= 10 and weight > rec["rep_max"].get(str(reps), 0))))
    if not rec["reps_by_weight"]:
        return False
    w = weight or 0.0
    same = next((x for x in rec["reps_by_weight"] if x["weight_kg"] == w), None)
    return reps > same["reps"] if same else w > max(x["weight_kg"] for x in rec["reps_by_weight"])


def _fold_record(kind: ExerciseKind, rec: dict, reps: int | None, weight: float | None, duration: int | None) -> None:
    """Add a set to the records, so a later set of the same workout must beat it too."""
    if duration:
        rec["longest_s"] = max(rec["longest_s"] or 0, duration)
    if not reps:
        return
    e = estimated_1rm(reps, weight)
    if e is not None:
        rec["est_1rm"] = max(rec["est_1rm"] or 0, round(e, 1))
        for n in range(1, min(reps, 10) + 1):
            rec["rep_max"][str(n)] = max(rec["rep_max"].get(str(n), 0), weight)
    w = weight or 0.0
    same = next((x for x in rec["reps_by_weight"] if x["weight_kg"] == w), None)
    if same:
        same["reps"] = max(same["reps"], reps)
    else:
        rec["reps_by_weight"].append({"weight_kg": w, "reps": reps})


def workout_detail(session: Session, workout_id: int) -> WorkoutDetail:
    """A workout with, per set, its 1RM estimate and whether it was a record at the time (against all earlier workouts)."""
    workout = get_workout(session, workout_id)
    detail = WorkoutDetail.model_validate(workout)
    for ex_row, ex_out in zip(workout.exercises, detail.exercises):
        exercise = session.get(Exercise, ex_row.exercise_id) if ex_row.exercise_id else None
        kind = exercise.kind if exercise else None
        ex_out.kind = kind
        rec = None
        if exercise:
            prior = exercise_progress(session, exercise.id, before=(workout.day, workout.id))["records"]
            rec = {**prior, "rep_max": dict(prior["rep_max"]), "reps_by_weight": [dict(x) for x in prior["reps_by_weight"]]}
        for st in ex_out.sets:
            st.est_1rm = _r(estimated_1rm(st.reps, st.weight_kg))
            if rec is not None:
                st.pr = _is_record(kind, rec, st.reps, st.weight_kg, st.duration_s)
                _fold_record(kind, rec, st.reps, st.weight_kg, st.duration_s)
    return detail


def list_workouts(session: Session, start: date, end: date) -> list[Workout]:
    return list(session.exec(
        select(Workout).where(Workout.day >= start, Workout.day <= end)
        .order_by(col(Workout.day).desc(), col(Workout.id).desc())))


def delete_workout(session: Session, workout_id: int) -> None:
    workout = session.get(Workout, workout_id)
    if workout is None:
        raise NotFound(f"workout {workout_id}")
    session.delete(workout)
    session.commit()


# --------------------------------------------------------------------------- exercises and progression
EXERCISE_ABBREVIATIONS = {
    "rdl": "romanian deadlift", "db": "dumbbell", "kb": "kettlebell", "bb": "barbell", "ohp": "overhead press",
    "t2b": "toes to bar", "ttb": "toes to bar", "c2b": "chest to bar", "hspu": "handstand push up", "sl": "single leg",
}


def exercise_key(name: str) -> str:
    """Spelling-proof identity: lower case, hyphens as spaces, common abbreviations written out (RDL = romanian deadlift),
    plural 's' of the last word dropped ("Back Squats" = "back squat")."""
    words: list[str] = []
    for w in name.lower().replace("-", " ").split():
        words.extend(EXERCISE_ABBREVIATIONS.get(w, w).split())
    if not words:
        raise ValueError("exercise name is empty")
    last = words[-1]
    if len(last) >= 3 and last.endswith("s") and not last.endswith(("ss", "us", "is")):
        words[-1] = last[:-1]
    return " ".join(words)


def infer_kind(sets) -> ExerciseKind:
    """Guess what counts as progress from a first logged set; the user can change it later."""
    if any(s.duration_s and not s.reps for s in sets):
        return ExerciseKind.time
    if any((s.weight_kg or 0) > 0 for s in sets):
        return ExerciseKind.weight_reps
    return ExerciseKind.max_reps


def resolve_exercise(session: Session, name: str) -> Exercise | None:
    """The exercise a typed name stands for: by its key, else through an alias left by a merge."""
    try:
        key = exercise_key(name)
    except ValueError:
        return None
    exercise = session.exec(select(Exercise).where(Exercise.key == key)).first()
    if exercise is None:
        alias = session.exec(select(ExerciseAlias).where(ExerciseAlias.key == key)).first()
        exercise = session.get(Exercise, alias.exercise_id) if alias else None
    return exercise


def get_or_create_exercise(session: Session, name: str, kind: ExerciseKind | None = None, sets=()) -> Exercise:
    exercise = resolve_exercise(session, name)
    if exercise is None:
        exercise = Exercise(key=exercise_key(name), name=" ".join(name.split()), kind=kind or infer_kind(sets))
        session.add(exercise)
        session.flush()
    return exercise


def merge_exercises(session: Session, source_id: int, target_id: int) -> Exercise:
    """Fold one exercise into another: its workouts move over and its name stays findable as an alias."""
    if source_id == target_id:
        raise ValueError("an exercise cannot be merged into itself")
    source, target = session.get(Exercise, source_id), session.get(Exercise, target_id)
    if source is None or target is None:
        raise NotFound(f"exercise {source_id if source is None else target_id}")
    for we in session.exec(select(WorkoutExercise).where(WorkoutExercise.exercise_id == source_id)):
        we.exercise_id, we.exercise = target.id, target.name
    for alias in list(source.aliases):
        alias.exercise_id = target.id
    if not session.exec(select(ExerciseAlias).where(ExerciseAlias.key == source.key)).first():
        session.add(ExerciseAlias(key=source.key, name=source.name, exercise_id=target.id))
    session.flush()
    session.refresh(source)
    session.delete(source)
    session.commit()
    session.refresh(target)
    return target


def rekey_exercises(session: Session) -> None:
    """Recompute every key after exercise_key changed; exercises that now share a key are merged."""
    for exercise in list(session.exec(select(Exercise).order_by(col(Exercise.id)))):
        key = exercise_key(exercise.name)
        if key == exercise.key:
            continue
        other = session.exec(select(Exercise).where(Exercise.key == key, Exercise.id != exercise.id)).first()
        if other:
            merge_exercises(session, exercise.id, other.id)
        else:
            exercise.key = key
            session.commit()


def search_exercises(session: Session, q: str = "", limit: int = 50) -> list[Exercise]:
    stmt = select(Exercise).order_by(col(Exercise.name))
    if q.strip():
        key = exercise_key(q)
        alias_ids = select(ExerciseAlias.exercise_id).where(col(ExerciseAlias.key).contains(key))
        stmt = stmt.where(or_(col(Exercise.key).contains(key), col(Exercise.id).in_(alias_ids)))
    return list(session.exec(stmt.limit(limit)))


def update_exercise(session: Session, exercise_id: int, data: ExerciseUpdate) -> Exercise:
    exercise = session.get(Exercise, exercise_id)
    if exercise is None:
        raise NotFound(f"exercise {exercise_id}")
    if data.name is not None:
        key = exercise_key(data.name)
        other = session.exec(select(Exercise).where(Exercise.key == key, Exercise.id != exercise_id)).first()
        if other:
            raise ValueError(f"'{other.name}' already exists")
        exercise.key, exercise.name = key, " ".join(data.name.split())
        for we in session.exec(select(WorkoutExercise).where(WorkoutExercise.exercise_id == exercise_id)):
            we.exercise = exercise.name
    if data.kind is not None:
        exercise.kind = data.kind
    session.commit()
    session.refresh(exercise)
    return exercise


def estimated_1rm(reps: int | None, weight_kg: float | None) -> float | None:
    """Epley: weight x (1 + reps / 30). One rep is the weight itself. None for sets without load."""
    if not reps or not weight_kg or weight_kg <= 0:
        return None
    return weight_kg if reps == 1 else weight_kg * (1 + reps / 30)


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def exercise_progress(session: Session, exercise_id: int, days: int | None = None, today: date | None = None,
                      before: tuple[date, int] | None = None) -> dict:
    """History of one exercise: sessions (oldest first), records over all time, monthly totals, last session.

    Which numbers matter follows `kind`: weight_reps has estimated 1RM, rep maxima (best weight for at least n reps)
    and tonnage (reps x weight); max_reps has the best reps per added weight or assistance; time has the longest hold.
    `days` only limits `sessions` and `monthly`; records and `last` always look at everything.
    `before=(day, workout_id)` leaves out that workout and everything after it (records as they were at that time).
    """
    exercise = session.get(Exercise, exercise_id)
    if exercise is None:
        raise NotFound(f"exercise {exercise_id}")
    stmt = (select(WorkoutSet, Workout.day, Workout.id, Workout.title, WorkoutExercise.id)
            .join(WorkoutExercise, col(WorkoutSet.workout_exercise_id) == col(WorkoutExercise.id))
            .join(Workout, col(WorkoutExercise.workout_id) == col(Workout.id))
            .where(WorkoutExercise.exercise_id == exercise_id))
    if before:
        stmt = stmt.where(or_(col(Workout.day) < before[0], (col(Workout.day) == before[0]) & (col(Workout.id) < before[1])))
    rows = session.exec(stmt.order_by(col(Workout.day), col(Workout.id), col(WorkoutExercise.position), col(WorkoutSet.position))).all()

    sessions: dict[int, dict] = {}
    rm: dict[int, float] = {}
    by_weight: dict[float, int] = {}
    best_1rm, longest = None, None
    for st, day, workout_id, title, we_id in rows:
        e1 = estimated_1rm(st.reps, st.weight_kg)
        sess = sessions.setdefault(we_id, {"day": day, "workout_id": workout_id, "title": title, "sets": [],
                                           "best_1rm": None, "tonnage": 0.0, "reps": 0, "max_reps": 0, "longest_s": None})
        sess["sets"].append({"reps": st.reps, "weight_kg": st.weight_kg, "duration_s": st.duration_s, "est_1rm": _r(e1)})
        sess["reps"] += st.reps or 0
        sess["max_reps"] = max(sess["max_reps"], st.reps or 0)
        if st.reps and st.weight_kg and st.weight_kg > 0:
            sess["tonnage"] += st.reps * st.weight_kg
        if e1 is not None:
            sess["best_1rm"] = max(sess["best_1rm"] or 0, e1)
            best_1rm = max(best_1rm or 0, e1)
            for n in range(1, min(st.reps, 10) + 1):
                rm[n] = max(rm.get(n, 0), st.weight_kg)
        if st.reps:
            w = st.weight_kg or 0.0
            by_weight[w] = max(by_weight.get(w, 0), st.reps)
        if st.duration_s:
            sess["longest_s"] = max(sess["longest_s"] or 0, st.duration_s)
            longest = max(longest or 0, st.duration_s)

    ordered = list(sessions.values())
    last = ordered[-1] if ordered else None
    if days is not None:
        cutoff = (today or date.today()) - timedelta(days=days)
        ordered = [x for x in ordered if x["day"] >= cutoff]
    monthly: dict[str, dict] = {}
    for x in ordered:
        m = monthly.setdefault(x["day"].strftime("%Y-%m"), {"month": x["day"].strftime("%Y-%m"), "tonnage": 0.0, "reps": 0})
        m["tonnage"] += x["tonnage"]
        m["reps"] += x["reps"]
    for x in [*ordered, *([last] if last else [])]:
        x["tonnage"] = round(x["tonnage"], 1)
        x["best_1rm"] = _r(x["best_1rm"])
    return {
        "exercise": {"id": exercise.id, "name": exercise.name, "kind": exercise.kind},
        "records": {"est_1rm": _r(best_1rm), "rep_max": {str(n): w for n, w in sorted(rm.items())},
                    "reps_by_weight": [{"weight_kg": w, "reps": r} for w, r in sorted(by_weight.items())],
                    "longest_s": longest},
        "sessions": ordered,
        "monthly": [{**m, "tonnage": round(m["tonnage"], 1)} for m in monthly.values()],
        "last": last,
    }


def exercise_overview(session: Session) -> list[dict]:
    """One line per exercise that was ever logged: last session, best value, and a trend (last k sessions vs the k before)."""
    out = []
    for exercise in session.exec(select(Exercise)):
        p = exercise_progress(session, exercise.id)
        sessions = [x for x in p["sessions"]]
        if not sessions:
            continue
        rec, kind = p["records"], exercise.kind
        if kind == ExerciseKind.weight_reps:
            best, metric = rec["est_1rm"], [x["best_1rm"] or 0 for x in sessions]
        elif kind == ExerciseKind.max_reps:
            hardest = rec["reps_by_weight"][-1] if rec["reps_by_weight"] else None
            best, metric = (hardest or {}).get("reps"), [x["max_reps"] for x in sessions]
        else:
            best, metric = rec["longest_s"], [x["longest_s"] or 0 for x in sessions]
        trend = None
        k = min(3, len(metric) // 2)
        if k:
            recent, before = sum(metric[-k:]) / k, sum(metric[-2 * k:-k]) / k
            if before:
                change = recent / before - 1
                trend = "up" if change > 0.02 else "down" if change < -0.02 else "flat"
        out.append({"id": exercise.id, "name": exercise.name, "kind": kind, "last": sessions[-1], "best": best,
                    "best_weight_kg": (rec["reps_by_weight"][-1]["weight_kg"] if kind == ExerciseKind.max_reps and rec["reps_by_weight"] else None),
                    "trend": trend, "sessions": len(sessions)})
    return sorted(out, key=lambda x: (x["last"]["day"], x["last"]["workout_id"]), reverse=True)


def migrate_legacy_workout_sets(session: Session) -> None:
    """Older databases keep one row per exercise with sets / reps / added_weight_kg / duration_s.
    Turn those into WorkoutSet rows and link every exercise to the library. Safe to run on every start."""
    cols = {r[1] for r in session.connection().exec_driver_sql("PRAGMA table_info(workout_exercise)")}
    legacy = {"sets", "reps", "added_weight_kg", "duration_s"} <= cols
    select_sql = "SELECT id, exercise, sets, reps, added_weight_kg, duration_s FROM workout_exercise WHERE exercise_id IS NULL" \
        if legacy else "SELECT id, exercise, NULL, NULL, NULL, NULL FROM workout_exercise WHERE exercise_id IS NULL"
    rows = session.connection().exec_driver_sql(select_sql).all()
    for we_id, name, count, reps, weight, duration in rows:
        if not name or not name.strip():
            continue
        has_sets = session.exec(select(WorkoutSet.id).where(WorkoutSet.workout_exercise_id == we_id)).first()
        sets = []
        if not has_sets and any(v is not None for v in (reps, weight, duration)):
            sets = [WorkoutSet(workout_exercise_id=we_id, position=i, reps=reps, weight_kg=weight, duration_s=duration)
                    for i in range(count if count and count > 0 else 1)]
        exercise = get_or_create_exercise(session, name, None, sets)
        session.add_all(sets)
        session.execute(text("UPDATE workout_exercise SET exercise_id = :e WHERE id = :i"), {"e": exercise.id, "i": we_id})
    session.commit()


# --------------------------------------------------------------------------- settings
KCAL_PER_G = {"protein": 4, "carbs": 4, "fat": 9}


def _goals(row: Settings) -> GoalsRead:
    grams = {f"{m}_g": round(row.kcal_target * getattr(row, f"{m}_pct") / 100 / k) for m, k in KCAL_PER_G.items()}
    return GoalsRead(**row.model_dump(include=set(GoalsUpdate.model_fields)), **grams)


def get_goals(session: Session) -> GoalsRead | None:
    row = session.get(Settings, 1)
    return _goals(row) if row else None


def save_goals(session: Session, data: GoalsUpdate) -> GoalsRead:
    total = data.protein_pct + data.carbs_pct + data.fat_pct
    if abs(total - 100) > 0.01:
        raise ValueError(f"protein, carbs and fat must add up to 100 % (got {total:g} %)")
    row = session.get(Settings, 1) or Settings(id=1, **data.model_dump())
    row.sqlmodel_update(data.model_dump())
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return _goals(row)


# --------------------------------------------------------------------------- api keys
# A key saved in the app wins; without one the environment variable (.env) is used, as before.
# Error messages and logs must never contain a key or a part of it.
API_KEY_ENV = {"garmin": "GARMIN_PERSONAL_API_KEY", "openai": "OPENAI_API_KEY"}


def _key_name(name: str) -> str:
    if name not in API_KEY_ENV:
        raise NotFound(f"api key {name}")
    return name


def garmin_key_error(value: str) -> str | None:
    """Why a Garmin Personal API key cannot be right, or None.

    Garmin keys look like GCDC_<id>.<id>.<secret>.<number>, and the number is the CRC32 of
    everything before the last dot. That catches a mistyped or cut-off key before Garmin sees it.
    """
    head, dot, tail = value.rpartition(".")
    if not dot or not head or not tail.isdigit():
        return "not a Garmin Personal API key (it must end in a dot and a checksum number)"
    if zlib.crc32(head.encode()) != int(tail):
        return "Garmin key checksum does not match: the key is mistyped or incomplete"
    return None


def stored_api_key(session: Session, name: str) -> str | None:
    row = session.get(ApiKey, _key_name(name))
    return row.value if row else None


def resolve_api_key(session: Session, name: str) -> tuple[str | None, str | None]:
    """(key, source) with source "app" or "env"; (None, None) when there is no key."""
    value = stored_api_key(session, name)
    if value:
        return value, "app"
    value = (os.environ.get(API_KEY_ENV[name]) or "").strip()
    return (value, "env") if value else (None, None)


def api_key_status(session: Session, name: str) -> ApiKeyStatus:
    value, source = resolve_api_key(session, name)
    # the last four characters only for keys long enough that they give nothing away
    return ApiKeyStatus(is_set=bool(value), source=source,
                        last4=value[-4:] if value and len(value) >= 20 else None)


def save_api_key(session: Session, name: str, value: str) -> ApiKeyStatus:
    value = "".join(value.split())  # pasted keys often carry a line break or spaces
    if len(value) < 20:
        raise ValueError("key is too short")
    if _key_name(name) == "garmin" and (error := garmin_key_error(value)):
        raise ValueError(error)
    row = session.get(ApiKey, name) or ApiKey(name=name, value=value)
    row.value, row.updated_at = value, utcnow()
    session.add(row)
    session.commit()
    return api_key_status(session, name)


def delete_api_key(session: Session, name: str) -> ApiKeyStatus:
    """Forget the key saved in the app; the one from the environment (if any) is used again."""
    row = session.get(ApiKey, _key_name(name))
    if row:
        session.delete(row)
        session.commit()
    return api_key_status(session, name)


# --------------------------------------------------------------------------- summaries
def day_summaries(session: Session, start: date, end: date) -> list[DaySummary]:
    """One row per day in [start, end] with intake, Garmin burn and balance.

    The burn is the Garmin total only: workouts logged by hand carry no kcal, and a session recorded on the
    watch is already in the Garmin total.
    """
    intake = {r[0]: r[1:] for r in session.exec(
        select(FoodLog.day, func.sum(FoodLog.kcal), func.sum(FoodLog.protein_g),
               func.sum(FoodLog.carbs_g), func.sum(FoodLog.fat_g))
        .where(FoodLog.day >= start, FoodLog.day <= end).group_by(FoodLog.day))}
    garmin = {g.day: g for g in session.exec(
        select(GarminDaily).where(GarminDaily.day >= start, GarminDaily.day <= end))}

    out = []
    for i in range((end - start).days + 1):
        d = start + timedelta(days=i)
        kin, p, c, f = intake.get(d, (0, 0, 0, 0))
        g = garmin.get(d)
        s = DaySummary(day=d, kcal_in=kin or 0, protein_g=p or 0, carbs_g=c or 0, fat_g=f or 0,
                       kcal_garmin=g.kcal_total if g else None,
                       steps=g.steps if g else None, weight_kg=g.weight_kg if g else None)
        if kin and s.kcal_garmin is not None:
            s.balance = round(kin - s.kcal_garmin)
        out.append(s)
    return out


# --------------------------------------------------------------------------- weight outlook
KCAL_PER_KG = 7500        # rule of thumb for one kg of body fat
OUTLOOK_MIN_DAYS = 3      # complete days needed before an average balance means anything
TREND_MIN_WEIGH_INS = 3   # weigh-ins needed for a trend ...
TREND_MIN_SPAN_DAYS = 7   # ... spread over at least this many days
ETA_MAX_DAYS = 3 * 365


def _slope_per_day(points: list[tuple[date, float]]) -> float | None:
    """Least-squares slope in kg per day, or None with too few or too close weigh-ins."""
    if len(points) < TREND_MIN_WEIGH_INS or (points[-1][0] - points[0][0]).days < TREND_MIN_SPAN_DAYS:
        return None
    xs = [(d - points[0][0]).days for d, _ in points]
    mx, my = sum(xs) / len(xs), sum(w for _, w in points) / len(points)
    return sum((x - mx) * (w - my) for x, (_, w) in zip(xs, points)) / sum((x - mx) ** 2 for x in xs)


def weight_outlook(session: Session, today: date, days: int = 28) -> dict:
    """Where the weight is heading, from the logged balance and from the scale, over the `days` before today.

    expected_kg_per_week comes from the average daily balance of complete days (intake and Garmin total;
    today is left out because it is not over) at KCAL_PER_KG. actual_kg_per_week is the slope of the
    weigh-ins. Comparing the two shows whether the log matches what the scale says. Each ETA is None when
    there is no target, too little data, or the weight is moving away from the target.
    """
    rows = day_summaries(session, today - timedelta(days=days), today)
    goals = get_goals(session)
    target = goals.target_weight_kg if goals else None
    weights = [(r.day, r.weight_kg) for r in rows if r.weight_kg]
    recent = [w for d, w in weights if (today - d).days < 7]
    current = round(sum(recent) / len(recent), 1) if recent else latest_weight(session)
    to_go = round(current - target, 1) if current and target else None   # positive = weight to lose

    balances = [r.balance for r in rows[:-1] if r.balance is not None]
    avg_balance = round(sum(balances) / len(balances)) if len(balances) >= OUTLOOK_MIN_DAYS else None
    expected = None if avg_balance is None else avg_balance * 7 / KCAL_PER_KG
    slope = _slope_per_day(weights)
    actual = None if slope is None else slope * 7

    def eta(kg_per_week: float | None) -> date | None:
        if not to_go or not kg_per_week or (to_go > 0) != (kg_per_week < 0):
            return None
        need = abs(to_go / kg_per_week) * 7
        return today + timedelta(days=round(need)) if need <= ETA_MAX_DAYS else None

    return {
        "days": days,
        "target_weight_kg": target,
        "weight_kg": current,
        "to_go_kg": to_go,
        "avg_balance_kcal": avg_balance,
        "balance_days": len(balances),
        "weigh_ins": len(weights),
        "expected_kg_per_week": None if expected is None else round(expected, 2),
        "actual_kg_per_week": None if actual is None else round(actual, 2),
        "actual_pct_per_week": round(actual / current * 100, 2) if actual is not None and current else None,
        "eta_by_balance": eta(expected),
        "eta_by_trend": eta(actual),
    }
