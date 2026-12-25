"""Friend Houses in the running core: one place that makes it so.

Friend Houses ("serverless messaging and friend system between households")
is **off by default**. While it's off, nothing runs and nothing connects: no
keys are made, no image is built, no Tor daemon starts. An admin turns it on
with the ``friend_houses_enabled`` setting.

:func:`reconcile` is the only thing that changes what runs. It is scheduled
(never run twice at once) whenever something that matters changes: the
setting, the internet answer, the friend list, and once at boot. It:

1. decides what the Tor daemon should be doing
   (:func:`domovoi.friend_houses.tor_config.wanted`): stopped unless
   Friend Houses is on, the internet answer isn't "never" and there's a
   friend or an open friend file. "Never" **stops the container**, not just
   this module's calls (threat-model finding 26);
2. writes the daemon's config and key files from the friend list, and
   the listener's files through :func:`write_listener_files`, their only
   writer (M2: it reads the database under its own lock each time, so a
   reconcile in flight can't put back an older friend list);
3. starts, stops, restarts or reloads the container
   (:mod:`domovoi.friend_houses.tor_runtime`), reloads at most once a
   minute (spike S1: each one briefly interrupts the onion);
4. keeps the inbound listener running in its own container while the
   house's onion exists (:mod:`domovoi.friend_houses.listener`, run by
   :mod:`domovoi.friend_houses.listener_runtime`), and writes the files it
   reads: the current friend list and this house's hello.

The container guard asks :func:`tor_wanted` what to expect of the
``domovoi-tor`` container, and pins the listener's image.

Away chat (1.5.0, domovoi/away/) rides the same reconcile: its onion
(``hs-away``) is wanted while "Chat from away" is on, the internet answer
isn't "never" and at least one phone has enrolled, whether or not Friend
Houses is on. The phones' Tor keys go in ``hs-away/authorized_clients``,
their Noise keys in the listener's ``phones.json`` (written first, so a
phone removed is refused from its next handshake), and the listener's
``away.sock`` hands each request to :mod:`domovoi.away.bridge`.

Hybrid connections (1.6.0, PQ-HYBRID): the core runs the ML-KEM start-up
check once (:mod:`domovoi.friend_houses.hybrid`), the listener runs its own
and reports it (``pqcheck``). Only when both passed (and the house has its
ML-DSA key) does :func:`write_listener_files` write ``hello2.bin`` (the v2
hello the listener answers DFH2 with) and does this house say CAPS 4, send
v2 statements, call with DFH2 and hand out v3 friend files (M2). The
friend list carries each friend's pins (``pq``, ``classical_until``,
``commit``, ``v2``) and the open friend files their versions.

Windows: the server runs Friend Houses on its Linux side (the WSL distro);
a core started natively on Windows (a developer's box) reports it as
unavailable rather than half-running it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import limits
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import session as fs
from domovoi.friend_houses import tor_config as tc

log = logging.getLogger(__name__)

GUARD_HOLD = "core:friend-houses"
RELOAD_MIN_INTERVAL_SEC = 60.0
#: Away chat turned back on (its onion coming back after an "off", or on for
#: the first time) reloads at once rather than after the spacing above, at
#: most once in this many seconds (retest 10: a quick off and on left the
#: away address out for 60 s though the listener was back in under 5 s).
#: A toggle faster than that waits the spacing as before, so a rapid
#: off/on/off/on never reloads Tor more than one extra time per window.
AWAY_ON_EARLY_EVERY_SEC = 600.0
ONION_WAIT_SEC = 90.0

_LOCK = asyncio.Lock()
_PENDING: set[asyncio.Task] = set()
_STATE: dict[str, Any] = {
    "applied": None,        # the last Wanted put into effect
    "applied_digest": None,  # tc.TorFolder.config_digest() of what Tor was last given
    "applied_roles": None,   # tc.TorFolder.role_digests() of the same, per Tor
    "last_reload": float("-inf"),  # never: time.monotonic() starts near 0 on a host just booted
    "away_early_at": None,  # monotonic time of the last away-on reload let past the spacing
    "status": "off",        # off | starting | on | stopped | unavailable | error
    "detail": None,
    "onion": None,          # the lowest running shard's onion: "Tor serves this house"
    "onions": {},           # shard -> onion key, for every shard Tor runs
    "pairing": None,
    "hellos": {},           # shard -> this house's hello (v1 statement) on that shard's onion (running shards only)
    "dormant_hellos": {},   # shard -> statement kept only for a pending removal notice (no socket answers there)
    "dormant_hellos2": {},
    "hellos2": {},          # shard -> the DFH2 hello (v2 statement), while this house speaks DFH2
}
_LISTENER: dict[str, Any] = {"proc": None, "task": None, "stopping": False, "image": None,
                             # (Friend Houses' sockets, away chat's socket) it serves
                             "mode": (True, False),
                             # how many of the house's addresses it has sockets for
                             "shards": 1}
# Away chat: "starting" while its onion is being brought up, "ready" once
# Tor runs it, None when it doesn't; ``authorized`` is the phones' file ids
# Tor has been given, ``keys`` the (file id, Tor key) pairs it was given,
# ``publishing`` file id -> (monotonic deadline, Noise key) for a phone
# whose key Tor took recently (away_status), ``phones`` the enrolments
# last applied.
_AWAY: dict[str, Any] = {"state": None, "authorized": frozenset(), "keys": frozenset(), "publishing": {},
                         "phones": (), "watch": None}
AWAY_WATCH_SEC = 30.0
#: While Tor should be running, the core looks this often whether it still
#: is. Its container has no restart policy (only the core starts it, with
#: the settings in force then: Testing r24, after a reboot Docker brought
#: three back with an old internet answer), so a crash is noticed here and
#: Tor is started again by a reconcile, with the current settings.
TOR_WATCH_SEC = 60.0
#: Crashes within TOR_CRASH_WINDOW_SEC after which the core stops starting
#: Tor again, and says so on the Friend Houses page.
TOR_CRASHES_MAX = 5
TOR_CRASH_WINDOW_SEC = 600.0
TOR_CRASH_LOOP_DETAIL = (
    "The private connection (Tor) stopped by itself {n} times in {m} minutes, so Domovoi stopped "
    "starting it again. Friends can't reach this house meanwhile. The server's log says what went "
    "wrong. To try again, turn Friend Houses off and on, or restart Domovoi.")
_TOR_WATCH: dict[str, Any] = {"task": None, "crashes": [], "gave_up": False}
# After Tor takes a phone's client key, it builds and uploads a new
# descriptor for the away onion, and the phone can't find the onion until
# that descriptor is out (40-90 s seen on phones, batching included). Tor
# runs with no control port (tor_config: core never talks to one), and its
# notice-level log doesn't say when an upload lands, so the upload can't be
# seen: away_status says "publishing" for these windows instead, or until a
# request from that phone arrives over the onion (it found it).
AWAY_PUBLISH_AFTER_RELOAD_SEC = 60.0
AWAY_PUBLISH_AFTER_START_SEC = 120.0  # a start or restart bootstraps first


def _root() -> Path:
    from domovoi.admin_auth import CONFIG_DIR

    return CONFIG_DIR / "friend-houses"


def _folder() -> tc.TorFolder:
    return tc.TorFolder(_root() / "tor")


def _listener_folder() -> Path:
    return _root() / "listener"


def _marker_path() -> Path:
    return _root() / "state-marker"


def tor_wanted() -> bool:
    """Whether the Tor container should be running, as last reconciled."""
    applied = _STATE["applied"]
    return bool(applied is not None and applied.run)


# Written by the installer's domovoi-fh-firewall.service after it applied
# its rules (scripts/linux/fh-firewall.sh): the Tor container's network can
# reach the internet only, not this box's own ports or the home network
# (threat-model finding 22). The core can't read the firewall itself (that
# needs root), so this root-owned file is how it knows.
FIREWALL_STATE = Path("/run/domovoi-fh-firewall/applied")


def firewall_state() -> str:
    """``in_place``, ``missing`` (a Linux server without the rules: an install
    from before them, or DOMOVOI_MANAGE_FH_FIREWALL=0), or ``unknown`` (not
    a Linux server)."""
    if sys.platform == "win32":
        return "unknown"
    try:
        text = FIREWALL_STATE.read_text(encoding="ascii")
    except OSError:
        return "missing"
    if "subnet=172.31.254.0/24" not in text or "bridge=domovoi-fh0" not in text:
        return "missing"
    # The unit's watcher rewrites the file every minute while the rules are
    # in place; an old one means nobody is watching (audit R6 FH-14).
    import re as _re

    m = _re.search(r"^checked=(\d+)$", text, _re.MULTILINE)
    if m is None or time.time() - int(m.group(1)) > FIREWALL_STALE_SEC:
        return "missing"
    return "in_place"


FIREWALL_STALE_SEC = 300


def _firewall_blocks_start() -> bool:
    """On a Linux server, Tor doesn't start without the firewall rules
    (audit R6 FH-14), unless the administrator manages the firewall
    themself (DOMOVOI_MANAGE_FH_FIREWALL=0, the installer's opt-out)."""
    import os

    if sys.platform == "win32" or os.environ.get("DOMOVOI_MANAGE_FH_FIREWALL") == "0":
        return False
    return firewall_state() == "missing"


def status() -> dict[str, Any]:
    """For the admin status route: plain facts, no secrets."""
    keys = fid.load() if sys.platform != "win32" else None
    return {
        "status": _STATE["status"],
        # While on, a listener that can't be set up is said here: the page
        # shows ``detail`` (friends can't reach the house meanwhile).
        "detail": _STATE["detail"] or (_LISTENER.get("problem") if _STATE["status"] == "on" else None),
        "fingerprint": keys.fingerprint if keys else None,
        "onion_ready": _STATE["onion"] is not None,
        "pairing_ready": _STATE.get("pairing") is not None,
        "listener_running": _LISTENER["proc"] is not None and _LISTENER["proc"].returncode is None,
        "firewall": firewall_state(),
        "protection": _protection_status(),
    }


def _protection_status() -> dict[str, Any]:
    """This house's future-proof (hybrid) state for the page: whether it
    speaks it, the one line to show when it can't, and the explainer."""
    from domovoi.friend_houses import hybrid, pq_labels

    return {**hybrid.house_state(), "explainer": pq_labels.explainer()}


def pq_ready() -> bool:
    """Whether this house speaks DFH2/DFP3/DAC2 now (core and listener both
    passed the ML-KEM check, the house has its ML-DSA key, M2)."""
    from domovoi.friend_houses import hybrid

    return hybrid.house_ready()


_AWAY_PQ: dict[str, Any] = {"commitment": None, "missing": False, "done": False, "since": None}


def away_pq_ready() -> bool:
    """Whether away chat speaks DAC2 now: core and listener passed the
    ML-KEM check and the server identity's ML-DSA commitment exists."""
    from domovoi.friend_houses import hybrid

    return bool(hybrid._HOUSE["core"]) and hybrid._HOUSE["listener"] is True \
        and _AWAY_PQ["commitment"] is not None


_PROCESS_STARTED = time.monotonic()


def away_pq_idle() -> bool:
    """Whether away chat will speak DAC2 as soon as a listener runs, and none
    does yet (no phone is enrolled, so nothing started one): the core's check
    passed, the ML-DSA commitment exists, and no check has failed. The first
    enrolment waits for the listener then (R8M-HANDSHAKES-5), not for the
    clock."""
    from domovoi.friend_houses import hybrid

    return (sys.platform != "win32" and bool(hybrid._HOUSE["core"]) and hybrid._HOUSE["listener"] is None
            and _AWAY_PQ["commitment"] is not None and _LISTENER["proc"] is None)


def away_pq_pending() -> bool:
    """Whether away chat can speak DAC2 but is merely not ready YET: no
    check has failed, and it is still within the first minutes after the
    listener started (the same wait as the friends' DFH2 hello, R8-PQ-2c;
    counted from the listener's own start, not the core's, so a listener
    that restarts later is waited for too, R8M-HANDSHAKES-2), or no
    listener runs yet but one will once a phone is enrolled
    (R8M-HANDSHAKES-5). A house whose check failed for good is not
    pending: it answers classically, and says so (R8-DAC2-1)."""
    from domovoi.friend_houses import hybrid
    from domovoi.away.listener import PQ_WAIT_SEC

    if sys.platform == "win32" or away_pq_ready():
        return False  # (no away chat on Windows)
    if hybrid._HOUSE["core"] is False or hybrid._HOUSE["listener"] is False:
        return False
    if _AWAY_PQ["done"] and _AWAY_PQ["commitment"] is None:
        return False
    if away_pq_idle():
        return True
    since = _AWAY_PQ.get("since")
    if since is None:
        since = _PROCESS_STARTED
    return time.monotonic() - since < PQ_WAIT_SEC


async def _away_pq_start() -> None:
    """Once per process while away chat runs: the core's ML-KEM check and
    the ML-DSA key beside the server identity (made if missing, unless a
    phone already pinned DAC2 with the old one: then it is said, not
    quietly replaced; PQ-HYBRID 3)."""
    if _AWAY_PQ["done"]:
        return
    from sqlalchemy import text

    from domovoi import server_identity
    from domovoi.db.session import session_scope
    from domovoi.friend_houses import hybrid

    hybrid.core_check()
    try:
        async with session_scope() as s:
            pinned = bool((await s.execute(text(
                "SELECT 1 FROM away_phones WHERE pq_since IS NOT NULL LIMIT 1"))).first())
        commit = await asyncio.to_thread(server_identity.ensure_pq_identity, allowed=not pinned)
    except Exception:  # noqa: BLE001 — classical until the next start
        log.exception("away chat: the hybrid identity key couldn't be set up")
        return
    _AWAY_PQ.update(commitment=commit, missing=commit is None, done=True)
    if commit is None:
        log.warning("away chat: the house's future-proof key is missing (restored from an older backup?); "
                    "phones that saw the old one must be set up again at home")


def _pq_changed() -> None:
    """Readiness changed: CAPS says 3 or 4 from now on, and the listener's
    files (hello2.bin, the invites' versions) are written again."""
    fs.HOUSE["pq"] = pq_ready()
    listener_files_soon(onion=True, then_deliver=pq_ready())


def _listener_checked(ok: bool | None) -> None:
    """The listener reported its check (or restarted: ``None``). The
    listener's files are written again when Friend Houses' readiness changed
    (hello2.bin, the invites' versions: :func:`_pq_changed`) and also when
    only away chat's changed, which does not depend on Friend Houses' key
    (R8M-HANDSHAKES-1)."""
    from domovoi.friend_houses import hybrid

    before = (away_pq_ready(), away_pq_pending())
    if hybrid.listener_checked(ok):
        _pq_changed()
    elif (away_pq_ready(), away_pq_pending()) != before:
        listener_files_soon()


def listener_files_soon(*, onion: bool = False, then_deliver: bool = False) -> None:
    """Rewrite the listener's files soon (a friend was pinned, an allowance
    began or ended). With ``onion``, the hellos too; with ``then_deliver``,
    pending requests and accepts go again once they are written (this
    house's DFH2 hello is back: retest 12, a first accept waited out the
    30 s retry for it)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return  # no loop (a test or a shutdown): the next reconcile writes them
    if onion and _STATE.get("onions"):
        spawn(_hellos_then(dict(_STATE["onions"]), then_deliver), "friend-houses-hellos")
    else:
        spawn(write_listener_files(), "friend-houses-files")


async def _hellos_then(onions: dict[int, bytes], deliver: bool) -> None:
    await write_listener_files(onion=onions)
    if deliver:
        schedule_deliveries()


def schedule_reconcile(why: str = "scheduled") -> None:
    """The reapply hook for ``friend_houses_enabled`` and ``internet_access``,
    and the boot start. A no-op without a running loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(reconcile(why), name="friend-houses-reconcile")
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)


async def _finish_blocks_if_any() -> None:
    """Start the cleanup of blocks that didn't finish, when there are any."""
    from domovoi.friend_houses import blocking

    try:
        if await blocking.unfinished():
            spawn(blocking.finish_blocks(), "friend-houses-finish-blocks")
    except Exception as e:  # noqa: BLE001 — looked at again at the next reconcile
        log.info("Friend Houses: a block's cleanup couldn't be looked at (%s)", type(e).__name__)


async def reconcile(why: str = "") -> None:
    """Make Tor, the listener and their files say what the database says.
    One at a time (``_LOCK``). Its start (who asked, how long it waited for
    the lock) and its end (how long, the action taken) are logged, with no
    content: a slow change can then be read from the log (Security,
    retest 9, item 3a, which had no timed line for 26 s)."""
    asked = time.monotonic()
    async with _LOCK:
        began = time.monotonic()
        _STATE["last_action"] = "none"
        log.info("Friend Houses: reconcile starts (%s; waited %.1f s for the lock)",
                 why or "unnamed", began - asked)
        try:
            await _reconcile()
            # A block whose cleanup didn't finish (it needs no friends left).
            await _finish_blocks_if_any()
        except Exception as e:  # noqa: BLE001 — reported on the status, and retried
            _STATE["status"], _STATE["detail"] = "error", str(e)[:300]
            from domovoi.friend_houses.tor_runtime import DockerFailed

            if isinstance(e, DockerFailed):
                # Docker slow or busy (Testing r22: "docker kill took longer
                # than 15 s"): one plain line; tried again by itself.
                log.warning("Friend Houses: reconcile didn't finish (%s); trying again shortly", e)
            else:
                log.exception("Friend Houses: reconcile failed")
            _retry_reconcile_later()
        log.info("Friend Houses: reconcile done in %.1f s (%s)", time.monotonic() - began,
                 _STATE.get("last_action") or "none")
    # Fast transfer's helper follows the same switches (Friend Houses, the
    # internet answer): it reconciles itself, never under this lock.
    from domovoi.friend_houses import direct_service

    direct_service.schedule_reconcile()


RECONCILE_RETRY_SEC = 120.0


def _retry_reconcile_later() -> None:
    """A failed reconcile (a Docker error, say) is tried again by itself,
    so Tor never keeps an old friend list in force (audit R6 FH-10)."""
    handle = _STATE.get("retry_handle")
    if handle is not None and not handle.cancelled():
        handle.cancel()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _STATE["retry_handle"] = loop.call_later(RECONCILE_RETRY_SEC, schedule_reconcile)


def _reload_later(wait: float) -> None:
    """A reload put off by the spacing: one reconcile when the spacing is
    up. One at a time: changes made meanwhile ride it."""
    handle = _STATE.get("reload_handle")
    if handle is not None and not handle.cancelled() and handle.when() > _loop_time():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _STATE["reload_handle"] = loop.call_later(max(0.0, wait) + 0.05, schedule_reconcile)


def _loop_time() -> float:
    try:
        return asyncio.get_running_loop().time()
    except RuntimeError:
        return 0.0


async def apply_soon() -> None:
    """A pairing change an admin just made (a friend file made or
    withdrawn, a file imported, a request accepted or taken back), and
    nothing more to wait for: the listener's files are rewritten now, so
    it takes or refuses from its next connection, and Tor follows in a
    background reconcile (a reload, spaced and batched). The admin's
    request never waits on Tor (Testing r24: an accept took ~60 s, a
    withdraw 25-52 s). What needs Tor done shows only once it is: a new
    friend file's pairing address comes with :func:`pairing_onion`, which
    stays empty until the reload made it (the page says it's being set up)."""
    if sys.platform != "win32" and tor_wanted():
        try:
            await write_listener_files()
        except Exception:  # noqa: BLE001 — the reconcile below writes them again
            log.exception("Friend Houses: rewriting the listener's files failed")
    schedule_reconcile()


@dataclass(frozen=True)
class _Peer:
    """One entry in Tor's key folders: a friend, or a house this one asked."""

    id: str
    reach_public: bytes
    reach_private: bytes | None
    onion_key: bytes | None
    session_key: bytes
    house_key: bytes
    pending: bool
    # The plugins this friend may mail (its "apps" in friends.json): set by
    # write_listener_files from the toggle and the allowed pairs.
    apps: tuple[str, ...] = ()
    # A house this one removed whose removal notice is still on its way
    # (goodbye.py): only the client key to reach it is kept; it can't reach
    # this house, and the listener doesn't know it.
    outbound_only: bool = False
    # ...unless the notice waits for its word (removed before its CAPS
    # came, r20): then it may call this house for CAPS and PING only (the
    # listener's "leaving" entry), with its pins (pinned, commit, v2).
    leaving: bool = False
    leaving_pins: tuple = (False, None, False)
    leaving_until: float = 0.0   # unix seconds: the listener refuses it after (24 h wait)
    # Which of this house's hidden addresses holds the peer's key (V120).
    shard: int = 0
    # The address a friend is being moved off (V123): its key is on that
    # address too until it has called in on ``shard``.
    moving_from: int | None = None
    # ...and whether Tor has loaded its key on ``shard`` (V123 move_ready_at).
    move_ready: bool = False
    # An address a friend named and this house hasn't reached it at yet
    # (R8M-FRIEND-6): it never outranks any other peer for an onion.
    claim: bool = False

    @property
    def address_shard(self) -> int:
        """The shard whose statement this friend is answered with (the same
        rule as ``store.FriendRow.address_shard``)."""
        if self.moving_from is not None and not self.move_ready:
            return self.moving_from
        return self.shard


async def _inputs() -> tuple[list[_Peer], dict[str, float]]:
    """The friends, the houses this one asked, and the open friend files."""
    from sqlalchemy import text

    from domovoi.db.session import session_scope
    from domovoi.friend_houses import store

    async with session_scope() as s:
        friends = await store.active_friends(s)
        asked = await store.requests(s, direction="out", states=("unsent", "sent"))
        invites = await store.open_invites(s)
        blocked = {bytes(r[0]) for r in await s.execute(text("SELECT house_key FROM friend_houses_blocked"))}
    peers = [_Peer(f.id, f.reach_public, f.reach_private, f.onion_key, f.session_key,
                   f.house_key, False, shard=f.shard,
                   moving_from=f.moving_from, move_ready=f.move_ready) for f in friends]
    peers += [_Peer(r["id"], r["reach_public"], None, None, r["session_key"], r["house_key"], True,
                    shard=r["shard"])
              for r in asked if r["reach_public"] is not None]
    from domovoi.friend_houses import goodbye, presence

    # An address a friend named and this house has not reached it at yet:
    # a key to call it (and nothing else; the friend stays on its own
    # address until it is reached there, R8M-FRIEND-6).
    for f in friends:
        named = presence.pending_for(f.house_key)
        if named is not None and f.reach_private is not None and named.onion_key != bytes(f.onion_key):
            peers.append(_Peer("adr" + bytes(f.house_key).hex()[:24], f.reach_public, f.reach_private,
                               named.onion_key, named.session_key, f.house_key, False,
                               outbound_only=True, shard=f.shard, claim=True))

    current = {p.house_key for p in peers}
    for g in await goodbye.pending_houses():
        if bytes(g["house_key"]) in current:
            continue
        leaving = not g["word_known"] and g["reach_public"] is not None
        peers.append(_Peer(
            "bye" + bytes(g["house_key"]).hex()[:24], bytes(g["reach_public"]) if leaving else b"",
            bytes(g["reach_private"]), bytes(g["onion_key"]), bytes(g["session_key"]), bytes(g["house_key"]),
            False, outbound_only=not leaving, leaving=leaving,
            leaving_pins=(bool(g["pq_pinned"]), bytes(g["pq_commit"]) if g["pq_commit"] else None,
                          bool(g["v2_seen"])), leaving_until=float(g["until"] or 0),
            shard=int(g.get("shard") or 0)))
    # A blocked house is refused from the moment it is blocked, whatever
    # cleanup is still to do.
    peers = [p for p in peers if p.house_key not in blocked or p.outbound_only]
    return peers, {i["id"]: i["expires_at"].timestamp() for i in invites}


async def _away_rows() -> tuple[bool, list[Any]]:
    """Whether "Chat from away" is on, and the phones stored (none while it
    is off): domovoi/away/store.py."""
    from domovoi.away import store as away_store
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        on = await away_store.setting_on(s)
        phones = await away_store.current_phones(s) if on else []
    return on, phones


async def _away_inputs() -> tuple[bool, list[Any]]:
    """Whether "Chat from away" is on, and the phones that count as
    enrolled: those whose stored Tor key Tor can use. A key that is a
    small-order X25519 point would give Tor an all-zero secret for that
    client, so a phone holding one counts as not enrolled EVERYWHERE the
    house decides about hs-away (whether the onion is wanted, its key
    files, the fingerprint and phones.json), one list for all of them: with
    no usable phone left the away onion goes by the going order, and the
    reconcile never fails over it (Security, R8-DELTA-2). Enrolment refuses
    such keys; only a row from before that check could hold one."""
    from domovoi.away import store as away_store

    on, phones = await _away_rows()
    usable = [p for p in phones if away_store.tor_auth_usable(away_store.tor_auth_raw(p.tor_auth_pub))]
    if len(usable) != len(phones):
        log.warning("away chat: %d phone(s) have a Tor key that can't be used; they count as not set up",
                    len(phones) - len(usable))
    return on, usable


def away_status(device_id: str | None = None) -> str | None:
    """Away chat's state for the web's ``GET /api/away/status``: ``ready``
    once Tor runs the away onion (with ``device_id``: and has that phone's
    key, and has had time to publish it), ``publishing`` for a while after
    Tor took that phone's key (:data:`AWAY_PUBLISH_AFTER_RELOAD_SEC`: the
    descriptor carrying it is probably still on its way, and the phone
    can't find the onion yet), ``starting`` while it is being brought up or
    that phone's key is waiting for the next batched reload, None when it
    isn't running."""
    state = _AWAY["state"]
    if state != "ready" or device_id is None:
        return state
    from domovoi.away.store import Phone

    file_id = Phone(device_id, "", b"").file_id
    if file_id not in _AWAY["authorized"]:
        return "starting"
    publishing = _AWAY["publishing"].get(file_id)
    if publishing is not None and time.monotonic() < publishing[0]:
        return "publishing"
    return "ready"


def away_seconds_left(device_id: str | None) -> int | None:
    """While :func:`away_status` says ``publishing`` for this phone: about
    how many seconds are left of its window (an estimate: the descriptor
    may land sooner), rounded up, never negative. None otherwise."""
    if device_id is None or away_status(device_id) != "publishing":
        return None
    from domovoi.away.store import Phone

    publishing = _AWAY["publishing"].get(Phone(device_id, "", b"").file_id)
    if publishing is None:
        return None
    return max(0, math.ceil(publishing[0] - time.monotonic()))


def away_reached(device_id: str, noise_hex: str) -> None:
    """A request from this phone came over the onion: it found the
    descriptor, so it isn't "publishing" any more. Only for the Noise key
    the phone enrolled with when Tor took its key (an enrolment since then
    waits out its own window)."""
    from domovoi.away.store import Phone

    file_id = Phone(device_id, "", b"").file_id
    publishing = _AWAY["publishing"].get(file_id)
    if publishing is not None and publishing[1] == noise_hex:
        _AWAY["publishing"] = {k: v for k, v in _AWAY["publishing"].items() if k != file_id}


def _away_applied(phones: list[Any], action: str) -> None:
    """Tor runs the away onion with ``phones``' keys, just applied by
    ``action``: each key Tor didn't have before (every key, after a start
    or a restart) is "publishing" for its window."""
    now = time.monotonic()
    keys = frozenset((p.file_id, p.tor_auth_pub) for p in phones)
    fresh_start = action in ("start", "restart")
    window = AWAY_PUBLISH_AFTER_START_SEC if fresh_start else AWAY_PUBLISH_AFTER_RELOAD_SEC
    fresh = keys if fresh_start else keys - _AWAY["keys"]
    ids = {file_id for file_id, _ in keys}
    publishing = {k: v for k, v in _AWAY["publishing"].items() if k in ids and v[0] > now}
    noise = {p.file_id: p.noise_pub.hex() for p in phones}
    for file_id, _ in fresh:
        publishing[file_id] = (now + window, noise[file_id])
    _AWAY.update(state="ready", authorized=frozenset(ids), keys=keys, publishing=publishing)


def _away_down() -> None:
    _AWAY.update(state=None, authorized=frozenset(), keys=frozenset(), publishing={})


async def _reconcile() -> None:
    from domovoi import egress
    from domovoi.config import settings
    from domovoi.container_guard import holds
    from domovoi.friend_houses import tor_runtime as rt

    enabled = bool(getattr(settings, "friend_houses_enabled", False))
    if sys.platform == "win32":
        _STATE.update(status="unavailable" if enabled else "off",
                      detail="Friend Houses runs on the server's Linux side" if enabled else None)
        _away_down()
        return
    from domovoi import docker_names

    if docker_names.unresolved():
        await _stop_for_copy_question(enabled)
        return
    policy = egress.policy()
    peers: list[_Peer] = []
    invites: dict[str, float] = {}
    away_on, phones = False, []
    # "never" is decided before the database is read, so an outage can't
    # keep Tor running against the internet answer.
    if policy != "never":
        if enabled:
            peers, invites = await _inputs()
        away_on, phones = await _away_inputs()
    # Only houses with an authorized-client key count toward the main onion;
    # a pending goodbye is outbound only and never does (R8-FHCORE-1).
    n_friends = sum(1 for p in peers if not p.outbound_only)
    # One onion per shard that holds a friend's key (an empty shard isn't
    # named in the torrc: it would be open, S1; its folder and key stay).
    # A friend being moved is on two (V123): both are served until it is done.
    active_shards = _shards_in_use(peers)
    w = tc.wanted(enabled=enabled, internet_policy=policy, friends=n_friends,
                  open_invites=len(invites), away_on=away_on, away_phones=len(phones),
                  outbound_only=len(peers) - n_friends, shards=active_shards)
    if away_on and sys.platform != "win32":
        # The house's DAC2 readiness starts with away chat being on, not with
        # the first phone: the first enrolment is answered with what the
        # house will speak (R8M-HANDSHAKES-5).
        await _away_pq_start()
    before = _STATE["applied"]
    action = tc.plan_change(before, w)
    # Friends just added hand this reconcile their one chance to restart the
    # client Tor instead of a SIGHUP (READD-RESTART.md); taken now, used or
    # not, so no later reconcile can use them.
    from domovoi.friend_houses import back_lookup

    readds = back_lookup.take_readds()
    fh_wanted = w.main_onion or w.pairing_onion or w.outbound
    if not w.run:
        # Off, "never", or nothing to do: a crash loop seen before is over.
        _TOR_WATCH.update(crashes=[], gave_up=False)
        _STATE["tor_died"] = False  # stopped anyway: nothing to start again
    elif _TOR_WATCH["gave_up"]:
        _stop_tor_watch()
        _STATE.update(status="error", detail=_crash_loop_detail())
        _away_down()
        return
    elif _STATE.pop("tor_died", False) and before is not None and before.run:
        # The watch found Tor stopped by itself: started again, with the
        # settings in force now; friends hear it's back.
        action = "start"
        _STATE["was_on"] = False

    _STATE["last_action"] = action   # for the reconcile's log line
    if not w.run:
        _stop_retries()  # first: nothing below may keep the house on Tor (R6 FH-2)
        _stop_away_watch()
        _stop_tor_watch()
        # Phones still connected hear BYE away_off, not shutting_down, when
        # away chat is what went (retest 8, S4).
        await _away_off_first(before, w)
        try:
            await _stop_listener()
        except Exception:
            log.exception("Friend Houses: stopping the listener failed; stopping Tor anyway")
        # At boot (nothing applied yet) a container left running from before
        # is stopped too, but only on a house that ever set Friend Houses
        # up: an untouched house never even asks Docker.
        if action == "stop" or (before is None and _folder().root.exists()
                                and await rt.state() == "running"):
            with holds.holding(GUARD_HOLD, "Friend Houses is stopping", settle_sec=60):
                await rt.stop()
        if _folder().root.exists():
            _folder().forget_onion("hs-pairing")  # the next friend file gets a new address
            _folder().set_applied(None)
        _STATE.update(applied_digest=None, applied_roles=None)
        _STATE["reload_owed"] = False
        _STATE.update(applied=w, onion=None, onions={}, pairing=None, was_on=False,
                      status="off" if not enabled else "stopped",
                      detail=None if not enabled else _why_stopped(policy, n_friends))
        _away_down()
        _AWAY["phones"] = ()
        return
    # From here Tor runs. hs-away is in the torrc only while a phone has a
    # usable client key on disk (tc.wanted, and the check below): an onion
    # with no clients is open (S1). Coming, the keys go first; going (the
    # last phone, or away chat off), the torrc without it goes first; either
    # way by reload (tc.plan_change), and the away listener refuses a removed
    # phone at once whenever the reload lands.

    if fh_wanted and fid.load() is None:
        fid.create()
    if fh_wanted:
        await _hybrid_start()
    if not fh_wanted:
        _stop_retries()  # Tor runs for away chat alone: no friends' work
    folder = _folder()
    # A Tor container can only be running from before if a torrc was ever
    # written; an untouched house never asks Docker (the tests' fake too).
    had_torrc = (folder.data / "torrc").exists()
    folder.ensure()
    for n in w.shards:
        folder.ensure_shard(n)
    if w.away_onion:
        _ensure_away_keys(folder)
        await _away_pq_start()
    if before is not None and before.pairing_onion and not w.pairing_onion:
        folder.forget_onion("hs-pairing")
    # A block asked for a new address (blocking.py): delete the onion key of
    # the blocked friend's shard so Tor makes a new one, restart rather than
    # reload, and come online again so every friend on it is told the new
    # address. The other shards keep theirs.
    moving = _STATE.pop("new_address", None) or set()
    new_address = any(m in w.shards for m in moving)
    for m in moving:
        folder.forget_onion(tc.shard_dir(int(m)))
    if new_address:
        _STATE["was_on"] = False
        if action == "reload":
            action = "restart"
    # The listener's lists first: a removed friend is refused from its next
    # connection however long Tor takes, or if Tor fails (audit R6 FH-10).
    # Read fresh from the database by the one writer (M2), never from the
    # snapshot above.
    await write_listener_files()
    # The client keys first, then the torrc that names the onions: a write
    # that fails leaves Tor's config as it was (review L2).
    # The main onion is the same, the other way round: with it wanted, the
    # keys go first; with it going or absent (the last friend removed, a
    # goodbye still pending), the torrc without it goes first, so a failure
    # in between never leaves a torrc naming hs-main over an empty client
    # folder (open, S1; R8-FHCORE-1).
    if w.main_onion:
        _sync_key_files(folder, peers, remove=False)
        for n in w.shards:
            if not folder.authorized(n):
                raise RuntimeError("no friend's Tor key is on disk; the main onion isn't configured")
    if w.away_onion:
        _sync_phone_files(folder, phones)
        if not folder.phones_authorized():
            raise RuntimeError("the phones' Tor keys aren't on disk; the away onion isn't configured")
        folder.write_torrc(w)
    else:
        # The other way round when hs-away goes (the last phone left, or
        # "Chat from away" off): the torrc without it first (an atomic
        # replace), THEN the phones' keys, so a failure in between never
        # leaves a torrc naming hs-away over an empty client folder that a
        # Tor restarting by itself would serve open (review R7-AWAY-4).
        folder.write_torrc(w)
        _sync_phone_files(folder, [])
    # Then the keys that went, after the torrc that no longer names a shard
    # which lost its last friend (an onion with no clients is open, S1).
    _sync_key_files(folder, peers)
    _AWAY["phones"] = _away_fingerprint(away_on, phones)
    digest = folder.config_digest()
    role_digests = folder.role_digests()

    if _firewall_blocks_start():
        log.warning("Friend Houses: not starting its Tor container without the firewall rules "
                    "(%s is missing or old)", FIREWALL_STATE)
        if await rt.state() == "running":
            with holds.holding(GUARD_HOLD, "Friend Houses is stopping", settle_sec=60):
                await rt.stop()
        folder.set_applied(None)
        _STATE.update(applied=None, applied_digest=None, applied_roles=None, onion=None, onions={}, pairing=None, was_on=False,
                      status="error" if enabled else "off",
                      detail="The firewall rules that keep Friend Houses away from your home network "
                             "aren't in place. Update Domovoi, or run its installer again."
                             if enabled else None)
        _away_down()
        _retry_reconcile_later()
        return
    if action == "start" and before is None and had_torrc and await rt.state() == "running":
        # The core restarted and left Tor running (shutdown keeps it up).
        # "docker start" on a running container applies nothing, so it is
        # never recorded as applied (review R7-AWAY-3): unchanged since the
        # last apply, it already has this; otherwise it restarts (an onion
        # may have come or gone). A new image still goes through start,
        # which recreates the container.
        if await rt.image_current():
            action = "none" if folder.applied_digest() == digest else "restart"
    elif (action == "reload" and digest == _STATE.get("applied_digest")
          and not _STATE.get("reload_owed")):
        # Nothing Tor reads changed: no SIGHUP for a reconcile that only
        # re-said the same thing (review R7-AWAY-5). Unless a reload was
        # put off: the pairing onion's keys may have gone since (a file
        # withdrawn, then a new one made), which the digest doesn't see.
        action = "none"
    _STATE["last_action"] = action
    if w.away_onion and _AWAY["state"] != "ready":
        _AWAY["state"] = "starting"
    reload_roles: tuple[str, ...] = rt.ROLES
    applied_roles = _STATE.get("applied_roles") or {}
    # The client Tor's own files (its torrc, the keys for friends' onions)
    # changed since it last read them; unknown counts as changed.
    client_changed = applied_roles.get(rt.CLIENT) != role_digests.get(rt.CLIENT)
    if action == "reload":
        # Only the Tor whose files changed (R8M-STRANGER-2, item 10); both
        # when what was applied is unknown. A reload owed for the pairing
        # onion's keys is the serving one's.
        reload_roles = tuple(r for r in rt.ROLES if applied_roles.get(r) != role_digests.get(r)) or (rt.SERVE,)
    # Reloads of the serving Tor are spaced (each briefly makes this
    # house's onions unreachable); the client's aren't (they touch none).
    if action == "reload" and rt.SERVE in reload_roles:
        now = time.monotonic()
        wait = RELOAD_MIN_INTERVAL_SEC - (now - _STATE["last_reload"])
        early_at = _STATE.get("away_early_at")
        if (wait > 0 and w.away_onion and not (before is not None and before.away_onion)
                and (early_at is None or now - early_at >= AWAY_ON_EARLY_EVERY_SEC)):
            # Away chat coming back: its phones are waiting on it now.
            _STATE["away_early_at"] = now
            log.info("Friend Houses: away chat is back on; reloading now, not in %d s", int(wait))
            wait = 0.0
        if wait > 0:
            # Reloads are spaced (S1: each one briefly makes the onions
            # unreachable). The files above are written, the listener
            # already says the new thing; Tor's reload follows in the
            # background, and every change until then rides it (Testing
            # r24: an accept waited ~60 s here). Nothing counts as applied
            # meanwhile: a new pairing address isn't handed out until the
            # reload made it.
            _STATE["reload_owed"] = True
            # Requests and accepts tried meanwhile may need a key Tor
            # doesn't have yet (an accept's way to the asking house): they
            # go again right after the reload.
            _STATE["deliver_after_reload"] = True
            if not w.pairing_onion:
                _STATE["pairing"] = None
            if rt.CLIENT in reload_roles:
                # The client's reload isn't spaced (it touches no onion of
                # this house): a new friend's key is read now, not with the
                # serving reload (retest 5: a friend took ten minutes to be
                # seen while the client Tor never read its key).
                if not await _restart_for_readds(readds):
                    await rt.reload((rt.CLIENT,))
            _reload_later(wait)
            _STATE["last_action"] = "reload put off"
            return
    if enabled:
        _STATE.update(status="starting", detail=None)
    # Nothing counts as applied until the action below has worked: a
    # failure (even one Tor half took) never lets a later reconcile with
    # this same config skip the reload it needs.
    folder.set_applied(None)
    _STATE.update(applied_digest=None, applied_roles=None)
    with holds.holding(GUARD_HOLD, "Friend Houses is starting its connection", settle_sec=120):
        if action == "start":
            await rt.start(data=folder.data, run=folder.run)
        elif action == "restart":
            log.info("Friend Houses: restarting its private connection (%s)", _restart_why(before, w, new_address))
            # The main onion coming or going restarts only the serving Tor:
            # the client's circuits and friends' descriptors stay
            # (R8M-STRANGER-2). Shards and the away onion go by reload.
            roles = tc.restart_roles(before, w)
            await rt.restart(roles)
            if rt.CLIENT not in roles and client_changed:
                # A restart for an onion coming or going is the serving
                # Tor's alone, but the same change (a friend added on a new
                # shard) also gave the client Tor a key to read: without
                # this it never read it, and the friend's onion couldn't be
                # opened (retest 5: "Fail to decrypt descriptor ... client
                # authorization" until a manual SIGHUP).
                if not await _restart_for_readds(readds):
                    await rt.reload((rt.CLIENT,))
        elif action == "reload":
            if rt.SERVE in reload_roles:
                await _away_off_first(before, w)   # hs-away going: phones hear BYE first
            if rt.CLIENT in reload_roles and await _restart_for_readds(readds):
                reload_roles = tuple(r for r in reload_roles if r != rt.CLIENT)   # the restart read them
            if reload_roles:
                await rt.reload(reload_roles)
            if rt.SERVE in reload_roles:
                _STATE["last_reload"] = time.monotonic()
    if action != "none":
        _STATE["reload_owed"] = False  # a start or restart reads everything too
        if _STATE.pop("deliver_after_reload", False) and fh_wanted:
            schedule_deliveries()
    _STATE["applied"] = w
    _STATE["applied_digest"] = digest
    _STATE["applied_roles"] = role_digests
    folder.set_applied(digest)
    _start_tor_watch()
    if w.away_onion:
        _away_applied(phones, action)
        _start_away_watch()
    else:
        _away_down()
        _stop_away_watch()

    onions = {n: await _wait_for_onion(folder, tc.shard_dir(n)) for n in w.shards} if w.main_onion else {}
    onion = onions[min(onions)] if onions else None
    _STATE["onions"] = onions
    _STATE["onion"] = onion
    if onions or moving:
        try:
            from domovoi.friend_houses import friending

            await friending.note_shard_onions(onions, moved=(next(iter(moving)) if len(moving) == 1 else sorted(moving)) if moving else None)
        except Exception:  # noqa: BLE001 — the notice is best-effort; the next reconcile looks again
            log.exception("Friend Houses: comparing the hidden addresses with the ones remembered failed")
    _STATE["pairing"] = await _wait_for_onion(folder, "hs-pairing") if w.pairing_onion else None
    await _moves_ready(peers, onions)
    await write_listener_files(onion=onions or None)
    _LISTENER["want_shards"] = max(w.shards) + 1 if w.shards else 1
    await _ensure_listener(folder, mode=(fh_wanted, w.away_onion))
    if fh_wanted:
        _start_retries()
    came_online = onion is not None and not _STATE.get("was_on")
    if fh_wanted:
        _STATE.update(status="on", detail=None, was_on=onion is not None)
    else:
        _STATE.update(status="stopped" if enabled else "off",
                      detail=_why_stopped(policy, n_friends) if enabled else None, was_on=False)
    if came_online:
        from domovoi.friend_houses import messages

        # "I'm back": friends flush their outboxes to this house now.
        spawn(_after_reconcile_then(messages.say_im_back), "friend-houses-im-back")
    elif action in ("start", "restart") and fh_wanted and onion is not None:
        # This house's own Tor was restarted: sends that failed while it was
        # down ("the Tor daemon isn't running") go now, not at the next
        # 5-minute pass, and the friends hear this house is back (cycle 160,
        # 9b: an outbox row sat for minutes after the restart).
        from domovoi.friend_houses import messages

        spawn(_after_reconcile_then(messages.flush_all), "friend-houses-flush-after-restart")
        spawn(_after_reconcile_then(messages.say_im_back), "friend-houses-im-back")


def _restart_why(before: tc.Wanted | None, w: tc.Wanted, new_address: bool) -> str:
    """The info line's reason for a restart (Testing r24 asked why a
    house's first friend restarts Tor rather than reloading it)."""
    if new_address:
        return "a new address"
    if before is not None and before.main_onion != w.main_onion:
        return ("the house's own address is added with its first friend's key; it never goes in by reload, "
                "which would leave it briefly open to anyone" if w.main_onion
                else "the house's own address is taken away with its last friend")
    # A shard or the away address coming or going is a reload now
    # (tc.plan_change), so it never reaches here.
    if before is not None and before.disguise != w.disguise:
        return "the bridge settings changed"
    return "an onion added or changed"


async def move_to_new_address(shard: int, *also: int) -> bool:
    """Give every address the blocked friend knew (its ``shard``, and
    ``also`` the one it was being moved off) a new onion (after a block); the
    others keep theirs. Each of them that runs is renewed, whichever of the
    two it is (a block mid-move onto a shard that doesn't run yet still
    renews the address the friend actually knew; R8-SHARDMOVE-3). False when
    the private connection isn't running any of them right now; the friends
    on them marked announce_needed are told on its next start either way."""
    shards = {int(shard), *map(int, also)}
    before = dict(_STATE.get("onions") or {})
    running = {n for n in shards if before.get(n) is not None}
    if not tor_wanted() or not running:
        return False
    _STATE["new_address"] = shards
    await reconcile()
    now = _STATE.get("onions") or {}
    return any(now.get(n) not in (None, before[n]) for n in running)


#: Friend Houses' status line while a copy question is open.
COPY_QUESTION_STOPPED = (
    "Stopped: Domovoi can't tell yet whether this house is a copy of another Domovoi on this "
    "machine (Settings, System, Health says what to do), so Friend Houses and its Tor container "
    "stay stopped. If the other copy uses that same container, its Friend Houses is stopped "
    "too. It starts again by itself once this is settled.")


async def _stop_for_copy_question(enabled: bool) -> None:
    """The owner's answer (2026-12-06), privacy first: while Domovoi can't
    tell whether this house is a copy of another (docker_names.unresolved),
    Friend Houses goes dark and its Tor container is stopped, even though
    that container may be the other copy's. Looked at again on the retry:
    once the question is settled the next reconcile starts it as usual."""
    from domovoi.container_guard import holds
    from domovoi.friend_houses import tor_runtime as rt

    _stop_retries()
    _stop_away_watch()
    _stop_tor_watch()
    try:
        await _stop_listener()
    except Exception:
        log.exception("Friend Houses: stopping the listener failed; stopping Tor anyway")
    # As at boot: a house that never set Friend Houses up never asks Docker.
    if _folder().root.exists():
        with holds.holding(GUARD_HOLD, "Friend Houses is stopping", settle_sec=60):
            await rt.stop()
        _folder().set_applied(None)
    _STATE.update(applied_digest=None, applied_roles=None)
    _STATE.update(applied=None, onion=None, onions={}, pairing=None, was_on=False,
                  status="stopped" if enabled else "off",
                  detail=COPY_QUESTION_STOPPED if enabled else None)
    _away_down()
    _AWAY["phones"] = ()
    _retry_reconcile_later()


def _why_stopped(policy: str, friends: int) -> str:
    if policy == "never":
        return "The internet answer is \"never\", so the private connection is stopped."
    if friends == 0:
        return "No friends or friend files yet, so nothing needs to run."
    return "Stopped."


async def _moves_ready(peers: list[_Peer], onions: dict[int, bytes]) -> None:
    """The reconcile that wrote friends' keys on their new address has also
    had Tor load them: the reload signal was delivered (``docker kill -s HUP``
    exited 0) or the restart completed, or Tor already had this very config.
    That is NOT proof that Tor serves the key yet, so this only notes WHEN
    (``move_loaded_at``); :func:`shard_move.settle` marks the move ready
    :data:`shard_move.MOVE_SETTLE_SEC` later, and only then is the friend told
    the new address and answered with it on the old socket. Before this the
    friend keeps getting the OLD address's statement: one that stored the new
    before it worked could not reach this house at all (R8-SHARDMOVE-1)."""
    ids = [p.id for p in peers if p.moving_from is not None and not p.move_ready
           and not p.outbound_only and p.shard in onions]
    if not ids:
        return
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            await s.execute(text(
                "UPDATE friend_houses_friends SET move_loaded_at = COALESCE(move_loaded_at, now()) "
                "WHERE id = ANY(:ids) AND moving_from IS NOT NULL AND move_ready_at IS NULL"), {"ids": ids})
    except Exception:  # noqa: BLE001 — the next reconcile marks them
        log.exception("Friend Houses: noting the loaded keys of moves failed")


def tell_moved_soon() -> None:
    """Moves just became ready (shard_move.settle): tell those friends
    (after the test-only delay, limits.MOVE_TELL_DELAY_SEC, when it is set)."""
    delay = limits.MOVE_TELL_DELAY_SEC
    if delay <= 0:
        spawn(_after_reconcile_then(_tell_moved), "friend-houses-move-ready")
        return

    async def later() -> None:
        await asyncio.sleep(delay)
        await _after_reconcile_then(_tell_moved)

    spawn(later(), "friend-houses-move-ready")


async def _tell_moved() -> None:
    from domovoi.friend_houses import presence

    await presence.check_all()


def _shards_in_use(peers: list[_Peer]) -> tuple[int, ...]:
    """The shards Tor must serve: each one a friend's key is on (a friend
    being moved is on its old shard too, until it has called in on the new)."""
    return tuple(sorted({n for p in peers if not p.outbound_only
                         for n in (p.shard, p.moving_from) if n is not None}))


def _sync_key_files(folder: tc.TorFolder, peers: list[_Peer], *, remove: bool = True) -> None:
    """Make Tor's key folders say exactly what the friend list says: each
    friend's key in the folder of its own shard and no other. ``remove``
    False only adds (the keys that go are taken out after the torrc, so a
    shard that loses its last friend is never named over an empty folder)."""
    members = [p for p in peers if not p.outbound_only]
    wanted_by_shard: dict[int, set[str]] = {}
    for p in members:
        wanted_by_shard.setdefault(p.shard, set()).add(p.id)
        if p.moving_from is not None:  # being moved: its key is on the old address too
            wanted_by_shard.setdefault(p.moving_from, set()).add(p.id)
    # One key file per onion, whatever the database says (R8M-STRANGER-1):
    # Tor refuses a ClientOnionAuthDir with two files for one address. A
    # current friend (or a house asked) wins over a "bye" peer; the other
    # is skipped, and its file taken out, even when only adding.
    held_ids: set[str] = set()
    skipped_ids: set[str] = set()
    seen_onions: set[bytes] = set()
    # A removed house's peer (outbound_only or leaving) sorts after the
    # friends, and an address a friend only named (a claim) after everything
    # (Security, round 8f): by what it is, never by its id's spelling (a
    # friend's random id may begin "bye" or "adr").
    for p in sorted((p for p in peers if p.reach_private is not None and p.onion_key is not None),
                    key=lambda p: (p.claim, bool(p.outbound_only or p.leaving))):
        assert p.onion_key is not None
        if bytes(p.onion_key) in seen_onions:
            skipped_ids.add(p.id)
            log.warning("friend houses: %s names an onion another house already uses; no second key file", p.id)
            continue
        seen_onions.add(bytes(p.onion_key))
        held_ids.add(p.id)
    for gone in skipped_ids:
        folder.drop_key_for(gone)
    if remove:
        for shard, ids in folder.authorized_by_shard().items():
            for stale in ids - wanted_by_shard.get(shard, set()):
                folder.deauthorize(stale, shard)
        for stale in folder.held() - held_ids:
            folder.drop_key_for(stale)
    for p in peers:
        if not p.outbound_only:
            folder.authorize(p.id, p.reach_public, p.shard)
            if p.moving_from is not None:
                folder.authorize(p.id, p.reach_public, p.moving_from)
        if p.id in held_ids:
            assert p.reach_private is not None and p.onion_key is not None
            folder.hold_key_for(p.id, p.onion_key, p.reach_private)


def _sync_phone_files(folder: tc.TorFolder, phones: list[Any]) -> None:
    """Make ``hs-away/authorized_clients`` say exactly which phones are
    enrolled (one ``<phone>.auth`` each; :class:`domovoi.away.store.Phone`).
    The new keys first, then the old ones go: replacing the only phone
    never leaves the folder empty, even for a moment or after a write
    that fails (an onion with no clients is open, S1)."""
    from domovoi.away import store as away_store

    # The phones come from _away_inputs, which already left out any whose
    # Tor key can't be used, so the onion is wanted from the same list. A
    # second look here is only a backstop: such a key is never written for
    # Tor (Security, 2026-12-16), and nothing below removes the last key on
    # its account while the torrc names hs-away (the caller writes the torrc
    # without hs-away first when no phone is left).
    phones = [p for p in phones if away_store.tor_auth_usable(away_store.tor_auth_raw(p.tor_auth_pub))]
    wanted_ids = {p.file_id for p in phones}
    for p in phones:
        folder.authorize_phone(p.file_id, p.tor_auth_pub)
    for stale in folder.phones_authorized() - wanted_ids:
        folder.deauthorize_phone(stale)


def _ensure_away_keys(folder: tc.TorFolder) -> None:
    """The house's away keys exist (the web process usually made them at
    the first enrolment), and Tor has the away onion's key in its format
    before it first starts, so the address phones were given is the one
    Tor publishes."""
    from domovoi.away import keys as away_keys

    away_keys.noise_key(create=True)
    seed = away_keys.onion_seed(create=True)
    assert seed is not None
    away_keys.write_tor_keys(folder.data / "hs-away", seed)


def _away_fingerprint(on: bool, phones: list[Any]) -> tuple:
    return (on, tuple((p.device_id, p.tor_auth_pub, p.noise_pub) for p in phones))


def _crash_loop_detail() -> str:
    return TOR_CRASH_LOOP_DETAIL.format(n=TOR_CRASHES_MAX, m=int(TOR_CRASH_WINDOW_SEC // 60))


def _start_tor_watch() -> None:
    """While Tor should run: every :data:`TOR_WATCH_SEC`, check it still
    does (:func:`check_tor`)."""
    task = _TOR_WATCH.get("task")
    if task is None or task.done():
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        _TOR_WATCH["task"] = loop.create_task(_tor_watch_loop(), name="friend-houses-tor-watch")


def _stop_tor_watch() -> None:
    task = _TOR_WATCH.get("task")
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()
    _TOR_WATCH["task"] = None


async def _tor_watch_loop() -> None:
    while True:
        await asyncio.sleep(TOR_WATCH_SEC)
        try:
            if not await check_tor():
                return
        except Exception as e:  # noqa: BLE001 — Docker slow or busy: the next look
            log.info("Friend Houses: checking the private connection failed (%s)", type(e).__name__)


async def check_tor() -> bool:
    """One look: Tor should be running (as last reconciled) but its
    container isn't. Counts the crash and asks a reconcile to start it
    again with the current settings (the internet answer, Friend Houses on
    or off, the friends), which may leave it stopped instead. After
    :data:`TOR_CRASHES_MAX` crashes in :data:`TOR_CRASH_WINDOW_SEC` it
    stops starting it, logs it plainly, and the page says so. False when
    the watch should end."""
    from domovoi.friend_houses import tor_runtime as rt

    if not tor_wanted() or _LOCK.locked():
        return tor_wanted()  # a reconcile in flight decides this time
    if await rt.state() == "running":
        return True
    now = time.monotonic()
    crashes = [t for t in _TOR_WATCH["crashes"] if now - t < TOR_CRASH_WINDOW_SEC] + [now]
    _TOR_WATCH["crashes"] = crashes
    if len(crashes) >= TOR_CRASHES_MAX:
        _TOR_WATCH["gave_up"] = True
        _STATE.update(status="error", detail=_crash_loop_detail())
        _away_down()
        log.warning("Friend Houses: the private connection (Tor) stopped by itself %d times in %d minutes; "
                    "not starting it again until Friend Houses is turned off and on or Domovoi restarts",
                    len(crashes), int(TOR_CRASH_WINDOW_SEC // 60))
        return False
    log.warning("Friend Houses: the private connection (Tor) stopped by itself; starting it again with "
                "the current settings")
    _STATE["tor_died"] = True
    schedule_reconcile()
    return True


def _start_away_watch() -> None:
    """While the away onion runs: every :data:`AWAY_WATCH_SEC` seconds,
    reconcile when the enrolments or the setting changed and nobody said
    so (the web process tells the core on every change; this catches a
    word that didn't arrive)."""
    task = _AWAY.get("watch")
    if task is None or task.done():
        _AWAY["watch"] = asyncio.get_running_loop().create_task(_away_watch(), name="away-chat-watch")


def _stop_away_watch() -> None:
    task = _AWAY.get("watch")
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()
    _AWAY["watch"] = None


async def _away_watch() -> None:
    while True:
        await asyncio.sleep(AWAY_WATCH_SEC)
        try:
            on, phones = await _away_inputs()
        except Exception as e:  # noqa: BLE001 — tried again on the next pass
            log.warning("away chat: checking the phones failed (%s)", type(e).__name__)
            continue
        if _away_fingerprint(on, phones) != _AWAY["phones"]:
            schedule_reconcile("away watch")
        elif _AWAY.get("pq_written") != (away_pq_ready(), away_pq_pending()):
            # phones.json says something else about DAC2 than the house
            # does now (a rewrite failed, or a check came in meanwhile).
            listener_files_soon()


def _write_invites(invites: dict[str, float], versions: dict[str, int] | None = None,
                   tries: dict[str, int] | None = None) -> None:
    """The open friend files: each one's expiry, the friend file version
    it hands out (2 or 3: which pairing the listener answers it on), the
    secret derived for it (the listener holds no seed to derive it:
    R8M-STRANGER-4) and the tries at its code already used (kept by core, so
    a listener start gives none back: R8M-STRANGER-5)."""
    folder = _listener_folder()
    folder.mkdir(parents=True, exist_ok=True)
    tc._chmod(folder, 0o700)
    versions = versions or {}
    tries = tries or {}
    keys = fid.load() if invites else None
    doc: dict[str, dict[str, Any]] = {}
    for k, v in invites.items():
        entry: dict[str, Any] = {"expires": v, "version": int(versions.get(k, 2)),
                                 "tries": int(tries.get(k, 0))}
        if keys is not None:
            try:
                entry["secret"] = keys.invite_secret(bytes.fromhex(k)).hex()
            except ValueError:
                continue
        doc[k] = entry
    tc._write_private(folder / fl.INVITES_FILE, json.dumps(doc))


_HYBRID_STARTED = {"done": False}
_LAST_PINS: dict[str, Any] = {"pins": None, "versions": {}}  # None: no good read yet since the core started


async def _hybrid_start() -> None:
    """Once per core process, on a house with Friend Houses keys: the core's
    ML-KEM check and this house's ML-DSA key (hybrid.ensure_own_key)."""
    from domovoi.friend_houses import hybrid

    if _HYBRID_STARTED["done"] and hybrid._HOUSE["key_problem"] != "unknown":
        return
    # R8-PQ-5: a key state that couldn't be read ("unknown", a database
    # hiccup) is read again at each reconcile until it is known, instead of
    # lasting until a restart. Until then the house isn't ready, and makes
    # no key by itself (ensure_own_key makes none on a failed read).
    before = pq_ready()
    hybrid.core_check()
    keys = fid.load()
    if keys is None:
        return
    try:
        await current_epoch()  # the state row exists before the key is remembered
        await hybrid.ensure_own_key(keys)
    except Exception:  # noqa: BLE001 — classical until the next start
        log.exception("Friend Houses: setting up the hybrid key failed; staying classical")
        return
    _HYBRID_STARTED["done"] = True
    fs.HOUSE["pq"] = pq_ready()
    if pq_ready() != before:
        _pq_changed()   # the hellos again, and what waited for DFH2 goes


async def _wait_for_onion(folder: tc.TorFolder, service: str = "hs-main") -> bytes:
    deadline = time.monotonic() + ONION_WAIT_SEC
    while time.monotonic() < deadline:
        onion = folder.onion_key(service)
        if onion is not None:
            return onion
        await asyncio.sleep(1.0)
    raise RuntimeError("the private connection didn't create this house's address in time")


#: The listener files' own lock (M2). current_epoch() runs under it too.
_FILES_LOCK = asyncio.Lock()
#: ``phones.json``'s own lock: every writer reads the database inside it, so
#: the newest answer is always written last. It never waits for the friend
#: files (their fsyncs can take seconds on a busy disk), so away chat turned
#: off closes connections at once.
_PHONES_LOCK = asyncio.Lock()
_KEEP = object()


async def current_epoch() -> bytes:
    """This run's sending epoch, starting a new one after a rollback
    (identity.resolve_epoch). Under the listener-file lock, so it is never
    an unlocked read-then-write (M1)."""
    async with _FILES_LOCK:
        return await _current_epoch_locked()


async def _current_epoch_locked(*, fresh_marker: bool = False) -> bytes:
    import secrets

    from domovoi.db.session import session_scope
    from domovoi.friend_houses import store

    path = _marker_path()
    try:
        file_marker = path.read_text(encoding="ascii").strip() or None
    except OSError:
        file_marker = None
    async with session_scope() as s:
        db_epoch, db_marker = await store.epoch_row(s)
        epoch, marker, changed = fid.resolve_epoch(db_epoch, db_marker, file_marker)
        if changed:
            await store.set_epoch(s, epoch, marker)
        elif fresh_marker:
            # M1: a fresh marker at every core start, database first, then
            # the file. A dump restored later carries an older marker than
            # the file, so it starts a new epoch; a crash between the two
            # writes does too, which is safe.
            marker = secrets.token_hex(16)
            await store.set_marker(s, marker)
    if changed or fresh_marker:
        path.parent.mkdir(parents=True, exist_ok=True)
        tc._write_private(path, marker + "\n")
    if changed:
        log.info("Friend Houses: started a new sending epoch")
        await _epoch_changed()
    return epoch


async def _epoch_changed() -> None:
    """This house's epoch changed: every friend with apps on is told again."""
    try:
        from domovoi.db.session import session_scope
        from domovoi.friend_houses import plugin_mail

        async with session_scope() as s:
            await plugin_mail.set_caps_needed(s, all_apps_on=True)
    except Exception:  # noqa: BLE001 — the 3-hour refresh tells them anyway
        log.exception("Friend Houses: marking friends for a new CAPS failed")


async def refresh_marker() -> None:
    """Core start (M1): resolve the epoch, then write a fresh restore marker
    (database, then file). Only on a house that set Friend Houses up."""
    if sys.platform == "win32" or fid.load() is None:
        return
    try:
        async with _FILES_LOCK:
            await _current_epoch_locked(fresh_marker=True)
    except Exception:  # noqa: BLE001 — the next start tries again
        log.exception("Friend Houses: writing the restore marker failed")


def _write_friend_list(peers: list[_Peer], pins: dict[bytes, Any] | None = None, *,
                       pins_unreadable: bool = False, pins_unknown: frozenset = frozenset()) -> Path:
    """The listener's friend list. Friends are written over houses this
    one only asked, so an asked house can never take a friend's entry
    (audit R6 FH-11). Called only by :func:`write_listener_files`.

    ``pins`` (session key -> hybrid.FriendPQ): each friend's hybrid pins,
    which the listener checks at the handshake (PQ-HYBRID 5.2, 3).
    ``pins_unreadable``: the pins could not be read and none are remembered
    (the first write after a start): every friend is then written as
    pinned, so the listener refuses classical calls rather than allowing
    them (R8-PQ-3). ``pins_unknown``: the session keys of friends made since
    the last good read, whose pins nobody remembers: written pinned too
    (R8M-HANDSHAKES-6)."""
    folder = _listener_folder()
    folder.mkdir(parents=True, exist_ok=True)
    tc._chmod(folder, 0o700)
    doc: dict[str, dict] = {}
    pins = pins or {}
    for p in sorted((p for p in peers if not p.outbound_only), key=lambda p: not p.pending):  # pending first
        entry: dict[str, Any] = {"house": p.house_key.hex(), "pending": p.pending,
                                 "apps": [] if p.pending or p.leaving else sorted(set(p.apps))}
        if not p.pending and not p.leaving:
            # Every friend is answered with the statement of the address this
            # house WANTS it on, whichever socket it called on: its own shard,
            # or the old one while a move isn't ready (Tor may still hold its
            # key on another address for a while after a move ends, and a call
            # there must never hand an address that is about to go back).
            entry["shard"] = p.address_shard
        f = pins.get(p.session_key) if not p.pending else None
        if p.leaving:
            # Removed, its notice waiting for its word: CAPS and PING only,
            # called the way it was pinned.
            entry["leaving"] = True
            entry["until"] = p.leaving_until
            pinned, commit, v2 = p.leaving_pins
            entry["pq"], entry["v2"] = bool(pinned), bool(v2)
            if commit is not None:
                entry["commit"] = commit.hex()
        elif f is None and (pins_unreadable or p.session_key in pins_unknown) and not p.pending:
            entry["pq"], entry["v2"] = True, True  # fail closed, like a malformed entry
        elif f is not None:
            entry["pq"] = f.pinned
            entry["v2"] = f.statement_version >= fid.STATEMENT_V2
            if f.pq_commit is not None:
                entry["commit"] = f.pq_commit.hex()
            if f.classical_ok():
                assert f.classical_until is not None
                entry["classical_until"] = f.classical_until.timestamp()
        doc[p.session_key.hex()] = entry
    tc._write_private(folder / fl.FRIENDS_FILE, json.dumps(doc))
    return folder


async def write_listener_files(*, onion: Any = _KEEP) -> None:
    """The ONLY writer of the listener's files (M2): the friend list with
    each friend's ``apps``, the houses this one asked (they may only deliver
    an accept), the open friend files, and, when ``onion`` is given, this
    house's hello. It takes its own lock and reads the database inside it
    every time, so a reconcile in flight can't overwrite a newer state
    with the friend list it read minutes earlier. Each friend's ``apps``
    is part of what the listener compares on every frame, so a change
    closes that friend's inbound connection."""
    from domovoi.db.session import session_scope
    from domovoi.friend_houses import plugin_mail

    from sqlalchemy import text

    from domovoi.friend_houses import hybrid

    async with _FILES_LOCK:
        # First: a phone turned away never waits for the rest. A failure here
        # never stops the friend list (a removed friend must still go); the
        # phone list is tried again after it.
        phones_written = True
        try:
            await write_phones_now()
        except Exception as e:  # noqa: BLE001 — tried again below, where it raises
            phones_written = False
            log.warning("away chat: the phone list couldn't be written (%s); trying again after the "
                        "friend list", type(e).__name__)
        peers, invites = await _inputs()
        try:
            await hybrid.expire_allowances()  # 7 days at most, logged
        except Exception:  # noqa: BLE001 — a lapsed one still reads as lapsed below
            log.exception("Friend Houses: ending lapsed allowances failed")
        async with session_scope() as s:
            apps = await plugin_mail.listener_apps(s)
        pins_unreadable = False
        pins_unknown: frozenset = frozenset()
        try:
            async with session_scope() as s:
                pins = await hybrid.all_friends_pq(s)
                versions = {str(r[0]): int(r[1]) for r in await s.execute(text(
                    "SELECT id, version FROM friend_houses_invites WHERE id = ANY(:ids)"),
                    {"ids": list(invites)})} if invites else {}
            _LAST_PINS["pins"], _LAST_PINS["versions"] = pins, dict(versions)
        except Exception as e:  # noqa: BLE001 — the last pins read stay: never fewer pins than before
            log.warning("Friend Houses: the hybrid pins couldn't be read (%s); keeping the last ones",
                        type(e).__name__)
            pins, versions = _LAST_PINS["pins"], dict(_LAST_PINS.get("versions") or {})
            # An unreadable invite version is never read as "classical": an
            # invite made since the last good read is a v3 file when this
            # house speaks it (R8M-HANDSHAKES-6).
            versions.update({k: (3 if pq_ready() else 2) for k in invites if k not in versions})
            if pins is None:  # nothing remembered: an unreadable pin is never "not set"
                pins, pins_unreadable = {}, True
            else:
                pins_unknown = frozenset(p.session_key for p in peers if p.session_key not in pins)
        peers = [_Peer(p.id, p.reach_public, p.reach_private, p.onion_key, p.session_key, p.house_key,
                       p.pending, tuple(apps.get(p.id, ())) if not p.pending else (), p.outbound_only,
                       p.leaving, p.leaving_pins, p.leaving_until, p.shard, p.moving_from,
                       p.move_ready)
                 for p in peers]
        # The writes fsync each file, which can take seconds on a busy
        # disk: off the event loop, so the core keeps answering meanwhile
        # (Testing r25 M3: a removal stalled core A ~19 s, and an API call,
        # a friend's notice and a plugin's handler all timed out). Still
        # one at a time, in order, under the lock.
        try:  # the tries used at each file's code (R8M-STRANGER-5); the last read stays if this fails
            from domovoi.friend_houses import friending

            async with session_scope() as s:
                tries = await friending.invite_tries(s)
            _LAST_PINS["tries"] = tries
        except Exception as e:  # noqa: BLE001
            log.warning("Friend Houses: the tries at the friend files couldn't be read (%s); keeping the last ones",
                        type(e).__name__)
            tries = _LAST_PINS.get("tries") or {}
        folder = await asyncio.to_thread(_write_friend_list, peers, pins, pins_unreadable=pins_unreadable,
                                       pins_unknown=pins_unknown)
        await asyncio.to_thread(_write_invites, invites, versions, tries)
        await _write_full_flag(folder)
        if not phones_written:
            await _write_phones(folder)
        if onion is _KEEP:
            return
        # ``onion``: None (no onion runs), one onion key (shard 0, as before
        # shards) or {shard: onion key}.
        onions: dict[int, bytes] = ({0: bytes(onion)} if isinstance(onion, (bytes, bytearray))
                                    else dict(onion) if onion else {})
        # A removed friend's notice is still on its way (goodbye.py) while the
        # address it was on may no longer run (its last friend left, so the
        # shard left the torrc: an onion with no clients is never served).
        # The notice is called with that address's statement, which only
        # needs the onion's name, still on disk: kept in memory, never as a
        # listener file (no socket answers there).
        dormant_shards = {p.shard for p in peers if p.id.startswith("bye")} - set(onions)
        keys = fid.load() if (onions or dormant_shards) else None
        if keys is None:
            if not onions:
                await asyncio.to_thread(_clear_hello_files, folder, ())
                _STATE["hellos"], _STATE["hellos2"] = {}, {}
                _STATE["dormant_hellos"], _STATE["dormant_hellos2"] = {}, {}
            return
        now = int(time.time())
        epoch = await _current_epoch_locked()
        dormant: dict[int, bytes] = {}
        for n in sorted(dormant_shards):
            o = await asyncio.to_thread(_folder().shard_onion, n)
            if o is not None:
                dormant[n] = o
        if not onions:
            await asyncio.to_thread(_clear_hello_files, folder, ())
            v2_ = pq_ready() and keys.mldsa_seed is not None
            _STATE["hellos"], _STATE["hellos2"] = {}, {}
            _STATE["dormant_hellos"] = {n: fs.Hello(keys.address_statement(o, now), epoch) for n, o in dormant.items()}
            _STATE["dormant_hellos2"] = ({n: fs.Hello(keys.address_statement_v2(o, now), epoch)
                                          for n, o in dormant.items()} if v2_ else {})
            return
        # One signed statement per shard: the same house key, session key and
        # flags, each with its own onion. The listener answers on shard N's
        # socket with shard N's file (hello.bin for 0, hello-N.bin).
        hellos: dict[int, fs.Hello] = {}
        hellos2: dict[int, fs.Hello] = {}
        v2 = pq_ready() and keys.mldsa_seed is not None
        for shard, o in sorted(onions.items()):
            hello = fs.Hello(keys.address_statement(o, now), epoch)
            hellos[shard] = hello
            await asyncio.to_thread(tc._write_private, folder / fl.hello_name(shard), hello.to_bytes())
            # The v2 hello only while this house speaks DFH2 (M2): without the
            # file the listener answers DFH1 only and pins nothing.
            if v2:
                hello2 = fs.Hello(keys.address_statement_v2(o, now), epoch)
                hellos2[shard] = hello2
                await asyncio.to_thread(tc._write_private, folder / fl.hello2_name(shard), hello2.to_bytes())
        await asyncio.to_thread(_clear_hello_files, folder, tuple(onions), v2)
        fs.HOUSE["pq"] = bool(hellos2)  # the running addresses only
        # The statements of shards that don't run live in their own map: only a
        # pending removal notice reads them (R8-SHARDMOVE-4), never hello_for.
        _STATE["dormant_hellos"] = {n: fs.Hello(keys.address_statement(o, now), epoch) for n, o in dormant.items()}
        _STATE["dormant_hellos2"] = ({n: fs.Hello(keys.address_statement_v2(o, now), epoch)
                                      for n, o in dormant.items()} if v2 else {})
        _STATE["hellos"], _STATE["hellos2"] = hellos, hellos2


def _clear_hello_files(folder: Path, keep: tuple[int, ...], keep_v2: bool = False) -> None:
    """Delete the listener's hello files of shards that don't run (every
    one when ``keep`` is empty), and the v2 ones when this house doesn't
    speak DFH2."""
    for path in folder.glob("hello*.bin"):
        shard = fl.shard_of_hello_file(path.name)
        if shard is None:
            continue
        v2 = path.name.startswith("hello2")
        if shard not in keep or (v2 and not keep_v2):
            path.unlink(missing_ok=True)


async def _write_full_flag(folder: Path) -> None:
    """``full.flag`` in the listener's folder while this house has as many
    friends as it can (active friends plus the requests it sent; a friend
    file is a place already held for its friend), so the listener answers a
    new request "full". Left as it was when the count can't be read."""
    from domovoi.db.session import session_scope
    from domovoi.friend_houses import store

    try:
        async with session_scope() as s:
            full = await store.is_full(s, invites=False)
    except Exception as e:  # noqa: BLE001 — the last flag stays
        log.warning("Friend Houses: the friend count couldn't be read (%s)", type(e).__name__)
        return

    def write() -> None:
        path = folder / fl.FULL_FILE
        if full:
            tc._write_private(path, "full")
        else:
            path.unlink(missing_ok=True)

    await asyncio.to_thread(write)


async def write_phones_now() -> None:
    """Rewrite only the listener's ``phones.json`` (away chat on or off, a
    phone added or removed), without waiting for the friend files."""
    folder = _listener_folder()
    folder.mkdir(parents=True, exist_ok=True)
    tc._chmod(folder, 0o700)
    await _write_phones(folder)


async def _write_phones(folder: Path) -> None:
    """The listener's ``phones.json``, under :data:`_PHONES_LOCK`."""
    async with _PHONES_LOCK:
        await _write_phones_locked(folder)


async def _write_phones_locked(folder: Path) -> None:
    """The listener's ``phones.json``: whether away chat is on and each
    current phone's Noise key (hex) with its device id. Called only through
    :func:`_write_phones`, read fresh each time. A database that can't be
    read writes nobody, never an older list."""
    from domovoi import egress

    doc: dict[str, Any] = {"on": False, "phones": {}}
    ready, pending = away_pq_ready(), away_pq_pending()
    if sys.platform != "win32" and egress.policy() != "never":
        try:
            on, phones = await _away_inputs()
        except Exception as e:  # noqa: BLE001 — nobody gets in
            log.warning("away chat: the phone list couldn't be read (%s); refusing every phone",
                        type(e).__name__)
            on, phones = False, []
        doc = {"on": on, "phones": {p.noise_pub.hex(): p.device_id for p in phones}}
        ready, pending = away_pq_ready(), away_pq_pending()
        # 1.6.0: DAC2 is answered only while the house speaks it (M2); a
        # pinned phone's DAC1 is refused (PQ-HYBRID 5.3). Left out when
        # neither applies (the listener reads a missing key as false/none).
        pinned = sorted(p.noise_pub.hex() for p in phones if p.pq)
        if ready or pinned:
            doc.update(pq_house=ready, pq=pinned)
        if pending:
            # Not ready YET (R8-DAC2-1): the listener closes a classical
            # hello from a pinned phone or a DAC2 app instead of answering
            # it, and the phone dials again.
            doc.update(pq_wait=True)
    from domovoi.away import listener as al

    write = asyncio.ensure_future(
        asyncio.to_thread(tc._write_private, folder / al.PHONES_FILE, json.dumps(doc)))
    try:
        await asyncio.shield(write)
    except asyncio.CancelledError:
        await write  # keep the lock until the thread is done: a newer list must land after it
        raise
    _AWAY["pq_written"] = (ready, pending)  # what the file says; the away watch compares (R8M-HANDSHAKES-1)


def shard_onions() -> dict[int, bytes]:
    """shard -> onion key, for every address Tor runs now."""
    return dict(_STATE.get("onions") or {})


def own_onions() -> set[bytes]:
    """Every address (shard) this house's Tor runs now."""
    found = set((_STATE.get("onions") or {}).values())
    if _STATE.get("onion") is not None:
        found.add(_STATE["onion"])
    return found


async def _shard_for(peer: Any) -> int | None:
    """The shard a peer is on: a friend row, a request or goodbye row (a
    dict with ``shard``), or a friend id (looked up). None for a friend id
    that is no friend here. There is deliberately no peerless version: a
    path that doesn't know whom it speaks to must not send any shard's
    statement (FRIEND-SHARDS, "the one real risk")."""
    if isinstance(peer, str):
        from domovoi.db.session import session_scope
        from domovoi.friend_houses import store

        async with session_scope() as s:
            row = await store.friend(s, peer)
        return row.tell_shard if row is not None else None
    if isinstance(peer, dict):
        if "shard" not in peer:
            raise TypeError("a row without its shard can't pick a hello")
        return int(peer["shard"])
    # A friend row: the address its statement names NOW (the old one while it
    # is being moved and Tor hasn't loaded its key on the new one yet).
    shard = getattr(peer, "tell_shard", getattr(peer, "address_shard", getattr(peer, "shard", None)))
    if shard is None:
        raise TypeError("hello_for needs a friend id or a row with a shard")
    return int(shard)


async def hello_for(peer: Any) -> fs.Hello | None:
    """This house's hello for a connection to ``peer`` (the same one its
    listener answers that friend with, on the friend's own shard), or None
    while that shard has no onion."""
    shard = await _shard_for(peer)
    return None if shard is None else (_STATE.get("hellos") or {}).get(shard)


def goodbye_hello_for(row: dict) -> fs.Hello | None:
    """The hello for a removal notice (goodbye.py), called on ``row["shard"]``:
    the address of a running shard, or, when its last friend left and the
    shard no longer runs, the statement kept just for the notice. Only the
    notice reads the dormant map; no friend is ever answered from it."""
    shard = int(row["shard"])
    return (_STATE.get("hellos") or {}).get(shard) or (_STATE.get("dormant_hellos") or {}).get(shard)


async def hello_pq_for(peer: Any) -> fs.Hello | None:
    """``peer``'s shard's DFH2 hello (a v2 statement), or None while this
    house doesn't speak DFH2 or that shard has no onion."""
    shard = await _shard_for(peer)
    if shard is None or not pq_ready():
        return None
    return (_STATE.get("hellos2") or {}).get(shard)


async def hello_pq_matching(hello: fs.Hello) -> fs.Hello | None:
    """The DFH2 hello on the same shard (onion) as ``hello``, a classical
    hello this house is calling with: the two halves of one dial must name
    the same address."""
    if not pq_ready():
        return None
    for hs, hs2 in ((_STATE.get("hellos"), _STATE.get("hellos2")),
                    (_STATE.get("dormant_hellos"), _STATE.get("dormant_hellos2"))):
        for shard, h in (hs or {}).items():
            if h.statement.onion_key == hello.statement.onion_key:
                return (hs2 or {}).get(shard)
    return None


def pairing_onion() -> bytes | None:
    return _STATE.get("pairing")


def socks_path() -> Path:
    return _folder().socks_path


# ─── the listener process ─────────────────────────────────────────────────


# The longest line the listener can print: an event with a 63 KiB envelope
# in hex, or an away chat request with its picture (1 MiB, base64), plus
# room. asyncio's default (64 KiB) let one large message end every event
# after it (audit R6 FH-2).
EVENT_LINE_MAX = 2 * 1024 * 1024

async def _ensure_listener(folder: tc.TorFolder, mode: tuple[bool, bool] = (True, False)) -> None:
    """The listener running, serving ``mode``: (Friend Houses' sockets,
    away chat's socket) and a socket for each of the house's addresses
    (``_LISTENER["want_shards"]``, set by the reconcile). A listener
    started for another mode or shard count is restarted."""
    shards = int(_LISTENER.get("want_shards", 1))
    proc = _LISTENER["proc"]
    running = proc is not None and proc.returncode is None
    if running and _LISTENER.get("mode") == mode and _LISTENER.get("shards", 1) == shards:
        return
    if running or _LISTENER.get("task") is not None:
        await _stop_listener()
    _LISTENER["mode"] = mode
    _LISTENER["shards"] = shards
    _LISTENER["stopping"] = False
    _LISTENER["task"] = asyncio.get_running_loop().create_task(
        _run_listener(folder), name="friend-houses-listener"
    )


# What the docker CLI that runs the listener may see of core's environment:
# enough to find Docker, nothing else (no database address, no tokens).
# The listener itself gets none of it: ``docker run`` passes no variables.
_DOCKER_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "HOME", "XDG_RUNTIME_DIR",
               "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "SYSTEMROOT")


def _listener_env() -> dict[str, str]:
    """The environment of the ``docker run`` that starts the listener's
    container (audit R6 FH-12)."""
    import os

    env = {k: os.environ[k] for k in _DOCKER_ENV if k in os.environ}
    env.setdefault("LANG", "C.UTF-8")
    return env


def _listener_command(folder: tc.TorFolder) -> list[str]:
    """``docker run -i --rm ...``: the listener in its own container, no
    network, read-only (:mod:`domovoi.friend_houses.listener_runtime`)."""
    import os

    from domovoi.friend_houses import listener_runtime as lrt

    from domovoi.away import keys as away_keys

    uid, gid = (os.getuid(), os.getgid()) if hasattr(os, "getuid") else (10001, 10001)
    fh, away = _LISTENER.get("mode", (True, False))
    keys_file = None
    if fh:
        # Only what the listener uses: the session key and the public house
        # key (R8M-STRANGER-4). A key file that can't be read is passed as it
        # is, and the listener refuses it.
        full = fid.load()
        keys_file = fid.write_listener_keys(full) if full is not None else fid.keys_path()
    return ["docker", *lrt.run_args(image_id=_LISTENER["image"], keys=keys_file,
                                    files=_listener_folder(), sockets=folder.listen,
                                    uid=uid, gid=gid,
                                    away_key=away_keys.noise_path() if away else None,
                                    shards=_LISTENER.get("shards", 1))]


LISTENER_PROBLEM = ("Friends can't reach this house right now: its Friend Houses listener "
                    "couldn't be set up. Domovoi keeps trying; this often clears once the "
                    "internet is back.")


async def _prepare_listener() -> None:
    """Build the listener's image when needed and clear out any container
    left behind. Raises DockerFailed or OSError."""
    from domovoi.friend_houses import listener_runtime as lrt

    _LISTENER["image"] = await lrt.prepare()


async def _run_listener(folder: tc.TorFolder) -> None:
    from domovoi.friend_houses.tor_runtime import DockerFailed

    backoff = 1.0
    while not _LISTENER["stopping"]:
        try:
            await _prepare_listener()
        except (DockerFailed, OSError) as e:
            log.warning("Friend Houses: the listener's container couldn't be set up: %s", e)
            _LISTENER["problem"] = LISTENER_PROBLEM
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300.0)
            continue
        _LISTENER["problem"] = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *_listener_command(folder),
                env=_listener_env(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=EVENT_LINE_MAX,  # an envelope is up to 63 KiB, so ~126 KiB of hex
            )
        except OSError:
            log.exception("Friend Houses: the listener couldn't start")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)
            continue
        _LISTENER["proc"] = proc
        started = time.monotonic()
        _AWAY_PQ["since"] = started  # the away wait counts from here (R8M-HANDSHAKES-2)
        _listener_checked(None)  # a new listener: it reports its check again

        await asyncio.gather(_read_events(proc), _read_log(proc))
        await proc.wait()
        _stop_away_relays()  # its connections are gone with it
        if _LISTENER["stopping"]:
            break
        log.warning("Friend Houses: the listener stopped (exit %s); starting it again", proc.returncode)
        backoff = 1.0 if time.monotonic() - started > 60 else min(backoff * 2, 60.0)
        await asyncio.sleep(backoff)
    _LISTENER["proc"] = None


async def _read_events(proc: asyncio.subprocess.Process) -> None:
    """Every event the listener prints. Should the pipe fail (a line over
    the limit, say), the listener is stopped so the loop above starts a new
    one, instead of a live process whose events nobody reads (R6 FH-2)."""
    assert proc.stdout is not None
    try:
        async for raw in proc.stdout:
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            try:
                handle_event(event)
            except Exception:
                log.exception("Friend Houses: an event from the listener failed")
    except Exception as e:  # noqa: BLE001 — L15: a RecursionError too; never a reader-less listener
        log.warning("Friend Houses: the listener's events stopped (%s); restarting it", type(e).__name__)
        if proc.returncode is None:
            proc.kill()


async def _read_log(proc: asyncio.subprocess.Process) -> None:
    assert proc.stderr is not None
    try:
        async for raw in proc.stderr:
            log.info("Friend Houses listener: %s", raw.decode(errors="replace").rstrip()[:300])
    except (ValueError, asyncio.LimitOverrunError, ConnectionError):
        if proc.returncode is None:
            proc.kill()


def handle_event(event: dict) -> None:
    """What the listener reported. Friend requests and accepts go to
    :mod:`domovoi.friend_houses.friending`, which checks them again before
    acting; messages (F3) and the outbox flush on "I'm back" hook in here."""
    kind = event.get("event")
    if kind in ("pqcheck", "pq_pin", "pq_refused"):
        _on_pq_event(event)
        return
    if kind == "away_pq_pin":
        _event(_away_pin(event), "away-pq-pin")
        return
    if kind == "away_link":
        _event(_away_link(event), "away-link")
        return
    if kind in ("listening", "connected", "im_back"):
        house = str(event.get("house", ""))[:16]
        log.info("Friend Houses: %s%s", kind, f" ({house}…)" if house else "")
    if kind == "plugin_mail":
        # Its own lane, never the message path, never the event pool (D7,
        # D12): plugin mail never reaches people's messages.
        from domovoi.friend_houses import plugin_mail

        plugin_mail.on_event(event)
        return
    if kind == "caps":
        _on_caps(event)
        return
    if kind in ("direct", "direct_unknown"):
        # Fast transfer's signalling (1.6.0): its own lane and bounds
        # (domovoi/friend_houses/direct_service.py), never the event pool.
        from domovoi.friend_houses import direct_service

        direct_service.on_event(event)
        return
    if kind == "connected":
        try:
            house_key, epoch = bytes.fromhex(str(event.get("house", ""))), \
                bytes.fromhex(str(event.get("epoch", "")))
        except ValueError:
            house_key, epoch = b"", b""
        if len(house_key) == 32 and len(epoch) == fid.EPOCH_BYTES:
            from domovoi.friend_houses import plugin_wire

            plugin_wire.KNOWN.saw_epoch(house_key, epoch)  # a restore forgets its apps
            from domovoi.friend_houses import plugin_mail

            plugin_mail.on_connected(house_key, epoch)  # the friend's epoch, persisted (L3)
    if kind in ("connected", "im_back"):
        # Presence, and a friend's newer address (presence.py).
        from domovoi.friend_houses import presence

        try:
            house_key = bytes.fromhex(str(event.get("house", "")))
            statement = bytes.fromhex(str(event.get("statement", ""))) or None
        except ValueError:
            house_key, statement = b"", None
        if len(house_key) == 32:
            try:
                socket_shard = int(str(event["shard"])) if kind == "connected" else None
            except (KeyError, ValueError):
                socket_shard = None
            # A friend being moved that called on its new address has
            # finished (shard_move.py), settled with its presence.
            if socket_shard is not None:
                presence.note_socket(house_key, socket_shard)
            presence.note_call(house_key)
            _event(presence.saw(house_key, statement), "friend-houses-presence")
            if kind == "connected":
                # A friend we could not reach just reached us: its route is
                # up, so its queue goes now, not at the next 5-minute pass
                # (cycle 160, items 9b and 10).
                from domovoi.friend_houses import messages

                if house_key in messages._FAILS:
                    _event(messages._flush_now(house_key), "friend-houses-flush")
    elif kind == "accepted":
        # Answered like a message (Testing r26 F2): the listener sends
        # ACCEPT_OK only once core says the accept is stored.
        _event(_accept_and_answer(event), "friend-houses-event")
    elif kind in ("request", "invite_closed", "try_used"):
        from domovoi.friend_houses import friending

        _event(_request_event(event) if kind == "request" else friending.on_event(event),
               "friend-houses-event")
    elif kind == "message":
        _event(_store_and_answer(event), "friend-houses-message")
    elif kind == "share":
        # A share offer or answer (1.6.0, FRIEND-SHARES): its own handler,
        # never stored as a person's message.
        _event(_store_and_answer(event, share=True), "friend-houses-share")
    elif kind == "unfriend":
        # A friend removed this house (1.6.0, goodbye.py).
        _event(_store_and_answer(event, unfriend=True), "friend-houses-unfriend")
    elif kind in ("away", "away_closed"):
        # Away chat (1.5.0): a phone's request, or its connection ended.
        # Its own lane and its own bounds (domovoi/away/bridge.py), never
        # the friends' event pool.
        from domovoi.away import bridge

        bridge.on_event(event)
        return
    if kind == "im_back":
        from domovoi.friend_houses import messages

        try:
            back = bytes.fromhex(str(event.get("house", "")))
        except ValueError:
            return
        # A try begun before the friend's Tor came back is dropped and the
        # friend dialled again at once (cycle 160 retest 3, item 10).
        messages.friend_back(back)
        # ... and a lookup our own Tor then refuses restarts it once
        # (back_lookup.py; retest 5, 9c).
        from domovoi.friend_houses import back_lookup

        back_lookup.note_back(back)
        # Under the retry pass's deadline: a friend that never acks
        # can't hold its flush (and an event-pool task) forever (R7-FH-2).
        _event(messages._flush_now(back), "friend-houses-flush")


async def _accept_and_answer(event: dict) -> None:
    """An ``accepted`` event: handled, then the listener is told what to
    answer: ACCEPT_OK (stored, or a repeat), ACCEPT_NO (this house won't
    have it), or nothing (a failure: the accepting house tries again)."""
    from domovoi.friend_houses import friending

    accept_id = str(event.get("id", ""))
    valid = len(accept_id) == 32 and all(c in "0123456789abcdef" for c in accept_id)
    answered = False

    async def answer(stored: bool) -> None:
        nonlocal answered
        if valid and not answered:
            answered = True
            await _answer_listener(f"{'stored' if stored else 'refused'} {accept_id}")

    done = False
    try:
        done = await friending.on_accepted(event, settled=lambda: answer(True))
    except Exception:  # noqa: BLE001 — not acknowledged: the accepting house tries again
        log.exception("Friend Houses: handling an accept failed")
    if done is friending.DECLINED and valid and not answered:
        answered = True
        await _answer_listener(f"declined {accept_id}")
    await answer(bool(done))


async def _store_and_answer(event: dict, *, share: bool = False, unfriend: bool = False) -> None:
    """Store a message (or a share offer or answer), then tell the listener
    whether to acknowledge it. The ack goes only after the row is
    committed: a crash in between means the sender sends it again, and the
    copy is de-duplicated."""
    from domovoi.friend_houses import messages

    stored = False
    try:
        if unfriend:
            from domovoi.friend_houses import goodbye

            stored = await goodbye.on_event(event)
        elif share:
            from domovoi.friend_houses import shares

            stored = await shares.on_event(event)
        else:
            stored = await messages.on_message(event)
    except Exception:  # noqa: BLE001 — not acknowledged: the sender keeps it
        log.exception("Friend Houses: storing a message failed")
    msg_id = _msg_id_of(event)
    if msg_id:
        await _answer_listener(f"{'stored' if stored else 'refused'} {msg_id}")


#: How long one answer to the listener may take to write (review D4).
PIPE_WRITE_SEC = 5.0
#: How long the house lets an away BYE travel to the phone before Tor takes
#: hs-away down (:func:`_away_off_first`).
AWAY_BYE_FLUSH_SEC = 2.5


async def _restart_for_readds(readds: list[tuple[bytes, float, float | None]]) -> bool:
    """Where the client Tor would get a SIGHUP to read its changed files (a
    new friend's key): for a friend just added whose house onion this
    client dialled before the add and since it last started, restart it
    instead, which reads them too and looks the friend up afresh
    (READD-RESTART.md; retest 10 item 4). Through every automatic restart's
    checks and caps. False: the caller's SIGHUP, exactly as before. Under
    ``_LOCK``, the key files already written."""
    from domovoi.friend_houses import back_lookup

    for key, set_at, began in readds:
        try:
            if await back_lookup.restart_for_readd(key, set_at, began):
                return True
        except Exception as e:  # noqa: BLE001 - any error deciding is a "no": the SIGHUP runs (Security)
            log.warning("Friend Houses: couldn't decide on restarting the private connection for a friend "
                        "added again (%s); reloading it instead", type(e).__name__)
    return False


async def _away_off_first(before: Any, w: Any) -> bool:
    """hs-away is going (away chat off, the last phone gone, "never"): the
    away listener is told to check its phones now, so every open phone hears
    BYE away_off (or revoked) and says so, and the BYE gets
    :data:`AWAY_BYE_FLUSH_SEC` to reach it before the reload or the stop
    takes the onion down. Before, Tor dropped the connection first and the
    phone kept trying, showing "Connecting to your house" (retest 8, S4).
    phones.json is written first (the stop path doesn't otherwise). Only the
    Tor step waits; the listener refuses the phones throughout. Returns
    whether it waited."""
    if before is None or not getattr(before, "away_onion", False) or w.away_onion:
        return False
    began = time.monotonic()
    try:
        await write_phones_now()
        if time.monotonic() - began > 1.0:   # where a slow away-off spends its time (Security)
            log.info("away chat: writing the phone list took %.1f s", time.monotonic() - began)
    except Exception as e:  # noqa: BLE001 - the listener's own 2 s check still runs
        log.warning("away chat: the phone list couldn't be written before taking it down (%s)",
                    type(e).__name__)
    # The whole step is bounded: a listener that is dead, hung or slow never
    # holds the reload or the stop past AWAY_BYE_FLUSH_SEC (Security).
    # Nothing here may keep the stop or the reload from happening (Security,
    # read of 293efbea0): any failure ends the step and Tor goes ahead.
    started = time.monotonic()
    try:
        told = await asyncio.wait_for(send_listener_line("away-check"), AWAY_BYE_FLUSH_SEC)
        if not told:
            return False
        await asyncio.sleep(max(0.0, AWAY_BYE_FLUSH_SEC - (time.monotonic() - started)))
    except asyncio.TimeoutError:
        return True
    except Exception as e:  # noqa: BLE001 - the house's off switch never fails on this step
        log.warning("away chat: telling the listener before taking it down failed (%s); going ahead",
                    type(e).__name__)
        return False
    return True


async def send_listener_line(line: str) -> bool:
    """One longer line to the listener's stdin (away chat's answers: an
    ASCII JSON line, ``domovoi.away.bridge``), with the same deadline as
    :func:`_answer_listener`. False when there is no listener to tell."""
    proc = _LISTENER["proc"]
    if proc is None or proc.stdin is None or proc.returncode is not None:
        return False
    try:
        proc.stdin.write((line + chr(10)).encode("ascii"))
        await asyncio.wait_for(proc.stdin.drain(), PIPE_WRITE_SEC)
    except (ConnectionError, RuntimeError, asyncio.TimeoutError):
        return False
    return True


async def _answer_listener(line: str) -> None:
    """One ASCII line to the listener's stdin, with a deadline: a listener
    that stops reading can't hold a core task for ever."""
    proc = _LISTENER["proc"]
    if proc is None or proc.stdin is None or proc.returncode is not None:
        return
    try:
        proc.stdin.write((line[:80] + chr(10)).encode("ascii"))
        await asyncio.wait_for(proc.stdin.drain(), PIPE_WRITE_SEC)
    except (ConnectionError, RuntimeError, asyncio.TimeoutError):
        pass


async def _away_pin(event: dict) -> None:
    """A phone completed DAC2, or said a DAC2 app version on DAC1: pin it
    (only for the Noise key it is enrolled with now) and tell the listener."""
    import re

    from domovoi.away import store as away_store
    from domovoi.db.session import session_scope

    device, noise = str(event.get("device", "")), str(event.get("noise", ""))
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", device) or not re.fullmatch(r"[0-9a-f]{64}", noise):
        return
    async with session_scope() as s:
        changed = await away_store.pin_phone(s, device, bytes.fromhex(noise))
    if changed:
        how = event.get("how")
        log.info("away chat: a phone now uses the hybrid protocol (%s)", how if how in ("dac2", "version") else "?")
        listener_files_soon()


async def _away_link(event: dict) -> None:
    """A phone completed an away connection: record its protocol (only for
    the Noise key it is enrolled with now)."""
    import re

    from domovoi.away import store as away_store
    from domovoi.db.session import session_scope

    device, noise, dac2 = str(event.get("device", "")), str(event.get("noise", "")), event.get("dac2")
    if (not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", device) or not re.fullmatch(r"[0-9a-f]{64}", noise)
            or dac2 not in ("0", "1")):
        return
    async with session_scope() as s:
        await away_store.record_link(s, device, bytes.fromhex(noise), dac2 == "1")


async def _request_event(event: dict) -> None:
    """A friend request from the listener, once its pairing (2: DFP2, 3: DFP3)
    is the version of the friend file it came on: the listener picks the
    pairing from the file it was last given, and a file it read wrongly
    (a database error while it was written) must not let a request in on
    the other pairing (R8M-HANDSHAKES-6)."""
    from domovoi.db.session import session_scope
    from domovoi.friend_houses import friending, store

    pairing = event.get("pairing")
    if pairing is not None:
        try:
            async with session_scope() as s:
                row = await store.invite(s, str(event.get("invite", "")))
        except Exception as e:  # noqa: BLE001 — a request that can't be checked is dropped
            log.warning("Friend Houses: a friend request couldn't be checked (%s); dropped", type(e).__name__)
            return
        if row is not None and str(row["version"]) != str(pairing):
            log.warning("Friend Houses: a friend request came in on another pairing than its friend "
                        "file's; dropped")
            return
    await friending.on_event(event)


def _on_pq_event(event: dict) -> None:
    """The listener's hybrid events: its start-up check, a friend to pin
    (a DFH2 handshake, or CAPS 4 inside DFH1), and a pinned friend refused
    on DFH1 (it went back). Checked again here."""
    from domovoi.friend_houses import hybrid

    kind = event.get("event")
    if kind == "pqcheck":
        ok = event.get("ok") == "1"
        if not ok:
            log.warning("Friend Houses: the listener can't do ML-KEM; this house stays classical")
        _listener_checked(ok)
        return
    try:
        house = bytes.fromhex(str(event.get("house", "")))
    except ValueError:
        return
    if len(house) != 32:
        return
    if kind == "pq_pin":
        how = event.get("how")
        if how in ("dfh2", "caps"):
            _event(hybrid.pin(house, str(how)), "friend-houses-pq-pin")
    elif kind == "pq_refused":
        _event(hybrid.went_back(house), "friend-houses-pq-refused")


def _on_caps(event: dict) -> None:
    """A friend's CAPS (the listener parsed it; checked again here)."""
    from domovoi.friend_houses import envelope as fe
    from domovoi.friend_houses import plugin_wire

    try:
        house = bytes.fromhex(str(event.get("house", "")))
        epoch = bytes.fromhex(str(event.get("epoch", "")))
        proto = int(str(event.get("proto", "")))
        raw = str(event.get("apps", ""))
        slugs = tuple(raw.split(",")) if raw else ()
    except ValueError:
        return
    if (len(house) != 32 or len(epoch) != fid.EPOCH_BYTES or not fs.PROTO <= proto <= 0xFFFF
            or len(slugs) > plugin_wire.MAX_SLUGS or not all(fe.valid_slug(s) for s in slugs)
            or list(slugs) != sorted(set(slugs))):
        log.warning("Friend Houses: a CAPS event failed its checks and was dropped")
        return
    plugin_wire.KNOWN.caps(house, plugin_wire.Caps(proto, slugs), epoch)
    from domovoi.friend_houses import plugin_mail

    plugin_mail.on_caps_event(house, proto, slugs, epoch)  # persisted: peer_proto, peer_caps (L8)
    if proto >= fs.PROTO_DIRECT:
        from domovoi.friend_houses import direct_service

        direct_service.on_peer_caps(house, proto)  # tell them ours, when fast transfer is on here


def _msg_id_of(event: dict) -> str | None:
    try:
        raw = bytes.fromhex(str(event.get("envelope", "")))
        return raw[66:82].hex() if len(raw) >= 82 else None
    except ValueError:
        return None


def spawn(coro, name: str) -> asyncio.Task:
    from domovoi.friend_houses import store

    task = asyncio.get_running_loop().create_task(store.quiet_if_gone(coro), name=name)
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)
    return task


# At most this many listener events are handled at once. Each opens its own
# database connection (NullPool), so a flood from one house mustn't use up
# Postgres for the whole core (audit R6 FH-3). One over the limit is
# dropped: a message or an accept isn't acknowledged and is sent again, a
# request is retried by the other house, presence is seen next time.
EVENT_TASKS_MAX = 24
_EVENT_NAMES = ("friend-houses-presence", "friend-houses-event", "friend-houses-message",
                "friend-houses-flush")


def _event(coro, name: str) -> None:
    busy = sum(1 for t in _PENDING if not t.done() and t.get_name() in _EVENT_NAMES)
    if busy >= EVENT_TASKS_MAX:
        coro.close()
        log.warning("Friend Houses: %d events already running; dropped a %s", busy, name)
        return
    spawn(coro, name)


# ─── retries: unsent requests and accepts ─────────────────────────────────

RETRY_EVERY_SEC = 300.0
_RETRY: dict[str, Any] = {"task": None}


def schedule_deliveries() -> None:
    """Try pending requests and accepts now (after a reconcile), in the
    background."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    from domovoi.friend_houses import friending

    spawn(_after_reconcile(friending.deliver_pending), "friend-houses-deliver")


# The longest one stage of the retry loop may run. Each stage bounds its
# own steps too; this keeps any one of them from holding up the others.
STAGE_DEADLINE_SEC = 600.0


async def _after_reconcile(fn) -> None:
    async with _LOCK:  # wait for a reconcile in flight: the onion must exist
        pass
    try:
        await asyncio.wait_for(fn(), STAGE_DEADLINE_SEC)
    except asyncio.TimeoutError:
        log.warning("Friend Houses: %s took too long; next round",
                    getattr(fn, "__name__", "a retry stage"))
    except Exception:  # noqa: BLE001 — retried on the next pass
        log.exception("Friend Houses: delivering pending requests failed")


async def _after_reconcile_then(fn) -> None:
    await asyncio.sleep(5)  # let the listener settle first
    await _after_reconcile(fn)


TOR_RESTART_EVERY_SEC = 30 * 60
_TOR_RESTARTED = {"at": -1e9}


async def _tor_watch() -> None:
    """Every call has timed out for ten minutes and none got through: this
    house's Tor client is stuck (Testing r18: ~20 minutes, fixed by a core
    restart). Restart it, at most every half hour, through the one guarded
    restart (back_lookup.restart_client: under the reconcile lock, only
    while Tor is meant to run, within the house's daily cap; Security's
    delta read of 7e8b0f18d)."""
    from domovoi.friend_houses import back_lookup
    from domovoi.friend_houses import connect as fc

    if not fc.tor_looks_stuck() or time.monotonic() - _TOR_RESTARTED["at"] < TOR_RESTART_EVERY_SEC:
        return
    await back_lookup.restart_client(
        gap=TOR_RESTART_EVERY_SEC, why="every call to a friend house timed out for 10 minutes")


#: Notices waiting for a word are checked against their 24 hours this
#: often (Testing r21: at the 5-minute retry pass a row outlived its cutoff
#: by up to 5 minutes; the listener refuses the house at the cutoff itself).
WORD_WAIT_SWEEP_SEC = 30.0


async def _word_wait_loop() -> None:
    from domovoi.friend_houses import goodbye

    while True:
        await asyncio.sleep(WORD_WAIT_SWEEP_SEC)
        try:
            await goodbye.end_waits()
            # Notices due now: a first try that timed out on a fresh
            # friendship goes again at +30 s and +90 s, not at the next
            # 5-minute pass (Testing r23: 143-215 s).
            await goodbye.deliver()
        except Exception:  # noqa: BLE001 — next pass
            log.exception("Friend Houses: removal notices' pass failed")


def _recheck_unknown_key() -> None:
    """While this house's key state couldn't be read ("unknown", R8-PQ-5),
    a reconcile every pass reads it again (_hybrid_start): one failed read
    at start no longer lasts until a restart."""
    from domovoi.friend_houses import hybrid

    if hybrid._HOUSE["key_problem"] == "unknown":
        schedule_reconcile("the key state couldn't be read; reading it again")


async def _retry_loop() -> None:
    from domovoi.friend_houses import friending, messages, presence
    from domovoi.handlers import friend_houses as voice

    # The friend names the voice patterns know ("ask the Smiths …"), read
    # once at start; a turn reads them again when they're a minute old.
    await _after_reconcile(voice.refresh_names)
    from domovoi.friend_houses import goodbye

    await _after_reconcile(goodbye.try_all_again)
    while True:
        await asyncio.sleep(RETRY_EVERY_SEC)
        _recheck_unknown_key()
        await _after_reconcile(friending.deliver_pending)
        await _after_reconcile(messages.flush_all)
        # Removal notices still on their way (goodbye.py), for up to a week.
        from domovoi.friend_houses import goodbye

        await _after_reconcile(goodbye.deliver)
        await _tor_watch()
        # Presence: ping friends not heard from in 10 minutes, and tell any
        # still waiting for this house's new address (after a block).
        await _after_reconcile(presence.check_all)
        await _after_reconcile(friending.announce_held)
        # Friends being moved to another hidden address (shard_move.py): a
        # few more start, the quiet ones are nudged to call in, and a move
        # past its time bound ends. Never part of start-up.
        from domovoi.friend_houses import shard_move

        await _after_reconcile(shard_move.step)


#: Shares are looked at every this many shared-list passes (30 s).
SHARES_EVERY_PASSES = 6


async def _shared_lists_loop() -> None:
    """Shared lists (F4): every few seconds, send what changed in a shared
    list here. A cheap query while nothing is shared."""
    from domovoi.friend_houses import shared_lists

    from domovoi.friend_houses import shares

    passes = 0
    try:
        await shares.startup_clean()
    except Exception:  # noqa: BLE001 — staging is cleaned again as shares end
        log.exception("Friend Houses: cleaning share staging failed")
    while True:
        await asyncio.sleep(shared_lists.SYNC_EVERY_SEC)
        try:
            if await shared_lists.any_active():
                await shared_lists.sync_local()
        except Exception:  # noqa: BLE001 — tried again on the next pass
            log.exception("Friend Houses: checking shared lists failed")
        passes += 1
        if passes % SHARES_EVERY_PASSES == 0:
            # Photos between friend houses (1.6.0): expiry, album changes,
            # preparing and moving.
            try:
                await shares.tick()
            except Exception:  # noqa: BLE001 — tried again on the next pass
                log.exception("Friend Houses: checking shares failed")


def _start_retries() -> None:
    loop = asyncio.get_running_loop()
    task = _RETRY["task"]
    if task is None or task.done():
        _RETRY["task"] = loop.create_task(_retry_loop(), name="friend-houses-retry")
    lists_task = _RETRY.get("lists")
    if lists_task is None or lists_task.done():
        _RETRY["lists"] = loop.create_task(_shared_lists_loop(), name="friend-houses-shared-lists")
    words = _RETRY.get("words")
    if words is None or words.done():
        _RETRY["words"] = loop.create_task(_word_wait_loop(), name="friend-houses-word-wait")


def _stop_retries() -> None:
    for key in ("task", "lists", "words"):
        task = _RETRY.get(key)
        if task is not None and not task.done():
            task.cancel()
        _RETRY[key] = None
    # The plugin mail senders stop too, and each closes its own held
    # connection (row 8 of the slice-4 re-check: nothing else would).
    from domovoi.friend_houses import plugin_sender

    plugin_sender.stop_all()


def _stop_away_relays() -> None:
    """Away chat's relays end with the listener process they answer."""
    from domovoi.away import bridge

    bridge.stop_all()


#: How long a listener gets to stop after its pipe closes, before SIGTERM.
LISTENER_PIPE_STOP_SEC = 3.0


async def _stop_listener() -> None:
    _LISTENER["stopping"] = True
    _stop_away_relays()
    proc = _LISTENER["proc"]
    if proc is not None and proc.returncode is None:
        # The listener stops when its pipe from core closes (it says its
        # BYEs and exits): that first. A SIGTERM alone waited out Docker's
        # 10 s every time, since the listener is PID 1 in its container and
        # PID 1 ignores SIGTERM without a handler, and Tor stayed up
        # meanwhile, "never" included (Security, retest 8 and 9).
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except Exception:  # noqa: BLE001 - the signals below still stop it
                pass
        try:
            await asyncio.wait_for(proc.wait(), LISTENER_PIPE_STOP_SEC)
        except asyncio.TimeoutError:
            proc.terminate()  # the docker CLI passes it on to the container
            try:
                await asyncio.wait_for(proc.wait(), 10)
            except asyncio.TimeoutError:
                proc.kill()
                await _remove_listener_container()
    task = _LISTENER["task"]
    if task is not None:
        try:
            await asyncio.wait_for(task, 15)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            task.cancel()
        except Exception:  # its error must never stop "off" from working (R6 FH-2)
            log.exception("Friend Houses: the listener task had failed")
    _LISTENER.update(proc=None, task=None, problem=None)


async def _remove_listener_container() -> None:
    """Best effort: a docker CLI killed hard can leave its container
    running (the next start removes it too)."""
    from domovoi.friend_houses import listener_runtime as lrt

    try:
        await lrt.remove()
    except Exception as e:  # noqa: BLE001 — "off" must keep working
        log.warning("Friend Houses: the listener's container wasn't removed: %s", e)


async def shutdown() -> None:
    """Core teardown: stop the listener. The Tor container keeps running so
    a core restart doesn't take the house offline; boot reconciles it."""
    _stop_retries()
    _stop_away_watch()
    from domovoi.friend_houses import direct_service

    try:
        await direct_service.shutdown()  # the helper removes its router mapping as it stops
    except Exception:  # noqa: BLE001 — the listener still stops
        log.exception("Friend Houses: stopping fast transfer failed")
    from domovoi.away import bridge

    bridge.stop_all()
    from domovoi.friend_houses import plugin_mail

    try:
        await plugin_mail.shutdown()  # clean: in-flight rows go back uncharged (H1)
    except Exception:  # noqa: BLE001 — the listener still stops
        log.exception("Friend Houses: stopping plugin mail failed")
    await _stop_listener()
