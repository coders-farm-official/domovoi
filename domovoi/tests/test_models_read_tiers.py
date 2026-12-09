"""Which Models reads a stranger on the Wi-Fi gets (R8-MAIN151-7).

Tiering ``GET /api/models/ai`` (db756b016) left the same facts on its
neighbours: ``/installed`` named every model, which were loaded and the
Ollama server's exact version (which advisories apply), and ``/jobs``
named every model being pulled. Those, and ``/catalog`` (which Whisper
models this host has cached), are household reads now. ``/active``,
``/hardware`` and ``/slots`` stay ungated at this hop on purpose: the core
decides on the forwarded credentials, and nothing of this process's goes
into a refused answer.

DB-free: auth faked; the jobs table is a fake session.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from domovoi import admin_auth
from domovoi.tests.auth_testkit import HEADER, bearer, install_fake_db
from web.backend.api import models as models_api
from web.backend.main import app

DEVICE_TOKEN = "d3v1ce-t0ken"
SESSION = "admin-session-1"
WS = {"X-Requested-With": "domovoi-tests"}
HOUSEHOLD = ("/api/models/installed", "/api/models/jobs", "/api/models/catalog")
FORWARDED = {
    "/api/models/active": "/v1/admin/config",
    "/api/models/hardware": "/v1/admin/hardware",
    "/api/models/slots": "/v1/admin/model-slots",
}


@pytest.fixture
def house(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={SESSION}, device_token=DEVICE_TOKEN)

    async def _tags():
        return [{"name": "secret-model:7b", "size": 1, "details": {}}]

    async def _ps():
        return [{"name": "secret-model:7b"}]

    async def _ver():
        return {"version": "0.12.9", "ok": True, "min": "0.12.7"}

    monkeypatch.setattr(models_api.ollama_client, "list_models", _tags)
    monkeypatch.setattr(models_api.ollama_client, "ps", _ps)
    monkeypatch.setattr(models_api.ollama_client, "server_version", _ver)
    monkeypatch.setattr(models_api.ollama_client, "tags_or_none", _tags)

    class _Rows:
        def all(self):
            return []

    class _Session:
        async def execute(self, *_a, **_k):
            return _Rows()

    @asynccontextmanager
    async def _scope():
        yield _Session()

    monkeypatch.setattr(models_api, "session_scope", _scope)
    return monkeypatch


def _get(path: str, headers: dict[str, str] | None = None):
    return TestClient(app, headers={**WS, **(headers or {})}).get(path)


@pytest.mark.parametrize("path", HOUSEHOLD)
def test_a_stranger_gets_nothing_from_the_household_reads(house, path) -> None:
    r = _get(path)
    assert r.status_code == 401, r.text
    assert "secret-model" not in r.text and "0.12.9" not in r.text


@pytest.mark.parametrize("path", HOUSEHOLD)
@pytest.mark.parametrize("who", ["device token", "admin"])
def test_the_household_and_an_admin_still_read_them(house, path, who) -> None:
    headers = {HEADER: DEVICE_TOKEN} if who == "device token" else bearer(SESSION)
    r = _get(path, headers)
    assert r.status_code == 200, r.text
    if path.endswith("/installed"):
        body = r.json()
        assert body["installed"][0]["name"] == "secret-model:7b" and body["installed"][0]["loaded"]
        assert body["ollama_version"]["version"] == "0.12.9"


@pytest.mark.parametrize("path", HOUSEHOLD)
def test_the_household_reads_wear_the_device_read_gate(path) -> None:
    # FastAPI 0.139 (CI's pin) keeps an included router as one entry in
    # app.routes: walk the effective routes (domovoi/tests/route_walk.py).
    from domovoi.tests.route_walk import iter_route_contexts

    route = next(r for r in iter_route_contexts(app.routes)
                 if getattr(r, "path", None) == path and "GET" in (getattr(r, "methods", None) or ()))
    calls = {d.call for d in route.dependant.dependencies}
    assert admin_auth.require_device_read in calls


@pytest.mark.parametrize("path", sorted(FORWARDED))
def test_the_forwarded_reads_say_only_what_the_core_says(house, path) -> None:
    """No gate at this hop: a refused caller gets the core's 401 and no
    model name, version or Ollama state of this process's."""
    asked: list[str] = []

    async def _core(core_path, headers=None, **_):
        asked.append(core_path)
        return 401, {"detail": "device credential required"}

    house.setattr(models_api, "get_admin", _core)
    r = _get(path)
    assert r.status_code == 401
    assert asked and asked[0] == FORWARDED[path]
    assert "secret-model" not in r.text and "0.12.9" not in r.text
