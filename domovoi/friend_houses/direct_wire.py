"""Faster direct connections between friend houses: the signalling on the wire.

Friend Houses ("serverless messaging and friend system between households")
carries the coordination of a fast transfer over the existing Tor session,
in one frame kind, ``DIRECT`` (0x70, :class:`domovoi.friend_houses.session.Kind`).
The bulk data never goes over Tor: it goes over a direct, encrypted link
between the two houses' helpers (``domovoi/fh_direct/``), and never falls
back to Tor. This module is the pure part: the frame layouts, the reason
codes with their plain sentences, the candidate list, and the two MACs the
helpers compute (so the shared test vectors can pin them on both sides).
It imports nothing but the standard library, because the listener (no
network, its own container) parses these frames with it.

A ``DIRECT`` body (20..4,096 bytes)::

    dver u8 (= 1)  type u8  attempt_id[16]  then the type's own layout

refused in the cheapest order: size, then the header, then the type, then
the exact length. An unknown ``dver`` or ``type`` is answered with
``CANCEL reason=version`` and nothing else (:class:`UnknownDirect` carries
the attempt id for that).

Types (``dver`` 1)
------------------
``STATUS`` (1)
    ``flags u16``, ``router u8``, ``nat u8``, ``helper u16``. No addresses,
    ever: it fills "Their house" on the Friend Houses page. The attempt id
    is all zeros.
``OFFER`` (2)
    ``purpose u8``, ``size u64``, ``key[32]``, ``token[32]``, ``steps u8``,
    ``count u8`` (at most 16) and each candidate (:class:`Candidate`), then
    (1.6.0, PQ-HYBRID 4) the sender's ``pq_half[32]``, which may be absent.
    Sent only when both houses have agreed to show their internet address
    to each other.
``ANSWER`` (3)
    ``accept u8``, ``reason u8``, ``retry_after u32``; when it accepts, its
    ``key[32]``, ``token[32]``, ``steps u8``, ``count u8``, candidates and
    (1.6.0) its ``pq_half[32]``, which may be absent.
``GO`` (4)
    ``step u8`` (dial, punch or dial back), ``delay_ms u32`` (at most 10 s).
``RESULT`` (5)
    ``ok u8``, ``code u8`` (the step that worked, or a :class:`Reason`),
    ``local_kind u8``, ``remote_kind u8``.
``CANCEL`` (6)
    ``reason u8``, ``retry_after u32`` (0: don't retry on your own).
"""

from __future__ import annotations

import enum
import hashlib
import hmac
import ipaddress
import struct
from dataclasses import dataclass, field

DVER = 1
BODY_MIN = 20
BODY_MAX = 4096
HEADER = struct.Struct(">BB16s")
ATTEMPT_ID_BYTES = 16
KEY_BYTES = 32
TOKEN_BYTES = 32
MAX_CANDIDATES = 16
#: The longest wait a GO may ask for before probing starts.
MAX_DELAY_MS = 10_000
#: The fast-transfer protocol number a CAPS frame carries (session.PROTO_DIRECT).
STATUS_ATTEMPT = bytes(ATTEMPT_ID_BYTES)


class DirectBad(ValueError):
    """A DIRECT body that breaks its layout. The connection is closed."""


class UnknownDirect(DirectBad):
    """A well-formed header with a ``dver`` or ``type`` this house doesn't
    know: answered with ``CANCEL version``, the connection stays."""

    def __init__(self, attempt_id: bytes) -> None:
        super().__init__("unknown direct version or type")
        self.attempt_id = attempt_id


class Type(enum.IntEnum):
    STATUS = 1
    OFFER = 2
    ANSWER = 3
    GO = 4
    RESULT = 5
    CANCEL = 6


class Purpose(enum.IntEnum):
    TEST = 1
    PHOTOS = 2
    FILES = 3
    CALL = 4


class Step(enum.IntEnum):
    """How a link was (to be) made. A dial: the initiator dials the
    responder's reachable addresses (its router mapping, port forward, LAN
    or IPv6), and only the dialler probes. A dial back: the same the other
    way round (Test uses it to prove this house's own inbound works). A
    punch: both probe at once, timed over Tor."""

    DIAL = 1
    PUNCH = 2
    DIAL_BACK = 3


#: OFFER/ANSWER ``steps``: which steps this side may try.
STEPS_DIAL = 0x01
STEPS_PUNCH = 0x02


class Kind(enum.IntEnum):
    """Where a candidate address came from (priority order for choosing
    a winner: LAN, IPv6, a mapping, STUN, the guess)."""

    LAN = 1
    IPV6 = 2
    UPNP = 3
    FORWARD = 4
    STUN = 5
    GUESS = 6
    CACHED = 7


KIND_PRIORITY = (Kind.LAN, Kind.IPV6, Kind.UPNP, Kind.FORWARD, Kind.STUN, Kind.CACHED, Kind.GUESS)


class Router(enum.IntEnum):
    NONE = 0
    UPNP = 1
    NATPMP = 2
    IGD2 = 3  # UPnP IGDv2, with IPv6 pinholes
    UNKNOWN = 255


class Nat(enum.IntEnum):
    UNKNOWN = 0
    OPEN = 1           # no NAT: the address is public
    KEEPS_PORT = 2     # one mapping per port, and the same port number
    ONE_MAPPING = 3    # one mapping per port, another port number (punchable)
    CHANGES_PORT = 4   # a new mapping per destination (hard)
    UDP_BLOCKED = 5


# STATUS flags
F_ON_FOR_FRIEND = 0x0001
F_CONSENT = 0x0002
F_FORWARD = 0x0004
F_IPV6 = 0x0008
F_LOOKUPS = 0x0010
F_MAPPING_WORKS = 0x0020
F_CARRIER_NAT = 0x0040
F_TWO_ROUTERS = 0x0080
F_HELPER_UP = 0x0100
F_NOT_AVAILABLE = 0x0200  # a Mac house before the helper runs outside the VM
F_KNOWN = 0x03FF


class Reason(enum.IntEnum):
    """Why an attempt was refused, cancelled or failed. The page shows the
    plain sentence (:func:`sentence`), never the code."""

    OFF_HERE = 1
    OFF_FOR_FRIEND = 2
    NO_CONSENT = 3
    CAP_NOT_ACCEPTED = 4
    BUSY = 5
    DISK_FULL = 6
    TOO_BIG = 7
    DAILY_LIMIT = 8
    DECLINED = 9
    NO_PACKETS = 10
    BOTH_STRICT = 11
    HELPER_DOWN = 12
    VERSION = 13
    INTERNET_OFF = 14
    CANCELLED = 15
    NOT_AVAILABLE = 16
    DAMAGED = 17
    RATE = 18


#: The words the helper and the logs use for each reason.
REASON_CODES: dict[Reason, str] = {r: r.name.lower() for r in Reason}

_SENTENCES: dict[Reason, str] = {
    Reason.OFF_HERE: "Fast transfer is off in this house.",
    Reason.OFF_FOR_FRIEND: "Fast transfer is off for this friend.",
    Reason.NO_CONSENT: "{friend} hasn't agreed to share their internet address with you yet.",
    Reason.CAP_NOT_ACCEPTED: "Someone in {house} needs to accept the data-use warning first.",
    Reason.BUSY: "{friend} is already sending or receiving. It will try again.",
    Reason.DISK_FULL: "{friend}'s house doesn't have room for this.",
    Reason.TOO_BIG: "This is bigger than {friend}'s limit for one share.",
    Reason.DAILY_LIMIT: "Today's limit for this friend is used up. It will continue tomorrow.",
    Reason.DECLINED: "{friend} said no.",
    Reason.NO_PACKETS: "Nothing got through. See what to try.",
    Reason.BOTH_STRICT: "Both routers block this kind of connection.",
    Reason.HELPER_DOWN: "The fast-transfer part of Domovoi isn't running.",
    Reason.VERSION: "One of the two houses needs an update.",
    Reason.INTERNET_OFF: "This house's internet setting doesn't allow it.",
    Reason.CANCELLED: "{person} cancelled it.",
    Reason.NOT_AVAILABLE: "Fast transfer isn't available on a Mac house yet.",
    Reason.DAMAGED: "{friend}'s house sent damaged data.",
    Reason.RATE: "Too many tries with this friend for now. It will try again later.",
}


def sentence(reason: Reason, *, friend: str = "Your friend", house: str = "the other house",
             person: str = "Someone") -> str:
    """The plain sentence for ``reason``, with the names filled in."""
    text = _SENTENCES[Reason(reason)].format(friend=friend, house=house, person=person)
    return text[0].upper() + text[1:]


def reason_from_code(code: str) -> Reason | None:
    for r, c in REASON_CODES.items():
        if c == code:
            return r
    return None


# ─── candidates ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Candidate:
    """One address a house can maybe be reached at: ``family u8`` (4 or 6),
    ``kind u8``, ``port u16``, then 4 or 16 address bytes."""

    family: int
    kind: Kind
    port: int
    address: str

    def to_bytes(self) -> bytes:
        ip = ipaddress.ip_address(self.address)
        if ip.version != self.family:
            raise ValueError("family and address disagree")
        return struct.pack(">BBH", self.family, int(self.kind), self.port) + ip.packed

    def as_dict(self) -> dict:
        return {"family": self.family, "kind": Kind(self.kind).name.lower(), "port": self.port,
                "address": self.address}


def usable(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether a probe may ever go to this address: never loopback,
    multicast, unspecified, link-local, reserved or broadcast. Private
    ranges are fine (two houses on one network connect over the LAN)."""
    if ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_link_local or ip.is_reserved:
        return False
    if isinstance(ip, ipaddress.IPv4Address) and (ip == ipaddress.IPv4Address("255.255.255.255")
                                                  or ip.packed[0] == 0):    # all of 0.0.0.0/8, as the helper (R8M-DIRECT-5)
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return False
    return True


def candidate(family: int, kind: int, port: int, address: str) -> Candidate:
    """A checked candidate (ValueError when it isn't one)."""
    if family not in (4, 6):
        raise ValueError("family")
    k = Kind(kind)
    if not 1 <= int(port) <= 0xFFFF:
        raise ValueError("port")
    ip = ipaddress.ip_address(address)
    if ip.version != family or not usable(ip):
        raise ValueError("address")
    return Candidate(family, k, int(port), str(ip))


def _encode_candidates(cands: list[Candidate]) -> bytes:
    if len(cands) > MAX_CANDIDATES:
        raise ValueError(f"at most {MAX_CANDIDATES} candidates")
    seen: set[tuple] = set()
    out = bytearray([len(cands)])
    for c in cands:
        key = (c.family, c.address, c.port)
        if key in seen:
            raise ValueError("duplicate candidate")
        seen.add(key)
        out += c.to_bytes()
    return bytes(out)


def _parse_candidates(body: bytes, at: int) -> tuple[list[Candidate], int]:
    if at >= len(body):
        raise DirectBad("short")
    count = body[at]
    at += 1
    if count > MAX_CANDIDATES:
        raise DirectBad("too many candidates")
    out: list[Candidate] = []
    seen: set[tuple] = set()
    for _ in range(count):
        if at + 4 > len(body):
            raise DirectBad("short")
        family, kind, port = struct.unpack_from(">BBH", body, at)
        at += 4
        size = {4: 4, 6: 16}.get(family)
        if size is None or at + size > len(body):
            raise DirectBad("bad candidate")
        raw = bytes(body[at:at + size])
        at += size
        try:
            ip = ipaddress.ip_address(raw)
            c = candidate(family, kind, port, str(ip))
        except ValueError as exc:
            raise DirectBad("bad candidate") from exc
        key = (c.family, c.address, c.port)
        if key in seen:
            raise DirectBad("duplicate candidate")
        seen.add(key)
        out.append(c)
    return out, at


# ─── the frames ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Status:
    flags: int
    router: Router
    nat: Nat
    helper: int

    def has(self, flag: int) -> bool:
        return bool(self.flags & flag)


@dataclass(frozen=True)
class Offer:
    purpose: Purpose
    size: int
    key: bytes
    token: bytes
    steps: int
    candidates: tuple[Candidate, ...]
    # PQ-HYBRID 4: this side's random half of the attempt's post-quantum
    # secret (32 bytes), or None from a house that sends none.
    pq_half: bytes | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Answer:
    accept: bool
    reason: Reason | None
    retry_after: int
    key: bytes = b""
    token: bytes = b""
    steps: int = 0
    candidates: tuple[Candidate, ...] = ()
    pq_half: bytes | None = field(default=None, repr=False)  # PQ-HYBRID 4, accepted answers only


@dataclass(frozen=True)
class Go:
    step: Step
    delay_ms: int


@dataclass(frozen=True)
class Result:
    ok: bool
    step: Step | None
    reason: Reason | None
    local_kind: int
    remote_kind: int


@dataclass(frozen=True)
class Cancel:
    reason: Reason
    retry_after: int


@dataclass(frozen=True)
class Frame:
    type: Type
    attempt_id: bytes
    msg: Status | Offer | Answer | Go | Result | Cancel


_STATUS = struct.Struct(">HBBH")
_OFFER_HEAD = struct.Struct(">BQ32s32sB")
_ANSWER_HEAD = struct.Struct(">BBI")
_ANSWER_KEYS = struct.Struct(">32s32sB")
_GO = struct.Struct(">BI")
_RESULT = struct.Struct(">BBBB")
_CANCEL = struct.Struct(">BI")


def _head(t: Type, attempt_id: bytes) -> bytes:
    if len(attempt_id) != ATTEMPT_ID_BYTES:
        raise ValueError("attempt_id is 16 bytes")
    return HEADER.pack(DVER, int(t), attempt_id)


def _sized(body: bytes) -> bytes:
    if not BODY_MIN <= len(body) <= BODY_MAX:
        raise ValueError("DIRECT body size")
    return body


def status(st: Status) -> bytes:
    if st.flags & ~F_KNOWN:
        raise ValueError("unknown status flag")
    return _sized(_head(Type.STATUS, STATUS_ATTEMPT)
                  + _STATUS.pack(st.flags, int(st.router), int(st.nat), st.helper & 0xFFFF))


def offer(attempt_id: bytes, o: Offer) -> bytes:
    _check_key_token(o.key, o.token)
    return _sized(_head(Type.OFFER, attempt_id)
                  + _OFFER_HEAD.pack(int(o.purpose), o.size, o.key, o.token, o.steps & 0x03)
                  + _encode_candidates(list(o.candidates)) + _pq_half(o.pq_half))


def answer(attempt_id: bytes, a: Answer) -> bytes:
    if a.accept:
        _check_key_token(a.key, a.token)
        return _sized(_head(Type.ANSWER, attempt_id) + _ANSWER_HEAD.pack(1, 0, 0)
                      + _ANSWER_KEYS.pack(a.key, a.token, a.steps & 0x03)
                      + _encode_candidates(list(a.candidates)) + _pq_half(a.pq_half))
    if a.reason is None:
        raise ValueError("a refusal needs a reason")
    return _sized(_head(Type.ANSWER, attempt_id)
                  + _ANSWER_HEAD.pack(0, int(a.reason), _retry(a.retry_after)))


def go(attempt_id: bytes, g: Go) -> bytes:
    if not 0 <= g.delay_ms <= MAX_DELAY_MS:
        raise ValueError("delay")
    return _sized(_head(Type.GO, attempt_id) + _GO.pack(int(g.step), g.delay_ms))


def result(attempt_id: bytes, r: Result) -> bytes:
    if r.ok:
        if r.step is None:
            raise ValueError("a success names its step")
        code = int(r.step)
    else:
        if r.reason is None:
            raise ValueError("a failure names its reason")
        code = int(r.reason)
    return _sized(_head(Type.RESULT, attempt_id)
                  + _RESULT.pack(1 if r.ok else 0, code, r.local_kind & 0xFF, r.remote_kind & 0xFF))


def cancel(attempt_id: bytes, c: Cancel) -> bytes:
    return _sized(_head(Type.CANCEL, attempt_id) + _CANCEL.pack(int(c.reason), _retry(c.retry_after)))


def _retry(secs: int) -> int:
    return max(0, min(int(secs), 24 * 3600))


PQ_HALF_SIZE = 32


def _pq_half(half: bytes | None) -> bytes:
    if half is None:
        return b""
    if len(half) != PQ_HALF_SIZE:
        raise ValueError("a pq_half is 32 bytes")
    return half


def _tail_pq_half(b: bytes, at: int) -> tuple[bytes | None, int]:
    """The optional ``pq_half`` after the candidates: exactly 32 bytes or
    none (anything else is trailing bytes, refused by :func:`parse`)."""
    if len(b) - at == PQ_HALF_SIZE:
        return b[at:at + PQ_HALF_SIZE], at + PQ_HALF_SIZE
    return None, at


def _check_key_token(key: bytes, token: bytes) -> None:
    if len(key) != KEY_BYTES or len(token) != TOKEN_BYTES:
        raise ValueError("key and token are 32 bytes each")


def peek(body: bytes) -> tuple[int, int, bytes]:
    """``(dver, type, attempt_id)``: size and header only."""
    if not BODY_MIN <= len(body) <= BODY_MAX:
        raise DirectBad("size")
    return HEADER.unpack_from(body, 0)


def parse(body: bytes) -> Frame:
    """A DIRECT body, every byte accounted for (DirectBad, or UnknownDirect
    for a version or type this house doesn't know)."""
    dver, t, attempt_id = peek(body)
    if dver != DVER:
        raise UnknownDirect(attempt_id)
    try:
        typ = Type(t)
    except ValueError:
        raise UnknownDirect(attempt_id) from None
    rest = memoryview(body)[HEADER.size:]
    try:
        msg, used = _PARSERS[typ](bytes(rest))
    except struct.error as exc:
        raise DirectBad("short") from exc
    except ValueError as exc:
        if isinstance(exc, DirectBad):
            raise
        raise DirectBad(str(exc) or "bad value") from exc
    if used != len(rest):
        raise DirectBad("trailing bytes")
    if typ is Type.STATUS and attempt_id != STATUS_ATTEMPT:
        raise DirectBad("status carries an attempt")
    if typ is not Type.STATUS and attempt_id == STATUS_ATTEMPT:
        raise DirectBad("no attempt id")
    return Frame(typ, attempt_id, msg)


def _p_status(b: bytes) -> tuple[Status, int]:
    flags, router, nat, helper = _STATUS.unpack_from(b, 0)
    if flags & ~F_KNOWN:
        raise DirectBad("unknown status flag")
    try:
        r = Router(router)
    except ValueError:
        r = Router.UNKNOWN
    try:
        n = Nat(nat)
    except ValueError:
        n = Nat.UNKNOWN
    return Status(flags, r, n, helper), _STATUS.size


def _p_offer(b: bytes) -> tuple[Offer, int]:
    purpose, size, key, token, steps = _OFFER_HEAD.unpack_from(b, 0)
    if steps & ~0x03 or not steps:
        raise DirectBad("steps")
    cands, at = _parse_candidates(b, _OFFER_HEAD.size)
    half, at = _tail_pq_half(b, at)
    return Offer(Purpose(purpose), size, key, token, steps, tuple(cands), half), at


def _p_answer(b: bytes) -> tuple[Answer, int]:
    accept, reason, retry = _ANSWER_HEAD.unpack_from(b, 0)
    if accept == 0:
        return Answer(False, Reason(reason), min(retry, 24 * 3600)), _ANSWER_HEAD.size
    if accept != 1 or reason != 0 or retry != 0:
        raise DirectBad("answer head")
    key, token, steps = _ANSWER_KEYS.unpack_from(b, _ANSWER_HEAD.size)
    if steps & ~0x03 or not steps:
        raise DirectBad("steps")
    cands, at = _parse_candidates(b, _ANSWER_HEAD.size + _ANSWER_KEYS.size)
    half, at = _tail_pq_half(b, at)
    return Answer(True, None, 0, key, token, steps, tuple(cands), half), at


def _p_go(b: bytes) -> tuple[Go, int]:
    step, delay = _GO.unpack_from(b, 0)
    if delay > MAX_DELAY_MS:
        raise DirectBad("delay")
    return Go(Step(step), delay), _GO.size


def _p_result(b: bytes) -> tuple[Result, int]:
    ok, code, lk, rk = _RESULT.unpack_from(b, 0)
    if ok == 1:
        return Result(True, Step(code), None, lk, rk), _RESULT.size
    if ok != 0:
        raise DirectBad("result")
    return Result(False, None, Reason(code), lk, rk), _RESULT.size


def _p_cancel(b: bytes) -> tuple[Cancel, int]:
    reason, retry = _CANCEL.unpack_from(b, 0)
    return Cancel(Reason(reason), min(retry, 24 * 3600)), _CANCEL.size


_PARSERS = {
    Type.STATUS: _p_status,
    Type.OFFER: _p_offer,
    Type.ANSWER: _p_answer,
    Type.GO: _p_go,
    Type.RESULT: _p_result,
    Type.CANCEL: _p_cancel,
}


# ─── the MACs the helpers compute (shared vectors with fh_direct) ──────────

PROBE_MAGIC = b"DFHP"
PROBE_VERSION = 1
PROBE_SIZE = 4 + 1 + 1 + ATTEMPT_ID_BYTES + 4 + 16


def probe_mac(token_a: bytes, token_b: bytes, direction: int, attempt_id: bytes, seq: int) -> bytes:
    """The 16-byte MAC on a hole-punch probe: HMAC-SHA256 keyed with
    ``token_a || token_b`` (initiator's half first) over everything before
    it, truncated. Mirrors ``fh_direct/src/probe.js``."""
    head = PROBE_MAGIC + bytes([PROBE_VERSION, direction]) + attempt_id + struct.pack(">I", seq)
    return hmac.new(token_a + token_b, head, hashlib.sha256).digest()[:16]


def probe(token_a: bytes, token_b: bytes, direction: int, attempt_id: bytes, seq: int) -> bytes:
    head = PROBE_MAGIC + bytes([PROBE_VERSION, direction]) + attempt_id + struct.pack(">I", seq)
    return head + probe_mac(token_a, token_b, direction, attempt_id, seq)


def stream_auth(token_a: bytes, token_b: bytes, initiator: bool, handshake_hash: bytes) -> bytes:
    """The first frame each side sends on the direct stream: ties the
    encrypted link to this attempt's exchange over Tor. Mirrors
    ``fh_direct/src/probe.js`` (``streamAuth``)."""
    return hmac.new(token_a + token_b, (b"I" if initiator else b"R") + handshake_hash,
                    hashlib.sha256).digest()


# ─── fast transfer's post-quantum secret (PQ-HYBRID.md section 4) ─────────

PQ_HALF_BYTES = 32
DIRECT_PQ_INFO = b"domovoi-fh-direct-pq-v1"


def _hkdf_sha256(salt: bytes, ikm: bytes, info: bytes, length: int = 32) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def direct_pq_psk(attempt_id: bytes, pq_half_initiator: bytes, pq_half_responder: bytes) -> bytes:
    """The per-attempt secret the helper mixes into the direct stream's keys:
    ``HKDF-SHA256(salt=attempt_id, ikm=pq_half_I || pq_half_R,
    info="domovoi-fh-direct-pq-v1", 32)``, the initiator's (OFFER's) half
    first. Mirrors ``fh_direct/src/pq.js`` (``psk``); the shared vectors pin
    both. Never stored: it lives as long as the attempt."""
    if len(attempt_id) != ATTEMPT_ID_BYTES:
        raise ValueError("the attempt id is 16 bytes")
    if len(pq_half_initiator) != PQ_HALF_BYTES or len(pq_half_responder) != PQ_HALF_BYTES:
        raise ValueError("each pq_half is 32 bytes")
    return _hkdf_sha256(attempt_id, pq_half_initiator + pq_half_responder, DIRECT_PQ_INFO)
