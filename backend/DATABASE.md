# FitApp database layer

SQLite via SQLModel. File: `backend/data/fitapp.db` (override with `FITAPP_DB=/path/to.db`).

| Table | What it holds |
|---|---|
| `food_item` | Food catalog keyed by unique barcode. Macros per 100 g, `source` = manual / ai_label / import. Once a label photo is read, the next scan of that barcode needs no photo. |
| `food_log` | What you ate per day: from a barcode (grams x per-100g), an AI text estimate, or manual. Macros are copied onto the entry, so editing the catalog later doesn't change history. |
| `workout` + `workout_exercise` | Calisthenics / CrossFit / weights sessions with exercises (sets, reps, added weight, hold time). kcal is manual, or estimated as MET x body weight x hours, using the last Garmin weight if none is given. |
| `garmin_daily` | Cache of Garmin steps, calories and weight per day. |

## Garmin caching
`app/garmin_cache.load_days(session, fetch_day, days=30)` serves finished days from SQLite and only calls Garmin for days not yet final (normally today and yesterday). That is 4-6 calls per load instead of 60-90. API errors are not cached, so a failed day is retried next time.

## Wiring (FastAPI)
```python
from app.db import init_db, get_session      # init_db() in the lifespan, get_session as a Depends
from app import crud                         # crud.NotFound -> 404, ValueError -> 422
```

## Tests
`cd backend && pytest`
