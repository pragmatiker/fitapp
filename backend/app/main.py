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
from .routers import dashboard, food_log, foods, workouts

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
FRONTEND = Path(os.getenv("FITAPP_FRONTEND", Path(__file__).resolve().parents[2] / "frontend"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="FitApp", lifespan=lifespan)
for r in (dashboard.router, foods.router, food_log.router, workouts.router):
    app.include_router(r, prefix="/api")

# The PWA is served from the same origin, so the camera, API and service worker share one URL.
if FRONTEND.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
