"""Pictures at friend tables (any game's: drawings, say).

A move or a view may hold pictures as data URLs (``data:image/png|jpeg|
webp;base64,…``). Mail can't carry them: a mail is at most 16 KiB and the
contract has no bytes fields. So a picture travels on its own as Friend
Houses IMAGE mail (``send_image``), and the move or view carries a short
reference in its place, ``"@img:<16 hex>"``, the first 16 hex of the
SHA-256 of the data URL as its sender holds it. The image mail's tag is
``img.<room code, lower case>.<16 hex>``.

Core fits each picture into its mail itself (its compact PNG: an exact
palette when it can, fewer colours, then smaller sizes down to 128 px;
``TooLarge`` past that), so a house sends the picture as its player drew
it. The receiving house's core opens a friend's picture in its
decode-only container and hands the plugin its OWN PNG (``FriendImage``);
that PNG is what goes back into the move or view, and what's passed on to
a third house (images leave only as the core's PNGs). A friend's own
picture is never sent back to it: the guest keeps what its player drew.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from typing import Any, Callable

PREFIX = "@img:"
REF_RE = re.compile(r"^@img:[0-9a-f]{16}\Z")
DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)\Z")
TAG_RE = re.compile(r"^img\.([a-z0-9]{1,8})\.([0-9a-f]{16})\Z")
#: The largest picture handed to core to fit into an image mail (core
#: shrinks it to 16 KiB with its tag; this only bounds what a player sends).
SOURCE_MAX = 1024 * 1024
#: Pictures a house keeps per table (far more than a drawing game's round needs).
PER_TABLE = 40
WALK_DEPTH = 12
#: Picture references one move or view may hold, counting repeats
#: (R7-FHMAIL-1: each one is filled in with a whole picture). A drawing
#: game's round shows a handful; more is refused before anything is filled.
MAX_REFS = 8
#: The largest PNG core hands over for a friend's picture
#: (domovoi.plugins_runtime.isolated.IMAGE_OUT_MAX), and its data URL.
CORE_PNG_MAX = 2560 * 1024
DATA_URL_MAX = len("data:image/png;base64,") + (CORE_PNG_MAX + 2) // 3 * 4
#: Bytes of pictures one move or view may be filled in with in all, each
#: occurrence counted: four pictures at core's largest (a drawing is
#: usually far smaller, so MAX_REFS of them fit).
MAX_FILLED_BYTES = 4 * DATA_URL_MAX


def filled_bytes(value: Any, size_of: Callable[[str], int]) -> int:
    """What filling every reference in ``value`` would add, counting each
    occurrence; ``size_of(ref)`` is that picture's data URL length (0 for
    one not here). Only called on a value already within MAX_REFS."""
    total = 0

    def see(s: str) -> str:
        nonlocal total
        if REF_RE.match(s):
            total += size_of(s[len(PREFIX):])
        return s
    swap(value, see)
    return total


def ref_of(data_url: str) -> str:
    return hashlib.sha256(data_url.encode("ascii")).hexdigest()[:16]


def tag_for(code: str, ref: str) -> str:
    return f"img.{code.lower()}.{ref}"


def parse_tag(tag: str) -> tuple[str, str] | None:
    """``(ROOM CODE, ref)`` from an image mail's tag, or None."""
    m = TAG_RE.match(tag or "")
    return (m.group(1).upper(), m.group(2)) if m else None


def is_picture(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("data:image/") and bool(DATA_URL_RE.match(value))


def picture_bytes(data_url: str) -> bytes | None:
    m = DATA_URL_RE.match(data_url)
    if not m:
        return None
    try:
        return base64.b64decode(m.group(2), validate=True)
    except (binascii.Error, ValueError):
        return None


def png_data_url(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def swap(value: Any, fn: Callable[[str], Any], depth: int = 0) -> Any:
    """A copy of ``value`` with every string passed through ``fn``."""
    if depth > WALK_DEPTH:
        return value
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, dict):
        return {k: swap(v, fn, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [swap(v, fn, depth + 1) for v in value]
    return value


class _TooMany(Exception):
    pass


def too_many_refs(value: Any, limit: int = MAX_REFS) -> bool:
    """Does ``value`` hold more than ``limit`` picture references (every
    occurrence counts)? Stops counting at the first one over."""
    seen = 0

    def see(s: str) -> str:
        nonlocal seen
        if REF_RE.match(s):
            seen += 1
            if seen > limit:
                raise _TooMany
        return s
    try:
        swap(value, see)
    except _TooMany:
        return True
    return False


def refs_in(value: Any) -> set[str]:
    found: set[str] = set()

    def see(s: str) -> str:
        if REF_RE.match(s):
            found.add(s[len(PREFIX):])
        return s
    swap(value, see)
    return found
