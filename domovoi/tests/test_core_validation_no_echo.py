"""The core's 422 never echoes what was sent.

FastAPI's default validation body carries each error's ``input``: a friend
file posted as a list or an object to preview / send-request came straight
back in the refusal. The app's handler keeps where and why, drops the value.
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import admin_auth
from domovoi.main import app as core_app

MARKER = "domovoi-friend-file-SECRET-7f3a"
ROUTES = ("/v1/admin/friend-houses/preview", "/v1/admin/friend-houses/requests")
BODIES = ({"file": [MARKER]}, {"file": {"x": MARKER}}, {"file": 7, "name": [MARKER]})


@pytest.fixture
def admin():
    core_app.dependency_overrides[admin_auth.require_admin_security] = lambda: None
    yield
    core_app.dependency_overrides.pop(admin_auth.require_admin_security, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("body", BODIES)
async def test_a_friend_file_in_the_wrong_shape_is_not_echoed(admin, route, body) -> None:
    async with AsyncClient(transport=ASGITransport(app=core_app), base_url="http://core") as c:
        r = await c.post(route, json=body)
    assert r.status_code == 422
    assert MARKER not in r.text
    detail = r.json()["detail"]
    assert detail and all("input" not in e and "ctx" not in e for e in detail)
    assert any(e["loc"][:2] == ["body", "file"] for e in detail)  # still says where


@pytest.mark.asyncio
async def test_other_routes_keep_where_and_why_but_not_the_value(admin) -> None:
    async with AsyncClient(transport=ASGITransport(app=core_app), base_url="http://core") as c:
        r = await c.put("/v1/admin/friend-houses/settings", json={"invite_days": MARKER})
    assert r.status_code == 422 and MARKER not in r.text
    (err,) = r.json()["detail"]
    assert err["loc"] == ["body", "invite_days"] and err["type"] and err["msg"]
