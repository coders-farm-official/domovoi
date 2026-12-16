"""The core's two away chat routes, for the web process (1.5.0).

The web's ``/api/away`` routes (``web/backend/api/away.py``) own the
enrolments and the setting (rows in the shared database); the core owns
Tor and the listener. These let the web say "the phones changed" and ask
"is the away onion up for this phone?". Device tier WITHOUT the
pre-setup grace (``require_device_after_setup``, review R7-AWAY-5): the
web calls them with the household token (``service_auth_headers``), and
after ``--reset-admin`` they answer 501 like the web's enrol route rather
than open to the LAN. Neither reveals a key, and reconciling twice is
harmless (a reconcile that changed nothing doesn't reload Tor).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from domovoi.admin_auth import require_device_after_setup

router = APIRouter(prefix="/v1/away", tags=["away-chat"])


_KICK: dict[str, Any] = {"task": None}


def kick() -> None:
    """Reconcile soon, unless a reconcile asked for here hasn't finished
    yet: the away watch (every 30 s while the onion runs) picks up anything
    that one read too early. The web's word and a phone's ``away.leave``
    (:mod:`domovoi.away.bridge`) both come here."""
    import asyncio

    from domovoi.friend_houses import service

    task = _KICK["task"]
    if task is None or task.done():
        _KICK["task"] = asyncio.get_running_loop().create_task(service.reconcile(),
                                                                name="away-chat-reconcile")
        service._PENDING.add(_KICK["task"])
        _KICK["task"].add_done_callback(service._PENDING.discard)


@router.post("/reconcile", dependencies=[Depends(require_device_after_setup)])
async def away_reconcile() -> dict[str, Any]:
    """Apply the enrolled phones and "Chat from away" now: the listener's
    phone list at once, Tor's keys in the next batched reload (the first
    phone: a restart). Asked again while one asked here hasn't finished,
    nothing more is queued (:func:`kick`)."""
    kick()
    return {"ok": True}


@router.get("/state", dependencies=[Depends(require_device_after_setup)])
async def away_state(device: str | None = Query(None, max_length=64)) -> dict[str, Any]:
    """``ready`` once Tor runs the away onion (and has ``device``'s key) and
    has had time to publish it, ``publishing`` while the onion's descriptor
    carrying ``device``'s key is probably still on its way to the Tor
    network, ``starting`` while it is coming up, null when it doesn't run
    (:func:`domovoi.friend_houses.service.away_status`). ``seconds_left``:
    while ``publishing``, about how many seconds of that window are left
    (an int, never negative); null otherwise."""
    from domovoi.friend_houses import service

    # ``pq``: the house speaks DAC2 (core and listener passed the ML-KEM
    # check, PQ-HYBRID M2), so the web signs v2 documents.
    # ``calls``: this house carries calls from away right now (CALLS.md
    # 8.2): the switches on and the helper running with its codec; the web
    # then puts ``"calls": 1`` in the signed status document.
    from domovoi import calls_away
    from domovoi.config import settings

    calls = bool(getattr(settings, "dropin_enabled", True) and getattr(settings, "calls_away_enabled", True)
                 and calls_away.audio_ready())
    return {"state": service.away_status(device), "seconds_left": service.away_seconds_left(device),
            "pq": service.away_pq_ready(), "pq_pending": service.away_pq_pending(),
            "pq_idle": service.away_pq_idle(),
            "calls": calls}
