"""A friend is back, but this house's Tor won't look it up (cycle 160,
retest 5: friends stuck 5 to 19 minutes after a house restarted).

Tor asks each directory that holds an onion's descriptor at most once every
15 minutes (``REND_HID_SERV_DIR_REQUERY_PERIOD``, tor's hs_common.h). A
friend that keeps dialling while this house's friend restarts can use up
every directory on the old descriptor. Its Tor then answers "onion
descriptor not found" (or closes the request) for that onion until the 15
minutes pass, whatever the restarted house does. Only NEWNYM clears it, and
NEWNYM needs a control port, which this house doesn't run
(tor_config.py). A restart of the client Tor clears it as well.
Design: design-notes 1.6.0/RESTART-STALL.md. The conditions are Security's
(2026-12-16):

1. A restart made for a friend is not repeated for that friend until a dial
   to it gets through, or :data:`SPENT_FOR_SEC` passes.
2. It never starts a Tor that is meant to be stopped: it runs under the
   service's reconcile lock, and only while Friend Houses is on (status
   "on", the applied state running, internet allowed).
3. Only a current friend counts, and only a dial begun after its "I'm back"
   and after the client Tor last finished changing (any cause).
4. One clock with ``service._tor_watch``: the restart is recorded in
   ``service._TOR_RESTARTED``, and the time-out count starts afresh.

The restart is ``docker restart`` of the client container
(``tor_runtime.restart((CLIENT,))``): same container, DataDirectory on the
host, so its guards are kept.
"""

from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger(__name__)

#: How long after a friend's "I'm back" a lookup failure counts (Tor's
#: requery period).
BACK_WINDOW_SEC = 15 * 60
#: At most one such restart this often, for the whole house.
RESTART_GAP_SEC = 10 * 60
#: A friend a restart didn't help can cause another only after this long.
SPENT_FOR_SEC = 24 * 3600

#: Tor's own answers when it can't reach the onion: the descriptor isn't
#: there, the request was closed with no answer, or Tor gave up on the
#: stream or the introduction (SOCKS 6, 0xF7). Retest 6 (restore case): a
#: friend locked out after the "I'm back" saw only "timed out" until its
#: client Tor was restarted. Our own wait ("timed out reaching the friend
#: house") and "Tor isn't running" don't count. Condition 1 bounds a friend
#: that answers like this for ever to one restart.
LOOKUP_FAILURES = frozenset({"onion descriptor not found", "the Tor daemon closed the connection",
                             "timed out", "onion introduction timed out"})

_BACK: dict[bytes, float] = {}   # friend -> when it said "I'm back" (monotonic)
_SPENT: dict[bytes, float] = {}  # friend -> when a restart was made for it
_TASK: dict[str, asyncio.Task | None] = {"task": None}


def note_back(house_key: bytes) -> None:
    """A current friend said "I'm back" (the listener takes it only from
    one)."""
    _BACK[bytes(house_key)] = time.monotonic()


def forget(house_key: bytes) -> None:
    """The friend was removed or blocked: its marks go (a removal notice
    still dials it; that dial must not count)."""
    _BACK.pop(bytes(house_key), None)
    _SPENT.pop(bytes(house_key), None)


def dial_ok(house_key: bytes) -> None:
    """A dial to the friend got through: a later lockout may restart again."""
    _SPENT.pop(bytes(house_key), None)
    _BACK.pop(bytes(house_key), None)


def _counts(house_key: bytes, began: float, why: str, now: float) -> bool:
    from domovoi.friend_houses import tor_runtime as rt

    if why not in LOOKUP_FAILURES:
        return False
    back = _BACK.get(house_key)
    if back is None or now - back > BACK_WINDOW_SEC or began < back:
        return False
    if rt.client_busy() or began <= rt.client_changed_at():
        return False  # the client Tor was changing when this dial began (a tie counts as during)
    spent = _SPENT.get(house_key)
    if spent is not None and now - spent < SPENT_FOR_SEC:
        return False
    return True


def dial_failed(house_key: bytes, began: float, why: str) -> None:
    """A dial to ``house_key`` begun at ``began`` (monotonic) failed with
    ``why``. Starts the restart when every condition holds. Never raises,
    never waits."""
    try:
        key = bytes(house_key)
        now = time.monotonic()
        if not _counts(key, began, why, now):
            return
        running = _TASK["task"]
        if running is not None and not running.done():
            return
        _TASK["task"] = asyncio.get_running_loop().create_task(
            restart_for(key), name="friend-houses-back-lookup")
    except Exception:  # noqa: BLE001 - a dial's failure path must not fail
        log.exception("Friend Houses: the lookup check failed")


async def restart_for(house_key: bytes) -> bool:
    """Restart the client Tor for ``house_key`` if every condition still
    holds under the reconcile lock. Returns whether it restarted."""
    from domovoi import egress
    from domovoi.friend_houses import connect as fc
    from domovoi.friend_houses import messages
    from domovoi.friend_houses import service
    from domovoi.friend_houses import store
    from domovoi.friend_houses import tor_runtime as rt

    async with service._LOCK:
        applied = service._STATE.get("applied")
        if service._STATE.get("status") != "on" or applied is None or not applied.run \
                or not egress.internet_allowed():
            return False   # Friend Houses off, stopped, or "never": nothing to restart
        now = time.monotonic()
        if now - service._TOR_RESTARTED["at"] < RESTART_GAP_SEC:
            return False
        spent = _SPENT.get(house_key)
        if spent is not None and now - spent < SPENT_FOR_SEC:
            return False
        async with messages._db() as s:
            friend = await store.friend_by_house(s, house_key)
        if friend is None or friend.state != "active":
            forget(house_key)
            return False
        service._TOR_RESTARTED["at"] = now
        _SPENT[house_key] = now
        fc.tor_ok()  # the streams the restart breaks are not "nothing but time-outs"
        log.warning("Friend Houses: house %s is back but this house's Tor won't look it up; "
                    "restarting its private connection", house_key.hex()[:12])
        try:
            await rt.restart((rt.CLIENT,))
        except Exception as e:  # noqa: BLE001 - the next lockout (after the gap) tries again
            log.warning("Friend Houses: restarting the private connection failed (%s)", type(e).__name__)
            return False
    service._event(messages._flush_now(house_key), "friend-houses-flush")
    return True


def _reset_for_tests() -> None:
    _BACK.clear()
    _SPENT.clear()
    _TASK["task"] = None
