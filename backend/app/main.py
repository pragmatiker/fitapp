"""FitApp API + PWA. Run from backend/:  uvicorn app.main:app --reload --host 0.0.0.0"""
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from .db import init_db
from .routers import body, coach, dashboard, exercises, food_log, foods, meal_templates, settings, workouts

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
FRONTEND = Path(os.getenv("FITAPP_FRONTEND", Path(__file__).resolve().parents[2] / "frontend"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="FitApp", lifespan=lifespan)
for r in (dashboard.router, body.router, coach.router, foods.router, food_log.router, meal_templates.router, workouts.router, exercises.router, settings.router):
    app.include_router(r, prefix="/api")

class AppShell(StaticFiles):
    """Static files that the browser must revalidate (ETag, cheap 304) before reuse.

    Without Cache-Control browsers guess a lifetime and can keep an old app.js after a deploy,
    which then talks to a newer API.
    """

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


# The PWA is served from the same origin, so the camera, API and service worker share one URL.
if FRONTEND.is_dir():
    app.mount("/", AppShell(directory=FRONTEND, html=True), name="frontend")
