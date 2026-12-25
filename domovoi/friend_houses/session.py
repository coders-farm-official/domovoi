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

Since 1.6.0 an upgraded house speaks ``DFH2`` too (design note PQ-HYBRID,
docs/FRIEND_HOUSES_WIRE.md): the same IK handshake with prologue
``domovoi-fh-session-v2-pq``, a v2 hello, the caller's ML-KEM-768
encapsulation key in message 1 and the answerer's ciphertext in message 2;
the transport keys come from :func:`domovoi.friend_houses.pq.combine`, and
each side rekeys its sending direction with a ``REKEY`` frame. Who calls
with which, and when a call may fall back, is in
:mod:`domovoi.friend_houses.connect` (:func:`dial`) and
:mod:`domovoi.friend_houses.hybrid`.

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
from domovoi.friend_houses import pq
from domovoi.friend_houses.noise import MAX_MESSAGE, TAGLEN, Handshake, NoiseError, Transport

PREFACE = b"DFH1"
PROLOGUE = b"domovoi-fh-session-v1"
# 1.6.0, the hybrid handshake (PQ-HYBRID 2): its own preface and prologue,
# so a DFH2 transcript can never be mixed with a DFH1 one.
PREFACE_PQ = b"DFH2"
PROLOGUE_PQ = b"domovoi-fh-session-v2-pq"
HANDSHAKE_TIMEOUT_SEC = 30.0
IDLE_TIMEOUT_SEC = 120.0

_HELLO = struct.Struct(f">{fid.STATEMENT_SIZE}s{fid.EPOCH_BYTES}s")
_HELLO_V2 = struct.Struct(f">{fid.STATEMENT_V2_SIZE}s{fid.EPOCH_BYTES}s")
# Noise IK message 1 = e (32) + encrypted s (32 + 16) + encrypted payload.
_MSG1_SIZE = 32 + 32 + TAGLEN + _HELLO.size + TAGLEN
# Message 2 = e (32) + encrypted payload.
_MSG2_SIZE = 32 + _HELLO.size + TAGLEN
# DFH2: message 1's payload is the v2 hello, the ML-KEM version byte and
# the caller's ML-KEM-768 encapsulation key; message 2's the v2 hello and
# the ciphertext. Fixed sizes, checked before anything is parsed.
_PQ_MSG1_PAYLOAD = _HELLO_V2.size + 1 + pq.EK_SIZE
_PQ_MSG2_PAYLOAD = _HELLO_V2.size + pq.CT_SIZE
_MSG1_SIZE_PQ = 32 + 32 + TAGLEN + _PQ_MSG1_PAYLOAD + TAGLEN
_MSG2_SIZE_PQ = 32 + _PQ_MSG2_PAYLOAD + TAGLEN


class Kind(enum.IntEnum):
    PING = 0x10
    PONG = 0x11
    # DFH2 only (1.6.0): the sender's last frame under its old sending key;
    # the receiver rekeys its receiving direction right after it.
    REKEY = 0x12
    IM_BACK = 0x30  # "I'm online again": flush your outbox to me now
    # Friending (F2): the inviting house accepted. Body: the private half of
    # the Tor client key it authorized, so the asker can reach its onion.
    ACCEPT = 0x40
    ACCEPT_OK = 0x41
    # The asking house will not have this friendship (it has no such request,
    # or it expired): said over the authenticated session, so it is their
    # word, unlike a dropped or unanswered connection.
    ACCEPT_NO = 0x42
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
#: 4 = "I speak DFH2" (1.6.0, PQ-HYBRID 5.2). Sent only by a house whose
#: core and listener both passed the ML-KEM start-up check.
PROTO_PQ = 4
#: Set by the core's service (never by the listener): whether this house
#: passed the start-up check on both sides and so says CAPS 4.
HOUSE: dict[str, bool] = {"pq": False}


def proto_sent() -> int:
    """What this house's CAPS says now: 4 when it speaks DFH2, else 3."""
    return PROTO_PQ if HOUSE["pq"] else PROTO_DIRECT

DIRECT_BODY_MIN = 20
DIRECT_BODY_MAX = 4096
CAPS_BODY_MAX = 3 + 32 * 33

# The exact body size each kind must have, or (min, max) for a capped one.
_BODY_SIZES: dict[Kind, int | tuple[int, int]] = {
    Kind.PING: 8,
    Kind.PONG: 8,
    Kind.REKEY: 0,
    Kind.IM_BACK: 0,
    Kind.ACCEPT: 32,
    Kind.ACCEPT_OK: 0,
    Kind.ACCEPT_NO: 0,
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


class AcceptRefused(SessionRefused):
    """The asking house answered ``ACCEPT_NO``."""


class ClosedBeforeAnswer(SessionRefused):
    """The stream ended before a complete message 2 arrived: the one case
    in which a DFH2 caller may fall back to DFH1 (PQ-HYBRID 5.2, H1). A
    timeout, a refused message 2 or a failed first frame is NOT this."""


class PinnedRefused(SessionRefused):
    """A friend pinned to DFH2 called with DFH1 (and no admin allowance
    lasts for it): refused without a word; the listener tells the core,
    which shows "Can't connect safely" on the friend's card."""

    def __init__(self, house_key: bytes) -> None:
        super().__init__("a friend pinned to DFH2 called with DFH1")
        self.house_key = house_key


@dataclass(frozen=True)
class Hello:
    statement: fid.AddressStatement
    epoch: bytes

    def to_bytes(self) -> bytes:
        layout = _HELLO_V2 if self.statement.version == fid.STATEMENT_V2 else _HELLO
        return layout.pack(self.statement.to_bytes(), self.epoch)

    @classmethod
    def parse(cls, data: bytes, *, v2: bool = False) -> Hello:
        """A DFH1 hello (a v1 statement) or, with ``v2``, a DFH2 one (a v2
        statement): each preface takes exactly its own layout."""
        layout = _HELLO_V2 if v2 else _HELLO
        if len(data) != layout.size:
            raise SessionRefused("hello has the wrong size")
        raw_statement, epoch = layout.unpack(data)
        statement = fid.AddressStatement.parse(raw_statement)
        if statement is None:
            raise SessionRefused("hello carries a bad statement")
        return cls(statement, epoch)


@dataclass(frozen=True)
class Friend:
    """What a house knows about a current friend.

    The 1.6.0 fields (PQ-HYBRID 3, 5): ``pq_pinned`` once the friend was
    seen to speak DFH2 (a DFH1 call from it is then refused, unless
    ``classical_ok``: an admin's allowance that hasn't ended),
    ``pq_commit`` its sticky ML-DSA commitment, and ``v2_seen`` once it
    showed a v2 statement (a v1 one is then never taken as its address)."""

    house_key: bytes
    session_key: bytes
    pq_pinned: bool = False
    classical_ok: bool = False
    pq_commit: bytes | None = None
    v2_seen: bool = False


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
        loop_time = _now()
        self._opened_at = loop_time
        self._rekeyed_at = loop_time
        # The CAPS body this side already sent on this connection (the DFH1
        # fallback's gate sends one first): a second is never sent, because
        # the answering listener closes on a second CAPS.
        self.caps_sent: bytes | None = None
        # Set on a session an upgraded house opened: a close after its CAPS
        # is a failed call, never a sign of a house before 1.5.0 (H1).
        self.no_legacy = False
        # The onion this house dialled (connect.open_session), None on a
        # session it answered: a same-time statement naming another address
        # is the friend moving it only as an answer to a call on another one.
        self.dialled_onion: bytes | None = None

    @property
    def hybrid(self) -> bool:
        """Whether this connection runs on hybrid (X25519 + ML-KEM) keys."""
        return self._transport.hybrid

    @property
    def handshake_hash(self) -> bytes:
        return self._transport.handshake_hash

    @property
    def peer_house_key(self) -> bytes:
        return self.peer.statement.house_key

    def _rekey_due(self) -> bool:
        return self._transport.hybrid and (
            self._transport.sent_since_rekey >= pq.REKEY_FRAMES
            or _now() - self._rekeyed_at >= pq.REKEY_SECONDS)

    async def send(self, kind: Kind, body: bytes = b"") -> None:
        _check_body(kind, body)
        if kind is Kind.REKEY:
            raise ValueError("REKEY is sent by the session itself")
        if kind is Kind.CAPS:
            if self.caps_sent is not None:
                return  # one CAPS per connection: the gate's already went
            self.caps_sent = body
        async with self._send_lock:
            if self._transport.hybrid and _now() - self._opened_at >= pq.MAX_CONNECTION_SECONDS:
                raise SessionRefused("the connection is too old; dial again")
            if self._rekey_due():
                # The last frame under the old key, then the switch (2.3).
                self._writer.write(frame(self._transport.encrypt(bytes([Kind.REKEY]))))
                self._transport.rekey_send()
                self._rekeyed_at = _now()
            self._writer.write(frame(self._transport.encrypt(bytes([kind]) + body)))
            await self._writer.drain()

    async def recv(self, *, timeout: float = IDLE_TIMEOUT_SEC,
                   accept: frozenset[Kind] | None = None) -> tuple[Kind, bytes]:
        """The next frame. With ``accept``, any other kind is refused, and
        no frame larger than the largest accepted body is even read."""
        max_size = MAX_MESSAGE
        if accept is not None:
            max_size = 1 + max(_max_body(k) for k in accept) + TAGLEN
        while True:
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
            if kind is not Kind.REKEY:
                break
            # DFH2 only, empty body: the other end's sending key changes now.
            if not self._transport.hybrid or len(plain) != 1:
                raise SessionRefused("REKEY isn't expected here")
            self._transport.rekey_recv()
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


def _now() -> float:
    import time

    return time.monotonic()


async def initiate(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    keys: fid.HouseKeys,
    me: Hello,
    friend: Friend,
    hybrid: bool = False,
) -> Session:
    """Open a session to ``friend`` over an already-connected stream.

    With ``hybrid`` (``me`` then carries a v2 statement) it speaks DFH2:
    a fresh ML-KEM-768 key goes in message 1 and the session runs on the
    combined keys. :class:`ClosedBeforeAnswer` means the stream ended
    before a complete message 2 (an older house closes on ``DFH2``); every
    other failure is a plain :class:`SessionRefused`."""
    if hybrid:
        return await _initiate_hybrid(reader, writer, keys=keys, me=me, friend=friend)
    hs = Handshake("IK", initiator=True, prologue=PROLOGUE, static=keys.session,
                   remote_static=friend.session_key)
    try:
        writer.write(PREFACE + frame(hs.write_message(me.to_bytes())))
        await writer.drain()
    except ConnectionError as exc:
        raise ClosedBeforeAnswer("the stream closed before message 2") from exc
    msg2 = await _read_answer(reader, _MSG2_SIZE)
    try:
        peer = Hello.parse(hs.read_message(msg2))
    except NoiseError as exc:
        raise SessionRefused("handshake failed") from exc
    _check_peer(peer, friend, hybrid=False)
    return Session(reader, writer, hs.transport(), peer)


async def _read_answer(reader: asyncio.StreamReader, max_size: int) -> bytes:
    """Message 2, telling a close before it is complete apart from the
    rest (only that close allows a fallback, H1)."""
    try:
        header = await asyncio.wait_for(reader.readexactly(2), HANDSHAKE_TIMEOUT_SEC)
        (size,) = struct.unpack(">H", header)
        if size > max_size:
            raise SessionRefused("frame too large")
        return await asyncio.wait_for(reader.readexactly(size), HANDSHAKE_TIMEOUT_SEC)
    except (asyncio.IncompleteReadError, ConnectionError) as exc:
        raise ClosedBeforeAnswer("the stream closed before message 2") from exc
    except asyncio.TimeoutError as exc:
        raise SessionRefused("no answer in time") from exc


async def _initiate_hybrid(reader, writer, *, keys: fid.HouseKeys, me: Hello, friend: Friend) -> Session:
    if me.statement.version != fid.STATEMENT_V2:
        raise ValueError("a DFH2 hello carries a v2 statement")
    hs = Handshake("IK", initiator=True, prologue=PROLOGUE_PQ, static=keys.session,
                   remote_static=friend.session_key)
    try:
        private, ek = pq.generate()
    except pq.PQUnavailable as exc:
        raise SessionRefused("this house can't do ML-KEM now") from exc
    try:
        writer.write(PREFACE_PQ + frame(hs.write_message(me.to_bytes() + bytes([pq.PQ_VERSION]) + ek)))
        await writer.drain()
    except ConnectionError as exc:
        raise ClosedBeforeAnswer("the stream closed before message 2") from exc
    msg2 = await _read_answer(reader, _MSG2_SIZE_PQ)
    # From here on a failure is never a fallback: message 2 arrived whole.
    try:
        payload = hs.read_message(msg2)
    except NoiseError as exc:
        raise SessionRefused("handshake failed") from exc
    if len(payload) != _PQ_MSG2_PAYLOAD:
        raise SessionRefused("message 2 has the wrong size")
    peer = Hello.parse(payload[:_HELLO_V2.size], v2=True)
    ct = payload[_HELLO_V2.size:]
    _check_peer(peer, friend, hybrid=True)
    try:
        ss = pq.decapsulate(private, ct)
    except pq.PQRefused as exc:
        raise SessionRefused("handshake failed") from exc
    del private
    return Session(reader, writer, hs.hybrid_transport(ss, ek, ct, pq.LABEL_SESSION), peer)


async def respond(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    *,
    keys: fid.HouseKeys,
    me: Hello,
    friend_for: Callable[[bytes], Awaitable[Friend | None]],
    me_v2: Hello | None = None,
    answer_for: Callable[[Friend], tuple[Hello, Hello | None] | None] | None = None,
) -> Session:
    """Answer a caller. ``friend_for(session_key)`` looks the caller up in
    the CURRENT friend list; a caller who isn't there is refused before its
    hello is even parsed.

    ``answer_for(friend)``, called once the caller is known and before any
    hello is written, may name the hellos to answer THIS friend with instead
    of ``me`` and ``me_v2`` (a friend being moved to another address of this
    house); it may raise :class:`SessionRefused`.

    ``me_v2`` (this house's v2 hello) is given only when this house passed
    the ML-KEM start-up check in the core AND the listener (M2): then
    ``DFH2`` is answered, and a ``DFH1`` call from a friend pinned to DFH2
    is refused (unless an admin's allowance for it lasts). Without it,
    ``DFH2`` is refused like any unknown preface, before message 2, so the
    caller may fall back."""
    try:
        preface = await asyncio.wait_for(reader.readexactly(len(PREFACE)), HANDSHAKE_TIMEOUT_SEC)
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError) as exc:
        raise SessionRefused("no preface") from exc
    hybrid = preface == PREFACE_PQ and me_v2 is not None
    if preface != PREFACE and not hybrid:
        raise SessionRefused("unknown protocol version")
    msg1 = await read_frame(reader, max_size=_MSG1_SIZE_PQ if hybrid else _MSG1_SIZE,
                            timeout=HANDSHAKE_TIMEOUT_SEC)
    hs = Handshake("IK", initiator=False, prologue=PROLOGUE_PQ if hybrid else PROLOGUE,
                   static=keys.session)
    try:
        payload = hs.read_message(msg1)
    except NoiseError as exc:
        raise SessionRefused("handshake failed") from exc
    caller_session_key = hs.remote_static
    assert caller_session_key is not None
    friend = await friend_for(caller_session_key)
    if friend is None:
        raise SessionRefused("not a friend")
    if answer_for is not None:
        chosen = answer_for(friend)
        if chosen is not None:
            me, chosen_v2 = chosen
            if hybrid:
                if chosen_v2 is None:
                    raise SessionRefused("no hybrid statement for that address")
                me_v2 = chosen_v2
    if not hybrid:
        if me_v2 is not None and friend.pq_pinned and not friend.classical_ok:
            raise PinnedRefused(friend.house_key)
        peer = Hello.parse(payload)
        _check_peer(peer, friend, hybrid=False)
        answer = me.to_bytes()
        transport = None
    else:
        if len(payload) != _PQ_MSG1_PAYLOAD or payload[_HELLO_V2.size] != pq.PQ_VERSION:
            raise SessionRefused("message 1 has the wrong size")
        peer = Hello.parse(payload[:_HELLO_V2.size], v2=True)
        _check_peer(peer, friend, hybrid=True)
        ek = payload[_HELLO_V2.size + 1:]
        # Only now, for a current friend: FIPS 203's key check, then one
        # encapsulation (L2: a bad key is a silent close, never a crash).
        try:
            ss, ct = pq.encapsulate(ek)
        except pq.PQRefused as exc:
            raise SessionRefused("handshake failed") from exc
        answer = me_v2.to_bytes() + ct
        transport = (ss, ek, ct)
    try:
        writer.write(frame(hs.write_message(answer)))
        await writer.drain()
    except ConnectionError as exc:
        raise SessionRefused("stream ended") from exc
    if transport is None:
        return Session(reader, writer, hs.transport(), peer)
    ss, ek, ct = transport
    return Session(reader, writer, hs.hybrid_transport(ss, ek, ct, pq.LABEL_SESSION), peer)


def _check_peer(peer: Hello, friend: Friend, *, hybrid: bool) -> None:
    """The hello must be signed by the friend's house key and name the very
    session key the Noise handshake authenticated. Since 1.6.0 also: a v2
    statement must carry the friend's pinned ML-DSA commitment (sticky from
    first sight, H2), and a friend that showed a v2 statement isn't taken
    on a v1 one, except on a DFH1 call an admin allowed."""
    if not secrets.compare_digest(peer.statement.house_key, friend.house_key):
        raise SessionRefused("hello from a different house")
    if not secrets.compare_digest(peer.statement.session_key, friend.session_key):
        raise SessionRefused("hello names a different session key")
    statement = peer.statement
    if statement.version >= fid.STATEMENT_V2:
        if friend.pq_commit is not None and not secrets.compare_digest(statement.pq_commit, friend.pq_commit):
            raise SessionRefused("hello names a different security key")
    elif friend.v2_seen and not (friend.classical_ok and not hybrid):
        raise SessionRefused("an older statement from a friend that showed a newer one")


async def caps_gate(sess: Session, caps_body: bytes, *, timeout: float = 60.0) -> None:
    """The DFH1 fallback's check (PQ-HYBRID 5.2, H1): this house's CAPS
    (saying ``proto 4``) and a PING, and nothing else until the PONG. A
    house that speaks DFH2 closes here instead of answering (the caller
    should have used DFH2: someone cut that call); a 1.5.0-or-later house
    without it answers. Raises :class:`SessionRefused` for anything but
    the PONG: a failed call, never a sign of an older house."""
    token = secrets.token_bytes(8)
    sess.no_legacy = True

    async def _wait() -> None:
        await sess.send(Kind.CAPS, caps_body)
        await sess.send(Kind.PING, token)
        answered = 0
        while True:
            kind, body = await sess.recv(timeout=timeout, accept=frozenset({Kind.PONG, Kind.PING, Kind.BYE}))
            if kind is Kind.PONG and body == token:
                return
            if kind is Kind.BYE:
                raise SessionRefused("closed at the CAPS check")
            if kind is Kind.PING:
                answered += 1
                if answered > PONGS_PER_WAIT:
                    raise SessionRefused("too many pings")
                await sess.send(Kind.PONG, body)

    try:
        await asyncio.wait_for(_wait(), timeout)
    except (asyncio.TimeoutError, ConnectionError, OSError) as exc:
        raise SessionRefused("no answer to the CAPS check") from exc
