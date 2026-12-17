"""A friend is back, but this house's Tor won't reach it (cycle 160,
retest 5: friends stuck 5 to 19 minutes after a house restarted; retest 6
reproduced it and a client-Tor restart cured it), and the one guarded way
the client Tor is restarted automatically.

Tor asks each directory that holds an onion's descriptor at most once every
15 minutes (``REND_HID_SERV_DIR_REQUERY_PERIOD``, tor's hs_common.h). A
friend that keeps dialling while this house's friend restarts can be left
unable to reach that onion for many minutes, whatever the restarted house
does. Only NEWNYM clears Tor's onion-service state, and NEWNYM needs a
control port, which this house doesn't run (tor_config.py). A restart of
the client Tor clears it as well.
Design: design-notes 1.6.0/RESTART-STALL.md. The conditions are Security's
(2026-12-16):

1. A restart made for a friend is not repeated for that friend until a dial
   to it gets through, or :data:`SPENT_FOR_SEC` passes; and whatever its
   dials do in between, one friend causes at most :data:`FRIEND_DAILY_MAX`
   in any 24 hours (R8-DELTA-1).
2. It never starts a Tor that is meant to be stopped: it runs under the
   service's reconcile lock, and only while Friend Houses is on (status
   "on", the applied state running, internet allowed). ``service._tor_watch``
   restarts through the same function (:func:`restart_client`).
3. Only a current friend counts, and only a dial begun after its "I'm back"
   and after the client Tor last finished changing (any cause).
4. One clock with ``service._tor_watch``: every automatic restart is
   recorded in ``service._TOR_RESTARTED`` and in the house's daily count
   (:data:`HOUSE_DAILY_MAX` in any 24 hours, both causes together), and the
   time-out count starts afresh. The stuck-Tor watch may take at most
   :data:`WATCH_DAILY_MAX` of them, so an internet outage leaves restarts
   for a friend's real restart.

The restart is ``docker restart`` of the client container
(``tor_runtime.restart((CLIENT,))``): same container, DataDirectory on the
host, so its entry guards are kept. Its second-layer (vanguards-lite)
guards are kept only in memory and are drawn anew, which is why the daily
caps exist.

A friend added again (READD-RESTART.md): a house this client Tor dialled
within :data:`BACK_WINDOW_SEC`, since it last started, may have its
descriptor lookups used up by that dial (the house's address then changed;
retest 10 item 4: the removal notice got through, the house's Tor
restarted twice, and the accept 67 s later waited 122 s for Tor's answer).
When it is added again, the reconcile that loads its key restarts the
client Tor instead of a SIGHUP (:func:`restart_for_readd`), through the
same checks and caps as every other automatic restart.
"""

from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger(__name__)

#: How long after a friend's "I'm back" a lookup failure counts (Tor's
#: requery period).
BACK_WINDOW_SEC = 15 * 60
#: At most one back-lookup restart this often, for the whole house.
RESTART_GAP_SEC = 10 * 60
#: A friend a restart didn't help can cause another only after this long.
SPENT_FOR_SEC = 24 * 3600
DAY_SEC = 24 * 3600
#: Restarts one friend can cause in any 24 hours, whatever its dials do.
FRIEND_DAILY_MAX = 2
#: Automatic client-Tor restarts in any 24 hours, both causes together.
HOUSE_DAILY_MAX = 8
#: Of those, the most the stuck-Tor watch (``service._tor_watch``) may take:
#: a long internet outage restarts every 30 minutes, and must not use up
#: the restarts a friend's real restart needs the next morning.
WATCH_DAILY_MAX = 4
#: The "not restarting: at the cap" line at most this often.
CAP_LOG_EVERY_SEC = 3600.0
#: The most friends this module keeps marks for (a friend house key is 32
#: bytes; anything else the listener names is ignored).
MAX_MARKS = 512
KEY_BYTES = 32

#: Tor's own answers when it can't reach the onion: the descriptor isn't
#: there, the request was closed with no answer, or Tor gave up on the
#: stream or the introduction (SOCKS 6, 0xF7). Retest 6 (restore case): a
#: friend locked out after the "I'm back" saw only "timed out" until its
#: client Tor was restarted. Our own wait ("timed out reaching the friend
#: house") and "Tor isn't running" don't count. The caps bound a friend
#: that answers like this.
LOOKUP_FAILURES = frozenset({"onion descriptor not found", "the Tor daemon closed the connection",
                             "timed out", "onion introduction timed out"})

#: Tor's own "timed out" comes only after its SocksTimeout (120 s): retest 7
#: saw the restart 2 min 12 s after the house came up. The owner asked for
#: about a minute ("Cut to ~1 min in 1.6.0"), so a dial after a friend's
#: "I'm back" that has no SOCKS answer from Tor within this long is
#: reported early, as :data:`NO_ANSWER` (design-notes 1.6.0/RESTART-STALL.md,
#: "Delta 2026-12-16"). The dial itself goes on.
BACK_SOCKS_WAIT_SEC = 45.0
NO_ANSWER = "no answer from Tor"
#: ... but only from a warm client Tor (its last start, restart or reload
#: this long before the dial began) ...
CLIENT_WARM_SEC = 180.0
#: ... that got a dial through to ANOTHER friend this recently, after it last
#: changed: the trouble is this onion's, not a slow network's.
OTHER_OK_WITHIN_SEC = 600.0

_BACK: dict[bytes, float] = {}    # friend -> when it said "I'm back" (monotonic)
_SPENT: dict[bytes, float] = {}   # friend -> a restart was made for it and hasn't helped yet
_FRIEND_RESTARTS: dict[bytes, list[float]] = {}   # friend -> restarts it caused (dial_ok keeps these)
_HOUSE_RESTARTS: list[float] = []                 # every automatic client-Tor restart
_OK_AT: dict[bytes, float] = {}                   # friend -> its last dial that got through
_WATCH_RESTARTS: list[float] = []                 # ... of which the stuck-Tor watch's
_CAP_LOGGED: dict[str, float] = {}                # which cap line was last written, when
_TASK: dict[str, asyncio.Task | None] = {"task": None}
_DIALLED_AT: dict[bytes, float] = {}              # friend -> its house onion's latest dial began (monotonic)
_READD: dict[bytes, tuple[float, float | None]] = {}   # friend -> (added at, its last dial before then)
#: A hand-off no reconcile took within this long is dropped (today's SIGHUP).
READD_HANDOFF_SEC = 5 * 60


def _key(house_key: object) -> bytes | None:
    try:
        key = bytes(house_key)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None
    return key if len(key) == KEY_BYTES else None


def _prune(now: float) -> None:
    """Drop marks past their use, and keep the tables at most
    :data:`MAX_MARKS` friends (the oldest go first)."""
    for k in [k for k, t in _BACK.items() if now - t > BACK_WINDOW_SEC]:
        del _BACK[k]
    for k in [k for k, t in _SPENT.items() if now - t >= SPENT_FOR_SEC]:
        del _SPENT[k]
    for k in list(_FRIEND_RESTARTS):
        recent = [t for t in _FRIEND_RESTARTS[k] if now - t < DAY_SEC]
        if recent:
            _FRIEND_RESTARTS[k] = recent
        else:
            del _FRIEND_RESTARTS[k]
    _HOUSE_RESTARTS[:] = [t for t in _HOUSE_RESTARTS if now - t < DAY_SEC]
    _WATCH_RESTARTS[:] = [t for t in _WATCH_RESTARTS if now - t < DAY_SEC]
    for k in [k for k, t in _OK_AT.items() if now - t > OTHER_OK_WITHIN_SEC]:
        del _OK_AT[k]
    for k in [k for k, t in _DIALLED_AT.items() if now - t > BACK_WINDOW_SEC]:
        del _DIALLED_AT[k]
    for k in [k for k, (t, _) in _READD.items() if now - t > READD_HANDOFF_SEC]:
        del _READD[k]
    for table in (_BACK, _SPENT, _OK_AT, _DIALLED_AT):
        while len(table) > MAX_MARKS:
            del table[min(table, key=table.__getitem__)]
    while len(_READD) > MAX_MARKS:
        del _READD[min(_READD, key=lambda k: _READD[k][0])]
    while len(_FRIEND_RESTARTS) > MAX_MARKS:
        del _FRIEND_RESTARTS[min(_FRIEND_RESTARTS, key=lambda k: _FRIEND_RESTARTS[k][-1])]


def note_back(house_key: object) -> None:
    """A current friend said "I'm back" (the listener takes it only from
    one). Anything that isn't a 32-byte house key is ignored."""
    key = _key(house_key)
    if key is None:
        return
    now = time.monotonic()
    _BACK[key] = now
    _prune(now)


def note_friend_added(house_key: object) -> None:
    """A friend was just added here (this house accepted it, or its accept
    arrived). Its onion is one this house's Tor may already be locked out
    of: retest 8 (S1a round 3) re-friended a house removed a minute before,
    whose removal notice had been tried while its address was restarting,
    and the accept then couldn't reach it for 7 minutes (it never says
    "I'm back": it didn't restart). Armed exactly like an "I'm back": the
    same window, conditions and caps; the per-friend cap is by house key, so
    a house removed and re-added again and again takes no more than its
    share (Security, #515)."""
    note_back(house_key)


def note_dial(house_key: object, began: float) -> None:
    """A dial to a friend's HOUSE onion began (connect.open_session only;
    a pairing address is another onion). Whatever it ends in (through,
    failed, cut, cancelled), it may have fetched the descriptor. A record
    only: it starts nothing."""
    key = _key(house_key)
    if key is not None:
        _DIALLED_AT[key] = max(began, _DIALLED_AT.get(key, began))
        _prune(time.monotonic())


def note_readd(house_key: object) -> None:
    """A friend was just added here (the same two places as
    :func:`note_friend_added`): the next reconcile, which loads its key, may
    restart the client Tor instead of a SIGHUP (:func:`restart_for_readd`).
    The friend's last dial is read NOW: only a dial that began before the
    add counts, never the add's own (its accept dial may begin before the
    reconcile runs and would replace the record)."""
    key = _key(house_key)
    if key is not None:
        now = time.monotonic()
        _prune(now)
        _READD[key] = (now, _DIALLED_AT.get(key))
        _prune(now)


def take_readds() -> list[tuple[bytes, float, float | None]]:
    """The reconcile takes every live hand-off once, whatever it then does:
    one add, one chance (a later reconcile finds none). Each is (friend,
    added at, its last dial before the add or None)."""
    _prune(time.monotonic())
    out = sorted(((k, t, d) for k, (t, d) in _READD.items()), key=lambda x: x[1])
    _READD.clear()
    return out


def dialled_before(began: float | None, set_at: float, client_age: float | None, now: float) -> bool:
    """A dial to the friend's house onion (``began``, read at the add)
    began before the add (``set_at``), within :data:`BACK_WINDOW_SEC`, and
    after the client Tor last started by Docker's clock (an unknown age:
    no)."""
    if began is None or client_age is None:
        return False
    return began < set_at and now - began <= BACK_WINDOW_SEC and began > now - client_age


def forget(house_key: object) -> None:
    """The friend was removed or blocked: its "I'm back" and "didn't help"
    marks go (a removal notice still dials it; that dial must not count).
    The restarts it caused stay counted for their 24 hours."""
    key = _key(house_key)
    if key is not None:
        _BACK.pop(key, None)
        _SPENT.pop(key, None)


def dial_ok(house_key: object) -> None:
    """A dial to the friend got through: a later lockout may restart again,
    within the daily caps (which this doesn't touch)."""
    key = _key(house_key)
    if key is not None:
        _SPENT.pop(key, None)
        _BACK.pop(key, None)
        now = time.monotonic()
        _OK_AT[key] = now
        _prune(now)


def _tor_working_elsewhere(key: bytes, began: float) -> bool:
    """A warm client Tor that got a dial through to another friend lately:
    the guards that keep a slow network or a Tor still starting from
    looking like one onion's lockout."""
    from domovoi.friend_houses import tor_runtime as rt

    changed = rt.client_changed_at()
    if began - changed < CLIENT_WARM_SEC:
        return False
    now = time.monotonic()
    return any(k != key and t > changed and now - t <= OTHER_OK_WITHIN_SEC for k, t in _OK_AT.items())


def _counts(key: bytes, began: float, why: str, now: float) -> bool:
    from domovoi.friend_houses import tor_runtime as rt

    if why not in LOOKUP_FAILURES and why != NO_ANSWER:
        return False
    if why == NO_ANSWER and not _tor_working_elsewhere(key, began):
        return False
    back = _BACK.get(key)
    if back is None or now - back > BACK_WINDOW_SEC or began < back:
        return False
    if rt.client_busy() or began <= rt.client_changed_at():
        return False  # the client Tor was changing when this dial began (a tie counts as during)
    spent = _SPENT.get(key)
    if spent is not None and now - spent < SPENT_FOR_SEC:
        return False
    return True


def dial_failed(house_key: object, began: float, why: str) -> None:
    """A dial to ``house_key`` begun at ``began`` (monotonic) failed with
    ``why``. Starts the restart when every condition holds. Never raises,
    never waits."""
    try:
        key = _key(house_key)
        if key is None:
            return
        now = time.monotonic()
        if not _counts(key, began, why, now):
            return
        running = _TASK["task"]
        if running is not None and not running.done():
            return
        _TASK["task"] = asyncio.get_running_loop().create_task(
            restart_for(key, early=(why == NO_ANSWER)), name="friend-houses-back-lookup")
    except Exception:  # noqa: BLE001 - a dial's failure path must not fail
        log.exception("Friend Houses: the lookup check failed")


def _cap_line(which: str, now: float, msg: str, *args: object) -> None:
    """A cap line, at most once an hour per cap (the watch asks every 5
    minutes while Tor looks stuck)."""
    last = _CAP_LOGGED.get(which)
    if last is not None and now - last < CAP_LOG_EVERY_SEC:
        return
    if len(_CAP_LOGGED) >= MAX_MARKS:
        _CAP_LOGGED.clear()
    _CAP_LOGGED[which] = now
    log.info(msg, *args)


class DialWatch:
    """Watches one dial's first SOCKS request (connect.open_session): if Tor
    hasn't answered within :data:`BACK_SOCKS_WAIT_SEC` of the request being
    sent, it is reported as :data:`NO_ANSWER`. The clock starts at
    :meth:`arm`, just before the request, not when the dial began (its
    database reads come first: Security, read of 87aafd5a8). Nothing is
    watched for a friend that hasn't said "I'm back" lately, and a dial's
    second SOCKS request (the DFH1 fallback) is never armed. ``answered``
    and ``close`` are safe to call always."""

    def __init__(self, house_key: object, began: float) -> None:
        self._handle: asyncio.TimerHandle | None = None
        self._done = False
        self._key: bytes | None = None
        self._began = began
        key = _key(house_key)
        if key is None:
            return
        back = _BACK.get(key)
        if back is None or began < back or time.monotonic() - back > BACK_WINDOW_SEC:
            return
        self._key = key

    def arm(self) -> None:
        """The SOCKS request is about to go: start the clock (once)."""
        if self._done or self._handle is not None or self._key is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._handle = loop.call_later(BACK_SOCKS_WAIT_SEC, dial_failed, self._key, self._began, NO_ANSWER)

    def answered(self) -> None:
        """Tor answered the SOCKS request (either way): nothing is early, and
        no later request of this dial is watched."""
        self.close()

    def close(self) -> None:
        self._done = True
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None


async def restart_client(*, gap: float, why: str, friend: bytes | None = None) -> bool:
    """The one way the client Tor is restarted automatically (this module
    and ``service._tor_watch``). Under the reconcile lock it checks that
    Friend Houses is on and its Tor meant to run, that ``gap`` seconds
    passed since the last automatic restart, the house's daily cap, and,
    for ``friend``, that it is a current friend under its own daily cap and
    not marked "didn't help". Then it records the restart everywhere,
    starts the time-out count afresh, logs ``why`` and restarts. Returns
    whether it restarted."""
    from domovoi import egress
    from domovoi.friend_houses import connect as fc
    from domovoi.friend_houses import service
    from domovoi.friend_houses import tor_runtime as rt

    async with service._LOCK:
        applied = service._STATE.get("applied")
        if service._STATE.get("status") != "on" or applied is None or not applied.run \
                or not egress.internet_allowed():
            return False   # Friend Houses off, stopped, or "never": nothing to restart
        if not await _admit(gap=gap, friend=friend):
            return False
        fc.tor_ok()  # the streams the restart breaks are not "nothing but time-outs"
        log.warning("Friend Houses: %s; restarting its private connection", why)
        try:
            await rt.restart((rt.CLIENT,))
        except Exception as e:  # noqa: BLE001 - counted all the same; a later cause may try after the gap
            log.warning("Friend Houses: restarting the private connection failed (%s)", type(e).__name__)
            return False
    return True


async def _admit(*, gap: float, friend: bytes | None) -> bool:
    """Every automatic client restart's checks and its record, in one
    place (Security, READD-RESTART condition 1): the gap since the last
    one, the house's daily cap, the watch's share, and for ``friend`` its
    daily cap, its "didn't help" mark and that it is a current friend. The
    caller holds ``service._LOCK`` and has checked that Friend Houses is on.
    True: the restart is recorded and the caller makes it now."""
    from domovoi.friend_houses import messages
    from domovoi.friend_houses import service
    from domovoi.friend_houses import store

    now = time.monotonic()
    _prune(now)
    if now - service._TOR_RESTARTED["at"] < gap:
        return False
    if len(_HOUSE_RESTARTS) >= HOUSE_DAILY_MAX:
        _cap_line("house", now, "Friend Houses: not restarting the private connection: %d automatic "
                  "restarts in the last 24 hours", len(_HOUSE_RESTARTS))
        return False
    if friend is None and len(_WATCH_RESTARTS) >= WATCH_DAILY_MAX:
        _cap_line("watch", now, "Friend Houses: not restarting the private connection: it was "
                  "restarted %d times in the last 24 hours for timing out", len(_WATCH_RESTARTS))
        return False
    if friend is not None:
        if len(_FRIEND_RESTARTS.get(friend, ())) >= FRIEND_DAILY_MAX:
            _cap_line("friend:" + friend.hex(), now, "Friend Houses: house %s caused %d restarts of "
                      "the private connection in the last 24 hours; not another",
                      friend.hex()[:12], FRIEND_DAILY_MAX)
            return False
        spent = _SPENT.get(friend)
        if spent is not None and now - spent < SPENT_FOR_SEC:
            return False
        async with messages._db() as s:
            row = await store.friend_by_house(s, friend)
        if row is None or row.state != "active":
            forget(friend)
            return False
        _SPENT[friend] = now
        _FRIEND_RESTARTS.setdefault(friend, []).append(now)
    service._TOR_RESTARTED["at"] = now
    _HOUSE_RESTARTS.append(now)
    if friend is None:
        _WATCH_RESTARTS.append(now)
    return True


async def restart_for_readd(key: bytes, set_at: float, began: float | None) -> bool:
    """Called by the reconcile (under ``service._LOCK``, Friend Houses on,
    the key file written) where it would SIGHUP the client Tor for a friend
    just added: restart it instead when this client dialled the friend's
    house onion before the add and since it last started. Through
    :func:`_admit`, so every cap holds. False: the caller SIGHUPs, as
    before (and :func:`note_friend_added` armed the detector)."""
    from domovoi import egress
    from domovoi.friend_houses import connect as fc
    from domovoi.friend_houses import tor_runtime as rt

    if not egress.internet_allowed():
        return False
    try:
        age = await rt.client_age()
    except Exception:  # noqa: BLE001 - unknown: no restart
        age = None
    if not dialled_before(began, set_at, age, time.monotonic()):
        return False
    if not await _admit(gap=RESTART_GAP_SEC, friend=key):
        return False
    fc.tor_ok()
    log.warning("Friend Houses: house %s was added again soon after this house reached it; restarting "
                "its private connection so it looks the house up afresh", key.hex()[:12])
    try:
        await rt.restart((rt.CLIENT,))
    except Exception as e:  # noqa: BLE001 - counted all the same; the caller SIGHUPs so the key is read
        log.warning("Friend Houses: restarting the private connection failed (%s)", type(e).__name__)
        return False
    return True


async def _warm_by_docker(house_key: bytes) -> bool:
    """For an early report: the client Tor is warm by Docker's own clock too,
    and another friend was reached since it last started. The core's record
    (tor_runtime.client_changed_at) knows only the changes the core made; a
    crash Docker restarted would look warm (Security). Unknown counts as
    not warm: Tor's own answer then decides, as before the early path."""
    from domovoi.friend_houses import tor_runtime as rt

    try:
        age = await rt.client_age()
    except Exception:  # noqa: BLE001 - treated as unknown
        age = None
    if age is None or age < CLIENT_WARM_SEC:
        log.info("Friend Houses: the private connection started %s ago; not restarting it early",
                 "an unknown time" if age is None else f"{age:.0f} s")
        return False
    started = time.monotonic() - age
    return any(k != house_key and t > started for k, t in _OK_AT.items())


async def restart_for(house_key: bytes, *, early: bool = False) -> bool:
    """The back-lookup restart for ``house_key``, then its flush at once.
    ``early``: reported by the 45 s watch, so the client Tor must also be
    warm by Docker's clock (:func:`_warm_by_docker`)."""
    from domovoi.friend_houses import messages
    from domovoi.friend_houses import service

    if early and not await _warm_by_docker(house_key):
        return False
    done = await restart_client(
        gap=RESTART_GAP_SEC, friend=house_key,
        why=f"house {house_key.hex()[:12]} is back but this house's Tor won't reach it")
    if done:
        service._event(messages._flush_now(house_key), "friend-houses-flush")
    return done


def _reset_for_tests() -> None:
    _BACK.clear()
    _SPENT.clear()
    _FRIEND_RESTARTS.clear()
    _HOUSE_RESTARTS.clear()
    _WATCH_RESTARTS.clear()
    _OK_AT.clear()
    _DIALLED_AT.clear()
    _READD.clear()
    _CAP_LOGGED.clear()
    _TASK["task"] = None
