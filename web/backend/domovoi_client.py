"""Thin best-effort client for the Domovoi server's admin endpoints.

The web backend runs in a separate process from the Domovoi server, so
in-memory state like ``app.state.active_sessions`` and
``app.state.wifi_status`` isn't directly reachable. A small admin
surface on the core exposes that state; this module is the wrapper the
web backend uses to call those endpoints.

Every method here returns ``None`` on any failure
(connection refused, 404, timeout) so route handlers can degrade
gracefully rather than 500-ing. That means rooms surface as
``status="unknown"`` rather than ``"online"``/``"offline"`` until the
Domovoi server side is wired up — surfaced honestly in the schema.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx

from domovoi import off_switches, outside_gate, web_hop

log = logging.getLogger(__name__)

# Cached short-lived snapshot. The poll loop refreshes this; route
# handlers read from it without paying a per-request HTTP round-trip
# back to the Domovoi server (which would dwarf the actual DB query).
_snapshot: dict[str, Any] | None = None


def domovoi_url() -> str:
    return os.environ.get("DOMOVOI_URL", "http://localhost:6370")


async def fetch_admin_snapshot(
    timeout: float = 1.5, headers: dict[str, str] | None = None
) -> dict[str, Any] | None:
    """Pull the Domovoi server's process-state snapshot.

    Expected shape:

    .. code-block:: json

        {
          "active_rooms": ["kitchen", "garage"],
          "resumable_music": {"kitchen": "http://..."},
          "wifi_status": {"kitchen": {"rx_mbits": 39, "tx_mbits": 72, "ssid": "..."}}
        }

    Returns ``None`` on any failure — connection refused, non-200,
    invalid JSON. Callers must handle that case.

    ``headers`` carries the web process's OWN credential on this hop (see
    :func:`service_auth_headers`): the poll loop runs on a timer with no
    request behind it, so there is no caller credential to forward.
    """
    url = f"{domovoi_url().rstrip('/')}/v1/admin/snapshot"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(url, headers=headers)
        if r.status_code != 200:
            return None
        data = r.json()
        if not isinstance(data, dict):
            return None
        return data
    except Exception as e:
        log.debug("admin snapshot fetch failed: %s", e)
        return None


def get_cached_snapshot() -> dict[str, Any] | None:
    """Return the most-recent snapshot the poll loop fetched, or ``None``."""
    return _snapshot


def set_cached_snapshot(snapshot: dict[str, Any] | None) -> None:
    global _snapshot
    _snapshot = snapshot
    # Off switches the core holds but .env doesn't (domovoi/off_switches.py):
    # this process reads some of them from .env too. An unanswered poll
    # keeps what it had.
    if snapshot is not None:
        off_switches.replace(snapshot.get("held_off"), snapshot.get("held_version"))


async def post_admin(
    path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """POST to a Domovoi server admin endpoint. Returns ``(status_code, json_or_text)``.

    Returns ``(0, None)`` on connection failure so callers can map that
    to a 502 / 503 without inspecting exception types. Default timeout
    is generous (30 s) because some admin paths invoke the LLM tool
    router for a transcribed-style intent — qwen2.5:14b can take a
    few seconds on first warm-up.

    ``headers`` lets proxies for admin-GATED core endpoints forward the
    caller's credentials (see :func:`auth_forward_headers`) — both
    processes validate against the same ``admin_sessions`` table.
    """
    url = f"{domovoi_url().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(url, json=body or {}, headers=headers)
    except Exception as e:
        log.warning("admin POST %s failed: %s", path, e)
        return 0, None
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, r.text


async def get_admin(
    path: str,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """GET a Domovoi server admin endpoint. Returns ``(status_code, json_or_text)``,
    or ``(0, None)`` on connection failure (callers map that to a 502).
    Mirrors :func:`post_admin` for read-only admin reads like the editable
    config registry, which must come from the Domovoi server process (the web
    process holds a separate, stale ``settings`` copy)."""
    url = f"{domovoi_url().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(url, headers=headers)
    except Exception as e:
        log.warning("admin GET %s failed: %s", path, e)
        return 0, None
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, r.text


async def put_admin(
    path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """PUT to a Domovoi server admin endpoint (the network name's
    ``/v1/lan-name``). Returns ``(status_code, json_or_text)``, or
    ``(0, None)`` on connection failure; mirrors :func:`post_admin`."""
    url = f"{domovoi_url().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.put(url, json=body or {}, headers=headers)
    except Exception as e:
        log.warning("admin PUT %s failed: %s", path, e)
        return 0, None
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, r.text


async def patch_admin(
    path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """PATCH a Domovoi server admin endpoint (a group's name or rooms).
    Returns ``(status_code, json_or_text)``, or ``(0, None)`` on connection
    failure; mirrors :func:`post_admin`."""
    url = f"{domovoi_url().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.patch(url, json=body or {}, headers=headers)
    except Exception as e:
        log.warning("admin PATCH %s failed: %s", path, e)
        return 0, None
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, r.text


async def delete_admin(
    path: str,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """DELETE a Domovoi server admin endpoint. Returns ``(status_code,
    json_or_text)``, or ``(0, None)`` on connection failure (callers map that
    to a 502). Mirrors :func:`post_admin` for admin-gated deletes like the
    satellite pairing reset; ``headers`` forwards the caller's credentials."""
    url = f"{domovoi_url().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.request("DELETE", url, headers=headers)
    except Exception as e:
        log.warning("admin DELETE %s failed: %s", path, e)
        return 0, None
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, r.text


def auth_forward_headers(request: Any) -> dict[str, str]:
    """Credential + provenance headers to forward on a web→core hop for
    admin-gated endpoints (design §7.3: both processes validate tokens
    against the same ``admin_sessions`` table, so forwarding the caller's
    ``Authorization``/``Cookie`` verbatim lets the core apply its own
    gate). ``X-Device-Token`` (the household device tier) rides along the
    same way so a core route on that tier sees the caller's token.
    ``X-Forwarded-For`` carries the real client for the core's
    per-source rate limiting — otherwise every proxied request would
    look like localhost.

    Three more ride along for a GUEST (no credential) on a playing room
    (``domovoi/guest_queue.py``): the self-asserted
    ``X-Domovoi-Device-Id`` the dashboard sends, the caller's own
    User-Agent as ``X-Forwarded-User-Agent`` — what the core matches a
    guest ban on and shows an admin under "guests seen recently" — and
    the caller's ``X-Requested-With``, without which the core refuses a
    guest as a cross-site request. None is a credential. Nothing here ever
    ADDS one: a caller that sent none reaches the core with none."""
    headers: dict[str, str] = {}
    auth = request.headers.get("authorization")
    if auth:
        headers["Authorization"] = auth
    cookie = request.headers.get("cookie")
    if cookie:
        headers["Cookie"] = cookie
    device_token = request.headers.get("x-device-token")
    if device_token:
        headers["X-Device-Token"] = device_token
    guest_device = (request.headers.get("x-domovoi-device-id") or "").strip()
    if guest_device:
        headers["X-Domovoi-Device-Id"] = guest_device
    # The core refuses a GUEST request without a custom header (a page on
    # another site can't add one without a preflight it fails); the
    # dashboard's own X-Requested-With rides through to say it is not that.
    requested_with = (request.headers.get("x-requested-with") or "").strip()
    if requested_with:
        headers["X-Requested-With"] = requested_with
    user_agent = (request.headers.get("user-agent") or "").strip()
    if user_agent:
        headers["X-Forwarded-User-Agent"] = user_agent
    if request.client is not None:
        headers["X-Forwarded-For"] = web_hop.forwarded_for(request)
        headers.update(web_hop.hop_headers(domovoi_url()))
        headers.update(outside_gate.hop_credential(request))
    return headers


# The household token, remembered after the first successful read so the
# 1.5 s poll loop doesn't re-query on every tick. Rotation rewrites the
# file mirror, which is what the reader below prefers.
_service_token: str | None = None


async def service_auth_headers() -> dict[str, str]:
    """Credentials for a hop the WEB PROCESS makes on its OWN behalf —
    the state poll loop, a background job, anything running on a timer
    rather than inside a request.

    There is no caller to forward here, so the process presents the
    household DEVICE token (``admin_auth.DEVICE_TOKEN_HEADER``): both
    processes read it from the same ``household_device_tokens`` row, and
    the web lifespan mirrors it to ``~/.domovoi/device-token.txt`` at
    boot, so the file is the cheap read and the table is the fallback.
    Returns ``{}`` when neither is available (a fresh install before the
    migration, or a DB hiccup) — the core's pre-setup grace covers that
    case, and once setup is done the hop's own 401 is the honest answer.
    """
    global _service_token
    from domovoi import admin_auth

    token = admin_auth.read_device_token_file()
    if token is None:
        token = _service_token
    if token is None:
        try:
            from web.backend.db import session_scope

            async with session_scope() as s:
                token = await admin_auth.get_device_token(s)
        except Exception as e:  # noqa: BLE001 — degrade, never break a poll
            log.debug("service credential unavailable: %s", e)
            token = None
    if token is None:
        return {}
    _service_token = token
    return {admin_auth.DEVICE_TOKEN_HEADER: token}


async def post_admin_bytes(
    path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    """POST to an admin endpoint that returns binary (e.g. synthesized audio).
    Returns ``(status_code, content, headers)``. ``(0, b"", {})`` on a
    connection failure so callers can map it to a 502. ``headers`` forwards
    the caller's credentials like :func:`post_admin`."""
    url = f"{domovoi_url().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(url, json=body or {}, headers=headers)
    except Exception as e:
        log.warning("admin POST(bytes) %s failed: %s", path, e)
        return 0, b"", {}
    return r.status_code, r.content, dict(r.headers)


async def post_admin_raw(
    path: str,
    content: bytes,
    params: dict[str, Any] | None = None,
    timeout: float = 90.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    """POST a file as the body of a core admin endpoint. Same answer and
    failure value as :func:`post_admin`."""
    url = f"{domovoi_url().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(
                url, content=content, params=params,
                headers={**(headers or {}), "Content-Type": "application/zip"},
            )
    except Exception as e:
        log.warning("admin POST(raw) %s failed: %s", path, e)
        return 0, None
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, r.text


async def get_admin_bytes(
    path: str,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    """GET an admin endpoint that returns binary (a download). Same shape
    and failure value as :func:`post_admin_bytes`."""
    url = f"{domovoi_url().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(url, headers=headers)
    except Exception as e:
        log.warning("admin GET(bytes) %s failed: %s", path, e)
        return 0, b"", {}
    return r.status_code, r.content, dict(r.headers)


def core_audio_refusal(status: int, body: bytes, what: str):
    """The HTTPException for a core audio call (``post_admin_bytes``) that
    gave no audio, carrying the core's own sentence so the page can show
    it (a voice sample's 409 says why the voice can't speak; a credential
    refusal names the header it wanted). The core's 4xx passes through
    with its status; anything else is a 502 naming ``what``."""
    from fastapi import HTTPException

    if status == 0:
        return HTTPException(status_code=502, detail=f"{what}: the Domovoi server is unreachable")
    detail = None
    try:
        parsed = json.loads(body.decode("utf-8")) if body else None
        if isinstance(parsed, dict) and isinstance(parsed.get("detail"), str):
            detail = parsed["detail"]
    except (UnicodeDecodeError, ValueError):
        pass
    if 400 <= status < 500:
        return HTTPException(status_code=status, detail=detail or f"{what} (HTTP {status})")
    return HTTPException(status_code=502, detail=f"{what}: {detail}" if detail else f"{what} (HTTP {status})")


def bridge_response(status_code: int, payload: Any):
    """Convert a Domovoi server admin call into a FastAPI response.

    ``status_code == 0`` (connection failure) → 502 Bad Gateway. Every
    other status passes through verbatim so the web caller sees the
    Domovoi server's own response — 404 when a room isn't connected,
    503 when nothing's connected, 200 with the announced-to list, etc.
    """
    from fastapi.responses import JSONResponse

    if status_code == 0:
        return JSONResponse(
            status_code=502,
            content={"detail": "domovoi unreachable"},
        )
    # Lists are valid JSON responses too — an endpoint that returns a
    # collection (satellite approvals, say) would otherwise be stringified
    # into {"detail": "[]"} and the caller would render nothing, silently.
    # The str() fallback is for text/error bodies, not for structured data.
    if isinstance(payload, (dict, list)):
        content = payload
    else:
        content = {"detail": str(payload)}
    return JSONResponse(status_code=status_code, content=content)
