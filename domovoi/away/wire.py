"""The away chat wire, as pure functions: no sockets, no clock, no files.

Away chat (1.5.0) lets a paired phone chat with its own house over a Tor
onion service of its own (design note AWAY-CHAT-WIRE, kept outside the
repo; docs/SECURITY_PRIVACY.md, "Away chat"). Everything here reads bytes
a phone sent, so it is written to be fuzzed (``domovoi/tests/fuzz_targets.py``,
target ``away_wire``) and runs inside the Friend Houses listener's
container (``listener_runtime.SOURCES``): standard library only.

On the wire::

    phone -> "DAC1"                               4-byte preface
    phone -> frame(Noise IK message 1)            payload: PHONE_HELLO
    house -> frame(Noise IK message 2)            payload: HOUSE_HELLO
    either-> frame(Noise transport message)       payload: one message

Since 1.6.0 the hybrid version (design note PQ-HYBRID 2, 5.3;
docs/FRIEND_HOUSES_WIRE.md "Away chat: DAC2")::

    phone -> "DAC2"
    phone -> frame(IK message 1)   payload: PHONE_HELLO (proto 2) || 0x01 || ek (1,184)
    house -> frame(IK message 2)   payload: HOUSE_HELLO (proto 2) || ct (1,088)

with prologue ``domovoi-away-v2-pq`` and the transport keyed by the hybrid
combiner (label ``away``); each side rekeys its sending direction with a
``REKEY`` message (phone 0x05, house 0x86) every 65,536 messages or 10
minutes. DAC1 is unchanged; its PHONE_HELLO says proto 1 only.

A frame is a 2-byte big-endian length (1..65535) and that many bytes. A
message is a 6-byte header (``kind u8``, ``req u32``, ``flags u8``) and a
body. Two kinds of failure, and they never mix:

* :class:`ProtocolError`: the stream is wrong (a bad header, an unknown
  kind, a picture piece that doesn't fit). The house closes the
  connection and says nothing.
* :class:`BadRequest`: a well-formed request asks for something it may not
  (``code`` is ``bad_request`` or ``too_large``). The house answers it with
  an ``ERR`` and the connection stays open.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
from dataclasses import dataclass, field
from typing import Any

PREFACE = b"DAC1"
PROLOGUE = b"domovoi-away-v1"
PROTO = 1
PREFACE_PQ = b"DAC2"
PROLOGUE_PQ = b"domovoi-away-v2-pq"
PROTO_PQ = 2
#: ML-KEM-768 sizes (FIPS 203), as domovoi.friend_houses.pq has them.
EK_SIZE = 1184
CT_SIZE = 1088
PQ_VERSION = 1
#: The first app version of each platform that speaks DAC2 (the two apps'
#: versions are independent). A DAC1 hello from a version at or above it
#: is a forced fallback: the house pins that phone and closes before
#: message 2 (PQ-HYBRID 5.3, H1). Android 1.6.0 is the first Android
#: release with DAC2; the iPhone app's first store release, 1.0.0, ships
#: with it (its version numbers are its own). A 1.0.0 iPhone test build
#: from before DAC2 is refused away until the release replaces it.
DAC2_FIRST_VERSION: dict[str, str | None] = {"android": "1.6.0", "iphone": "1.0.0"}

TAGLEN = 16
MAX_FRAME = 65535
#: The most plaintext one transport message carries.
MAX_PLAINTEXT = MAX_FRAME - TAGLEN

# PHONE_HELLO: proto u16, platform u8, ver_len u8, version.
HELLO_MIN = 4
HELLO_MAX = 4 + 32
PLATFORMS = {1: "android", 2: "iphone"}
_VERSION = re.compile(rb"^[0-9A-Za-z.+\-]*\Z")
# Noise IK message 1 = e (32) + encrypted s (32 + 16) + encrypted payload.
MSG1_MIN = 32 + 32 + TAGLEN + HELLO_MIN + TAGLEN
MSG1_MAX = 32 + 32 + TAGLEN + HELLO_MAX + TAGLEN
MSG1_MIN_PQ = MSG1_MIN + 1 + EK_SIZE
MSG1_MAX_PQ = MSG1_MAX + 1 + EK_SIZE

MAX_PICTURE = 1_048_576
HOUSE_HELLO = struct.pack(">HI", PROTO, MAX_PICTURE)
HOUSE_HELLO_PQ = struct.pack(">HI", PROTO_PQ, MAX_PICTURE)

# The header.
_HEADER = struct.Struct(">BIB")
HEADER_SIZE = _HEADER.size
FLAG_MORE = 0x01

# Phone -> house.
REQ = 0x01
BLOB = 0x02
PING = 0x03
BYE = 0x04
REKEY = 0x05  # DAC2 only: the phone's last message under its old sending key
PHONE_KINDS = frozenset({REQ, BLOB, PING, BYE})
PHONE_KINDS_PQ = PHONE_KINDS | {REKEY}
# House -> phone.
RESP = 0x81
EVENT = 0x82
ERR = 0x83
PONG = 0x84
HOUSE_BYE = 0x85
HOUSE_REKEY = 0x86  # DAC2 only

#: A REQ's JSON, all its pieces together.
MAX_REQ = 160 * 1024
#: A RESP's JSON, all its pieces together.
MAX_RESP = 1024 * 1024
#: One BLOB's picture bytes.
MAX_BLOB_PIECE = 65_000
#: Past this much of an over-long REQ, the house stops reading and closes.
MAX_REQ_DISCARD = 1024 * 1024

MAX_DEPTH = 4
MAX_TEXT = 32_000
MAX_LIMIT = 50
MAX_CHAT_ID = 2**63 - 1
MAX_GRANT = 256
MAX_CURSOR = 200
MAX_VERSION = 32

#: The closed request set. ``away.leave`` (the phone turns away chat off for
#: itself, from away) is answered by the core, never the chat code.
OPS = ("chat.list", "chat.history", "chat.send", "chat.stream", "chat.cancel", "chat.lookup", "away.leave",
       "call.listen", "call.start", "call.answer", "call.decline", "call.media", "call.result", "call.hangup")
LEAVE = "away.leave"
#: The answer to a web-lookup permission card (1.6.0): ``chat.lookup``.
LOOKUP = "chat.lookup"
#: Its decisions, the home route's (``POST /api/chat/threads/{id}/lookups/{message_id}``).
LOOKUP_DECISIONS = ("once", "chat", "no")
PICTURE_TYPES = ("jpeg", "webp")

# ─── Calls from away (1.6.0, design note CALLS.md 8.2) ────────────────────
#: The call requests. Answered by the core (domovoi/calls_away.py), never
#: the chat code. No proto change: an older house answers them
#: ``ERR bad_request`` (unknown op) and the app hides away calling.
CALL_OPS = ("call.listen", "call.start", "call.answer", "call.decline", "call.media", "call.result",
            "call.hangup")
#: What a ring-only connection (the always-on away ringing link, CALLS.md
#: 5.5, Security's C4) may ask: never call.start, never a chat op.
RING_ONLY_OPS = frozenset({"call.listen", "call.answer", "call.decline", "call.media", "call.result",
                           "call.hangup"})
#: A call id: 32 random bytes, unpadded base64url (domovoi/calls.py).
_CALL_ID = re.compile(r"^[A-Za-z0-9_\-]{43}\Z")
#: 32 bytes, unpadded base64url: a key, a token half, a pq half.
_B64_32 = re.compile(r"^[A-Za-z0-9_\-]{43}\Z")
_ROOM_ID = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}\Z")
MAX_CALL_CANDIDATES = 16
CANDIDATE_KINDS = ("lan", "ipv6", "upnp", "forward", "stun", "guess", "cached")
DECLINE_REASONS = ("declined", "busy")
#: call.result's ``step`` (how it connected) or ``reason`` (why not).
RESULT_STEPS = ("dial", "ipv6", "punch")
RESULT_REASONS = ("no_direct_path", "link_lost", "timeout", "udp_blocked", "cancelled", "failed")
_IPISH = re.compile(r"^[0-9A-Fa-f:.]{2,45}\Z")

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_SHA256 = re.compile(r"^[0-9a-f]{64}\Z")
_CURSOR = re.compile(r"^[A-Za-z0-9_\-]{1,200}\Z")
_GRANT = re.compile(r"^[\x21-\x7e]{1,256}\Z")


class ProtocolError(Exception):
    """The stream broke the protocol: close it without a word."""


class BadRequest(Exception):
    """A well-formed request that is refused: an ``ERR`` with ``code``."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


# ─── the hello ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PhoneHello:
    proto: int
    platform: str
    version: str


def parse_phone_hello(data: bytes, *, proto: int = PROTO) -> PhoneHello:
    """PHONE_HELLO, exactly: ``proto u16`` (1 on DAC1, 2 on DAC2),
    ``platform u8`` (1 Android, 2 iPhone), ``ver_len u8`` (0..32), then
    ``version`` in ``[0-9A-Za-z.+-]``. Anything else is a :class:`ProtocolError`."""
    if not HELLO_MIN <= len(data) <= HELLO_MAX:
        raise ProtocolError("hello has the wrong size")
    said, platform, ver_len = struct.unpack(">HBB", data[:4])
    if said != proto:
        raise ProtocolError("a proto this house doesn't speak")
    if platform not in PLATFORMS:
        raise ProtocolError("unknown platform")
    if ver_len > MAX_VERSION or len(data) != 4 + ver_len:
        raise ProtocolError("hello has the wrong size")
    version = data[4:]
    if not _VERSION.match(version):
        raise ProtocolError("bad version")
    return PhoneHello(said, PLATFORMS[platform], version.decode("ascii"))


def split_pq_payload(payload: bytes) -> tuple[bytes, bytes]:
    """DAC2 message 1's payload as ``(PHONE_HELLO, ek)``: the hello, the
    ML-KEM version byte (1) and the 1,184-byte key. A :class:`ProtocolError`
    for anything else."""
    if not HELLO_MIN + 1 + EK_SIZE <= len(payload) <= HELLO_MAX + 1 + EK_SIZE:
        raise ProtocolError("message 1 has the wrong size")
    hello, version, ek = payload[:-EK_SIZE - 1], payload[-EK_SIZE - 1], payload[-EK_SIZE:]
    if version != PQ_VERSION:
        raise ProtocolError("an ML-KEM version this house doesn't speak")
    return hello, ek


def speaks_dac2(hello: PhoneHello) -> bool:
    """Whether the app that sent this (authenticated) hello is a release
    that speaks DAC2 (:data:`DAC2_FIRST_VERSION`)."""
    floor = DAC2_FIRST_VERSION.get(hello.platform)
    if floor is None:
        return False

    def _v(text: str) -> tuple[int, ...] | None:
        m = re.match(r"^(\d{1,6})(?:\.(\d{1,6}))?(?:\.(\d{1,6}))?", text)
        return tuple(int(g) if g else 0 for g in m.groups()) if m else None

    have, need = _v(hello.version), _v(floor)
    return have is not None and need is not None and have >= need


def encode_phone_hello(platform: int = 1, version: str = "", *, proto: int = PROTO) -> bytes:
    """For tests and the loopback client."""
    raw = version.encode("ascii")
    return struct.pack(">HBB", proto, platform, len(raw)) + raw


def parse_house_hello(data: bytes) -> tuple[int, int]:
    """For tests and the loopback client: ``(proto, max_picture)`` (DAC2:
    the first 6 bytes of message 2's payload; the ciphertext follows)."""
    if len(data) != len(HOUSE_HELLO):
        raise ProtocolError("house hello has the wrong size")
    return struct.unpack(">HI", data)


# ─── frames and headers ───────────────────────────────────────────────────


def frame(data: bytes) -> bytes:
    if not 1 <= len(data) <= MAX_FRAME:
        raise ValueError("a frame is 1..65535 bytes")
    return struct.pack(">H", len(data)) + data


def frame_size(header: bytes, *, max_size: int = MAX_FRAME, min_size: int = 1) -> int:
    """The length a 2-byte frame header announces; zero, or outside
    ``min_size..max_size``, is a :class:`ProtocolError`."""
    if len(header) != 2:
        raise ProtocolError("short frame header")
    (size,) = struct.unpack(">H", header)
    if size == 0 or size < min_size or size > max_size:
        raise ProtocolError("frame size out of range")
    return size


@dataclass(frozen=True)
class Message:
    kind: int
    req: int
    more: bool
    body: bytes


def parse_message(plain: bytes, *, hybrid: bool = False) -> Message:
    """One phone message (a decrypted transport payload), its header
    checked: a known phone kind, flags with only MORE, ``req`` zero exactly
    for PING, BYE and (DAC2 only) REKEY (empty, never MORE), and a BLOB at
    least an offset and one byte, at most :data:`MAX_BLOB_PIECE` bytes of
    picture."""
    if len(plain) < HEADER_SIZE:
        raise ProtocolError("short message")
    kind, req, flags = _HEADER.unpack_from(plain)
    body = plain[HEADER_SIZE:]
    if kind not in (PHONE_KINDS_PQ if hybrid else PHONE_KINDS):
        raise ProtocolError("unknown message kind")
    if flags & ~FLAG_MORE:
        raise ProtocolError("unknown flags")
    more = bool(flags & FLAG_MORE)
    if kind in (PING, BYE, REKEY):
        if req != 0 or more or body:
            raise ProtocolError("malformed ping or bye")
    elif req == 0:
        raise ProtocolError("req 0 is for ping and bye only")
    if kind == REQ and not body:
        raise ProtocolError("empty request piece")
    if kind == BLOB and not 4 < len(body) <= 4 + MAX_BLOB_PIECE:
        raise ProtocolError("blob piece out of range")
    return Message(kind, req, more, body)


def header(kind: int, req: int, *, more: bool = False) -> bytes:
    return _HEADER.pack(kind, req, FLAG_MORE if more else 0)


def encode_message(kind: int, req: int, body: bytes = b"", *, more: bool = False) -> bytes:
    if not 0 <= req <= 0xFFFFFFFF:
        raise ValueError("req is a u32")
    out = header(kind, req, more=more) + body
    if len(out) > MAX_PLAINTEXT:
        raise ValueError("message too large")
    return out


def split_json(kind: int, req: int, body: bytes) -> list[bytes]:
    """A house JSON body as one message, or several with MORE when it is
    longer than a transport message holds (``RESP`` only: an ``EVENT`` and
    an ``ERR`` are never split, and must fit)."""
    room = MAX_PLAINTEXT - HEADER_SIZE
    if len(body) <= room:
        return [encode_message(kind, req, body)]
    if kind != RESP:
        raise ValueError("only a RESP is split")
    pieces = [body[i:i + room] for i in range(0, len(body), room)]
    return [encode_message(kind, req, p, more=i < len(pieces) - 1) for i, p in enumerate(pieces)]


def blob_body(offset: int, data: bytes) -> bytes:
    return struct.pack(">I", offset) + data


def parse_blob(body: bytes) -> tuple[int, bytes]:
    (offset,) = struct.unpack_from(">I", body)
    return offset, body[4:]


# ─── strict JSON ──────────────────────────────────────────────────────────


def _depth_ok(raw: bytes, limit: int = MAX_DEPTH) -> bool:
    """Whether no object or array in ``raw`` nests deeper than ``limit``,
    before the JSON parser sees it (a deep one would otherwise reach the
    parser's own recursion limit). Brackets inside strings don't count."""
    if raw.count(b"{") + raw.count(b"[") <= limit:
        return True
    depth = 0
    in_string = False
    escaped = False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # quote
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x7B, 0x5B):
            depth += 1
            if depth > limit:
                return False
        elif byte in (0x7D, 0x5D):
            depth -= 1
    return True


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise BadRequest("bad_request", "a key appears twice")
        out[key] = value
    return out


def _no_constants(name: str) -> Any:
    raise BadRequest("bad_request", "NaN and Infinity aren't JSON")


def load_object(raw: bytes, *, max_size: int = MAX_REQ) -> dict[str, Any]:
    """One JSON object from UTF-8 ``raw``: no duplicate keys, nesting at
    most :data:`MAX_DEPTH`, no NaN or Infinity, at most ``max_size``
    bytes. A :class:`BadRequest` otherwise (``too_large`` for the size)."""
    if len(raw) > max_size:
        raise BadRequest("too_large", "the request is too large")
    if not _depth_ok(raw):
        raise BadRequest("bad_request", "nested too deep")
    try:
        text = raw.decode("utf-8")
        doc = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constants)
    except BadRequest:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise BadRequest("bad_request", "not JSON") from exc
    if not isinstance(doc, dict):
        raise BadRequest("bad_request", "not a JSON object")
    return doc


def dump(obj: Any) -> bytes:
    """A house JSON body: compact, UTF-8."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


# ─── the request set ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class Picture:
    type: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Request:
    """One validated request. Only the fields its ``op`` takes are set."""

    op: str
    archived: bool = False
    limit: int = MAX_LIMIT
    cursor: str | None = None
    chat_id: int | None = None
    before_id: int | None = None
    client_id: str | None = None
    text: str = ""
    picture: Picture | None = None
    admin_grant: str | None = None
    message_id: int | None = None
    decision: str | None = None
    # call.* (1.6.0): the request's own fields, validated, as core is told them.
    call: tuple[tuple[str, Any], ...] = ()

    @property
    def call_fields(self) -> dict[str, Any]:
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in self.call}

    def to_json(self) -> dict[str, Any]:
        """The request as core is told it (and :func:`parse_request` reads
        back): only the op's own keys."""
        out: dict[str, Any] = {"op": self.op}
        if self.op == "chat.list":
            out |= {"archived": self.archived, "limit": self.limit, "cursor": self.cursor}
        elif self.op == "chat.history":
            out |= {"chat_id": self.chat_id, "before_id": self.before_id, "limit": self.limit}
        elif self.op == "chat.send":
            out |= {"chat_id": self.chat_id, "client_id": self.client_id, "text": self.text}
            if self.picture is not None:
                out["picture"] = {"type": self.picture.type, "size": self.picture.size,
                                  "sha256": self.picture.sha256}
            if self.admin_grant is not None:
                out["admin_grant"] = self.admin_grant
        elif self.op in ("chat.stream", "chat.cancel"):
            out["chat_id"] = self.chat_id
        elif self.op == LOOKUP:
            out |= {"chat_id": self.chat_id, "message_id": self.message_id, "decision": self.decision}
        elif self.op in CALL_OPS:
            out |= {k: ([dict(c) for c in v] if k == "candidates" else v) for k, v in self.call}
        return out


_KEYS: dict[str, frozenset[str]] = {
    "chat.list": frozenset({"op", "archived", "limit", "cursor"}),
    "chat.history": frozenset({"op", "chat_id", "before_id", "limit"}),
    "chat.send": frozenset({"op", "chat_id", "client_id", "text", "picture", "admin_grant"}),
    "chat.stream": frozenset({"op", "chat_id"}),
    "chat.cancel": frozenset({"op", "chat_id"}),
    LOOKUP: frozenset({"op", "chat_id", "message_id", "decision"}),
    LEAVE: frozenset({"op"}),
    "call.listen": frozenset({"op", "ring_only"}),
    "call.start": frozenset({"op", "room_id", "client_id"}),
    "call.answer": frozenset({"op", "call_id"}),
    "call.decline": frozenset({"op", "call_id", "reason"}),
    "call.media": frozenset({"op", "call_id", "pub", "token_half", "pq_half", "candidates"}),
    "call.result": frozenset({"op", "call_id", "connected", "step", "reason"}),
    "call.hangup": frozenset({"op", "call_id"}),
}
_REQUIRED: dict[str, frozenset[str]] = {
    "chat.list": frozenset({"op"}),
    "chat.history": frozenset({"op", "chat_id"}),
    "chat.send": frozenset({"op", "client_id"}),
    "chat.stream": frozenset({"op", "chat_id"}),
    "chat.cancel": frozenset({"op", "chat_id"}),
    LOOKUP: frozenset({"op", "chat_id", "message_id", "decision"}),
    LEAVE: frozenset({"op"}),
    "call.listen": frozenset({"op"}),
    "call.start": frozenset({"op", "room_id", "client_id"}),
    "call.answer": frozenset({"op", "call_id"}),
    "call.decline": frozenset({"op", "call_id"}),
    "call.media": frozenset({"op", "call_id", "pub", "token_half", "pq_half", "candidates"}),
    "call.result": frozenset({"op", "call_id", "connected"}),
    "call.hangup": frozenset({"op", "call_id"}),
}
assert set(_KEYS) == set(_REQUIRED) == set(OPS)
_PICTURE_KEYS = frozenset({"type", "size", "sha256"})


def _bad(detail: str) -> BadRequest:
    return BadRequest("bad_request", detail)


def _int(doc: dict[str, Any], key: str, lo: int, hi: int, *, default: int | None = None,
         nullable: bool = False) -> int | None:
    if key not in doc:
        return default
    value = doc[key]
    if value is None and nullable:
        return None
    # bool is an int in Python; JSON true is not a number.
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise _bad(f"{key} is out of range")
    return value


def _clean_text(value: str, key: str) -> str:
    """A string the house can store: no lone surrogate (an escaped one
    parses) and no NUL (Postgres text can't hold one)."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _bad(f"{key} isn't valid text") from exc
    if "\x00" in value:
        raise _bad(f"{key} isn't valid text")
    return value


def parse_request(doc: dict[str, Any]) -> Request:
    """A REQ body (already a JSON object) as a :class:`Request`. The
    request set is closed: an unknown op or key, a wrong type or an
    out-of-range field is ``bad_request``; text over its cap or a picture
    over 1 MiB is ``too_large``."""
    op = doc.get("op")
    if not isinstance(op, str) or op not in _KEYS:
        raise _bad("unknown op")
    keys = set(doc)
    if keys - _KEYS[op]:
        raise _bad("unknown key")
    if _REQUIRED[op] - keys:
        raise _bad("a required key is missing")
    if op == LEAVE:
        return Request(op)
    if op in CALL_OPS:
        return Request(op, call=_parse_call(op, doc))
    if op == "chat.list":
        archived = doc.get("archived", False)
        if not isinstance(archived, bool):
            raise _bad("archived is a boolean")
        cursor = doc.get("cursor")
        if cursor is not None and (not isinstance(cursor, str) or not _CURSOR.match(cursor)):
            raise _bad("bad cursor")
        limit = _int(doc, "limit", 1, MAX_LIMIT, default=MAX_LIMIT)
        assert limit is not None
        return Request(op, archived=archived, limit=limit, cursor=cursor)
    if op == "chat.history":
        limit = _int(doc, "limit", 1, MAX_LIMIT, default=MAX_LIMIT)
        assert limit is not None
        return Request(op, chat_id=_int(doc, "chat_id", 1, MAX_CHAT_ID),
                       before_id=_int(doc, "before_id", 1, MAX_CHAT_ID, nullable=True), limit=limit)
    if op in ("chat.stream", "chat.cancel"):
        return Request(op, chat_id=_int(doc, "chat_id", 1, MAX_CHAT_ID))
    if op == LOOKUP:
        decision = doc["decision"]
        if not isinstance(decision, str) or decision not in LOOKUP_DECISIONS:
            raise _bad("decision is once, chat or no")
        return Request(op, chat_id=_int(doc, "chat_id", 1, MAX_CHAT_ID),
                       message_id=_int(doc, "message_id", 1, MAX_CHAT_ID), decision=decision)
    # chat.send
    chat_id = _int(doc, "chat_id", 1, MAX_CHAT_ID, nullable=True)
    client_id = doc["client_id"]
    if not isinstance(client_id, str) or not _UUID.match(client_id):
        raise _bad("client_id is a lower-case UUID")
    text = doc.get("text", "")
    if not isinstance(text, str):
        raise _bad("text is a string")
    if len(text) > MAX_TEXT:
        raise BadRequest("too_large", "the message is too long")
    text = _clean_text(text, "text")
    picture = None
    if doc.get("picture") is not None:
        picture = _parse_picture(doc["picture"])
    if not text.strip() and picture is None:
        raise _bad("a message needs some words or a picture")
    grant = doc.get("admin_grant")
    if grant is not None and (not isinstance(grant, str) or not _GRANT.match(grant)):
        raise _bad("bad admin_grant")
    return Request(op, chat_id=chat_id, client_id=client_id, text=text, picture=picture,
                   admin_grant=grant)


def _call_id(doc: dict[str, Any]) -> str:
    value = doc.get("call_id")
    if not isinstance(value, str) or not _CALL_ID.match(value):
        raise _bad("call_id is 43 characters of base64url")
    return value


def _b64_32(doc: dict[str, Any], key: str) -> str:
    value = doc.get(key)
    if not isinstance(value, str) or not _B64_32.match(value):
        raise _bad(f"{key} is 32 bytes of unpadded base64url")
    return value


def _parse_candidate(raw: Any) -> tuple[tuple[str, Any], ...]:
    """One offered address: ``{"family": 4|6, "kind", "address", "port"}``.
    Only its SHAPE here; whether the house may ever probe it is the
    core's filter (domovoi/calls_away.py ``usable_phone_candidates``)."""
    if not isinstance(raw, dict) or set(raw) != {"family", "kind", "address", "port"}:
        raise _bad("a candidate is {family, kind, address, port}")
    family, kind, address, port = raw["family"], raw["kind"], raw["address"], raw["port"]
    if family not in (4, 6) or isinstance(family, bool):
        raise _bad("candidate family is 4 or 6")
    if not isinstance(kind, str) or kind not in CANDIDATE_KINDS:
        raise _bad("unknown candidate kind")
    if not isinstance(address, str) or not _IPISH.match(address):
        raise _bad("candidate address is an IP address")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 0xFFFF:
        raise _bad("candidate port is out of range")
    return (("family", family), ("kind", kind), ("address", address), ("port", port))


def _parse_call(op: str, doc: dict[str, Any]) -> tuple[tuple[str, Any], ...]:
    """A call request's fields, checked (CALLS.md 8.2)."""
    if op == "call.listen":
        ring_only = doc.get("ring_only", False)
        if not isinstance(ring_only, bool):
            raise _bad("ring_only is a boolean")
        return (("ring_only", ring_only),)
    if op == "call.start":
        room = doc["room_id"]
        if not isinstance(room, str) or not _ROOM_ID.match(room):
            raise _bad("room_id is a room id")
        client_id = doc["client_id"]
        if not isinstance(client_id, str) or not _UUID.match(client_id):
            raise _bad("client_id is a lower-case UUID")
        return (("room_id", room), ("client_id", client_id))
    call_id = _call_id(doc)
    if op in ("call.answer", "call.hangup"):
        return (("call_id", call_id),)
    if op == "call.decline":
        reason = doc.get("reason", "declined")
        if not isinstance(reason, str) or reason not in DECLINE_REASONS:
            raise _bad("reason is declined or busy")
        return (("call_id", call_id), ("reason", reason))
    if op == "call.media":
        raw = doc["candidates"]
        if not isinstance(raw, list) or len(raw) > MAX_CALL_CANDIDATES:
            raise _bad(f"candidates is a list of at most {MAX_CALL_CANDIDATES}")
        cands = tuple(_parse_candidate(c) for c in raw)
        return (("call_id", call_id), ("pub", _b64_32(doc, "pub")), ("token_half", _b64_32(doc, "token_half")),
                ("pq_half", _b64_32(doc, "pq_half")), ("candidates", cands))
    # call.result
    connected = doc["connected"]
    if not isinstance(connected, bool):
        raise _bad("connected is a boolean")
    step, reason = doc.get("step"), doc.get("reason")
    if connected:
        if reason is not None or not isinstance(step, str) or step not in RESULT_STEPS:
            raise _bad("a connected result names its step")
        return (("call_id", call_id), ("connected", True), ("step", step))
    if step is not None or not isinstance(reason, str) or reason not in RESULT_REASONS:
        raise _bad("a failed result names its reason")
    return (("call_id", call_id), ("connected", False), ("reason", reason))


def _parse_picture(raw: Any) -> Picture:
    if not isinstance(raw, dict) or set(raw) != _PICTURE_KEYS:
        raise _bad("picture is {type, size, sha256}")
    kind, size, digest = raw["type"], raw["size"], raw["sha256"]
    if not isinstance(kind, str) or kind not in PICTURE_TYPES:
        raise _bad("picture type is jpeg or webp")
    if not isinstance(size, int) or isinstance(size, bool) or size < 1:
        raise _bad("picture size is out of range")
    if size > MAX_PICTURE:
        raise BadRequest("too_large", "the picture is larger than 1 MiB")
    if not isinstance(digest, str) or not _SHA256.match(digest):
        raise _bad("picture sha256 is 64 lower-case hex")
    return Picture(kind, size, digest)


def parse_request_bytes(raw: bytes) -> Request:
    return parse_request(load_object(raw))


# ─── assembling a REQ and its picture ─────────────────────────────────────


@dataclass
class RequestPieces:
    """A REQ arriving in pieces (MORE). Over :data:`MAX_REQ` it keeps
    reading without keeping, to answer ``too_large`` at its last piece;
    past :data:`MAX_REQ_DISCARD` it is a :class:`ProtocolError`."""

    size: int = 0
    parts: list[bytes] = field(default_factory=list)
    over: bool = False

    def add(self, body: bytes) -> None:
        self.size += len(body)
        if self.size > MAX_REQ_DISCARD:
            raise ProtocolError("request far over its cap")
        if self.size > MAX_REQ:
            self.over = True
            self.parts = []
        elif not self.over:
            self.parts.append(body)

    def finish(self) -> Request:
        if self.over:
            raise BadRequest("too_large", "the request is larger than 160 KiB")
        return parse_request_bytes(b"".join(self.parts))


def sniff(data: bytes) -> str | None:
    """``"jpeg"`` / ``"webp"`` from the magic bytes, else None."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


@dataclass
class PictureSink:
    """A request's picture arriving in BLOBs: offsets in order from 0, no
    gap, overlap or overrun (each a :class:`ProtocolError`). With ``keep``
    False the bytes are checked and dropped (a refused request's picture
    still on its way)."""

    picture: Picture
    keep: bool = True
    received: int = 0
    parts: list[bytes] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.received == self.picture.size

    def add(self, offset: int, data: bytes) -> bool:
        """Take one piece; True once the picture is complete."""
        if offset != self.received:
            raise ProtocolError("picture piece out of order")
        if not data or len(data) > MAX_BLOB_PIECE:
            raise ProtocolError("picture piece out of range")
        if self.received + len(data) > self.picture.size:
            raise ProtocolError("picture overrun")
        self.received += len(data)
        if self.keep:
            self.parts.append(data)
        return self.complete

    def finish(self) -> bytes:
        """The whole picture, checked: its sha256 and that its bytes are
        the JPEG or WebP it said (``unsupported_picture`` otherwise). The
        house decodes and re-encodes it later, before anything reads it."""
        if not self.complete or not self.keep:
            raise ProtocolError("picture not complete")
        data = b"".join(self.parts)
        self.parts = []
        if hashlib.sha256(data).hexdigest() != self.picture.sha256:
            raise BadRequest("unsupported_picture", "the picture's sha256 doesn't match")
        if sniff(data) != self.picture.type:
            raise BadRequest("unsupported_picture", "the picture isn't the JPEG or WebP it said")
        return data
