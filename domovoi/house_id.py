"""This house's id for browsers, and the cookie names built from it.

Two houses can look like one origin to a browser (``domovoi.local`` on two
different networks, the same router-given address). The dashboard keeps what
it stores per house under a random id (``name#<id>``, web/static/auth.js),
asked from the open ``GET /api/house``, and the server names the two device
cookies after it so one house never overwrites another's.

The id is 32 random hex characters in ``household_settings`` (key
``house_id``), made on first use. It is not derived from anything secret and
is not the signing fingerprint: it says only "this is the same house as
before". It travels with the database, so a restored or copied house keeps it
(the copy also keeps the household token and the device keys, so what a
browser holds is right at both).

It stops two honest houses mixing each other up. It is no defence against a
hostile house served at the same address: that one reads the browser's whole
storage and receives every cookie for the name.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from typing import Any

from sqlalchemy import text

log = logging.getLogger(__name__)

SETTING_KEY = "house_id"
_SHAPE = re.compile(r"[0-9a-f]{32}\Z")
#: How much of the id a cookie name carries.
SUFFIX_LEN = 16
#: The cookies named per house (their bare names are what a browser holds
#: from before 1.6.2, or what another house set).
PER_HOUSE_COOKIES = ("domovoi-device-key", "domovoi-device-id")

_suffix: str | None = None
_house: str | None = None


def last_known() -> str | None:
    """The id last read by this process: what ``GET /api/house`` answers
    while the database is away, so the dashboard can still say what is
    wrong."""
    return _house


def _note(house: str) -> str:
    global _suffix, _house
    _house = house
    _suffix = house[:SUFFIX_LEN]
    return house


def forget_cached() -> None:
    """For tests, and after the database is swapped under a process."""
    global _suffix, _house
    _suffix = None
    _house = None


def cookie_name(base: str) -> str:
    """``base`` named for this house; the bare name while the id is not
    known (never for a request the middleware saw with a named cookie)."""
    return f"{base}-{_suffix}" if _suffix else base


def read_cookie(cookies: Any, base: str) -> str | None:
    """This house's cookie, else the bare one (from before 1.6.2). The bare
    one may be another house's: it is a lookup by hash or a self-asserted id,
    so it matches nothing it should not."""
    if _suffix:
        value = cookies.get(f"{base}-{_suffix}")
        if value:
            return value
    return cookies.get(base)


def _valid(value: Any) -> str | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict):
        return None
    house = value.get("id")
    return house if isinstance(house, str) and _SHAPE.match(house) else None


async def stored(session: Any) -> str | None:
    """The id in the database, or None when there is none yet."""
    row = (await session.execute(
        text("SELECT value FROM household_settings WHERE key = :k"), {"k": SETTING_KEY}
    )).first()
    house = _valid(row[0]) if row is not None else None
    return _note(house) if house else None


async def get_or_create(session: Any) -> str:
    """The id, made now if there is none. Two processes racing: the first
    insert wins and both read it back."""
    house = await stored(session)
    if house:
        return house
    fresh = json.dumps({"id": secrets.token_hex(16)})
    await session.execute(
        text("INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
             "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now() "
             "WHERE household_settings.value->>'id' IS NULL "
             "OR household_settings.value->>'id' !~ '^[0-9a-f]{32}$'"),
        {"k": SETTING_KEY, "v": fresh},
    )
    house = await stored(session)
    if not house:  # pragma: no cover — the insert above leaves one
        raise RuntimeError("no house id")
    return house


class HouseCookieMiddleware:
    """Makes this house's cookie suffix known before a request that carries
    a per-house cookie is handled, so :func:`read_cookie` (which is sync)
    picks this house's. Reads the database only when the request carries a
    named cookie and none of them is the suffix already known. Never fatal:
    a failure leaves the bare names."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            await _learn(scope)
        await self.app(scope, receive, send)


async def _learn(scope: Any) -> None:
    raw = b"; ".join(v for k, v in scope.get("headers", ()) if k == b"cookie")
    if b"domovoi-device-" not in raw:
        return
    from starlette.requests import HTTPConnection

    names = HTTPConnection(scope).cookies.keys()
    named = [n for n in names if any(n.startswith(f"{b}-") for b in PER_HOUSE_COOKIES)]
    if not named or (_suffix and any(n.endswith(f"-{_suffix}") for n in named)):
        return
    try:
        from domovoi import admin_auth

        async with admin_auth.session_scope() as s:
            await stored(s)
    except Exception as e:  # noqa: BLE001 — a request is never refused for this
        log.warning("house id not read: %s", e)
