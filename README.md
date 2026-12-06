# FitApp

FastAPI backend + installable phone web app (PWA) for fat loss and muscle gain with calisthenics / CrossFit training.

```
fitapp/
  backend/   FastAPI app (API under /api) + SQLite database (see backend/DATABASE.md)
  frontend/  PWA, plain HTML/JS, no build step; served by the backend at /
```

## Run it

```bash
git clone https://github.com/pragmatiker/fitapp.git
cd fitapp/backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pip install -e /path/to/garmin_personal_api      # the Garmin client from the old prototype
cp .env.example .env                              # put your keys in
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 on your computer. API docs: http://localhost:8000/docs

### On your phone
The camera (barcode scanning) only works over **HTTPS**. The easiest ways:
- **Tailscale**: install it on computer and phone, then `tailscale serve 8000` gives you an https URL only your devices can reach.
- or a tunnel like `cloudflared tunnel --url http://localhost:8000`, or `ngrok http 8000` (public URL, so add auth before using it long-term).

Then open the URL in Safari / Chrome and choose "Add to Home Screen".
Without HTTPS everything else works; type the barcode in instead of scanning.

## What works

| Feature | How |
|---|---|
| Garmin steps, calories, weight | Daily summary + weight endpoints, cached in SQLite (only today/yesterday refetched) |
| Calorie balance | Eaten vs. Garmin total + logged strength workouts |
| Barcode scanning | Native BarcodeDetector (Android Chrome) or ZXing (iPhone) |
| Barcode lookup | Your own DB first, then Open Food Facts (saved for next time) |
| New products | Photo of the nutrition label, AI reads per-100 g values, you check them, saved with the barcode, so no photo needed next time |
| Typed meals | AI estimate ("3 Rühreier mit Speck"), confirm to log |
| Strength workouts | Type, intensity, duration, exercises (sets/reps/+kg); kcal estimated from MET × body weight × time |
| Trends | 30-day weight, eaten vs. burned, steps |

## Not verified yet
- `garmin.fetch_activities` (cardio list) and `garmin.fetch_profile` (age) use the usual Garmin Connect endpoints. Whether the
  Personal API key allows them is untested; they quietly return nothing if not.
- The Open Food Facts lookup and the AI calls were tested with mocked responses only.

## API (short)
`GET /api/summary?date=` · `GET /api/trends?days=30` · `GET /api/foods/barcode/{code}` · `POST /api/foods/label` (photo) ·
`POST /api/foods` · `GET /api/foods?q=` · `POST /api/food-log` · `POST /api/food-log/barcode` · `POST /api/food-log/estimate` ·
`POST /api/workouts` · `GET /api/workouts` · `GET /api/garmin/activities` · `GET /api/profile`
