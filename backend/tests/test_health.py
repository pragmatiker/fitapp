"""/api/health answers 200 while the database works."""
import os

os.environ["FITAPP_DB"] = ":memory:"

from fastapi.testclient import TestClient

from app.main import app


def test_health():
    with TestClient(app) as c:
        r = c.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
