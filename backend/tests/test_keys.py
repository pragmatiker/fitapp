"""API keys entered in the app: write-only storage, fallback to the environment, Garmin re-login.

Garmin and OpenAI are replaced by fakes; no test talks to the network.
"""
import logging
import os
import time
import zlib

os.environ["FITAPP_DB"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel

from app import garmin, keys, nutrition
from app.db import engine, init_db
from app.main import app


def garmin_key(secret: str = "s3cret") -> str:
    head = f"GCDC_11111111-2222-3333-4444-555555555555.66666666-7777-8888-9999-000000000000.{secret}"
    return f"{head}.{zlib.crc32(head.encode())}"


ENV_KEY, APP_KEY, OTHER_KEY = garmin_key("fromenv"), garmin_key("fromapp"), garmin_key("other")
OPENAI_KEY = "sk-test-0123456789abcdefghijWXYZ"


class FakeToken:
    def __init__(self, key, expires_in=24 * 3600):
        self.access_token, self.expires_at = f"token-for-{key}", time.time() + expires_in


class FakeAuth:
    """Stands in for PersonalApiAuthenticator: records the keys it was asked to log in with."""
    logins: list[str] = []
    reject: set[str] = set()
    expires_in = 24 * 3600

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def obtain_token(self, key):
        FakeAuth.logins.append(key)
        if key in FakeAuth.reject:
            raise RuntimeError("HTTP 401")
        return FakeToken(key, FakeAuth.expires_in)


class FakeClient:
    def __init__(self, token):
        self.token = token


@pytest.fixture()
def client(monkeypatch):
    SQLModel.metadata.drop_all(engine)
    init_db()
    FakeAuth.logins, FakeAuth.reject, FakeAuth.expires_in = [], set(), 24 * 3600
    monkeypatch.setattr(garmin, "PersonalApiAuthenticator", FakeAuth, raising=False)
    monkeypatch.setattr(garmin, "GarminPersonalApiClient", FakeClient)
    monkeypatch.setattr(garmin, "resolve_api_key", lambda: (_ for _ in ()).throw(RuntimeError("no key")), raising=False)
    monkeypatch.delenv("GARMIN_PERSONAL_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    garmin.reset_api()
    with TestClient(app) as c:
        yield c
    garmin.reset_api()


def put(client, name, value):
    return client.put(f"/api/settings/keys/{name}", json={"value": value})


def test_nothing_set(client):
    assert client.get("/api/settings/keys").json() == {
        "garmin": {"is_set": False, "source": None, "last4": None, "connected": None},
        "openai": {"is_set": False, "source": None, "last4": None, "connected": None}}
    assert garmin.get_api() is None and keys.current("openai") is None


def test_env_key_is_used_until_one_is_saved_and_again_after_removal(client, monkeypatch):
    monkeypatch.setenv("GARMIN_PERSONAL_API_KEY", ENV_KEY)
    assert client.get("/api/settings/keys").json()["garmin"] == {
        "is_set": True, "source": "env", "last4": ENV_KEY[-4:], "connected": None}
    assert garmin.get_api().token == f"token-for-{ENV_KEY}"

    r = put(client, "garmin", APP_KEY)
    assert r.status_code == 200
    assert r.json() == {"is_set": True, "source": "app", "last4": APP_KEY[-4:], "connected": True}
    assert garmin.get_api().token == f"token-for-{APP_KEY}"  # no restart needed

    r = client.delete("/api/settings/keys/garmin").json()
    assert r["source"] == "env" and r["connected"] is True
    assert garmin.get_api().token == f"token-for-{ENV_KEY}"


def test_one_login_per_key(client):
    put(client, "garmin", APP_KEY)
    for _ in range(3):
        garmin.get_api()
    assert FakeAuth.logins == [APP_KEY]


def test_key_changed_elsewhere_is_picked_up(client):
    """Another worker process saved a new key: this one notices without being told."""
    from sqlmodel import Session

    from app import crud
    put(client, "garmin", APP_KEY)
    garmin._profile_cache = (time.monotonic(), {"age": 40})
    with Session(engine) as s:
        crud.save_api_key(s, "garmin", OTHER_KEY)
    assert garmin.get_api().token == f"token-for-{OTHER_KEY}"
    assert garmin._profile_cache is None  # the cached age belonged to the old key's account


def test_failed_login_is_retried_after_a_pause_and_at_once_for_a_new_key(client, monkeypatch):
    FakeAuth.reject = {APP_KEY}
    r = put(client, "garmin", APP_KEY).json()
    assert r["is_set"] and r["connected"] is False  # saved, but Garmin said no
    garmin.get_api()
    assert FakeAuth.logins == [APP_KEY]  # not asked again within the pause

    FakeAuth.reject = set()
    monkeypatch.setattr(garmin, "LOGIN_RETRY_S", 0)
    assert garmin.get_api() is not None  # previously this stayed None until a restart

    FakeAuth.reject = {OTHER_KEY}
    monkeypatch.setattr(garmin, "LOGIN_RETRY_S", 60)
    assert put(client, "garmin", OTHER_KEY).json()["connected"] is False
    assert put(client, "garmin", APP_KEY).json()["connected"] is True


def test_expiring_token_is_renewed(client):
    FakeAuth.expires_in = 600  # less than the refresh window
    put(client, "garmin", APP_KEY)
    garmin.get_api()
    assert len(FakeAuth.logins) >= 2


@pytest.mark.parametrize("bad", [
    APP_KEY[:-1] + ("0" if APP_KEY[-1] != "0" else "1"),       # wrong checksum
    APP_KEY.replace("fromapp", "fromapq"),                      # typo in the secret
    APP_KEY.rpartition(".")[0],                                 # cut off before the checksum
    "sk-this-is-an-openai-key-0123456789",
])
def test_garmin_key_with_wrong_checksum_is_rejected(client, bad):
    r = put(client, "garmin", bad)
    assert r.status_code == 422
    assert client.get("/api/settings/keys").json()["garmin"]["is_set"] is False
    assert FakeAuth.logins == []


def test_pasted_whitespace_is_removed(client):
    assert put(client, "garmin", f"  {APP_KEY[:30]}\n{APP_KEY[30:]} \n").status_code == 200
    assert keys.current("garmin") == APP_KEY


def test_unknown_name_and_short_key(client):
    assert put(client, "other", "x" * 30).status_code == 404
    assert client.delete("/api/settings/keys/other").status_code == 404
    assert put(client, "openai", "short").status_code == 422


def test_openai_client_follows_the_key(client, monkeypatch):
    import openai
    built = []

    class FakeOpenAI:
        def __init__(self, api_key=None):
            if not api_key:
                raise RuntimeError("no key")
            built.append(api_key)

    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(nutrition, "_client", None)
    with pytest.raises(RuntimeError):
        nutrition._openai()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-0123456789abcdefghij")
    a = nutrition._openai()
    assert nutrition._openai() is a
    assert put(client, "openai", OPENAI_KEY).json() == {
        "is_set": True, "source": "app", "last4": "WXYZ", "connected": None}
    assert nutrition._openai() is not a
    assert built == ["sk-env-0123456789abcdefghij", OPENAI_KEY]


def test_keys_never_leave_the_server(client, monkeypatch, caplog):
    """No response and no log line contains a key, whichever endpoint is asked."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-0123456789abcdefghij")
    bodies = [put(client, "garmin", APP_KEY).text, put(client, "openai", OPENAI_KEY).text,
              put(client, "garmin", APP_KEY[:-2] + "00").text]
    FakeAuth.reject = {OTHER_KEY}
    bodies.append(put(client, "garmin", OTHER_KEY).text)
    for path in ("/api/settings/keys", "/api/settings", "/api/garmin/check", "/api/profile", "/openapi.json"):
        bodies.append(client.get(path).text)
    bodies.append(client.delete("/api/settings/keys/openai").text)
    everything = "\n".join(bodies) + caplog.text
    for secret in (APP_KEY, OTHER_KEY, OPENAI_KEY, "sk-env-0123456789abcdefghij", "fromapp", APP_KEY[:-2] + "00"):
        assert secret not in everything
