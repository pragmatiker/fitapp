# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

FitApp is a single-user app for fat loss and muscle gain with calisthenics / CrossFit training. A FastAPI backend (`backend/`) serves a JSON API under `/api` and also serves the PWA (`frontend/`) at `/` from the same origin. Data comes from Garmin Connect (steps, calories, weight), manual strength-workout logging, and food logging by barcode, label photo or typed meal.

The UI text is German (`lang="de"`, `de-DE` number formatting). Code, comments and API field names are English. Keep it that way.

## Commands

All backend commands run from `backend/`.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                      # OPENAI_API_KEY, GARMIN_PERSONAL_API_KEY (or enter them in the app)

uvicorn app.main:app --reload --host 0.0.0.0 --port 8000   # app at /, Swagger at /docs

pytest                                    # all tests
pytest tests/test_db.py::test_search      # one test
```

There is no linter, formatter or type-checker config, and the frontend has no build step or package.json.

The Garmin client imports as `garmin_personal_api` but its PyPI name is `garmin-connect-personal-api-python` (Python 3.12+, source: https://github.com/garmin/connect-personal-api-python); it is in `requirements.txt`. The app and the tests also run without it: `garmin.py` catches the ImportError and Garmin data is simply absent.

Environment variables: `FITAPP_DB` (SQLite path, or `:memory:`; default `backend/data/fitapp.db`), `FITAPP_AI_MODEL` (default `gpt-4o-mini`), `FITAPP_FRONTEND` (frontend directory override), `LOG_LEVEL`.

## Backend architecture

Layering is `routers/` → `crud.py` → `models.py`, with three external-service modules on the side.

- **`models.py`** holds every SQLModel table plus its `*Create` / `*Read` / `*Update` API schemas. Tables: `food_item`, `food_log`, `meal_template`, `meal_template_item`, `workout`, `workout_exercise`, `garmin_daily`, `settings`, `api_key`. There is no migration tool. `init_db()` runs `create_all` and then adds the columns listed in `db.ADDED_COLUMNS` to existing tables, so a new column on an existing table needs an entry there (with a default); anything beyond adding a column needs a manual migration.
- **`crud.py`** holds all persistence and business logic. Every function takes an open `Session` and commits itself. It raises `crud.NotFound` or `ValueError`; routers wrap calls in `with http_errors():` (`routers/deps.py`), which maps them to 404 and 422. Routers stay thin and should not query the DB directly.
- **`db.py`** creates the engine at import time from `FITAPP_DB`. Tests therefore set `os.environ["FITAPP_DB"] = ":memory:"` before importing anything from `app`. New test modules must do the same, or they will write to the real DB file.
- **`garmin.py`** wraps the Garmin Personal API client. `get_api()` keeps one client per key and token lifetime (it logs in again when the key changed, when the 24 h token is about to expire, and `LOGIN_RETRY_S` after a failed login) and returns `None` when the package or key is missing or the login failed; every fetch function degrades to empty results instead of raising. `fetch_activities` is confirmed with real data. Garmin's profile settings endpoint has no birth date or age, so `fetch_profile` takes the age from the fitness age endpoint (`chronologicalAge`, "the user's actual age" in Garmin's OpenAPI document; nullable; confirmed with real data) and keeps it in memory for a day. `GET /api/garmin/check` calls the activity, profile settings and fitness age endpoints and returns status and structure (field names and value types, no values) for checking what Garmin really answers. Garmin's Swagger page (https://developer.garmin.com/gc-developer-program/personal/swagger-docs/) renders its spec in the browser; the npm package `@micsob/garmin-connect-personal-api` ships TypeScript types generated from that spec (`dist/index.d.mts`), which is a quick way to look up paths and response fields.
- **`keys.py`** answers "which key now" for `garmin.py` and `nutrition.py`: `keys.current(name)` reads the `api_key` table on every call and falls back to the environment variable, so a key saved in the app works at once and in every worker.
- **`garmin_cache.py`** is the only path that writes `garmin_daily` (steps, calories, weight and the day's parsed activities as JSON). `load_days(session, fetch_days, days)` serves days from SQLite and asks Garmin only for days that are due: never fetched, or not "final" (fetched less than `FINAL_AFTER_DAYS` = 2 days after the day itself) and last fetched more than `REFRESH_AFTER_S` (15 minutes) ago. All due days are fetched with one `garmin.fetch_days(start, end)` call, which is three Garmin requests (daily summaries, weight range, activity list) whatever the range, because those endpoints take date ranges. So tapping around the app costs nothing, and today/yesterday cost three requests per 15 minutes. A failed fetch stores nothing and also waits 15 minutes; a part that failed (weight or activities) leaves the stored value alone. `force=True` (`/api/summary?refresh=true`, the "Aktualisieren" button) skips the waiting time for days that are not final. `fetch_days=None` means "serve cache only". Do not add per-day or per-request Garmin calls to the dashboard routes; read from `garmin_daily` instead.
- **`nutrition.py`** has the two AI calls (OpenAI structured output): `estimate_meal(text)` and `read_label(image)`. Both return `None` on any failure and the routers turn that into 502.
- **`openfoodfacts.py`** does barcode lookup and returns a dict in `FoodItemCreate` shape, or `None`.

### Rules the data model depends on

- Barcodes are normalized to digits only (`crud.normalize_barcode`) on every write and lookup. `food_item.barcode` is unique, and `upsert_food` updates the existing row for a known barcode.
- Barcode resolution order (`GET /api/foods/barcode/{code}`): own catalog, then Open Food Facts (result saved into the catalog), otherwise `found: false`, which tells the frontend to ask for a label photo.
- `LabelReading` fields are `None` when the AI could not read them; the frontend leaves those inputs empty instead of showing a guess.
- `estimate_meal` asks the AI only for ingredients with amount, unit, weight of one unit and per-100g values (temperature 0, fixed seed); grams (`MealItem.grams` = amount × weight of one unit) and totals are computed in code (`nutrition.totals`) and results are cached per text in memory. Do not go back to letting the model output totals: that gave 600 to 1100 kcal for the same meal. Do not go back to a single grams field either: the model copied counts into it ("Ein Brötchen" = 1 g). For unit `g` the weight is read from whichever of the two fields the model put it in.
- AI results are never saved by the endpoint that produces them. `/foods/label` and `/food-log/estimate` return values for the user to check; the frontend then posts the confirmed values to `/foods` or `/food-log`.
- `food_log.meal` (breakfast / lunch / dinner / snack, or NULL for old entries) is set by the frontend from the meal picker on the Essen tab, which defaults by time of day. The Heute tab groups by it; `PATCH /api/food-log/{id}` only changes the meal.
- A meal template (`meal_template` + `meal_template_item`) is a named copy of the `food_log` rows of one meal of a day (`POST /api/meal-templates` with name, day, meal; "Als Vorlage speichern" under each meal frame on the Heute tab). Items copy name, grams and macros, so later changes to the day or the catalog never change a template. `POST /api/meal-templates/{id}/log` creates one ordinary `food_log` row per item and returns them; the toast's "Rückgängig" deletes exactly those rows. Changing or deleting logged entries or the template never touches the other side. The template remembers the meal it was saved from: the Vorlagen card on the Essen tab lists the templates of the chosen meal and folds the rest under "Weitere Vorlagen", and any template can be logged to any meal. Templates can only be renamed or deleted, their items cannot be edited.
- `settings` has one row (id 1) with the daily kcal target and the macro split in percent, which must add up to 100 (`crud.save_goals`). Gram targets are derived, never stored: 4 kcal/g for protein and carbs, 9 kcal/g for fat. The row also holds the optional `target_weight_kg` (entered on the Settings tab, saved with the same form); the Verlauf tab uses it for the outlook below, and it is there for a later AI diet adjustment. `/api/summary` returns them as `goals` (null until set) and the Heute tab draws the rings from that.
- `crud.weight_outlook` (`GET /api/outlook`, the Zielgewicht card on the Verlauf tab) compares two rates over the 28 days before today: expected kg per week from the average balance of complete days at `KCAL_PER_KG` = 7500, and actual kg per week as the least-squares slope of the weigh-ins. Today is left out of the balance because the day is not over. A rate is `None` with fewer than 3 complete days, or fewer than 3 weigh-ins over 7 days; an ETA is `None` when its rate moves away from the target. The current weight is the mean of the last 7 days' weigh-ins. The hint texts and their thresholds are in `drawOutlook` in `app.js`.
- API keys (`garmin`, `openai`) can be saved in the app (`api_key` table, Settings tab) and then win over `.env`. They are write-only: `GET /api/settings/keys` returns only `is_set`, `source` (`app` / `env`) and the last four characters, and no response, error message or log line may contain a key. Garmin keys are checked against their CRC32 suffix on save (`crud.garmin_key_error`) and tried at once (`connected`); the key is kept even if that login fails.
- `food_log` rows copy their macros at log time, so editing or deleting a catalog item never changes history (`food_item_id` becomes NULL on delete).
- Workout kcal is either manual (`kcal_is_manual`) or estimated as MET × body weight × hours from the `MET_VALUES` table in `crud.py`. Body weight falls back to the latest cached Garmin weight, and creation fails with `ValueError` (422) if neither exists.
- Daily balance = intake − Garmin total − logged strength kcal, and is `None` unless there is both intake and a Garmin total for that day. A workout with `recorded_on_watch` is left out of the strength kcal, because the watch already put it into the Garmin total. A session recorded on the watch but not marked is counted twice.

## Frontend

Plain HTML/CSS/JS in `frontend/`, one `app.js` module, Chart.js from a CDN. All calls go through the `api()` / `post()` helpers to `/api/...`.

- There is no authentication in the app. It is expected to run behind a login at the reverse proxy (Authelia forward auth, see README). `api()` treats a 401 or a redirect as an expired session and reloads the page once (`toLogin`), so the proxy can show the login. Keep new fetches going through `api()` so they get this behaviour.
- Icons are one inline SVG set (the `<symbol>` sprite at the top of `index.html`: 24x24, outline, 1.8 stroke, `currentColor`), used via `<svg class="icon"><use href="#i-name"/></svg>` or `icon(name)` in `app.js`. No emoji or bitmap icons in the UI; add a symbol in the same style instead.
- Food entries on the Heute tab are deleted in two steps on touch screens: swiping the row to the left moves it 70 px and docks a red trash button at its right edge (`swipeToDelete` in `app.js`, `.trash` in `style.css`), and only a tap on that button deletes. Touching anywhere else closes the row. The X button is hidden on touch screens (`hover:none` and `pointer:coarse`) and stays for mouse users. The toast after a delete offers "Rückgängig", which posts the same values again as a new entry (new id, no `food_item_id`). The workout list keeps its X.
- The header with the day arrows is hidden on the Verlauf and Settings tabs (they have no day). Verlauf has its own range picker (1T / 7T / 4W / 1J = 1 / 7 / 28 / 365 days, kept in `localStorage`) that feeds `/api/trends?days=` for the charts; the Zielgewicht card calls `/api/outlook?days=` with at least 14 days, because 1T and 7T are too short for a trend.
- The day picked with the header arrows is the day every log call writes to. The "Heute" tab in the bottom bar always jumps to today; the way back to a picked day is `showDay()` in `app.js` (the "Anzeigen" button in the toast after logging, and the "Tag anzeigen" note at the top of the Essen tab, which only shows for a day other than today). Logging stays on the Essen tab so several foods can be added in a row.
- Barcode scanning uses the native `BarcodeDetector` where available and falls back to ZXing (needed on iPhone). The camera only works over HTTPS or on localhost; see the README for the Tailscale / tunnel options when testing on a phone.
- `sw.js` caches the app shell (network first, cache as offline fallback) and never touches `/api/` or non-GET requests. When adding a shell file, add it to `SHELL`, and bump `CACHE` (`fitapp-v4`) when the cached shell must be invalidated. Only `ok` responses are cached, so a login redirect never ends up in the cache. The shell is served with `Cache-Control: no-cache` (`AppShell` in `main.py`) and the service worker fetches it with `cache: "no-cache"`, so a deploy reaches the phone on the next open; keep both, or an old `app.js` ends up talking to a newer API.

## Tests

`backend/tests/test_db.py` covers `crud`, `garmin_cache` and the added-column step against SQLite, with a fixture that drops and recreates all tables per test. `backend/tests/test_garmin.py` covers the activity, profile and range (`fetch_days`) parsing with a fake client. `backend/tests/test_keys.py` covers the key endpoints, the `.env` fallback, the Garmin re-login and that keys never show up in responses or logs, with fake Garmin and OpenAI clients. `backend/tests/test_meal_templates.py` covers saving, logging, renaming and deleting meal templates through the HTTP API. `backend/tests/test_food_api.py` drives the barcode / label / log / meal-estimate flow through the HTTP API with Open Food Facts and the AI monkeypatched. There are no tests for the workout and dashboard routers or the real AI calls in `nutrition.py`. `backend/conftest.py` is empty on purpose: it puts `backend/` on `sys.path` so plain `pytest` finds `app`.
