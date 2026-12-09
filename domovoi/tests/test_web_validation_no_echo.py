"""The dashboard's refusals never repeat what was sent (R8-MAIN151-1).

The core dropped pydantic's ``input`` from its 422s (domovoi/main.py); the
web process answered with FastAPI's default, so a too-short new admin
password came straight back in the refusal. The web app now has the same
handler: where (``loc``) and why (``msg``, ``type``) stay, the value goes.
The hand-written refusals that quoted a value or a server path say what is
wrong in words instead.
"""

from __future__ import annotations

import logging

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from domovoi import admin_auth
from web.backend.api import podcasts, satellite_media
from web.backend.main import app

HEADERS = {"X-Requested-With": "domovoi-tests"}
SECRET = "Pw-9chars"  # nine characters: under the 10-character floor


def _client() -> TestClient:
    # No lifespan: validation runs before any route body, so no DB is needed.
    return TestClient(app, headers=HEADERS)


def test_a_too_short_new_admin_password_is_not_echoed() -> None:
    r = _client().post(
        "/api/auth/password", json={"old_password": "old-password-1", "new_password": SECRET}
    )
    assert r.status_code == 422, r.text
    assert SECRET not in r.text
    assert "old-password-1" not in r.text
    detail = r.json()["detail"]
    assert detail and all("input" not in e and "ctx" not in e for e in detail)
    (err,) = detail
    assert err["loc"] == ["body", "new_password"] and err["type"] and err["msg"]


def test_a_too_short_setup_password_is_not_echoed() -> None:
    r = _client().post("/api/auth/setup", json={"setup_code": "123456", "password": SECRET})
    assert r.status_code == 422, r.text
    assert SECRET not in r.text
    assert all("input" not in e and "ctx" not in e for e in r.json()["detail"])


def test_a_value_in_the_wrong_shape_is_not_echoed() -> None:
    marker = "domovoi-wrong-shape-SECRET-41c2"
    r = _client().post("/api/auth/password", json={"old_password": [marker], "new_password": {"x": marker}})
    assert r.status_code == 422
    assert marker not in r.text
    locs = {tuple(e["loc"]) for e in r.json()["detail"]}
    assert ("body", "old_password") in locs and ("body", "new_password") in locs


@pytest.fixture
def media_admin(monkeypatch):
    async def _unfrozen(*_a, **_k):
        return None

    monkeypatch.setattr(satellite_media.container_freeze, "require_unfrozen", _unfrozen)
    app.dependency_overrides[admin_auth.require_admin_read] = lambda: None
    app.dependency_overrides[admin_auth.require_admin_mutation] = lambda: None
    yield
    app.dependency_overrides.pop(admin_auth.require_admin_read, None)
    app.dependency_overrides.pop(admin_auth.require_admin_mutation, None)


@pytest.mark.parametrize(
    ("field", "marker", "words"),
    [
        ("board", "board-MARKER-1", "board"),
        ("mic_profile", "mic-MARKER-2", "microphone"),
        ("wifi_country", "wifi-MARKER-3", "two-letter"),
        ("setup_transport", "route-MARKER-4", "setup route"),
    ],
)
def test_satellite_card_refusals_say_what_without_the_value(media_admin, field, marker, words) -> None:
    body = {"board": "pi02w", "mic_profile": "none", "target": {"kind": "zip"}, field: marker}
    r = _client().post("/api/satellites/media/prepare", json=body)
    assert r.status_code == 422, r.text
    assert marker not in r.text
    assert words in r.json()["detail"]


def test_a_stored_episode_path_outside_podcasts_is_not_named(monkeypatch, tmp_path, caplog) -> None:
    home = tmp_path / "private-home" / "Podcasts"
    home.mkdir(parents=True)
    monkeypatch.setattr(podcasts.core_settings, "podcasts_dir", str(home))
    stored = str(tmp_path / "private-home" / "elsewhere" / "ep.mp3")
    with caplog.at_level(logging.WARNING, logger=podcasts.log.name):
        with pytest.raises(HTTPException) as e:
            podcasts._safe_episode_path(stored)
    assert e.value.status_code == 400
    detail = str(e.value.detail)
    assert "Podcasts folder" in detail
    assert "private-home" not in detail and "ep.mp3" not in detail
    assert "private-home" in caplog.text  # the log keeps it
