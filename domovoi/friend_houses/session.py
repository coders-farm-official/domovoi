"""One connection between two friend houses: framing, handshake, frames.

Friend Houses ("serverless messaging and friend system between households")
carries everything between two houses over a single Tor stream per
connection. This module turns that byte stream into an authenticated,
encrypted channel and refuses everything else as early and as cheaply as it
can (threat-model finding 2: size, then authentication, then a fixed-schema
parse).

On the wire
-----------
::

    caller  ->  "DFH1"                            4-byte preface (version)
    caller  ->  frame(Noise IK message 1)         payload: HELLO
    answerer->  frame(Noise IK message 2)         payload: HELLO
    either  ->  frame(Noise transport message)    payload: kind byte + body
    ...

A frame is a 2-byte big-endian length followed by that many bytes; the
length can never exceed a Noise message (65,535 bytes).

The HELLO in each handshake message is the sender's signed address
statement plus its current sending epoch. The answering house checks the
caller's Noise static key against its **current** friend list before it
looks at anything else, and drops the connection without a word if the key
isn't a friend's. Tor's client authorization alone doesn't do this: a
removed friend can keep reaching the onion for minutes (spike S1).

Frame kinds
-----------
Only the kinds below exist; anything else closes the connection (finding
20). Later phases add kinds here, each with a fixed body size or a capped
one.

1.5.0 added two, for plugin mail ("apps with friends"), behind a protocol
number so a house from before it never sees either unasked:

``CAPS`` (0x60, 3..1,059 bytes)
    sent by the calling house, at most once per connection: ``proto u16``
    (:data:`PROTO`), ``count u8`` (at most 32), then each plugin slug as
    ``len u8`` + slug, ascending, no duplicates, exact length
    (:mod:`domovoi.friend_houses.plugin_wire`). Sent only to friends an
    admin turned "Apps with this friend" on for. A house before 1.5.0 doesn't
    know the kind and closes the connection: that is how the caller learns
    it is an older house (it records presence first).
``MESSAGE_NACK`` (0x52, 21 bytes)
    ``msg_id[16]``, ``reason u8`` (:class:`Nack`), ``retry_after_s u32``:
    the answering house refuses one plugin mail and says why. Sent only on a
    connection whose caller sent a CAPS with ``proto >= 2`` on that same
    connection, and only for plugin mail; people's messages keep silence.

A plugin-mail sender reads its connection with :data:`SENDER_ACCEPTS`:
only the fixed-size answers, anything else closes it.

1.6.0 added one, for faster direct connections between friend houses
(``TRANSPORT.md``), behind protocol 3:

``DIRECT`` (0x70, 20..4,096 bytes)
    the signalling of a fast transfer: ``dver u8``, ``type u8``,
    ``attempt_id[16]`` and the type's own fixed or capped layout
    (:mod:`domovoi.friend_houses.direct_wire`). Sent only to a friend
    whose CAPS said ``proto >= 3``, and taken only on a connection whose
    caller sent such a CAPS first. The bulk data never travels here.
"""

from __future__ import annotations

import asyncio
import enum
import secrets
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from domovoi.friend_houses import identity as fid
from domovoi.friend_houses.noise import MAX_MESSAGE, TAGLEN, Handshake, NoiseError, Transport

PREFACE = b"DFH1"
PROLOGUE = b"domovoi-fh-session-v1"
HANDSHAKE_TIMEOUT_SEC = 30.0
IDLE_TIMEOUT_SEC = 120.0

_HELLO = struct.Struct(f">{fid.STATEMENT_SIZE}s{fid.EPOCH_BYTES}s")
# Noise IK message 1 = e (32) + encrypted s (32 + 16) + encrypted payload.
_MSG1_SIZE = 32 + 32 + TAGLEN + _HELLO.size + TAGLEN
# Message 2 = e (32) + encrypted payload.
_MSG2_SIZE = 32 + _HELLO.size + TAGLEN


class Kind(enum.IntEnum):
    PING = 0x10
    PONG = 0x11
    IM_BACK = 0x30  # "I'm online again": flush your outbox to me now
    # Friending (F2): the inviting house accepted. Body: the private half of
    # the Tor client key it authorized, so the asker can reach its onion.
    ACCEPT = 0x40
    ACCEPT_OK = 0x41
    # Messages (F3): one signed envelope (envelope.py) per frame, and the
    # receiver's ack, sent only after the message is safely stored.
    MESSAGE = 0x50
    MESSAGE_ACK = 0x51
    # Plugin mail (1.5.0): the receiver refuses one mail, with a reason.
    MESSAGE_NACK = 0x52
    # Plugin mail (1.5.0): the caller's protocol number and its apps.
    CAPS = 0x60
    # Fast transfer (1.6.0): the signalling of a direct link (direct_wire).
    DIRECT = 0x70
    BYE = 0x7F


#: The protocol number a CAPS frame carries: 2 = plugin mail (1.5.0). A
#: house that closes on CAPS is recorded as 1 (before 1.5.0).
PROTO = 2
PROTO_LEGACY = 1
#: 3 = fast transfer's DIRECT frames (1.6.0). What this house's CAPS says.
PROTO_DIRECT = 3
PROTO_SENT = PROTO_DIRECT
DIRECT_BODY_MIN = 20
DIRECT_BODY_MAX = 4096
CAPS_BODY_MAX = 3 + 32 * 33

# The exact body size each kind must have, or (min, max) for a capped one.
_BODY_SIZES: dict[Kind, int | tuple[int, int]] = {
    Kind.PING: 8,
    Kind.PONG: 8,
    Kind.IM_BACK: 0,
    Kind.ACCEPT: 32,
    Kind.ACCEPT_OK: 0,
    Kind.MESSAGE: (1, 63 * 1024),
    Kind.MESSAGE_ACK: 16,
    Kind.MESSAGE_NACK: 21,
    Kind.CAPS: (3, CAPS_BODY_MAX),
    Kind.DIRECT: (DIRECT_BODY_MIN, DIRECT_BODY_MAX),
    Kind.BYE: 0,
}


class Nack(enum.IntEnum):
    """Why a plugin mail was refused (``MESSAGE_NACK``)."""

    FULL = 1         # a quota: keep it, back off at least the retry-after
    NOT_ALLOWED = 2  # this plugin isn't allowed with this house: drop its queue
    RATE = 3         # a budget: keep it, back off the retry-after
    UNAVAILABLE = 4  # paused, busy, or not handled yet: keep it, back off


_NACK = struct.Struct(">16sBI")
#: What a sender honours of a retry-after: at least 2 seconds, at most a day.
RETRY_AFTER_MIN = 2
RETRY_AFTER_MAX = 24 * 3600


def nack_body(msg_id: bytes, reason: Nack, retry_after_s: int) -> bytes:
    if len(msg_id) != 16:
        raise ValueError("msg_id is 16 bytes")
    return _NACK.pack(msg_id, int(Nack(reason)), max(0, min(int(retry_after_s), 0xFFFFFFFF)))


def parse_nack(body: bytes) -> tuple[bytes, Nack, int]:
    """``(msg_id, reason, retry_after)`` with the retry-after clamped to
    [:data:`RETRY_AFTER_MIN`, :data:`RETRY_AFTER_MAX`]. An unknown reason
    is a protocol error (SessionRefused)."""
    if len(body) != _NACK.size:
        raise SessionRefused("MESSAGE_NACK body has the wrong size")
    msg_id, reason, secs = _NACK.unpack(body)
    try:
        why = Nack(reason)
    except ValueError as exc:
        raise SessionRefused("unknown refusal reason") from exc
    return msg_id, why, max(RETRY_AFTER_MIN, min(secs, RETRY_AFTER_MAX))


#: What the plugin-mail sender's connection accepts: fixed-size answers
#: only (review D4; a dialled session otherwise accepts every kind).
SENDER_ACCEPTS = frozenset({Kind.PONG, Kind.MESSAGE_ACK, Kind.MESSAGE_NACK, Kind.BYE})


class SessionRefused(Exception):
    """The other end isn't a friend, broke the protocol, or went quiet.

    Callers close the connection and log; they never tell the other end
    why (no roster or presence leak, finding 29)."""


@dataclass(frozen=True)
class Hello:
    statement: fid.AddressStatement
    epoch: bytes

    def to_bytes(self) -> bytes:
        return _HELLO.pack(self.statement.to_bytes(), self.epoch)

    @classmethod
    def parse(cls, data: bytes) -> Hello:
        if len(data) != _HELLO.size:
            raise SessionRefused("hello has the wrong size")
        raw_statement, epoch = _HELLO.unpack(data)
        statement = fid.AddressStatement.parse(raw_statement)
        if statement is None:
            raise SessionRefused("hello carries a bad statement")
        return cls(statement, epoch)


@dataclass(frozen=True)
class Friend:
    """What the answering house knows about a current friend."""

    house_key: bytes
    session_key: bytes


# ─── framing ──────────────────────────────────────────────────────────────


async def read_frame(reader: asyncio.StreamReader, *, max_size: int = MAX_MESSAGE,
                     timeout: float = IDLE_TIMEOUT_SEC) -> bytes:
    try:
        header = await asyncio.wait_for(reader.readexactly(2), timeout)
        (size,) = struct.unpack(">H", header)
        if size > max_size:
            raise SessionRefused("frame too large")
        return await asyncio.wait_for(reader.readexactly(size), timeout)
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError) as exc:
        raise SessionRefused("stream ended") from exc


def frame(data: bytes) -> bytes:
    if len(data) > MAX_MESSAGE:
        raise ValueError("frame too large")
    return struct.pack(">H", len(data)) + data


# ─── the session ──────────────────────────────────────────────────────────


class Session:
    """An authenticated connection to one friend house."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 transport: Transport, peer: Hello) -> None:
        self._reader = reader
        self._writer = writer
        self._transport = transport
        self.peer = peer
        self._send_lock = asyncio.Lock()

    @property
    def peer_house_key(self) -> bytes:
        return self.peer.statement.house_key

    async def send(self, kind: Kind, body: bytes = b"") -> None:
        _check_body(kind, body)
        async with self._send_lock:
            self._writer.write(frame(self._transport.encrypt(bytes([kind]) + body)))
            await self._writer.drain()

    async def recv(self, *, timeout: float = IDLE_TIMEOUT_SEC,
                   accept: frozenset[Kind] | None = None) -> tuple[Kind, bytes]:
        """The next frame. With ``accept``, any other kind is refused, and
        no frame larger than the largest accepted body is even read."""
        max_size = MAX_MESSAGE
        if accept is not None:
            max_size = 1 + max(_max_body(k) for k in accept) + TAGLEN
        data = await read_frame(self._reader, max_size=max_size, timeout=timeout)
        try:
            plain = self._transport.decrypt(data)
        except NoiseError as exc:
            raise SessionRefused("frame refused") from exc
        if not plain:
            raise SessionRefused("empty frame")
        try:
            kind = Kind(plain[0])
        except ValueError as exc:
            raise SessionRefused("unknown frame kind") from exc
        if accept is not None and kind not in accept:
            raise SessionRefused(f"{kind.name} isn't expected here")
        body = plain[1:]
        _check_body(kind, body)
        return kind, body

    async def ping(self, *, timeout: float = 60.0) -> float:
        """Round-trip a PING; returns seconds. For checks and the spike rig.

        ``timeout`` bounds the whole round trip, not each frame: other
        frames arriving meanwhile don't extend it."""
        loop = asyncio.get_running_loop()
        token = secrets.token_bytes(8)
        start = loop.time()

        async def _round_trip() -> float:
            await self.send(Kind.PING, token)
            answered = 0
            while True:
                kind, body = await self.recv(timeout=timeout)
                if kind is Kind.PONG and body == token:
                    return loop.time() - start
                if kind is Kind.PING:
                    answered += 1
                    if answered > PONGS_PER_WAIT:
                        raise SessionRefused("too many pings")
                    await self.send(Kind.PONG, body)

        try:
            return await asyncio.wait_for(_round_trip(), timeout)
        except asyncio.TimeoutError as exc:
            raise SessionRefused("no answer to the ping in time") from exc

    async def close(self) -> None:
        # Bounded: a peer that stopped reading must not hold the closer
        # (its BYE would wait on a full buffer for ever).
        try:
            await asyncio.wait_for(self.send(Kind.BYE), CLOSE_DEADLINE_SEC)
        except Exception:  # noqa: BLE001 — closing a broken stream is fine
            pass
        self._writer.close()
        try:
            await asyncio.wait_for(self._writer.wait_closed(), CLOSE_DEADLINE_SEC)
        except Exception:  # noqa: BLE001 — already gone
            pass


def _max_body(kind: Kind) -> int:
    rule = _BODY_SIZES[kind]
    return rule if isinstance(rule, int) else rule[1]


#: How long :meth:`Session.close` waits for its BYE and for the stream.
CLOSE_DEADLINE_SEC = 5.0
#: Pings a waiting side answers before it gives up on the wait: a friend
#: that keeps pinging cannot keep a wait going for ever.
PONGS_PER_WAIT = 16


def _check_body(kind: Kind, body: bytes) -> None:
    rule = _BODY_SIZES[kind]
    if isinstance(rule, int):
        ok = len(body) == rule
    else:
        ok = rule[0] <= len(body) <= rule[1]
    if not ok:
        raise SessionRefused(f"{kind.name} body has the wrong size")


# ─── the handshake ────────────────────────────────────────────────────────


async def initiate(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    keys: fid.HouseKeys,
    me: Hello,
    friend: Friend,
) -> Session:
    """Open a session to ``friend`` over an already-connected stream."""
    hs = Handshake("IK", initiator=True, prologue=PROLOGUE, static=keys.session,
                   remote_static=friend.session_key)
    try:
        writer.write(PREFACE + frame(hs.write_message(me.to_bytes())))
        await writer.drain()
        msg2 = await read_frame(reader, max_size=_MSG2_SIZE, timeout=HANDSHAKE_TIMEOUT_SEC)
        peer = Hello.parse(hs.read_message(msg2))
    except (NoiseError, ConnectionError) as exc:
        raise SessionRefused("handshake failed") from exc
    _check_peer(peer, friend)
    return Session(reader, writer, hs.transport(), peer)


async def respond(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    keys: fid.HouseKeys,
    me: Hello,
    friend_for: Callable[[bytes], Awaitable[Friend | None]],
) -> Session:
    """Answer a caller. ``friend_for(session_key)`` looks the caller up in
    the CURRENT friend list; a caller who isn't there is refused before its
    hello is even parsed."""
    try:
        preface = await asyncio.wait_for(reader.readexactly(len(PREFACE)), HANDSHAKE_TIMEOUT_SEC)
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError) as exc:
        raise SessionRefused("no preface") from exc
    if preface != PREFACE:
        raise SessionRefused("unknown protocol version")
    msg1 = await read_frame(reader, max_size=_MSG1_SIZE, timeout=HANDSHAKE_TIMEOUT_SEC)
    hs = Handshake("IK", initiator=False, prologue=PROLOGUE, static=keys.session)
    try:
        payload = hs.read_message(msg1)
    except NoiseError as exc:
        raise SessionRefused("handshake failed") from exc
    caller_session_key = hs.remote_static
    assert caller_session_key is not None
    friend = await friend_for(caller_session_key)
    if friend is None:
        raise SessionRefused("not a friend")
    peer = Hello.parse(payload)
    _check_peer(peer, friend)
    try:
        writer.write(frame(hs.write_message(me.to_bytes())))
        await writer.drain()
    except ConnectionError as exc:
        raise SessionRefused("stream ended") from exc
    return Session(reader, writer, hs.transport(), peer)


def _check_peer(peer: Hello, friend: Friend) -> None:
    """The hello must be signed by the friend's house key and name the very
    session key the Noise handshake authenticated."""
    if not secrets.compare_digest(peer.statement.house_key, friend.house_key):
        raise SessionRefused("hello from a different house")
    if not secrets.compare_digest(peer.statement.session_key, friend.session_key):
        raise SessionRefused("hello names a different session key")
