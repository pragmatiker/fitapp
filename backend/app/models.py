"""Database tables (SQLModel).

FoodItem        Food catalog keyed by barcode (EAN). Nutrition per 100 g, as printed on the pack.
                Filled manually or from an AI read of a nutrition-label photo, so the next scan
                of the same barcode needs no photo.
FoodLog         What was eaten: from the catalog (barcode + grams), from an AI text estimate,
                or typed in by hand. Macros are stored on the entry so later catalog edits
                don't rewrite history.
MealTemplate    A named group of foods ("Standard-Frühstück") that is logged in one step.
MealTemplateItem  The foods of a template, with amounts and macros copied from the log entries
                it was made from. Logging a template creates ordinary FoodLog rows.
Workout         A strength / calisthenics / CrossFit session, with estimated or manual kcal.
WorkoutExercise The exercises of a workout, linked to an Exercise.
WorkoutSet      One set of a WorkoutExercise: reps, added weight (negative = assisted) or hold time.
Exercise        The exercise library: one row per exercise, with what counts as progress (kind).
GarminDaily     Persistent cache of Garmin daily values (steps, calories, weight).

Settings        One row with the daily targets (kcal and macro split in percent) and the target weight.
ApiKey          Garmin / OpenAI keys entered in the app (override the environment).

Each table also has *Create / *Read / *Update models for the API layer.
"""

from datetime import date, datetime, time, timezone
from enum import Enum
from typing import Optional

from sqlalchemy import JSON, Column
from pydantic import model_validator
from sqlmodel import Field, Relationship, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- enums
class FoodSource(str, Enum):
    manual = "manual"
    ai_label = "ai_label"   # read from a nutrition-label photo
    import_ = "import"      # e.g. Open Food Facts


class LogSource(str, Enum):
    catalog = "catalog"     # barcode + grams
    ai_text = "ai_text"     # free-text meal estimated by AI
    manual = "manual"


class Meal(str, Enum):
    breakfast = "breakfast"
    lunch = "lunch"
    dinner = "dinner"
    snack = "snack"


class WorkoutType(str, Enum):
    calisthenics = "calisthenics"
    crossfit = "crossfit"
    weights = "weights"
    mobility = "mobility"


class Intensity(str, Enum):
    light = "light"
    moderate = "moderate"
    vigorous = "vigorous"


# --------------------------------------------------------------------------- food catalog
class FoodItemBase(SQLModel):
    barcode: str = Field(index=True, unique=True, max_length=32)
    name: str
    brand: str | None = None
    kcal_100g: float = Field(ge=0)
    protein_100g: float = Field(default=0, ge=0)
    carbs_100g: float = Field(default=0, ge=0)
    sugar_100g: float | None = Field(default=None, ge=0)
    fat_100g: float = Field(default=0, ge=0)
    sat_fat_100g: float | None = Field(default=None, ge=0)
    fiber_100g: float | None = Field(default=None, ge=0)
    salt_100g: float | None = Field(default=None, ge=0)
    serving_g: float | None = Field(default=None, gt=0)   # typical portion, pre-fills the grams field
    source: FoodSource = FoodSource.manual


class FoodItem(FoodItemBase, table=True):
    __tablename__ = "food_item"
    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class FoodItemCreate(FoodItemBase):
    pass


class FoodItemUpdate(SQLModel):
    name: str | None = None
    brand: str | None = None
    kcal_100g: float | None = Field(default=None, ge=0)
    protein_100g: float | None = Field(default=None, ge=0)
    carbs_100g: float | None = Field(default=None, ge=0)
    sugar_100g: float | None = Field(default=None, ge=0)
    fat_100g: float | None = Field(default=None, ge=0)
    sat_fat_100g: float | None = Field(default=None, ge=0)
    fiber_100g: float | None = Field(default=None, ge=0)
    salt_100g: float | None = Field(default=None, ge=0)
    serving_g: float | None = Field(default=None, gt=0)
    source: FoodSource | None = None


class FoodItemRead(FoodItemBase):
    id: int
    created_at: datetime
    updated_at: datetime


# --------------------------------------------------------------------------- food log
class FoodLogBase(SQLModel):
    day: date = Field(index=True)
    eaten_at: time | None = None   # local time of day
    meal: Meal | None = None
    name: str
    grams: float | None = Field(default=None, gt=0)
    kcal: float = Field(ge=0)
    protein_g: float = Field(default=0, ge=0)
    carbs_g: float = Field(default=0, ge=0)
    fat_g: float = Field(default=0, ge=0)
    note: str | None = None


class FoodLog(FoodLogBase, table=True):
    __tablename__ = "food_log"
    id: int | None = Field(default=None, primary_key=True)
    food_item_id: int | None = Field(default=None, foreign_key="food_item.id", ondelete="SET NULL", index=True)
    source: LogSource = LogSource.manual
    created_at: datetime = Field(default_factory=utcnow)


class FoodLogCreate(FoodLogBase):
    """Manual or AI-estimated entry with explicit macros."""
    source: LogSource = LogSource.manual


class FoodLogFromBarcode(SQLModel):
    """Entry from the catalog: macros are computed from per-100g values x grams."""
    day: date
    barcode: str
    grams: float = Field(gt=0)
    meal: Meal | None = None
    eaten_at: time | None = None   # local time of day
    note: str | None = None


class FoodLogUpdate(SQLModel):
    """Move an entry to another meal (None = no meal)."""
    meal: Meal | None = None


class FoodLogRead(FoodLogBase):
    id: int
    food_item_id: int | None
    source: LogSource
    created_at: datetime


# --------------------------------------------------------------------------- meal templates
class MealTemplateItemBase(SQLModel):
    name: str
    grams: float | None = Field(default=None, gt=0)
    kcal: float = Field(ge=0)
    protein_g: float = Field(default=0, ge=0)
    carbs_g: float = Field(default=0, ge=0)
    fat_g: float = Field(default=0, ge=0)


class MealTemplateItem(MealTemplateItemBase, table=True):
    __tablename__ = "meal_template_item"
    id: int | None = Field(default=None, primary_key=True)
    template_id: int = Field(foreign_key="meal_template.id", ondelete="CASCADE", index=True)
    position: int = 0
    food_item_id: int | None = Field(default=None, foreign_key="food_item.id", ondelete="SET NULL")
    source: LogSource = LogSource.manual
    template: Optional["MealTemplate"] = Relationship(back_populates="items")


class MealTemplate(SQLModel, table=True):
    __tablename__ = "meal_template"
    id: int | None = Field(default=None, primary_key=True)
    name: str
    meal: Meal | None = None   # the meal it was saved from; the Essen tab offers it first for that meal
    created_at: datetime = Field(default_factory=utcnow)
    items: list["MealTemplateItem"] = Relationship(
        back_populates="template",
        sa_relationship_kwargs={"cascade": "all, delete-orphan", "order_by": "MealTemplateItem.position"},
    )


class MealTemplateFromDay(SQLModel):
    """Save what is logged for one meal of a day (meal None = entries without a meal) as a template."""
    name: str
    day: date
    meal: Meal | None = None


class MealTemplateUpdate(SQLModel):
    name: str


class MealTemplateLog(SQLModel):
    """Log all foods of a template to a day and meal."""
    day: date
    meal: Meal | None = None
    eaten_at: time | None = None


class MealTemplateItemRead(MealTemplateItemBase):
    id: int


class MealTemplateRead(SQLModel):
    id: int
    name: str
    meal: Meal | None
    items: list[MealTemplateItemRead] = []


# --------------------------------------------------------------------------- workouts
class ExerciseKind(str, Enum):
    """What counts as progress for an exercise."""
    weight_reps = "weight_reps"   # barbell / weighted: estimated 1RM, rep maxima, tonnage
    max_reps = "max_reps"         # bodyweight: best reps per added weight or assistance
    time = "time"                 # holds: longest time


class Exercise(SQLModel, table=True):
    """One exercise, found again under spelling variants ("Back Squats" = "back squat") through `key`."""
    id: int | None = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)
    name: str
    kind: ExerciseKind = ExerciseKind.weight_reps
    created_at: datetime = Field(default_factory=utcnow)
    aliases: list["ExerciseAlias"] = Relationship(sa_relationship_kwargs={"cascade": "all, delete-orphan"})


class ExerciseAlias(SQLModel, table=True):
    """Another name that leads to an exercise (set when two exercises are merged)."""
    __tablename__ = "exercise_alias"
    id: int | None = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)
    name: str
    exercise_id: int = Field(foreign_key="exercise.id", ondelete="CASCADE", index=True)


class ExerciseAliasRead(SQLModel):
    name: str


class ExerciseRead(SQLModel):
    id: int
    name: str
    kind: ExerciseKind
    aliases: list[ExerciseAliasRead] = []


class ExerciseMerge(SQLModel):
    into_id: int


class ExerciseUpdate(SQLModel):
    name: str | None = None
    kind: ExerciseKind | None = None


class WorkoutSetBase(SQLModel):
    reps: int | None = Field(default=None, ge=0)
    weight_kg: float | None = None            # added weight; negative = assistance; None/0 = bodyweight only
    duration_s: int | None = Field(default=None, ge=0)   # holds


class WorkoutSet(WorkoutSetBase, table=True):
    __tablename__ = "workout_set"
    id: int | None = Field(default=None, primary_key=True)
    workout_exercise_id: int = Field(foreign_key="workout_exercise.id", ondelete="CASCADE", index=True)
    position: int = 0
    workout_exercise: Optional["WorkoutExercise"] = Relationship(back_populates="sets")


class WorkoutSetRead(WorkoutSetBase):
    id: int
    position: int


class WorkoutExerciseBase(SQLModel):
    exercise: str
    kind: ExerciseKind | None = None   # only used when the exercise is new; otherwise the stored kind stays
    note: str | None = None
    sets: list[WorkoutSetBase] = []

    @model_validator(mode="before")
    @classmethod
    def _legacy_shape(cls, data):
        """Old clients send `sets` as a count with one reps / added_weight_kg / duration_s for all of them."""
        if isinstance(data, dict) and not isinstance(data.get("sets"), list):
            count = data.get("sets")
            one = {"reps": data.get("reps"), "weight_kg": data.get("added_weight_kg"),
                   "duration_s": data.get("duration_s")}
            if any(v is not None for v in one.values()):
                data = {**data, "sets": [one] * (count if isinstance(count, int) and count > 0 else 1)}
            else:
                data = {**data, "sets": []}
        return data


class WorkoutExercise(SQLModel, table=True):
    __tablename__ = "workout_exercise"
    id: int | None = Field(default=None, primary_key=True)
    workout_id: int = Field(foreign_key="workout.id", ondelete="CASCADE", index=True)
    position: int = 0
    exercise: str
    exercise_id: int | None = Field(default=None, foreign_key="exercise.id", index=True)
    note: str | None = None
    workout: Optional["Workout"] = Relationship(back_populates="exercises")
    sets: list["WorkoutSet"] = Relationship(
        back_populates="workout_exercise",
        sa_relationship_kwargs={"cascade": "all, delete-orphan", "order_by": "WorkoutSet.position"},
    )


class WorkoutExerciseRead(SQLModel):
    id: int
    position: int
    exercise: str
    exercise_id: int | None = None
    note: str | None = None
    sets: list[WorkoutSetRead] = []


class WorkoutBase(SQLModel):
    day: date = Field(index=True)
    title: str
    workout_type: WorkoutType = WorkoutType.calisthenics
    intensity: Intensity = Intensity.moderate
    duration_min: float = Field(gt=0)
    body_weight_kg: float | None = Field(default=None, gt=0)
    # Also recorded as an activity on the watch: its kcal are already in the Garmin total,
    # so the session is kept as a log entry but left out of the calorie balance.
    recorded_on_watch: bool = False
    note: str | None = None


class Workout(WorkoutBase, table=True):
    __tablename__ = "workout"
    id: int | None = Field(default=None, primary_key=True)
    kcal: float = Field(ge=0)
    kcal_is_manual: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    exercises: list["WorkoutExercise"] = Relationship(
        back_populates="workout",
        sa_relationship_kwargs={"cascade": "all, delete-orphan", "order_by": "WorkoutExercise.position"},
    )


class WorkoutCreate(WorkoutBase):
    kcal: float | None = Field(default=None, ge=0)  # leave empty to estimate from MET x body weight x time
    exercises: list[WorkoutExerciseBase] = []


class WorkoutRead(WorkoutBase):
    id: int
    kcal: float
    kcal_is_manual: bool
    created_at: datetime
    exercises: list[WorkoutExerciseRead] = []


class WorkoutSetDetail(WorkoutSetRead):
    est_1rm: float | None = None   # Epley estimate, only for sets with reps and weight above 0
    pr: bool = False               # beat everything logged for this exercise before this set


class WorkoutExerciseDetail(WorkoutExerciseRead):
    kind: ExerciseKind | None = None
    sets: list[WorkoutSetDetail] = []


class WorkoutDetail(WorkoutRead):
    exercises: list[WorkoutExerciseDetail] = []


# --------------------------------------------------------------------------- garmin cache
class GarminDaily(SQLModel, table=True):
    __tablename__ = "garmin_daily"
    day: date = Field(primary_key=True)
    steps: int | None = None
    kcal_total: float | None = None
    kcal_active: float | None = None
    kcal_bmr: float | None = None
    weight_kg: float | None = None
    activities: list | None = Field(default=None, sa_column=Column(JSON))  # parsed Garmin activities of the day
    fetched_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- settings
class GoalsBase(SQLModel):
    """Daily targets. The three percentages are shares of kcal_target and must add up to 100."""
    kcal_target: float = Field(gt=0, le=20000)
    protein_pct: float = Field(ge=0, le=100)
    carbs_pct: float = Field(ge=0, le=100)
    fat_pct: float = Field(ge=0, le=100)
    # Optional. Nothing is derived from it yet; it is stored for later diet adjustments.
    target_weight_kg: float | None = Field(default=None, ge=20, le=400)


class Settings(GoalsBase, table=True):
    """Single row (id 1): the app has one user."""
    __tablename__ = "settings"
    id: int | None = Field(default=1, primary_key=True)
    updated_at: datetime = Field(default_factory=utcnow)


class GoalsUpdate(GoalsBase):
    pass


class GoalsRead(GoalsBase):
    """Targets plus the gram targets derived from them (4 kcal/g protein and carbs, 9 kcal/g fat)."""
    protein_g: int
    carbs_g: int
    fat_g: int


class ApiKey(SQLModel, table=True):
    """A key for an external service entered in the app. It wins over the environment variable.

    The value is never part of an API response: ApiKeyStatus is all the frontend gets.
    """
    __tablename__ = "api_key"
    name: str = Field(primary_key=True)   # "garmin" or "openai"
    value: str
    updated_at: datetime = Field(default_factory=utcnow)


class ApiKeyUpdate(SQLModel):
    value: str = Field(min_length=1, max_length=500)


class ApiKeyStatus(SQLModel):
    """Where a key comes from and its last four characters, so the user can tell keys apart."""
    is_set: bool
    source: str | None = None   # "app" (saved here), "env" (environment / .env) or None
    last4: str | None = None
    connected: bool | None = None   # Garmin only, and only right after a change: did the login work


# --------------------------------------------------------------------------- summaries
class DaySummary(SQLModel):
    """Calorie balance for one day: eaten vs. Garmin burn + logged strength work."""
    day: date
    kcal_in: float = 0
    protein_g: float = 0
    carbs_g: float = 0
    fat_g: float = 0
    kcal_garmin: float | None = None
    kcal_strength: float = 0   # logged sessions that are not already in the Garmin total
    steps: int | None = None
    weight_kg: float | None = None
    balance: float | None = None   # kcal_in - kcal_garmin - kcal_strength; negative = deficit
