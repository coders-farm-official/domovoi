"""Dial a friend house: SOCKS5 to the local Tor daemon, then the handshake.

Friend Houses ("serverless messaging and friend system between households")
never opens a network port of its own. Outbound, core speaks SOCKS5 to the
Tor daemon over a unix socket in the folder they share
(:mod:`domovoi.friend_houses.tor_config`). The SOCKS port is not a TCP port,
so no other program on the box or the network can use the daemon as a
proxy around the internet answer (threat-model finding 26).

Only the CONNECT command to a ``.onion`` name on port 80 is ever sent: this
is not a general-purpose proxy client.
"""

from __future__ import annotations

import asyncio
import secrets
import struct
import sys
import time
from typing import Any
from pathlib import Path

from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import session as fs

CONNECT_TIMEOUT_SEC = 180.0  # spike S1: a cold onion connect can take minutes

# RFC 1928 reply codes, plus Tor's onion-service extensions (prop 304).
_SOCKS_REPLIES = {
    1: "general failure", 2: "not allowed", 3: "network unreachable",
    4: "host unreachable", 5: "connection refused", 6: "timed out",
    7: "command not supported", 8: "address type not supported",
    0xF0: "onion descriptor not found", 0xF1: "onion descriptor invalid",
    0xF2: "onion introduction failed", 0xF3: "onion rendezvous failed",
    0xF4: "onion client authorization missing",
    0xF5: "onion client authorization wrong", 0xF6: "onion address invalid",
    0xF7: "onion introduction timed out",
}


class Unreachable(Exception):
    """The friend house couldn't be reached right now. Plain words for the
    log; the outbox simply tries again later. ``code``: Tor's SOCKS reply,
    when it was Tor's answer."""

    def __init__(self, words: str, code: int | None = None) -> None:
        super().__init__(words)
        self.code = code


class Shut(Unreachable):
    """Their onion's descriptor was fetched and our key no longer opens it
    (0xF5, "client authorization wrong"): they took our way in away."""


class Gone(Unreachable):
    """No descriptor for their onion (0xF0): switched off for hours, moved,
    or gone. It says something only while this house's Tor is shown to work
    (:func:`reaches_own_onion`, :func:`reached_other`)."""


#: Tor's replies that say something about the other house. Everything else
#: says nothing: "general failure", "host unreachable" (also a lookup Tor
#: declines to repeat), "introduction failed" (a house just switched off),
#: time-outs (also a house of ours with no network) and 0xF4, "client
#: authorization missing" (no key held HERE).
_ABOUT_THEM = {0xF0: Gone, 0xF5: Shut}

#: House key -> when a call to it last got through (monotonic).
_REACHED: dict[bytes, float] = {}


#: Tor's replies that come only after it could read their descriptor with
#: our key: introduction failed, rendezvous failed, introduction timed out.
#: Their house is there (or was, hours ago) and still lets this one look.
STILL_THERE = frozenset({0xF2, 0xF3, 0xF7})


def reached_since(house_key: bytes, since: float) -> bool:
    """Whether a stream to their house opened at or after ``since``
    (monotonic), whatever became of it."""
    at = _REACHED.get(house_key)
    return at is not None and at >= since


def reached_other(house_key: bytes, *, within: float) -> bool:
    """Whether a call to any OTHER house got through in the last ``within``
    seconds."""
    now = time.monotonic()
    return any(key != house_key and now - at < within for key, at in _REACHED.items())


async def reaches_own_onion(socks_path: Path, onion: str) -> bool:
    """Proof that this house's Tor can look onions up: it reaches one of its
    own, as far as being told it holds no key for it (0xF4), or through."""
    try:
        _, writer = await open_stream(socks_path, onion=onion, timeout=60.0, own_cut=True)
    except Unreachable as exc:
        return exc.code == 0xF4
    writer.close()
    return True


# ─── Tor's own health, as the calls see it ────────────────────────────────
#
# Testing r18: for about 20 minutes every call between two houses "timed
# out" while Tor logged its circuits abandoned at the first hop; restarting
# the cores (which restarted Tor) fixed it. An offline friend answers
# quickly ("onion descriptor not found"); only the time-outs count here: a
# stretch of nothing but time-outs, with no call getting through, means
# this house's Tor client is stuck, and the service restarts it
# (service._tor_watch).

#: SOCKS answers (and our own wait) that mean "Tor couldn't build the way".
TOR_TIMEOUTS = frozenset({"timed out", "onion introduction timed out", "general failure",
                          "timed out reaching the friend house", "timed out reaching the other house"})
#: A dial cut short by a caller's own per-try limit (``own_cut=True`` and
#: a wait under :data:`CONNECT_TIMEOUT_SEC`: friending.DIAL_TRY_SEC, for a
#: request's dial to a pairing address only; open_session has no such cut,
#: so back_lookup's watch on a friend's house onion is never cut short).
#: Not one of Tor's answers and not a full wait, so it never counts toward
#: "Tor looks stuck" (nor back_lookup's failures): a slow but working Tor
#: cut at 45 s must not get its client restarted. Every other caller's
#: time-out (direct_service's 90 s, plugin_sender's) counts as before.
CUT_SHORT = "no answer from the other house yet"
TOR_STUCK_AFTER_SEC = 10 * 60
TOR_STUCK_FAILURES = 4
_TOR: dict[str, float | int | None] = {"since": None, "failures": 0}


def tor_ok() -> None:
    """A call got through Tor."""
    _TOR.update(since=None, failures=0)


def tor_failed(why: str, *, now: float | None = None) -> None:
    """A call failed; only Tor's time-outs count."""
    if why not in TOR_TIMEOUTS:
        return
    now = time.monotonic() if now is None else now
    if _TOR["since"] is None:
        _TOR["since"] = now
    _TOR["failures"] = int(_TOR["failures"] or 0) + 1


def _timed_out(onion: str, cut: bool, why: str) -> Unreachable:
    """Our own wait ran out: a new circuit for the next try. A caller's own
    per-try cut (``cut``) is not one of Tor's time-outs; any other is."""
    fresh_route(onion)
    if cut:
        return Unreachable(CUT_SHORT)
    tor_failed(why)
    return Unreachable(why)


def tor_looks_stuck(*, now: float | None = None) -> bool:
    """Nothing but time-outs for :data:`TOR_STUCK_AFTER_SEC`, at least
    :data:`TOR_STUCK_FAILURES` of them, and no call through since."""
    now = time.monotonic() if now is None else now
    since = _TOR["since"]
    return since is not None and int(_TOR["failures"] or 0) >= TOR_STUCK_FAILURES and \
        now - float(since) >= TOR_STUCK_AFTER_SEC


async def _readexactly(reader: asyncio.StreamReader, n: int) -> bytes:
    try:
        return await reader.readexactly(n)
    except asyncio.IncompleteReadError as exc:
        raise Unreachable("the Tor daemon closed the connection") from exc


# Tor isolation per friend onion (Testing, the reload test, 2026-12-12):
# Tor reuses an open rendezvous circuit for every new stream to the same
# onion with the same SOCKS isolation, and after the other house's Tor
# reloads that circuit can hang (120 s and more) while a new one works in
# seconds. So each onion's streams carry a SOCKS username (Tor isolates by it:
# IsolateSOCKSAuth is on by default), and a failure switches that onion to a
# new one, so the next try builds a fresh circuit instead of waiting on the
# stuck one. Normal sends keep reusing the open circuit (fast).
_ISOLATION: dict[str, str] = {}


def isolation_for(onion: str) -> str:
    """This onion's current SOCKS isolation token (made on first use)."""
    key = onion.lower()
    token = _ISOLATION.get(key)
    if token is None:
        token = _ISOLATION[key] = secrets.token_hex(8)
    return token


def fresh_route(onion: str) -> None:
    """Something failed reaching ``onion``: its next stream gets a new Tor
    circuit (a new isolation token), never the one that may be stuck."""
    _ISOLATION[onion.lower()] = secrets.token_hex(8)


async def socks_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                        onion: str, port: int = 80, *, isolation: str | None = None) -> None:
    """Ask the daemon, over an open stream, for a stream to ``onion:port``.
    ``isolation``: a SOCKS username (RFC 1929) Tor isolates circuits by;
    None: no authentication (one shared isolation)."""
    if fid.parse_onion(onion) is None:
        raise ValueError("not a v3 onion address")
    host = onion.lower().encode("ascii")
    if isolation is None:
        writer.write(b"\x05\x01\x00")  # version 5, one method: no authentication
        await writer.drain()
        if await _readexactly(reader, 2) != b"\x05\x00":
            raise Unreachable("the Tor daemon refused the SOCKS greeting")
    else:
        user = isolation.encode("ascii")[:255]
        writer.write(b"\x05\x01\x02")  # version 5, one method: username/password
        await writer.drain()
        if await _readexactly(reader, 2) != b"\x05\x02":
            raise Unreachable("the Tor daemon refused the SOCKS greeting")
        writer.write(b"\x01" + bytes([len(user)]) + user + b"\x01x")  # Tor takes any password
        await writer.drain()
        if (await _readexactly(reader, 2))[1] != 0:
            raise Unreachable("the Tor daemon refused the SOCKS greeting")
    writer.write(b"\x05\x01\x00\x03" + bytes([len(host)]) + host + struct.pack(">H", port))
    await writer.drain()
    head = await _readexactly(reader, 4)
    if head[0] != 5:
        raise Unreachable("the Tor daemon answered something other than SOCKS5")
    if head[1] != 0:
        words = _SOCKS_REPLIES.get(head[1], f"SOCKS error {head[1]}")
        raise _ABOUT_THEM.get(head[1], Unreachable)(words, head[1])
    atyp = head[3]
    if atyp == 1:
        await _readexactly(reader, 4 + 2)
    elif atyp == 4:
        await _readexactly(reader, 16 + 2)
    elif atyp == 3:
        size = (await _readexactly(reader, 1))[0]
        await _readexactly(reader, size + 2)
    else:
        raise Unreachable("the Tor daemon answered an unknown address type")


async def open_stream(socks_path: Path, *, onion: str, timeout: float = CONNECT_TIMEOUT_SEC,
                      own_cut: bool = False) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A raw stream to ``onion:80`` through the local Tor daemon (the
    pairing exchange runs its own handshake on it)."""
    if sys.platform == "win32":  # pragma: no cover — the daemon runs on Linux
        raise Unreachable("Friend Houses runs on the Linux side of the server")

    async def _dial() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            reader, writer = await asyncio.open_unix_connection(str(socks_path))
        except OSError as exc:
            raise Unreachable("the Tor daemon isn't running") from exc
        try:
            await socks_connect(reader, writer, onion, isolation=isolation_for(onion))
        except BaseException:
            writer.close()
            raise
        return reader, writer

    try:
        out = await asyncio.wait_for(_dial(), timeout)
    except asyncio.TimeoutError as exc:
        raise _timed_out(onion, own_cut and timeout < CONNECT_TIMEOUT_SEC,
                         "timed out reaching the other house") from exc
    except Unreachable as exc:
        fresh_route(onion)
        tor_failed(str(exc))
        raise
    tor_ok()
    return out


async def _plan(house_key: bytes):
    from domovoi.friend_houses import hybrid

    return await hybrid.dial_plan(house_key)


async def _gate_caps(friend: fs.Friend) -> bytes:
    """The CAPS the DFH1 fallback's check carries: the same apps this house
    would announce to that friend anyway (none unless an admin turned
    "Apps with this friend" on), so the friend's record of them stays right."""
    from domovoi.db.session import session_scope
    from domovoi.friend_houses import plugin_mail, plugin_wire

    slugs: list[str] = []
    try:
        async with session_scope() as s:
            row = await plugin_mail.friend_row(s, house=friend.house_key)
            if row is not None and row["apps_on"]:
                slugs = list(await plugin_mail.caps_slugs(s, row))
    except Exception:  # noqa: BLE001 — no apps said is safe; the 3-hour refresh corrects it
        slugs = []
    return plugin_wire.encode_caps(slugs)


async def _hybrid_hello(me: fs.Hello) -> fs.Hello | None:
    """The DFH2 hello on the same address as ``me``, the classical hello the
    same dial would use (so the two never name different shards)."""
    from domovoi.friend_houses import service

    return await service.hello_pq_matching(me)


async def _pinned(house_key: bytes, how: str) -> None:
    from domovoi.friend_houses import hybrid

    await hybrid.pin(house_key, how)


async def _fell_back(house_key: bytes) -> None:
    from domovoi.friend_houses import hybrid

    await hybrid.spoke_dfh1(house_key)


#: Seams the tests replace (loopback houses have no database or service).
PLAN = _plan
GATE_CAPS = _gate_caps
HYBRID_HELLO = _hybrid_hello
PINNED = _pinned
FELL_BACK = _fell_back


async def open_session(
    socks_path: Path,
    *,
    onion: str,
    keys: fid.HouseKeys,
    me: fs.Hello,
    friend: fs.Friend,
    timeout: float = CONNECT_TIMEOUT_SEC,
    plan: Any = None,
) -> fs.Session:
    """A session with a friend house, through the local Tor daemon.
    ``plan``: how to call when the house is no longer a friend here (a
    removal notice, goodbye.py); otherwise read from its friend row."""
    if sys.platform == "win32":  # pragma: no cover — the daemon runs on Linux
        raise Unreachable("Friend Houses runs on the Linux side of the server")

    from domovoi.friend_houses import back_lookup

    began = time.monotonic()
    # After a friend's "I'm back", a SOCKS request Tor leaves unanswered for
    # 45 s is reported early (back_lookup.DialWatch); Tor's own answer ends
    # the watch, whichever it is.
    watch = back_lookup.DialWatch(friend.house_key, began)

    async def _connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        # Any connect to a house onion, whatever it ends in, may fetch its
        # descriptor: a record for a re-add (READD-RESTART.md). Taken here,
        # not when the dial begins, so a dial refused before connecting (a
        # v2-only friend while this house can't speak DFH2) leaves none.
        # Starts nothing.
        back_lookup.note_dial(friend.house_key, time.monotonic())
        try:
            reader, writer = await asyncio.open_unix_connection(str(socks_path))
        except OSError as exc:
            raise Unreachable("the Tor daemon isn't running") from exc
        watch.arm()   # the clock starts with the request itself
        try:
            await socks_connect(reader, writer, onion, isolation=isolation_for(onion))
        except BaseException:
            writer.close()
            raise
        finally:
            watch.answered()
        return reader, writer

    async def _counted() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            stream = await _connect()
        except Unreachable as exc:
            tor_failed(str(exc))
            raise
        tor_ok()
        _REACHED[friend.house_key] = time.monotonic()
        return stream

    try:
        sess = await asyncio.wait_for(dial(_counted, keys=keys, me=me, friend=friend, plan=plan), timeout)
        sess.dialled_onion = fid.parse_onion(onion)
        back_lookup.dial_ok(friend.house_key)
        return sess
    except asyncio.TimeoutError as exc:
        raise _timed_out(onion, False, "timed out reaching the friend house") from exc
    except Unreachable as exc:
        fresh_route(onion)
        # Tor won't look this onion up: after a friend's "I'm back", the
        # client Tor may be restarted once (back_lookup.py).
        back_lookup.dial_failed(friend.house_key, began, str(exc))
        raise
    except Exception:
        fresh_route(onion)  # a refusal or a broken handshake: try a new circuit next time
        raise
    finally:
        watch.close()   # a dial that ended before Tor answered leaves no timer behind


def _why_not_dfh1() -> str:
    """The refusal of a DFH1 call to a v2-only friend, saying which case this
    is: a house settled as unable to speak DFH2, or one not ready yet."""
    from domovoi.friend_houses import hybrid

    if hybrid.house_unable():
        return "this house can't speak DFH2 (its check failed or its key is missing); not calling a friend on DFH1 that would be refused"
    return "this house isn't ready for DFH2 yet; not calling a friend on DFH1 that would be refused"


def _v2_only(friend: fs.Friend) -> bool:
    """A friend this house takes only on a v2 statement (it showed one, and
    no admin allowance lets DFH1 through): a DFH1 call to it is answered with
    a v1 statement, which session._check_peer refuses, so it is never made."""
    return bool(friend.v2_seen) and not friend.classical_ok


async def dial(connect, *, keys: fid.HouseKeys, me: fs.Hello, friend: fs.Friend, plan: Any = None) -> fs.Session:
    """The calling rules of PQ-HYBRID 5.2 over ``connect()`` (a fresh
    stream each time it is called):

    * a house that doesn't speak DFH2 itself calls with DFH1, as before;
    * a friend pinned to DFH2 is called with DFH2 only (with an admin's
      allowance for it: DFH1 after a close before message 2);
    * any other friend: DFH2 first, and only a close before message 2 falls
      back to DFH1 (remembered for a day). Every DFH1 call an upgraded
      house makes then sends CAPS 4 and a PING and nothing else until the
      PONG (:func:`fs.caps_gate`), except to a friend recorded as older
      than 1.5.0 before this house upgraded.
    """
    if plan is None:
        plan = await PLAN(friend.house_key)
    if plan is not None:
        friend = plan.friend
    fell_back = False
    me_v2 = await HYBRID_HELLO(me) if plan is not None and plan.hybrid_first else None
    if plan is not None and plan.hybrid_first and me_v2 is not None:
        reader, writer = await connect()
        try:
            sess = await fs.initiate(reader, writer, keys=keys, me=me_v2, friend=friend, hybrid=True)
        except fs.ClosedBeforeAnswer:
            writer.close()
            if not plan.fallback or _v2_only(friend):
                raise
            # Remembered only once the friend has shown it is older (below):
            # a close can be the network's, or an upgraded friend's busy
            # slots (R8M-HANDSHAKES-3).
            fell_back = True
        except BaseException:
            writer.close()
            raise
        else:
            sess.no_legacy = True
            await PINNED(friend.house_key, "dfh2")
            return sess
    if plan is not None and plan.hybrid_first and me_v2 is None and friend.pq_pinned and not plan.gate:
        # R8-PQ-2: our own DFH2 hello isn't written yet (a start or a listener
        # restart). A pinned friend is never called classically and ungated:
        # this is a failed call, tried again later.
        raise fs.SessionRefused("this house isn't ready for DFH2 yet; not calling a pinned friend classically")
    if _v2_only(friend):
        # Never a classical connection to a friend that showed a v2 statement
        # (no admin allowance), whatever the plan and this house's readiness
        # (Security on 874178eda): its answer can only end in _check_peer's
        # "an older statement from a friend that showed a newer one", and a
        # friend that pinned this house would mark it "went back". Retest 12:
        # just after this house's listener (re)started (a first friend adds
        # this house's own address) it isn't ready until the new listener
        # reports its check, and the plan is a classical one. A failed call
        # now, with no connect; the deliveries go again as soon as this house
        # speaks DFH2 (service._pq_changed).
        raise fs.SessionRefused(_why_not_dfh1())
    reader, writer = await connect()
    try:
        sess = await fs.initiate(reader, writer, keys=keys, me=me, friend=friend)
        if plan is not None and plan.gate:
            await fs.caps_gate(sess, await GATE_CAPS(friend))
        if fell_back:
            await FELL_BACK(friend.house_key)  # the friend answered DFH1 and its CAPS is below 4
    except BaseException:
        writer.close()
        raise
    return sess
