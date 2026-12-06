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
cp .env.example .env                              # put your keys in, or enter them in the app under Settings
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 on your computer. API docs: http://localhost:8000/docs

### On your phone
The camera (barcode scanning) only works over **HTTPS**. The easiest ways:
- **Tailscale**: install it on computer and phone, then `tailscale serve 8000` gives you an https URL only your devices can reach.
- or a tunnel like `cloudflared tunnel --url http://localhost:8000`, or `ngrok http 8000` (public URL, so add auth before using it long-term).

Then open the URL in Safari / Chrome and choose "Add to Home Screen".
Without HTTPS everything else works; type the barcode in instead of scanning.

## Login (required when it is reachable from the internet)

The app has no login of its own. Anyone who can reach it can read and change your data and use your OpenAI key,
so put a login in front of it at the reverse proxy and make sure the uvicorn port is not reachable directly.

Example with [Authelia](https://www.authelia.com/) forward auth (4.38+) and Caddy:

```
fit.example.com {
    forward_auth authelia:9091 {
        uri /api/authz/forward-auth
        copy_headers Remote-User Remote-Groups Remote-Email Remote-Name
    }
    reverse_proxy localhost:8000
}
```

```yaml
# Authelia configuration.yml
access_control:
  rules:
    - domain: fit.example.com
      policy: two_factor
```

When the login session expires while the app is open, the app notices (401 or a redirect on an API call) and reloads,
so the proxy sends you to the login page. HTTP basic auth at the proxy works too.

## What works

| Feature | How |
|---|---|
| Garmin steps, calories, weight, activities | Range endpoints, cached in SQLite: three Garmin requests at most every 15 minutes for today and yesterday, none for older days. "Aktualisieren" on the Heute tab asks Garmin right away |
| Calorie balance | Eaten vs. Garmin total + logged strength workouts |
| Barcode scanning | Native BarcodeDetector (Android Chrome) or ZXing (iPhone) |
| Barcode lookup | Your own DB first, then Open Food Facts (saved for next time) |
| New products | Photo of the nutrition label, AI reads per-100 g values, you check them, saved with the barcode, so no photo needed next time |
| Typed meals | AI estimate ("3 Rühreier mit Speck"), confirm to log |
| Strength workouts | Type, intensity, duration, exercises (sets/reps/+kg); kcal estimated from MET × body weight × time; sessions also recorded on the watch are not counted twice |
| Trends | 30-day weight, eaten vs. burned, steps |

## Not verified yet
- Age: Garmin's profile settings carry no birth date, so `garmin.fetch_profile` reads the age from Garmin's fitness age
  endpoint (`chronologicalAge` in Garmin's API docs), not yet seen with a real key. Open `/api/garmin/check` on the running app: it shows status
  and field names only, no values, so the output is safe to share. The cardio list is confirmed with real data.
- Daily values and weight are requested for a date range in one call each, as Garmin's API definition describes it
  (`dailysummaries` with several days, `weight/range` with `dailyWeightSummaries`). The parsing was tested with made-up
  responses in that shape, not yet with a real multi-day answer.
- The Open Food Facts lookup and the AI calls were tested with mocked responses only.

## API (short)
`GET /api/summary?date=` · `GET /api/trends?days=30` · `GET /api/foods/barcode/{code}` · `POST /api/foods/label` (photo) ·
`POST /api/foods` · `GET /api/foods?q=` · `POST /api/food-log` · `POST /api/food-log/barcode` · `POST /api/food-log/estimate` ·
`POST /api/workouts` · `GET /api/workouts` · `GET /api/garmin/activities` · `GET /api/garmin/check` · `GET /api/profile`
