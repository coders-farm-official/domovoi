"""A share offer between friend houses, as it travels (1.6.0, P2 and P3).

Photos and files go straight between two friend houses over fast transfer
(design note 1.6.0/FRIEND-SHARES.md, TRANSPORT.md 3.2 and 10). What goes
over Tor is only this: a small signed envelope of kind
:data:`domovoi.friend_houses.envelope.KIND_SHARE` (4), sent as a normal
``MESSAGE``, so it waits in the outbox like a text message when the friend
is offline. It is signed under its own context
(:data:`domovoi.friend_houses.identity.CTX_SHARE`), so a share can never
pass as a message or the other way round.

Two body types, both big-endian and consumed to the exact length:

**OFFER** (the sending house)::

    ver         1   (1)
    type        1   (1: offer)
    share_id    16  random, chosen by the sender
    purpose     1   (1 photos, 2 files)
    handle      16  the sending person, as the sending house derives it
    name_len    1   then the person's name, UTF-8, 1..60 characters
    note_len    2   then the note, UTF-8, at most 200 characters
    space_id    16  the shared album (zeros: none)
    flags       1   bit 0: made smaller (about 2048 px)
    total       8   bytes, the sum of the item sizes
    hashlist    32  SHA-256 of the share's index (see below)
    count       2   1..500, then per item:
      name_len  1   1..100, then the name (UTF-8)
      type_len  1   1..100, then the type (ASCII, like image/jpeg)
      size      8
      flag      1   (0 none, 1 program, 2 locked zip, 3 zip inside a zip,
                    4 old-format Office file: P3)
      photo_id  16  photos: the per-friend photo id (zeros for files)
      taken     8   photos: date taken, unix seconds (0: none)
      offset    2   its UTC offset in minutes, signed (-900..900)

**STATE** (either house: the receiver's answer, or a later change)::

    ver 1, type 1 (2: state), share_id 16, state 1, reason 1,
    count 2, then count item indexes (2 bytes each, < 500)

States: 1 accepted, 2 declined, 3 later, 4 cancelled, 5 expired,
6 failed, 7 done. The indexes are the items the receiver already holds
(dedupe: the sender skips them) with "accepted"; empty otherwise.

**The index** that ``hashlist`` hashes is, per item in order, its size (8)
and the SHA-256 of its chunk-hash list (32). It travels over the direct
link first; the receiver checks it against the signed offer before it
asks for a single chunk, then each item's chunk-hash list against the
index.

The receiver refuses in order: size, version and type, each field's
bounds, the item count against the bytes left, then trailing bytes.
Everything is checked here, in pure code (no database, no network).
"""

from __future__ import annotations

import struct
import unicodedata
from dataclasses import dataclass

VERSION = 1
T_OFFER = 1
T_STATE = 2
PURPOSES = {"photos": 1, "files": 2}
PURPOSE_NAMES = {v: k for k, v in PURPOSES.items()}
STATES = {"accepted": 1, "declined": 2, "later": 3, "cancelled": 4, "expired": 5, "failed": 6, "done": 7}
STATE_NAMES = {v: k for k, v in STATES.items()}
FLAGS = {"none": 0, "program": 1, "locked": 2, "nested": 3, "old_office": 4}
FLAG_NAMES = {v: k for k, v in FLAGS.items()}
F_RESIZED = 0x01

MAX_ITEMS = 500
NAME_MAX_BYTES = 100
TYPE_MAX_BYTES = 100
PERSON_MAX_CHARS = 60
NOTE_MAX_CHARS = 200
OFFSET_MAX_MIN = 900
#: Room the envelope's header and signature need (envelope._HEADER + 64).
_ENVELOPE_OVERHEAD = 108 + 64
#: The envelope's cap (envelope.ENVELOPE_MAX), copied so this module stays
#: free of imports (the listener's container carries it).
ENVELOPE_MAX = 63 * 1024
BODY_MAX = ENVELOPE_MAX - _ENVELOPE_OVERHEAD
NO_ID = bytes(16)

_OFFER_HEAD = struct.Struct(">BB16sB16s")
_ITEM_TAIL = struct.Struct(">QB16sqh")
_STATE_HEAD = struct.Struct(">BB16sBBH")
_INDEX_ENTRY = struct.Struct(">Q32s")


class BadShare(ValueError):
    """Refused. Never says more than that to the sender."""


class TooMany(ValueError):
    """The item list doesn't fit one offer (the send is refused)."""


def clean(text: str) -> str:
    """Text a friend chose, with nothing a screen could be tricked by:
    control and format characters (bidi overrides included) dropped, spaces
    folded, outer whitespace trimmed (the rule of envelope.clean_text,
    without line breaks)."""
    out = [ch if unicodedata.category(ch)[0] != "C" else " " for ch in str(text)]
    return " ".join("".join(out).split())


@dataclass(frozen=True)
class Item:
    name: str
    type: str
    size: int
    flag: str = "none"
    photo_id: bytes = NO_ID
    taken: int = 0          # unix seconds, 0: no date
    offset_min: int = 0


@dataclass(frozen=True)
class Offer:
    share_id: bytes
    purpose: str
    handle: bytes
    person: str
    items: tuple[Item, ...]
    total: int
    hashlist: bytes
    note: str = ""
    space_id: bytes = NO_ID
    resized: bool = True


@dataclass(frozen=True)
class State:
    share_id: bytes
    state: str
    reason: int = 0
    have: tuple[int, ...] = ()


def shorten_name(name: str, limit: int = NAME_MAX_BYTES) -> str:
    """A name cut to ``limit`` UTF-8 bytes, keeping its extension."""
    name = clean(name)
    if len(name.encode("utf-8")) <= limit:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem or len(ext.encode("utf-8")) > 16:
        stem, ext = name, ""
    tail = ("." + ext) if ext else ""
    room = limit - len(tail.encode("utf-8"))
    raw = stem.encode("utf-8")[:room]
    while raw:
        try:
            return raw.decode("utf-8").rstrip() + tail
        except UnicodeDecodeError:
            raw = raw[:-1]
    return tail.lstrip(".")[:limit] or "file"


def _text(value: str, max_chars: int, *, empty_ok: bool, what: str) -> bytes:
    v = clean(value)
    if not empty_ok and not v:
        raise ValueError(f"{what} is empty")
    if len(v) > max_chars:
        raise ValueError(f"{what} is too long")
    return v.encode("utf-8")


def encode_offer(o: Offer) -> bytes:
    """The offer's body. ValueError for a field out of bounds; TooMany
    when it doesn't fit one envelope."""
    if len(o.share_id) != 16 or len(o.handle) != 16 or len(o.space_id) != 16 or len(o.hashlist) != 32:
        raise ValueError("an id has the wrong length")
    if o.purpose not in PURPOSES:
        raise ValueError("unknown purpose")
    if not 1 <= len(o.items) <= MAX_ITEMS:
        raise TooMany("a share holds 1 to 500 items")
    person = _text(o.person, PERSON_MAX_CHARS, empty_ok=False, what="the sender's name")
    note = _text(o.note, NOTE_MAX_CHARS, empty_ok=True, what="the note")
    if not 0 <= o.total < 1 << 63 or o.total != sum(i.size for i in o.items):
        raise ValueError("the total isn't the sum of the sizes")
    out = bytearray(_OFFER_HEAD.pack(VERSION, T_OFFER, o.share_id, PURPOSES[o.purpose], o.handle))
    out += bytes([len(person)]) + person + struct.pack(">H", len(note)) + note
    out += o.space_id + bytes([F_RESIZED if o.resized else 0]) + struct.pack(">Q", o.total) + o.hashlist
    out += struct.pack(">H", len(o.items))
    for it in o.items:
        name = it.name.encode("utf-8")
        kind = it.type.encode("ascii")
        if not 1 <= len(name) <= NAME_MAX_BYTES or clean(it.name) != it.name:
            raise ValueError("an item's name is 1 to 100 bytes of clean text")
        if not 1 <= len(kind) <= TYPE_MAX_BYTES or not _type_ok(it.type):
            raise ValueError("an item's type is like image/jpeg")
        if it.flag not in FLAGS or len(it.photo_id) != 16 or not 0 <= it.size < 1 << 63:
            raise ValueError("an item field is out of bounds")
        if abs(it.offset_min) > OFFSET_MAX_MIN:
            raise ValueError("a time offset is out of bounds")
        out += bytes([len(name)]) + name + bytes([len(kind)]) + kind
        out += _ITEM_TAIL.pack(it.size, FLAGS[it.flag], it.photo_id, it.taken, it.offset_min)
    if len(out) > BODY_MAX:
        raise TooMany("too many files at once")
    return bytes(out)


#: A type's two parts, as V110's CHECK on friend_share_items.type allows
#: them: an offer that parses always stores (it is never resent for ever).
TYPE_MAJOR_MAX = 40
TYPE_MINOR_MAX = 60


def _type_ok(t: str) -> bool:
    major, slash, minor = t.partition("/")
    ok = set("abcdefghijklmnopqrstuvwxyz0123456789.+-")
    return bool(slash and 1 <= len(major) <= TYPE_MAJOR_MAX and 1 <= len(minor) <= TYPE_MINOR_MAX
                and set(major) <= ok and set(minor) <= ok)


class _Reader:
    def __init__(self, body: bytes) -> None:
        self.b = body
        self.pos = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.b):
            raise BadShare("truncated")
        out = bytes(self.b[self.pos:self.pos + n])
        self.pos += n
        return out

    def unpack(self, st: struct.Struct) -> tuple:
        return st.unpack(self.take(st.size))

    def text(self, n: int, max_chars: int, *, empty_ok: bool) -> str:
        raw = self.take(n)
        try:
            v = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BadShare("encoding") from exc
        if clean(v) != v or len(v) > max_chars or (not empty_ok and not v):
            raise BadShare("text")
        return v


def kind_of(body: bytes) -> int:
    """The body's type (T_OFFER or T_STATE), or BadShare."""
    if not isinstance(body, (bytes, bytearray)) or len(body) < 2 or len(body) > BODY_MAX:
        raise BadShare("size")
    if body[0] != VERSION or body[1] not in (T_OFFER, T_STATE):
        raise BadShare("version or type")
    return body[1]


def parse_offer(body: bytes) -> Offer:
    """A checked offer body (BadShare)."""
    if kind_of(body) != T_OFFER:
        raise BadShare("not an offer")
    r = _Reader(body)
    _v, _t, share_id, purpose, handle = r.unpack(_OFFER_HEAD)
    if purpose not in PURPOSE_NAMES:
        raise BadShare("purpose")
    person = r.text(r.take(1)[0], PERSON_MAX_CHARS, empty_ok=False)
    (note_len,) = struct.unpack(">H", r.take(2))
    if note_len > NOTE_MAX_CHARS * 4:
        raise BadShare("note length")
    note = r.text(note_len, NOTE_MAX_CHARS, empty_ok=True)
    space_id = r.take(16)
    flags = r.take(1)[0]
    if flags & ~F_RESIZED:
        raise BadShare("flags")
    (total,) = struct.unpack(">Q", r.take(8))
    hashlist = r.take(32)
    (count,) = struct.unpack(">H", r.take(2))
    if not 1 <= count <= MAX_ITEMS:
        raise BadShare("count")
    # Every item is at least 2 + 2 + the tail: a count the bytes can't hold
    # is refused before the loop.
    if count * (4 + _ITEM_TAIL.size) > len(body) - r.pos:
        raise BadShare("count against size")
    items = []
    total_seen = 0
    for _ in range(count):
        nlen = r.take(1)[0]
        if not 1 <= nlen <= NAME_MAX_BYTES:
            raise BadShare("name length")
        name = r.text(nlen, NAME_MAX_BYTES, empty_ok=False)
        tlen = r.take(1)[0]
        if not 1 <= tlen <= TYPE_MAX_BYTES:
            raise BadShare("type length")
        try:
            kind = r.take(tlen).decode("ascii")
        except UnicodeDecodeError as exc:
            raise BadShare("type") from exc
        if not _type_ok(kind):
            raise BadShare("type")
        size, flag, photo_id, taken, offset = r.unpack(_ITEM_TAIL)
        if flag not in FLAG_NAMES or size >= 1 << 63 or abs(offset) > OFFSET_MAX_MIN:
            raise BadShare("item field")
        if PURPOSE_NAMES[purpose] == "photos" and photo_id == NO_ID:
            raise BadShare("a photo without its id")
        total_seen += size
        items.append(Item(name, kind, size, FLAG_NAMES[flag], photo_id, taken, offset))
    if r.pos != len(body):
        raise BadShare("trailing bytes")
    if total_seen != total:
        raise BadShare("total")
    return Offer(share_id, PURPOSE_NAMES[purpose], handle, person, tuple(items), total, hashlist,
                 note, space_id, bool(flags & F_RESIZED))


def encode_state(st: State) -> bytes:
    if len(st.share_id) != 16 or st.state not in STATES or not 0 <= st.reason <= 255:
        raise ValueError("a state field is out of bounds")
    have = tuple(st.have)
    if have and st.state != "accepted":
        raise ValueError("only an accept lists what is held already")
    if len(have) > MAX_ITEMS or any(not 0 <= i < MAX_ITEMS for i in have) or len(set(have)) != len(have):
        raise ValueError("bad item indexes")
    return _STATE_HEAD.pack(VERSION, T_STATE, st.share_id, STATES[st.state], st.reason, len(have)) + \
        b"".join(struct.pack(">H", i) for i in have)


def parse_state(body: bytes) -> State:
    if kind_of(body) != T_STATE:
        raise BadShare("not a state")
    if len(body) < _STATE_HEAD.size:
        raise BadShare("truncated")
    _v, _t, share_id, state, reason, count = _STATE_HEAD.unpack(body[:_STATE_HEAD.size])
    if state not in STATE_NAMES:
        raise BadShare("state")
    if len(body) != _STATE_HEAD.size + 2 * count or count > MAX_ITEMS:
        raise BadShare("length")
    have = tuple(struct.unpack(f">{count}H", body[_STATE_HEAD.size:])) if count else ()
    if any(i >= MAX_ITEMS for i in have) or len(set(have)) != len(have):
        raise BadShare("item indexes")
    if have and STATE_NAMES[state] != "accepted":
        raise BadShare("item indexes")
    return State(share_id, STATE_NAMES[state], reason, have)


def parse_body(body: bytes) -> Offer | State:
    """Either body, checked (BadShare)."""
    return parse_offer(body) if kind_of(body) == T_OFFER else parse_state(body)


# ─── the index over the direct link ───────────────────────────────────────


def index_bytes(entries: list[tuple[int, bytes]]) -> bytes:
    """The share's index: per item its size and its chunk-hash list's
    SHA-256. ``hashlist`` in the offer is this index's SHA-256."""
    return b"".join(_INDEX_ENTRY.pack(size, digest) for size, digest in entries)


def parse_index(raw: bytes, count: int) -> list[tuple[int, bytes]]:
    if len(raw) != count * _INDEX_ENTRY.size:
        raise BadShare("index length")
    return [_INDEX_ENTRY.unpack_from(raw, i * _INDEX_ENTRY.size) for i in range(count)]
