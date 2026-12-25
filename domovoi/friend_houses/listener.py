"""The inbound side of Friend Houses, in a process of its own.

Friend Houses ("serverless messaging and friend system between households")
receives connections from other houses through the Tor daemon, which hands
each one to a unix socket. Whatever arrives there came from the internet,
from a house this one only partly trusts, and every Domovoi runs the same
code: a defect here could spread from house to house along friendships
(threat-model finding 2). So the code that reads those bytes doesn't run in
the core process:

* it runs in a container of its own (:mod:`domovoi.friend_houses.listener_runtime`):
  no network at all, a read-only root, no capabilities, and only this
  house's keys and three small files core writes (the current friend list,
  its own hello, the open friend files) mounted read-only, plus the folder
  its unix sockets live in (audit R6 FH-12). Core starts and watches it
  (:mod:`domovoi.friend_houses.service`) and talks to it over stdin and
  stdout; when stdin closes (core went away) it stops;
* it has **no database access and no network**: it answers on unix
  sockets only;
* it refuses in the cheapest order: size, then the Noise handshake, then
  "is this a current friend (or an open invite)?", then a fixed-schema
  parse;
* it hands core only what survived, one JSON line per event on stdout.
  Core checks each event again before acting on it (an invite is used
  once, an accept must match a request this house sent).

Plugin mail (1.5.0)
-------------------
Two frames are no longer fixed-size: a friend's ``CAPS`` and a plugin mail
envelope (``KIND_PLUGIN``). The listener parses CAPS (bounded, exact
length) and, of a plugin mail, only what it must to sort it: the kind byte
and the app's slug. **The payload stays opaque here**; it is checked only
by its signature. In order, for a ``MESSAGE`` frame:

1. size (the session's frame cap; plugin mail has its own, smaller one);
2. peek the envelope's kind (:func:`envelope.peek`);
3. plugin mail: only on a connection whose caller sent a CAPS with
   ``proto >= 2`` first (else the connection closes), and only for an app
   in this friend's ``apps`` list in ``friends.json``: an unlisted one gets
   ``MESSAGE_NACK not_allowed`` and **spends no budget**;
4. the plugin buckets (:mod:`domovoi.friend_houses.budget`: per friend and
   app, per friend, per friend in bytes, per house, per house in bytes) or
   ``MESSAGE_NACK rate`` (a house bucket answers a fixed 60 s, L7);
   people's budget (30 in 5 minutes, 300 an hour) is spent only on text
   and list changes;
5. the full parse and the signature;
6. a ``plugin_mail`` event for core (never ``message``), then the ACK or
   ``MESSAGE_NACK`` with core's reason (``refused <id> <reason> <secs>``).

Fast transfer (1.6.0)
---------------------
A ``DIRECT`` frame (the signalling of a direct link between the two
houses, :mod:`domovoi.friend_houses.direct_wire`) is taken only on a
connection whose caller sent a CAPS with ``proto >= 3`` first (else the
connection closes), spends only its own buckets
(:class:`domovoi.friend_houses.budget.DirectBudgets`; over them the
connection closes), and is parsed in full here: size, header, type, exact
length. A frame of a version or type this house doesn't know becomes a
``direct_unknown`` event (core answers ``CANCEL version``); a broken one
closes the connection. What survives goes to core as a ``direct`` event,
and core parses it again before acting on it. Nothing is answered here.

Core waits at most :data:`PLUGIN_STORE_WAIT_SEC` (20 s, under the sender's
30, L10); after :data:`NOT_ALLOWED_PER_CONNECTION` refusals of unlisted
apps the connection is closed (L9). A CAPS is reported to core whenever it
differs from the last one reported for that friend; only a repeat spends
the CAPS budget (L8).

Three sockets (the first one once per shard):

``main.sock``, ``main-1.sock``, ...
    the house's own onions, one per shard (FRIEND-SHARDS): friends only
    (:mod:`domovoi.friend_houses.session`). A friend can only reach the
    shard its key is authorized on, so a call on ``main-N.sock`` is a
    shard-N friend's, and it is answered with shard N's hello
    (``hello-N.bin``, ``hello2-N.bin``; shard 0's are ``hello.bin`` and
    ``hello2.bin``), so a friend is always told the address it uses.
    A house this one *asked* to be friends with (a pending request) may
    connect too, but only to deliver its accept.
``pairing.sock``
    the pairing onion, open while friend files are outstanding
    (:mod:`domovoi.friend_houses.pairing`): at most :data:`PAIRING_PER_HOUR`
    handshakes an hour, and only for an invite id in the open list.
``away.sock``
    away chat's onion (1.5.0): the household's own phones, each a key in
    ``phones.json`` (written by core, read-only here), never a friend
    (:mod:`domovoi.away.listener`). Its Noise key is the house's away key,
    not the session key, and it is served whether or not Friend Houses is
    on: the house keys and the two friends' sockets are only given when it
    is (``--keys``).

The files are re-read whenever they change, before each handshake, so
removing a friend or cancelling a friend file takes effect on the next
connection, whatever Tor still has cached.

Hybrid connections (1.6.0, PQ-HYBRID)
-------------------------------------
At start the listener runs the ML-KEM-768 self-check
(:func:`domovoi.friend_houses.pq.self_check`) and tells core
(``pqcheck``). It answers ``DFH2`` and ``DFP3`` only while that passed AND
core wrote ``hello2.bin`` (this house's v2 hello), which core does only when
its own check passed too (M2). Then:

* a ``DFH2`` handshake that completes is reported (``pq_pin``, ``dfh2``);
* a ``DFH1`` call from a friend ``friends.json`` marks ``pq`` (pinned) is
  refused before message 2, unless its ``classical_until`` (an admin's
  allowance) is still ahead; core hears ``pq_refused``;
* a ``CAPS`` saying ``proto >= 4`` inside a ``DFH1`` call means the caller
  should have used DFH2 (someone cut that call): the friend is pinned
  (``pq_pin``, ``caps``) and the connection closes before its PING is
  answered, so the caller sends nothing classically (H1);
* a ``DFH2`` key that fails FIPS 203's check closes silently (L2).

A house whose check failed answers DFH1 as before and pins nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import sys
import time
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from domovoi.friend_houses import budget as fb
from domovoi.friend_houses import direct_wire as dw
from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import pairing as fp
from domovoi.friend_houses import plugin_wire as pw
from domovoi.friend_houses import pq
from domovoi.friend_houses import session as fs

log = logging.getLogger("domovoi.friend_houses.listener")

MAX_CONNECTIONS = 32       # on main.sock
MAX_PAIRING_CONNECTIONS = 8  # on pairing.sock: its own slots (audit R6 FH-9)
MAX_PER_FRIEND = 4
# Connections still before their handshake (main.sock) or before naming an
# open friend file (pairing.sock). When these are full, the oldest is
# closed to make room, so callers that say nothing can't hold every slot.
MAX_HANDSHAKING = 8
MAX_PAIRING_HANDSHAKING = 4
#: After a listener start, how long a house whose own ML-KEM check passed waits
#: for core to write hello2.bin before it answers DFH1 callers that speak DFH2
#: as an older house would (R8-PQ-2c). Past it, a house whose core never made
#: the file (its own check failed) is answered classically as before.
HELLO2_WAIT_SEC = 600.0
PINGS_PER_CONNECTION = 16  # a house pings once per check; more is closed
# Frames that ask nothing of us (a PONG we didn't ask for, "I'm back" again,
# an ACCEPT_OK unasked): a few are harmless, a stream of them is closed.
IDLE_FRAMES_PER_CONNECTION = 16
PAIRING_PER_HOUR = 20      # requests that name one open friend file, per file
# People's messages per friend (threat-model finding 32), owner 2026-12-13:
# up to 30 in any 5 minutes and 300 an hour, so a lively chat isn't held back
# while a flood still is. Over either, the message is refused and the sender
# keeps it and tries again later.
MESSAGES_PER_HOUR = 300
MESSAGES_PER_BURST = 30
MESSAGES_BURST_SEC = 300.0
EVENTS_PER_HOUR = 120      # per house: connected / I'm back / accepted (R6 FH-3)
#: A friend sending often (a fresh session per message) is still one "connected"
#: a minute per address: core needs it for presence and a move's finish, not per
#: call, and the 120 an hour stays for the rest (Testing, cycle 160).
CONNECTED_EVERY_SEC = 60.0
# A DFH2 pin is passed on again after a minute while the friend list shows
# the friend unpinned (core missed it), and hourly once it is pinned.
PIN_TOLD_UNPINNED_SEC = 60.0
PIN_TOLD_PINNED_SEC = 3600.0
HANDSHAKE_DEADLINE_SEC = 20.0  # preface + handshake, all of it (R6 FH-9)
PAIRING_DEADLINE_SEC = 90.0    # a whole friend request, round trips over Tor
STORE_WAIT_SEC = 30.0      # how long a message waits for core to store it


def accept_event_id(house_key: bytes, reach_private: bytes) -> bytes:
    """The id core answers an ``accepted`` event with (``stored <hex>``):
    16 bytes, from the accepting house and the key it gave."""
    return hashlib.sha256(b"domovoi-fh-accept\x00" + house_key + reach_private).digest()[:16]
# A plugin mail waits less than its sender (30 s), so core's "unavailable"
# reaches the sender before it gives up (L10).
PLUGIN_STORE_WAIT_SEC = 20.0
# Refusals of unlisted apps on one connection before it is closed (L9).
NOT_ALLOWED_PER_CONNECTION = 16
# A plugin mail core didn't answer in time is refused as "unavailable".
UNANSWERED_RETRY_SEC = 10

# {"<session key hex>": {"house": hex, "pending": bool, "apps": [slug, ...]}}
# "apps": the plugins this friend may mail (an admin's "Apps with this
# friend" and each app allowed); missing or unreadable means none.
FRIENDS_FILE = "friends.json"
HELLO_FILE = "hello.bin"          # this house's Hello (statement + epoch), shard 0
# This house's DFH2 hello (a v2 statement + epoch): written by core only
# while core's own ML-KEM check passed and this listener said it passed.
HELLO2_FILE = "hello2.bin"


def hello_name(shard: int) -> str:
    """The hello file of a shard: ``hello.bin`` (0), ``hello-1.bin``, ..."""
    return HELLO_FILE if shard == 0 else f"hello-{int(shard)}.bin"


def hello2_name(shard: int) -> str:
    return HELLO2_FILE if shard == 0 else f"hello2-{int(shard)}.bin"


def shard_of_hello_file(name: str) -> int | None:
    """The shard a hello file name is for, or None for any other name."""
    import re

    m = re.fullmatch(r"hello2?(?:-([1-9][0-9]{0,2}))?\.bin", name)
    if m is None:
        return None
    return int(m.group(1)) if m.group(1) else 0


def socket_for(base: Path, shard: int) -> Path:
    """The socket of a shard beside shard 0's ``base`` (``main.sock``)."""
    return base if shard == 0 else base.with_name(f"{base.stem}-{int(shard)}{base.suffix}")
# {"<invite id hex>": <expires, unix seconds>}, or since 1.6.0
# {"<invite id hex>": {"expires": <unix seconds>, "version": 2 | 3}}
INVITES_FILE = "invites.json"
# Present while this house is at its friend limit (core writes it): a
# friend request is answered "full" instead of "received".
FULL_FILE = "full.flag"

# core's answer words for a refused plugin mail -> the NACK reason
_REASONS = {"full": fs.Nack.FULL, "not_allowed": fs.Nack.NOT_ALLOWED, "rate": fs.Nack.RATE,
            "unavailable": fs.Nack.UNAVAILABLE}


@dataclass(frozen=True)
class Peer:
    friend: fs.Friend
    pending: bool  # a house this one asked: may only deliver its accept
    # The apps this friend may mail. Part of the equality the per-frame
    # check uses, so any change closes the friend's connection (§6.8).
    apps: frozenset[str] = frozenset()
    # Its hybrid pins (1.6.0): (pinned, classical_until, pq_commit, v2_seen).
    # NOT part of the equality: a friend pinned during a connection keeps it.
    pq: tuple = field(default=(False, 0.0, None, False), compare=False)
    # A house this one removed whose removal notice waits for its word
    # (goodbye.py, r20): it may say its CAPS (and PING), nothing else.
    leaving: bool = False
    leaving_until: float = 0.0   # unix seconds; past it, refused at once
    # A friend being moved to another hidden address (FRIEND-SHARDS): the
    # shard whose hello it is answered with on EVERY socket, so a call on the
    # old address never hands it the old statement again. None: answered
    # with the socket's own. Not part of the equality (a change must not cut
    # a connected friend off).
    shard: int | None = field(default=None, compare=False)

    def view(self, now: float) -> fs.Friend:
        """The friend with its pins, for the handshake's checks."""
        pinned, until, commit, v2 = self.pq
        return replace(self.friend, pq_pinned=pinned, classical_ok=until > now, pq_commit=commit,
                       v2_seen=v2)


@dataclass(frozen=True)
class Answer:
    """Core's answer about one envelope."""

    stored: bool
    reason: fs.Nack = fs.Nack.UNAVAILABLE
    retry_after: int = UNANSWERED_RETRY_SEC
    #: Core said no (an accept it won't have): its own line, never a silence.
    declined: bool = False


@dataclass
class _Cached:
    mtime: int | None = None
    value: dict = field(default_factory=dict)


@dataclass
class State:
    """What the listener knows, refreshed from core's files on change."""

    folder: Path
    # Only the session key and the public house key (R8M-STRANGER-4);
    # a full ``fid.HouseKeys`` also works (tests, tools). None: away chat only.
    keys: fid.ListenerKeys | fid.HouseKeys | None
    # This listener's own ML-KEM start-up check (set by main, M2).
    pq_ok: bool = False
    started: float = field(default_factory=time.monotonic)
    _friends: _Cached = field(default_factory=_Cached)
    _invites: _Cached = field(default_factory=_Cached)
    _invite_secrets: _Cached = field(default_factory=_Cached)
    _invite_tries: _Cached = field(default_factory=_Cached)
    _seeded: set = field(default_factory=set)
    _open: int = 0
    _open_pairing: int = 0
    _handshaking: deque = field(default_factory=deque)          # main.sock writers
    _pairing_handshaking: deque = field(default_factory=deque)  # pairing.sock writers
    _per_friend: dict[bytes, int] = field(default_factory=dict)
    _event_times: dict[bytes, deque] = field(default_factory=dict)
    _event_capped: set = field(default_factory=set)  # houses told about, until the window frees
    # When core was last told a house connected on an address, and when its
    # DFH2 pin was last passed on: again after a minute while the friend list
    # still shows it unpinned (core may have missed it), hourly once it is.
    _connected_at: dict[tuple[bytes, int], float] = field(default_factory=dict)
    _pinned_told: dict[bytes, float] = field(default_factory=dict)
    _pairing_times: dict[bytes, deque] = field(default_factory=dict)
    # invite id -> runs broken off after this house's nonce went out, plus
    # runs still going (each holds its place until it ends)
    _abandoned: dict[bytes, int] = field(default_factory=dict)
    _closed_said: set = field(default_factory=set)
    # Friend files with a run going (one at a time) or one finished: a
    # second run can't complete with another code (Testing r21, F-9).
    _running: set = field(default_factory=set)
    _answered: set = field(default_factory=set)
    _message_times: dict[bytes, deque] = field(default_factory=dict)
    _refusal_logged: dict[bytes, float] = field(default_factory=dict)
    _caps_times: dict[bytes, deque] = field(default_factory=dict)
    # house -> (proto, slugs) of the last CAPS reported to core (L8)
    _caps_reported: dict[bytes, tuple[int, tuple[str, ...]]] = field(default_factory=dict)
    # Plugin mail's own buckets, separate from people's (review D7).
    budgets: fb.PluginBudgets = field(default_factory=fb.PluginBudgets)
    # Fast transfer's signalling: its own buckets (TRANSPORT.md 3.4).
    direct_budgets: fb.DirectBudgets = field(default_factory=fb.DirectBudgets)
    # msg_id -> the future core's "stored"/"refused" line resolves
    _waiting: dict[bytes, asyncio.Future] = field(default_factory=dict)

    def refusal_loggable(self, house: bytes) -> bool:
        """Whether a refusal from ``house`` gets a log line: once per
        :data:`MESSAGES_BURST_SEC` per friend, bounded like the other maps."""
        now = time.monotonic()
        last = self._refusal_logged.get(house)
        if last is not None and now - last < MESSAGES_BURST_SEC:
            return False
        if house not in self._refusal_logged and len(self._refusal_logged) >= 4 * MAX_CONNECTIONS:
            self._refusal_logged.pop(next(iter(self._refusal_logged)))
        self._refusal_logged[house] = now
        return True

    def message_allowed(self, house: bytes) -> bool:
        """People's budget: text and list changes only, never plugin mail.
        At most :data:`MESSAGES_PER_BURST` in any :data:`MESSAGES_BURST_SEC`
        and :data:`MESSAGES_PER_HOUR` in any hour; a refused one isn't counted."""
        times = self._message_times.setdefault(house, deque())
        now = time.monotonic()
        while times and now - times[0] > 3600.0:
            times.popleft()
        recent = sum(1 for t in times if now - t <= MESSAGES_BURST_SEC)
        if len(times) >= MESSAGES_PER_HOUR or recent >= MESSAGES_PER_BURST:
            return False
        times.append(now)
        return True

    def caps_allowed(self, house: bytes) -> bool:
        """CAPS events have their own budget, not the shared 120."""
        return _within(self._caps_times.setdefault(house, deque()), pw.CAPS_PER_HOUR)

    def caps_reportable(self, house: bytes, caps: pw.Caps) -> bool:
        """L8: a CAPS that differs from the last one reported for this
        friend is always reported; a repeat only within its budget."""
        content = (caps.proto, tuple(caps.slugs))
        if self._caps_reported.get(house) != content:
            if house not in self._caps_reported and len(self._caps_reported) >= 4 * MAX_CONNECTIONS:
                self._caps_reported.pop(next(iter(self._caps_reported)))
            self._caps_reported[house] = content
            return True
        return self.caps_allowed(house)

    def event_allowed(self, house: bytes) -> bool:
        """Whether core hears about one more connected / I'm back / accept
        from this house this hour. Each becomes a task in core with its own
        database connection, so none of them is unbounded (R6 FH-3). The
        first refusal for a house is logged once, until its hour frees a
        place again (Testing r27, G2)."""
        if _within(self._event_times.setdefault(house, deque()), EVENTS_PER_HOUR):
            self._event_capped.discard(house)
            return True
        if house not in self._event_capped:
            self._event_capped.add(house)
            log.info("event limit reached for house %s (%d an hour): its connects, accepts and "
                     "I'm back are not passed on until the hour frees a place", house.hex()[:12],
                     EVENTS_PER_HOUR)
        return False

    async def stored(self, msg_id: bytes) -> bool:
        """Wait for core to say it stored (True) or refused (False) a
        message. No answer in time counts as refused: the sender keeps it
        and tries again later, so nothing is lost by saying no."""
        return (await self.answer_for(msg_id)).stored

    async def answer_for(self, msg_id: bytes, wait: float | None = None) -> Answer:
        """Core's whole answer; no answer in time is ``unavailable``."""
        if msg_id in self._waiting:  # the same id twice at once: refuse the second
            return Answer(False)
        fut = asyncio.get_running_loop().create_future()
        self._waiting[msg_id] = fut
        try:
            return await asyncio.wait_for(fut, STORE_WAIT_SEC if wait is None else wait)
        except asyncio.TimeoutError:
            return Answer(False)
        finally:
            self._waiting.pop(msg_id, None)

    def answer(self, line: str) -> None:
        """One line from core on stdin: ``stored <hex>``, ``refused <hex>``
        or ``refused <hex> <reason> <secs>`` (plugin mail)."""
        parts = line.strip().split()
        if len(parts) not in (2, 4) or parts[0] not in ("stored", "refused", "declined"):
            return
        if parts[0] == "declined" and len(parts) != 2:
            return
        if len(parts) == 4 and (parts[0] != "refused" or parts[2] not in _REASONS
                                or not parts[3].isdigit() or len(parts[3]) > 6):
            return
        try:
            msg_id = bytes.fromhex(parts[1])
        except ValueError:
            return
        fut = self._waiting.get(msg_id)
        if fut is None or fut.done():
            return
        if parts[0] == "stored":
            fut.set_result(Answer(True))
        elif parts[0] == "declined":
            fut.set_result(Answer(False, declined=True))
        elif len(parts) == 4:
            fut.set_result(Answer(False, _REASONS[parts[2]], int(parts[3])))
        else:
            fut.set_result(Answer(False))

    def _reload(self, name: str, cache: _Cached, parse) -> dict:
        path = self.folder / name
        try:
            mtime = path.stat().st_mtime_ns
        except FileNotFoundError:
            cache.mtime, cache.value = None, {}
            return cache.value
        if mtime != cache.mtime:
            cache.value, cache.mtime = parse(path), mtime
        return cache.value

    def peers(self) -> dict[bytes, Peer]:
        before = self._friends.value
        now = self._reload(FRIENDS_FILE, self._friends, _read_friends)
        if now is not before:
            self._forget_changed_caps(before or {}, now)
        return now

    def _forget_changed_caps(self, before: dict[bytes, Peer], now: dict[bytes, Peer]) -> None:
        """A house whose entry changed (removed, asked again, friends again,
        leaving) starts a new CAPS record: its first CAPS in the new state is
        always reported (Testing r23: the last CAPS of an ended friendship,
        remembered per house, kept a re-friended house's first CAPS from
        core while the PING was still answered, so the sender counted it
        delivered)."""
        old = {p.friend.house_key: p for p in before.values()}
        new = {p.friend.house_key: p for p in now.values()}
        for house in set(old) | set(new):
            if old.get(house) != new.get(house):
                self._caps_reported.pop(house, None)
                self._caps_times.pop(house, None)

    def friends(self) -> dict[bytes, fs.Friend]:
        """Current friends only (not pending, not leaving)."""
        return {k: p.friend for k, p in self.peers().items() if not p.pending and not p.leaving}

    def _seed_tries(self, invite_id: bytes) -> None:
        """Tries used in an earlier life of this listener, as core kept them
        (invites.json): taken in once per file, so a start never gives them
        back (R8M-STRANGER-5)."""
        if invite_id in self._seeded:
            return
        self._seeded.add(invite_id)
        used = self._reload(INVITES_FILE, self._invite_tries, _read_invite_tries).get(invite_id, 0)
        if used:
            self._abandoned[invite_id] = max(self._abandoned.get(invite_id, 0), used)

    def invite_secret(self, invite_id: bytes) -> bytes:
        """The secret core derived for this open friend file. A full
        ``HouseKeys`` (tests only) derives its own; the container never has one."""
        got = self._reload(INVITES_FILE, self._invite_secrets, _read_invite_secrets).get(invite_id)
        if got is not None:
            return got
        derive = getattr(self.keys, "invite_secret", None)
        if derive is None:
            raise fp.PairingRefused("no such invite")
        return derive(invite_id)

    def invite_open(self, invite_id: bytes) -> bool:
        self._seed_tries(invite_id)
        if self._abandoned.get(invite_id, 0) >= fp.ABANDONED_MAX:
            return False  # closed here; core closes it for good
        entry = self._reload(INVITES_FILE, self._invites, _read_invites).get(invite_id)
        return entry is not None and entry[0] > time.time()

    def at_friend_limit(self) -> bool:
        return (self.folder / FULL_FILE).exists()

    def invite_version(self, invite_id: bytes) -> int:
        entry = self._reload(INVITES_FILE, self._invites, _read_invites).get(invite_id)
        return entry[1] if entry is not None else 0

    def hello(self, shard: int = 0) -> fs.Hello | None:
        try:
            return fs.Hello.parse((self.folder / hello_name(shard)).read_bytes())
        except (OSError, fs.SessionRefused):
            return None

    def hello2(self, shard: int = 0) -> fs.Hello | None:
        """This house's DFH2 hello, only while it speaks DFH2: this
        listener's check passed and core wrote the file (its own passed)."""
        if not self.pq_ok:
            return None
        try:
            return fs.Hello.parse((self.folder / hello2_name(shard)).read_bytes(), v2=True)
        except (OSError, fs.SessionRefused):
            return None

    def awaiting_hello2(self, shard: int = 0) -> bool:
        """This house can speak DFH2 (this listener's check passed) but core
        has not written hello2.bin yet, in the first minutes after a start:
        it must not present itself to a DFH2-speaking caller as an older
        house (R8-PQ-2c)."""
        return self.pq_ok and time.monotonic() - self.started < HELLO2_WAIT_SEC \
            and self.hello2(shard) is None

    def pairing_allowed(self, invite_id: bytes) -> bool:
        """Per friend file, so the holder of one file cannot spend the
        budget of the others."""
        return _within(self._pairing_times.setdefault(invite_id, deque()), PAIRING_PER_HOUR)

    def start_try(self, invite_id: bytes) -> bool:
        """Whether a run on this friend file may go on, holding its place
        among the file's tries until it ends (:meth:`end_try`). Counted
        before the nonce can go out, with no await between the check and
        the count, so runs in parallel cannot each find a try left."""
        if invite_id in self._running or invite_id in self._answered:
            return False
        if not (self.invite_open(invite_id) and self.pairing_allowed(invite_id)):
            return False
        self._abandoned[invite_id] = self._abandoned.get(invite_id, 0) + 1
        self._running.add(invite_id)
        return True

    def end_try(self, invite_id: bytes, *, counts: bool) -> bool:
        """A run on ``invite_id`` ended. One that finished, or ended before
        this house's nonce went out, gives its place back; one broken off
        after it keeps it. True the first time the file runs out of tries."""
        self._running.discard(invite_id)
        if not counts:
            left = self._abandoned.get(invite_id, 1) - 1
            if left > 0:
                self._abandoned[invite_id] = left
            else:
                self._abandoned.pop(invite_id, None)
            return False
        if self._abandoned.get(invite_id, 0) >= fp.ABANDONED_MAX and invite_id not in self._closed_said:
            self._closed_said.add(invite_id)
            return True
        return False


def _admit(open_now: int, max_open: int, waiting: deque, max_waiting: int) -> bool:
    """Whether a new connection gets a slot. When every slot is taken, or
    too many are still before their handshake, the oldest of those is
    closed to make room (its handler sees its stream end and gives the slot
    back); with every slot past its handshake, the newcomer is refused."""
    if open_now >= max_open:
        if not waiting:
            return False
        waiting.popleft().close()
    while len(waiting) >= max_waiting:
        waiting.popleft().close()
    return True


def _done_waiting(waiting: deque, writer: asyncio.StreamWriter) -> None:
    try:
        waiting.remove(writer)
    except ValueError:
        pass


def _within(times: deque, limit: int, window: float = 3600.0) -> bool:
    now = time.monotonic()
    while times and now - times[0] > window:
        times.popleft()
    if len(times) >= limit:
        return False
    times.append(now)
    return True


def _read_friends(path: Path) -> dict[bytes, Peer]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        out = {}
        for session_hex, entry in doc.items():
            if isinstance(entry, str):  # F1's format: a plain house key
                entry = {"house": entry, "pending": False}
            session_key, house_key = bytes.fromhex(session_hex), bytes.fromhex(entry["house"])
            if len(session_key) == 32 and len(house_key) == 32:
                pending = bool(entry.get("pending"))
                leaving = bool(entry.get("leaving")) and not pending
                until = float(entry.get("until") or 0) if leaving else 0.0
                apps = frozenset() if pending or leaving else _read_apps(entry.get("apps"))
                out[session_key] = Peer(fs.Friend(house_key, session_key), pending, apps,
                                        _read_pq(entry), leaving, until, _read_shard(entry))
        return out
    except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError) as e:
        # An unreadable list means nobody gets in, never everybody.
        log.error("the friend list can't be read (%s); refusing every caller", e)
        return {}


def _read_shard(entry: dict) -> int | None:
    """A friend entry's ``shard`` (the address this house answers it with,
    whichever socket it called on), or None.
    Anything else reads as none: the friend is then answered with the
    statement of the socket it called on, as any friend is."""
    raw = entry.get("shard")
    if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= 1000:
        return raw
    return None


def _read_pq(entry: dict) -> tuple:
    """A friend entry's pins: ``pq`` (bool), ``classical_until`` (unix
    seconds), ``commit`` (64 hex) and ``v2`` (bool). Anything malformed in
    them reads as pinned with no allowance: a bad entry never lets a
    classical call through."""
    try:
        pinned = entry.get("pq", False)
        until = entry.get("classical_until", 0)
        commit = entry.get("commit")
        v2 = entry.get("v2", False)
        if not isinstance(pinned, bool) or not isinstance(v2, bool) \
                or isinstance(until, bool) or not isinstance(until, (int, float)):
            raise ValueError("bad pins")
        raw = bytes.fromhex(commit) if commit is not None else None
        if raw is not None and len(raw) != 32:
            raise ValueError("bad commitment")
        return (pinned, float(until), raw, v2)
    except (ValueError, TypeError, AttributeError):
        log.error("a friend's hybrid pins can't be read; treating it as pinned")
        return (True, 0.0, None, True)


def _read_apps(raw: object) -> frozenset[str]:
    """A friend entry's ``apps``: a list of at most 32 plugin slugs by the
    manifest's rule. Anything else means no apps for that friend (its
    people's messages are unaffected): a bad list never opens anything."""
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or len(raw) > pw.MAX_SLUGS or \
            not all(fe.valid_slug(s) for s in raw):
        log.error("a friend's app list can't be read; no apps for that friend")
        return frozenset()
    return frozenset(raw)


def _read_invites(path: Path) -> dict[bytes, tuple[float, int]]:
    """``{invite id: (expires, friend file version)}``."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        out: dict[bytes, tuple[float, int]] = {}
        for k, v in doc.items():
            if len(k) != 32:
                continue
            if isinstance(v, dict):
                version = int(v["version"])
                if version not in (2, 3):
                    continue
                out[bytes.fromhex(k)] = (float(v["expires"]), version)
            else:
                out[bytes.fromhex(k)] = (float(v), 2)
        return out
    except (OSError, ValueError, AttributeError, TypeError, KeyError) as e:
        log.error("the open friend files can't be read (%s); refusing every request", e)
        return {}


def _read_invite_secrets(path: Path) -> dict[bytes, bytes]:
    """``{invite id: its derived secret}`` from invites.json (core derives
    them; the listener holds no seed). Entries without one are left out."""
    out: dict[bytes, bytes] = {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        for k, v in doc.items():
            if len(k) == 32 and isinstance(v, dict) and isinstance(v.get("secret"), str):
                raw = bytes.fromhex(v["secret"])
                if len(raw) == 32:
                    out[bytes.fromhex(k)] = raw
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
    return out


def _read_invite_tries(path: Path) -> dict[bytes, int]:
    """``{invite id: tries at its code already used}``, as core counted them."""
    out: dict[bytes, int] = {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        for k, v in doc.items():
            if len(k) == 32 and isinstance(v, dict):
                n = v.get("tries", 0)
                if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                    out[bytes.fromhex(k)] = min(n, fp.ABANDONED_MAX)
    except (OSError, ValueError, AttributeError, TypeError):
        return {}
    return out


def _progress_words(progress: dict, opened: float) -> str:
    """How far a connection got: its stage (the handshake, or which kind of
    house), the frames read, the last one's kind, and how long it was open.
    No content."""
    return (f"{progress['stage']}, {progress['frames']} frame(s) read, last {progress['last']}, "
            f"{time.monotonic() - opened:.1f} s open")


def emit(event: str, **fields: str) -> None:
    """One event for core, on stdout. Hex strings, digits and one cleaned
    name only."""
    sys.stdout.write(json.dumps({"event": event, **fields}, separators=(",", ":")) + "\n")
    sys.stdout.flush()


# ─── the house's own onion ────────────────────────────────────────────────


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, state: State,
                 shard: int = 0) -> None:
    """One inbound connection on a shard's socket (main.sock for shard 0),
    start to finish. Answered with that shard's hello. Never raises."""
    if not _admit(state._open, MAX_CONNECTIONS, state._handshaking, MAX_HANDSHAKING):
        writer.close()
        return
    state._open += 1
    state._handshaking.append(writer)
    caller: bytes | None = None
    pings = 0
    # Where a closed connection was, for its log line (retest 11: a first
    # accept ended as "stream ended" with nothing to say how far it got).
    opened = time.monotonic()
    progress = {"stage": "handshake", "frames": 0, "last": "none"}
    try:
        hello = state.hello(shard)
        if hello is None:
            return
        peer: Peer | None = None

        async def friend_for(session_key: bytes) -> fs.Friend | None:
            nonlocal peer
            peer = state.peers().get(session_key)
            if peer is None or state._per_friend.get(session_key, 0) >= MAX_PER_FRIEND:
                return None
            if peer.leaving and time.time() >= peer.leaving_until:
                return None  # its 24 hours to say its word are over
            return peer.view(time.time())

        hello2 = state.hello2(shard)

        def answer_for(friend: fs.Friend) -> tuple[fs.Hello, fs.Hello | None] | None:
            """A friend is answered with the statement of the address this
            house wants it on, whichever socket it called on (so a call on
            an address its key is still loaded on, or one being left, never
            hands that address back). No file for that address: refuse (the
            caller tries again), never another address."""
            if peer is None or peer.shard is None or peer.shard == shard:
                return None
            target, target2 = state.hello(peer.shard), state.hello2(peer.shard)
            if target is None or (hello2 is not None and target2 is None):
                raise fs.SessionRefused("this friend's new address isn't ready")
            # Seen from the core's log (the listener's lines are forwarded): a
            # call on one address answered with another's statement is a move
            # being handled (cycle 160, item 9: Testing couldn't show it).
            log.info("answered %s on address %d with address %d's statement",
                     friend.house_key.hex()[:8], shard, peer.shard)
            return target, target2
        # One deadline for the preface and the whole handshake: a caller
        # that connects and says nothing gives its slot back soon (R6 FH-9).
        try:
            sess = await asyncio.wait_for(
                fs.respond(reader, writer, keys=state.keys, me=hello, friend_for=friend_for,
                           me_v2=hello2, answer_for=answer_for),
                HANDSHAKE_DEADLINE_SEC)
        except fs.PinnedRefused as e:
            if state.event_allowed(e.house_key):
                emit("pq_refused", house=e.house_key.hex())
            raise
        _done_waiting(state._handshaking, writer)
        assert peer is not None
        progress["stage"] = "a pending house" if peer.pending else "a friend"
        caller = sess.peer.statement.session_key
        state._per_friend[caller] = state._per_friend.get(caller, 0) + 1
        house = sess.peer_house_key.hex()
        house_key = sess.peer_house_key
        member = not peer.pending and not peer.leaving
        now_m = time.monotonic()
        pinned_at = state._pinned_told.get(house_key)
        pin_every = PIN_TOLD_PINNED_SEC if peer.pq[0] else PIN_TOLD_UNPINNED_SEC
        if (sess.hybrid and member and (pinned_at is None or now_m - pinned_at >= pin_every)
                and state.event_allowed(house_key)):
            if len(state._pinned_told) >= 4 * MAX_CONNECTIONS:
                state._pinned_told.pop(next(iter(state._pinned_told)))
            state._pinned_told[house_key] = now_m
            emit("pq_pin", house=house, how="dfh2")
        last = state._connected_at.get((house_key, shard))
        if member and (last is None or now_m - last >= CONNECTED_EVERY_SEC) and state.event_allowed(house_key):
            if len(state._connected_at) >= 4 * MAX_CONNECTIONS:
                state._connected_at.pop(next(iter(state._connected_at)))
            state._connected_at[(house_key, shard)] = now_m
            # ``shard``: which address's socket the call came on (a friend
            # being moved has finished when it calls on its new one).
            emit("connected", house=house, statement=sess.peer.statement.to_bytes().hex(),
                 epoch=sess.peer.epoch.hex(), shard=str(shard))
        said_back = False
        caps_seen = False
        refusals = [0]  # not_allowed refusals on this connection (L9)
        proto: int | None = None  # what the caller's CAPS said, on THIS connection
        notice_ok = False         # ...and whether it said the removal notice's word
        idle = 0
        while True:
            kind, body = await sess.recv()
            progress["frames"] += 1
            progress["last"] = kind.name
            # The friend list is checked on every frame, not just at the
            # handshake: a friend removed (or blocked) mid-session is cut
            # off at its next frame (R6 FH-10).
            if state.peers().get(caller) != peer:
                log.info("connection closed: the house's entry changed during the connection (%s)",
                         _progress_words(progress, opened))
                break
            if kind is fs.Kind.ACCEPT and not peer.leaving:  # a removed house: CAPS and PING only (R8M-STRANGER-7)
                # ACCEPT_OK only once core says it stored the accept (Testing
                # r26 F2: it went even when the hourly event cap or core's
                # event pool dropped it, and the accepting house, thinking it
                # landed, dropped its request: the friendship was lost on
                # this side). Unanswered, the accepting house tries again.
                if state.event_allowed(house_key):
                    accept_id = accept_event_id(house_key, body)
                    emit("accepted", house=house, statement=sess.peer.statement.to_bytes().hex(),
                         reach_private=body.hex(), id=accept_id.hex())
                    answer = await state.answer_for(accept_id)
                    log.info("an accept from %s: %s (%s)", house[:8],
                             "core stored it" if answer.stored else "core turned it down" if answer.declined
                             else "core didn't confirm it; the house tries again",
                             _progress_words(progress, opened))
                    if answer.stored:
                        await sess.send(fs.Kind.ACCEPT_OK)
                    elif answer.declined:
                        await sess.send(fs.Kind.ACCEPT_NO)
                break  # one accept per connection (R6 FH-3); over the event limit it's logged once an hour
            elif kind is fs.Kind.BYE:
                break
            elif peer.pending:
                break  # a pending house may only deliver its accept
            elif peer.leaving and (kind not in (fs.Kind.PING, fs.Kind.CAPS) or time.time() >= peer.leaving_until):
                break  # a removed house whose notice waits for its word: CAPS and PING only, 24 h
            elif kind is fs.Kind.PING:
                pings += 1
                if pings > PINGS_PER_CONNECTION:
                    break
                await sess.send(fs.Kind.PONG, body)
            elif kind is fs.Kind.IM_BACK and not said_back:
                if state.event_allowed(house_key):
                    emit("im_back", house=house)
                said_back = True  # once per connection
            elif kind is fs.Kind.CAPS:
                # After the pending check above; one per connection (D6, D14).
                if caps_seen:
                    break
                caps_seen = True
                caps = pw.parse_caps(body)  # BadCaps closes the connection
                proto = caps.proto
                notice_ok = caps.knows(pw.FEATURE_UNFRIEND)
                if proto >= fs.PROTO_PQ and not sess.hybrid and hello2 is None and state.awaiting_hello2(shard):
                    # The caller speaks DFH2 and this house does too, but its
                    # hello isn't written yet: close before the PING, so the
                    # call fails and is tried again; no pin needed (R8-PQ-2c).
                    break
                if proto >= fs.PROTO_PQ and not sess.hybrid and hello2 is not None:
                    # It speaks DFH2 and called with DFH1: someone cut its
                    # DFH2 call. Pin it and close before its PING (H1).
                    if member and state.event_allowed(house_key):
                        emit("pq_pin", house=house, how="caps")
                    break
                if state.caps_reportable(house_key, caps):  # a repeat over its budget: not reported
                    emit("caps", house=house, proto=str(caps.proto), apps=",".join(caps.slugs),
                         epoch=sess.peer.epoch.hex())
            elif kind is fs.Kind.DIRECT:
                if proto is None or proto < fs.PROTO_DIRECT:
                    break  # DIRECT only after a CAPS saying proto 3 on this connection
                if not state.direct_budgets.spend(house_key):
                    break  # over its own budget: the friend tries again later
                try:
                    dw.parse(body)  # DirectBad closes the connection
                except dw.UnknownDirect as e:
                    emit("direct_unknown", house=house, attempt=e.attempt_id.hex())
                    continue
                # Whether it came over DFH2: fast transfer counts an
                # attempt as protected only if both halves did (PQ-HYBRID 4).
                emit("direct", house=house, body=body.hex(), hybrid="1" if sess.hybrid else "0")
            elif kind is fs.Kind.MESSAGE:
                head = fe.peek(body)  # BadEnvelope closes the connection
                if head.kind == fe.KIND_PLUGIN:
                    if proto is None or proto < fs.PROTO:
                        break  # plugin mail only after a CAPS on this connection
                    await _plugin_mail(sess, state, peer, head, body, refusals)
                    if refusals[0] >= NOT_ALLOWED_PER_CONNECTION:
                        break  # L9: a friend looping unlisted apps is cut off
                    continue
                if head.kind in (fe.KIND_SHARE, fe.KIND_UNFRIEND):
                    # A share offer or answer (only after a CAPS saying
                    # protocol 3 on this connection), or a removal notice
                    # (only after a CAPS saying its feature word,
                    # core_unfriend, whatever the protocol): 1.6.0, on
                    # DIRECT signalling's budget, never people's messages'.
                    if head.kind == fe.KIND_SHARE and (proto is None or proto < fs.PROTO_DIRECT):
                        break
                    if head.kind == fe.KIND_UNFRIEND and not notice_ok:
                        break
                    if not state.direct_budgets.spend(house_key):
                        break
                    env = fe.parse(body, sender=sess.peer_house_key, recipient=state.keys.house_key)
                    emit("share" if head.kind == fe.KIND_SHARE else "unfriend", house=house,
                         envelope=env.to_bytes().hex())
                    if await state.stored(env.msg_id):
                        await sess.send(fs.Kind.MESSAGE_ACK, env.msg_id)
                    continue
                if not state.message_allowed(sess.peer_house_key):
                    # Over the limit: the sender keeps it for later. Said in
                    # the log (once per friend per 5 minutes), so a refusal
                    # isn't read as a network failure (retest 3).
                    if state.refusal_loggable(sess.peer_house_key):
                        log.info("refused a message from %s: over its limit (%d in %d minutes, %d an hour); "
                                 "it will send it again later", house[:8], MESSAGES_PER_BURST,
                                 int(MESSAGES_BURST_SEC // 60), MESSAGES_PER_HOUR)
                    break
                env = fe.parse(body, sender=sess.peer_house_key, recipient=state.keys.house_key)
                if env.kind not in fe.PEOPLE_KINDS:
                    break  # never: peek sorted it; checked again all the same
                emit("message", house=house, envelope=env.to_bytes().hex())
                if await state.stored(env.msg_id):
                    await sess.send(fs.Kind.MESSAGE_ACK, env.msg_id)
            else:
                # PONG without a PING of ours, "I'm back" again, ACCEPT_OK or
                # MESSAGE_NACK unasked: ignored, up to a point.
                idle += 1
                if idle > IDLE_FRAMES_PER_CONNECTION:
                    break
    except (fs.SessionRefused, fe.BadEnvelope, pw.BadCaps, dw.DirectBad, asyncio.TimeoutError) as e:
        log.info("connection closed: %s (%s)", e, _progress_words(progress, opened))
    except Exception:  # noqa: BLE001 — one bad connection never stops the listener
        log.exception("connection failed")
    finally:
        state._open -= 1
        _done_waiting(state._handshaking, writer)
        if caller is not None:
            state._per_friend[caller] -= 1
            if not state._per_friend[caller]:
                del state._per_friend[caller]
        writer.close()


async def _plugin_mail(sess: fs.Session, state: State, peer: Peer, head: fe.Peek,
                       body: bytes, refusals: list[int] | None = None) -> None:
    """One plugin mail, in the order in the module docstring (steps 3-6).
    Its payload is never looked at here."""
    house_key = sess.peer_house_key
    assert head.slug is not None
    if head.slug not in peer.apps:
        # Unlisted: refused before any bucket is spent (review D7).
        if refusals is not None:
            refusals[0] += 1
        await sess.send(fs.Kind.MESSAGE_NACK, fs.nack_body(head.msg_id, fs.Nack.NOT_ALLOWED, 0))
        return
    wait = state.budgets.spend(house_key, head.slug, len(body))
    if wait:
        await sess.send(fs.Kind.MESSAGE_NACK, fs.nack_body(head.msg_id, fs.Nack.RATE, wait))
        return
    env = fe.parse(body, sender=house_key, recipient=state.keys.house_key)
    emit("plugin_mail", house=house_key.hex(), envelope=env.to_bytes().hex(),
         hello_epoch=sess.peer.epoch.hex())
    answer = await state.answer_for(env.msg_id, PLUGIN_STORE_WAIT_SEC)
    if answer.stored:
        await sess.send(fs.Kind.MESSAGE_ACK, env.msg_id)
    else:
        if refusals is not None and answer.reason is fs.Nack.NOT_ALLOWED:
            refusals[0] += 1
        await sess.send(fs.Kind.MESSAGE_NACK,
                        fs.nack_body(env.msg_id, answer.reason, answer.retry_after))


# ─── the pairing onion ────────────────────────────────────────────────────


async def handle_pairing(reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                         state: State) -> None:
    """One friend request on pairing.sock. Never raises.

    Its connections have their own slots, separate from friends' (R6 FH-9),
    and only a handshake that names an open friend file spends the hourly
    budget: empty connections from anyone who once saw a file don't."""
    if not _admit(state._open_pairing, MAX_PAIRING_CONNECTIONS,
                  state._pairing_handshaking, MAX_PAIRING_HANDSHAKING):
        writer.close()
        return
    state._open_pairing += 1
    state._pairing_handshaking.append(writer)
    revealed: list[bytes] = []
    started: list[bytes] = []
    done = False

    def nonce_sent(invite_id: bytes) -> None:
        # It named an open friend file: no longer one that can be closed
        # to make room.
        _done_waiting(state._pairing_handshaking, writer)
        revealed.append(invite_id)

    try:
        async def invite_open(invite_id: bytes) -> bool:
            if started or not state.start_try(invite_id):
                return False
            started.append(invite_id)
            return True

        req = await asyncio.wait_for(
            # DFP3 is answered when THIS listener passed its ML-KEM check;
            # the core hands out v3 friend files only when it passed its
            # own too, and invite_version answers a v3 file only on DFP3.
            # Not tied to hello2.bin: that is the DFH2 hello of the house's
            # main onion, which exists only while it has a friend. A house
            # with no friends (a fresh one, or one that removed its last)
            # refused every v3 request: "unknown protocol" (Testing r19).
            fp.answer(reader, writer, keys=state.keys, invite_open=invite_open,
                      invite_secret=state.invite_secret, nonce_sent=nonce_sent, hybrid=state.pq_ok,
                      invite_version=state.invite_version, full=state.at_friend_limit),
            PAIRING_DEADLINE_SEC)
        done = True
        state._answered.add(req.invite_id)  # one finished run per friend file
        emit("request", invite=req.invite_id.hex(), statement=req.statement.to_bytes().hex(),
             reach_private=req.reach_private.hex(), name=req.name, code=req.code,
             pairing=str(req.version))
    except fp.PairingFull:
        done = True  # answered, not broken off: it doesn't count against the file
        log.info("friend request refused: this house is at its friend limit")
    except fp.PairingRefused as e:
        log.info("friend request refused: %s", e)
    except asyncio.TimeoutError:
        log.info("friend request took too long")
    except Exception:  # noqa: BLE001 — one bad connection never stops the listener
        log.exception("friend request failed")
    finally:
        state._open_pairing -= 1
        _done_waiting(state._pairing_handshaking, writer)
        if started:
            # A run broken off after the nonce went out is one try at the
            # code: a file allows only a few, then it is closed.
            invite_id = started[0]
            counted = bool(revealed) and not done
            closed = state.end_try(invite_id, counts=counted)
            if counted:
                emit("try_used", invite=invite_id.hex())  # core keeps the count (R8M-STRANGER-5)
            if closed:
                emit("invite_closed", invite=invite_id.hex())
        writer.close()


async def _serve_unix(path: Path, handler) -> asyncio.AbstractServer:  # pragma: no cover — Linux
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    server = await asyncio.start_unix_server(handler, path=str(path))
    os.chmod(path, 0o600)
    return server


#: The longest line core writes on stdin: an away answer (a RESP of up to
#: 1 MiB of JSON, escaped to ASCII) and room. A longer one is dropped.
CORE_LINE_MAX = 8 * 1024 * 1024


async def read_answers(reader: asyncio.StreamReader, state: State, away: Any = None) -> None:
    """Core's answers, one line each, until stdin closes: about messages
    (short ASCII lines, :meth:`State.answer`) and, starting ``away ``,
    away chat's answers (:meth:`domovoi.away.listener.AwayState.from_core`)."""
    while True:
        try:
            line = await reader.readline()
        except ValueError:  # a line over the reader's limit: dropped, never fatal
            continue
        if not line:
            return
        if line.strip() == b"away-check":
            # Core is about to take hs-away down (away chat off, the last
            # phone gone, internet "never"): phones.json is already
            # rewritten, so check every open away connection now and say
            # BYE (away_off, revoked) before Tor drops it (retest 8, S4).
            if away is not None:
                try:
                    away.watch_once()
                except Exception:  # noqa: BLE001 - as the periodic watch: never ends the reader
                    log.exception("away: the phone check failed")
            continue
        if line.startswith(b"away "):
            if away is not None:
                away.from_core(line[5:])
            continue
        state.answer(line.decode("ascii", errors="ignore")[:80])


async def until_stopped(reader: asyncio.StreamReader, state: State, away: Any,
                        stop: asyncio.Event) -> str:
    """Read core's lines until its pipe closes or ``stop`` is set (SIGTERM),
    whichever comes first; the other is cancelled. Says which it was."""
    reading = asyncio.ensure_future(read_answers(reader, state, away))
    stopping = asyncio.ensure_future(stop.wait())
    try:
        done, _ = await asyncio.wait({reading, stopping}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (reading, stopping):
            if not t.done():
                t.cancel()
    if stopping in done and reading not in done:
        return "SIGTERM"
    if not reading.cancelled() and reading.exception() is not None:
        # Stopped all the same (closed), but say why (Security, read of ca7ad8d93).
        return f"reading core's lines failed ({type(reading.exception()).__name__})"
    return "core closed the pipe"


async def serve(main_socket: Path | None, pairing_socket: Path | None, state: State,
                away_socket: Path | None = None, away: Any = None,
                shards: int = 1) -> None:  # pragma: no cover
    servers = []
    if state.keys is not None and main_socket is not None and pairing_socket is not None:
        for shard in range(max(1, shards)):
            servers.append(await _serve_unix(
                socket_for(main_socket, shard), lambda r, w, n=shard: handle(r, w, state, n)))
        servers.append(await _serve_unix(pairing_socket, lambda r, w: handle_pairing(r, w, state)))
    if away is not None and away_socket is not None:
        servers.append(await _serve_unix(away_socket, away.handle))
    loop = asyncio.get_running_loop()
    stdin = asyncio.StreamReader(limit=CORE_LINE_MAX)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(stdin), sys.stdin)
    # M2: core advertises the hybrid protocols only once this says passed.
    emit("pqcheck", ok="1" if state.pq_ok else "0")
    emit("listening")
    watch = loop.create_task(away.watch()) if away is not None else None
    try:
        for server in servers:
            await server.start_serving()
        # Serve until core goes away (its pipe closing) or a SIGTERM: the
        # listener is PID 1 in its container, where SIGTERM is ignored
        # unless handled, and a stop then waited Docker's 10 s with Tor up
        # (Security, retests 8 and 9).
        stop = asyncio.Event()
        try:
            import signal

            loop.add_signal_handler(signal.SIGTERM, stop.set)
        except (NotImplementedError, RuntimeError, AttributeError):
            pass  # no signal handlers here (Windows): the pipe still stops it
        why = await until_stopped(stdin, state, away, stop)
        log.info("%s; stopping", why)
    finally:
        # Fails closed: no new connection is taken from here on (the
        # sockets close first), then the open ones hear their BYEs.
        for server in servers:
            server.close()
        if watch is not None:
            watch.cancel()
        if away is not None:
            away.shutdown()
            await asyncio.sleep(0.5)  # the BYEs out


def main(argv: list[str] | None = None) -> int:  # pragma: no cover — run by core
    parser = argparse.ArgumentParser(description="Friend Houses inbound listener")
    parser.add_argument("--keys", type=Path, help="the house keys (Friend Houses on)")
    parser.add_argument("--folder", type=Path, required=True,
                        help="friends.json, hello.bin, invites.json and phones.json")
    parser.add_argument("--socket", type=Path, help="the house's onion (shard 0)")
    parser.add_argument("--shards", type=int, default=1,
                        help="how many shards' sockets to serve: main.sock, main-1.sock, ...")
    parser.add_argument("--pairing-socket", type=Path, help="the pairing onion")
    parser.add_argument("--away-socket", type=Path, help="away chat's onion")
    parser.add_argument("--away-key", type=Path, help="the house's away Noise key")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    keys = None
    if args.keys is not None:
        keys = fid.load_listener(args.keys)
        if keys is None:
            log.error("no listener keys at %s", args.keys)
            return 2
    away = None
    if args.away_socket is not None and args.away_key is not None:
        from domovoi.away import listener as al

        away = al.AwayState(args.folder, al.load_key(args.away_key))
        if away.key is None:
            log.error("no away key at %s", args.away_key)
            return 2
    if keys is None and away is None:
        log.error("nothing to serve")
        return 2
    pq_ok = pq.self_check()
    if away is not None:
        away.pq_ok = pq_ok
    asyncio.run(serve(args.socket, args.pairing_socket, State(args.folder, keys, pq_ok=pq_ok),
                      args.away_socket, away, max(1, min(args.shards, 1000))))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
