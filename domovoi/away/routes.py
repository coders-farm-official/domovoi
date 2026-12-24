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

import logging

from typing import Any

from fastapi import APIRouter, Depends, Query

from domovoi.admin_auth import require_admin_read, require_device_after_setup

router = APIRouter(prefix="/v1/away", tags=["away-chat"])
#: What an admin reads about calls from away (the admin tier, not the web's
#: household token).
admin_router = APIRouter(prefix="/v1/admin/away", tags=["away-chat"])


log = logging.getLogger(__name__)

_KICK: dict[str, Any] = {"task": None, "again": False}


async def _reconcile_until_settled() -> None:
    """Reconcile, and once more for every word that came while it ran (it
    may have read the phones and the setting before that change)."""
    from domovoi.friend_houses import service

    first = True
    while True:
        _KICK["again"] = False
        await service.reconcile("away chat" if first else "away chat, once more")
        first = False
        if not _KICK["again"]:
            return


#: How long the listener's word may take (it is best effort: the reconcile
#: that follows does the same).
LISTENER_NOW_SEC = 2.5
#: A listener word slower than this is logged (Security: if a slow write is
#: where the time goes, the log must say so).
SLOW_WORD_SEC = 1.0
#: The listener's word in flight, and whether another came meanwhile: one
#: running and one more after is all correctness needs, since the writer
#: reads the database fresh (Security, read of 724872844).
_NOW: dict[str, Any] = {"task": None, "again": False}


async def _listener_now() -> None:
    """The listener's gate first, before any reconcile: its phone list
    rewritten now (``write_phones_now`` has its own lock, never the friend
    files', and reads the database fresh), then told to check its
    connections, so a phone removed
    or away chat turned off is refused and hears its BYE at once, even
    while a reconcile is busy (retest 9, item 3a: 26 s of a phone still
    admitted). Tor follows in the reconcile. Goes once more if words came
    while it ran. Never raises."""
    import asyncio
    import time

    from domovoi.friend_houses import service

    while True:
        _NOW["again"] = False
        began = time.monotonic()
        try:
            await service.write_phones_now()
            wrote = time.monotonic() - began
            await asyncio.wait_for(service.send_listener_line("away-check"), LISTENER_NOW_SEC)
            if time.monotonic() - began > SLOW_WORD_SEC:
                log.info("away chat: the listener's word took %.1f s (the files %.1f s)",
                         time.monotonic() - began, wrote)
        except Exception as e:  # noqa: BLE001 - the reconcile does the same right after
            log.info("away chat: the listener wasn't told at once (%s, after %.1f s)",
                     type(e).__name__, time.monotonic() - began)
        if not _NOW["again"]:
            return


def _listener_soon() -> None:
    """Start the listener's word, or mark the running one to go once more."""
    import asyncio

    from domovoi.friend_houses import service

    task = _NOW["task"]
    if task is not None and not task.done():
        _NOW["again"] = True
        return
    _NOW["task"] = asyncio.get_running_loop().create_task(_listener_now(), name="away-chat-listener-now")
    service._PENDING.add(_NOW["task"])
    _NOW["task"].add_done_callback(service._PENDING.discard)


def kick() -> None:
    """Reconcile soon. The listener hears first (:func:`_listener_now`). A
    word that comes while a reconcile asked for here is still running is
    never dropped: that one may have read the phones and the setting before
    the change, so it runs once more right after (retest 9, item 3a: away
    chat turned off waited 26 s for the 30 s away watch). Words that come
    together share one more run. The web's word and a phone's
    ``away.leave`` (:mod:`domovoi.away.bridge`) both come here."""
    import asyncio

    from domovoi.friend_houses import service

    _listener_soon()
    task = _KICK["task"]
    if task is not None and not task.done():
        _KICK["again"] = True
        log.info("away chat: a reconcile is running; it goes once more after")
        return
    log.info("away chat: reconcile asked for")
    _KICK["task"] = asyncio.get_running_loop().create_task(_reconcile_until_settled(),
                                                            name="away-chat-reconcile")
    service._PENDING.add(_KICK["task"])
    _KICK["task"].add_done_callback(service._PENDING.discard)


@router.post("/reconcile", dependencies=[Depends(require_device_after_setup)])
async def away_reconcile() -> dict[str, Any]:
    """Apply the enrolled phones and "Chat from away" now: the listener's
    phone list at once, Tor's keys in the reconcile that follows (a reload).
    Asked again while one asked here is running, that one goes once more
    (:func:`kick`)."""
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


@admin_router.get("/calls", dependencies=[Depends(require_admin_read)])
async def away_calls_status() -> dict[str, Any]:
    """Whether calls from away are on, and when they aren't, why
    (:func:`domovoi.calls_away.admin_status`). Needs no enrolled phone."""
    from domovoi import calls_away

    return await calls_away.admin_status()
