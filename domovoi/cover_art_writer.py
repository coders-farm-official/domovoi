"""Putting a front cover into a music file, and taking it out again (V058).

The one place Domovoi changes a music file. Used by the Cover Art Archive
worker (``domovoi/workers/library_cover_art.py``) to write a cover, by
the dashboard's **Undo** to put a file back as it was, and by the one-off
names repair (``domovoi/cover_art_names.py``), which goes through the same
verified copy and rename. Domovoi's tag
library only reads (``domovoi.media_tags``; mutagen is GPL and not used),
so this writes the two formats whose structure lets a picture be swapped
without touching anything else, from the format specifications:

* **MP3** (ID3v2.3 / 2.4 at the start of the file): the tag's frames are
  kept byte for byte, the front-cover pictures (``APIC`` type 3, and type 0
  "Other", which taggers use for the cover) are taken out, one ``APIC``
  type 3 is added. A file with no ID3 tag gets an ID3v2.3 tag holding only
  the picture. A tag that is unsynchronised as a whole, has a footer, or is
  ID3v2.2 is not written (rare, and rewriting it safely needs more than
  this module does). Neither is a tag whose frames can't be told apart
  with certainty (:func:`_walk_id3`): a tag size with a high bit set, a
  frame id that isn't four letters or digits (an old tagger's three-letter
  id padded with a NUL or a space inside a v2.3 tag), anything but zero
  bytes after the last frame, a frame that runs past the tag, or a v2.4
  tag whose frame sizes don't read one way only (syncsafe and plain
  integers both walking it, differently; plain integers alone without a
  size byte that proves syncsafe wrong). Such a file is skipped and left
  byte for byte as it was. What is guaranteed for a file that is written:
  its tag is rebuilt from every frame the one possible walk found, each
  frame's id, flags and bytes unchanged, all but the replaced covers kept
  and in order, and the result is read back the same way before and after
  it replaces the file. Domovoi's own tag is laid out so that it, too,
  reads one way only (the padding is chosen for it). Before 1.5.0 the walk
  stopped silently at an unknown id and every frame after it was lost
  (R7-MEDIA2-3, 2026-11-29).
* **FLAC**: the ``PICTURE`` blocks of type 3 / 0 are replaced by one of
  type 3; every other metadata block is kept byte for byte; the padding is
  remade. A FLAC file with an ID3 tag in front is not written.

Everything else (M4A/MP4, Ogg Vorbis/Opus, WMA, WAV ...) is **not written**
(:func:`writable_kind` None): the worker keeps the picture in Domovoi's own
cover folder instead and the dashboard shows it from there.

**How a write is done** (:func:`write_front_cover`): the file is read, a
new copy is made beside it (same folder, so same drive) with the new
tags and the audio copied unchanged, the copy is read back (it must parse,
hold the new cover, keep the length, its audio bytes must hash the same as
the original's, and its tag must hold exactly the frames meant: every
frame of the original but the replaced cover pictures, id, flags and bytes
alike), the original is checked not to have changed since it was read
(size and modification time), and only then does the copy replace it in
one rename. The file is then read once more in place; should its frames
differ after all, the original tag is put back the same way and the write
is refused. A folder or file Domovoi may not write is skipped
(:class:`CoverWriteSkipped`, with a plain reason).

**The snapshot.** Before the first write to a file, the pictures it is
about to lose are saved, as they were (the raw frames or blocks: bytes,
type, description), in a JSON file in Domovoi's cover folder
(``~/.domovoi/cover_art/originals``), never in the music folder. Since
1.5.0 the file's whole original tag (the ID3 block, or FLAC's metadata
blocks, byte for byte) is kept beside it (``<snapshot>.tag``). Later
writes keep that first snapshot. :func:`undo` puts the whole original tag
back when the file's tag is still exactly what Domovoi last wrote (so
nothing anyone changed since is lost); otherwise, and for files written
before 1.5.0 (whose snapshot holds only the pictures), it takes out the
picture Domovoi wrote and puts the saved ones back (a file that had none
just loses the added picture; a tag Domovoi had to create is removed
again). After an Undo the snapshot is marked ``undone``, and a later
write starts a fresh one.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import struct
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: Pictures Domovoi treats as "the cover": ID3/FLAC type 3 (front) and 0
#: (other — what a tagger that doesn't ask writes).
COVER_TYPES = (3, 0)
FRONT = 3
#: Padding left after a written tag / metadata (so a tagger editing the
#: file later rarely has to rewrite it whole).
PADDING = 2048
#: Largest picture written (the archive's 1200-pixel covers are a few
#: hundred kilobytes; R7-MEDIA2-5 lowered it from 8 MiB).
MAX_IMAGE_BYTES = 2 * 1024 * 1024
#: The sides a fetched cover may have, in pixels (:func:`check_cover_image`).
MIN_COVER_SIDE = 100
MAX_COVER_SIDE = 4000
#: Largest tag / metadata read whole.
MAX_TAG_BYTES = 64 * 1024 * 1024
_COPY_CHUNK = 1024 * 1024


class CoverWriteSkipped(Exception):
    """The file was not changed; ``str(e)`` says why, in plain words."""


@dataclass
class _Frame:
    fid: str
    flags: int
    body: bytes


@dataclass
class _Parsed:
    kind: str                       # "id3" | "flac"
    head_len: int                   # bytes before the audio
    version: int = 3                # ID3 major version
    frames: list[_Frame] = field(default_factory=list)   # id3 frames / flac blocks (fid = str(type))
    created: bool = False           # no ID3 tag was there
    raw: bytes = b""                # the head as it is in the file (head_len bytes)


# ─── images ─────────────────────────────────────────────────────────────


def sniff_image(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return None


def check_cover_image(data: bytes) -> str:
    """The MIME type of ``data`` when it is a real JPEG or PNG Domovoi will
    embed: at most :data:`MAX_IMAGE_BYTES`, opened through
    ``domovoi.image_safety`` (that format only, its pixel cap), each side
    between :data:`MIN_COVER_SIDE` and :data:`MAX_COVER_SIDE`, and decoded
    whole without an error (R7-MEDIA2-5). Raises :class:`CoverWriteSkipped`
    otherwise. Blocking (a decode): run it in the ``pictures`` pool."""
    import io

    from domovoi import image_safety

    mime = sniff_image(data)
    if mime is None:
        raise CoverWriteSkipped("the picture isn't a JPEG or PNG")
    if len(data) > MAX_IMAGE_BYTES:
        raise CoverWriteSkipped("the picture is too large")
    fmt = "JPEG" if mime == "image/jpeg" else "PNG"
    try:
        with image_safety.open_image(io.BytesIO(data), (fmt,)) as im:
            if im.format != fmt:
                raise CoverWriteSkipped("the picture isn't a JPEG or PNG")
            w, h = im.size
            if not (MIN_COVER_SIDE <= w <= MAX_COVER_SIDE and MIN_COVER_SIDE <= h <= MAX_COVER_SIDE):
                raise CoverWriteSkipped(f"the picture's size ({w} x {h}) isn't a cover's")
            im.load()
    except CoverWriteSkipped:
        raise
    except Exception as e:  # noqa: BLE001 — PictureRefused, a broken stream, Pillow's own errors
        raise CoverWriteSkipped("the picture doesn't decode") from e
    return mime


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) of a JPEG or PNG from its header; None otherwise."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:2] != b"\xff\xd8":
        return None
    pos = 2
    n = len(data)
    while pos + 4 <= n:
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        if pos + 4 > n:
            break
        seg = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if pos + 9 <= n:
                h, w = struct.unpack(">HH", data[pos + 5:pos + 9])
                return w, h
            return None
        pos += 2 + seg
    return None


def same_picture(a: bytes | None, b: bytes | None) -> bool:
    """Byte-identical, or the same length and the same dimensions (a copy
    re-saved by another tagger is not worth a rewrite)."""
    if not a or not b:
        return False
    if a == b:
        return True
    return len(a) == len(b) and image_size(a) is not None and image_size(a) == image_size(b)


# ─── reading ─────────────────────────────────────────────────────────────


def _syncsafe(b: bytes) -> int:
    n = 0
    for byte in b:
        n = (n << 7) | (byte & 0x7F)
    return n


def _to_syncsafe(n: int) -> bytes:
    if n >= 1 << 28:
        raise CoverWriteSkipped("the tag would be too large")
    return bytes(((n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F))


def writable_kind(path: Path) -> str | None:
    """``"id3"`` (an MP3 Domovoi can write), ``"flac"``, or None."""
    try:
        with open(path, "rb") as f:
            head = f.read(10)
    except OSError:
        return None
    if head[:4] == b"fLaC":
        return "flac"
    ext = path.suffix.lower()
    if ext != ".mp3":
        return None
    if head[:3] == b"ID3":
        major, flags = head[3], head[5]
        if major not in (3, 4) or flags & 0x80 or (major == 4 and flags & 0x10):
            return None
        return "id3"
    # No tag at all: a bare MPEG stream (a frame sync at the start).
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "id3"
    return None


def _walk_strict(data: bytes, bits: int, start: int, end: int) -> list[_Frame] | None:
    """Every frame from ``start`` to ``end``, sizes read with ``bits`` bits a
    byte (7: syncsafe, 8: plain), or None unless the walk accounts for every
    byte: each frame id four of ``A-Z0-9``, each frame inside the tag, and
    nothing but zero bytes after the last frame."""
    frames: list[_Frame] = []
    pos = start
    while pos + 10 <= end:
        if data[pos] == 0:
            break
        fid = data[pos:pos + 4]
        if not all(48 <= c <= 57 or 65 <= c <= 90 for c in fid):
            return None
        raw = data[pos + 4:pos + 8]
        if bits == 7:
            if any(b & 0x80 for b in raw):
                return None
            size = _syncsafe(raw)
        else:
            size = struct.unpack(">I", raw)[0]
        flags = struct.unpack(">H", data[pos + 8:pos + 10])[0]
        if pos + 10 + size > end:
            return None
        frames.append(_Frame(fid.decode("ascii"), flags, bytes(data[pos + 10:pos + 10 + size])))
        pos += 10 + size
    if any(data[pos:end]):
        return None          # not padding: an id the walk can't read, or garbage
    return frames


def _walk_id3(data: bytes, major: int, start: int, end: int) -> list[_Frame]:
    """The tag's frames, every one of them, or :class:`CoverWriteSkipped`.

    Never a part: a tag rebuilt from the frames read before a walk stopped
    loses every frame after that point (R7-MEDIA2-3). v2.3 sizes are plain
    integers, and the walk must account for every byte. v2.4 sizes are
    syncsafe, as the specification says, but iTunes and other old writers
    put plain integers there, and either reading can walk "cleanly" over
    the other's tag: plain integers read from a syncsafe tag step past any
    frame of 128 bytes or more and can land in the padding, swallowing the
    frames between; syncsafe read from a plain tag can end a frame early
    when its last bytes are zeros. So a v2.4 tag is written only when its
    frames read one way only:

    * syncsafe walks it and plain integers don't, or both give the same
      frames: syncsafe;
    * plain integers walk it, syncsafe doesn't, a size field on that walk
      has a byte with the high bit set (which syncsafe never has, so
      syncsafe is proven wrong), and it holds no chapters (``CHAP`` /
      ``CTOC``, whose inner frames would keep plain sizes in a tag
      rewritten as syncsafe): plain;
    * anything else (both walk it, differently; plain alone without that
      proof; neither): skipped, the file left byte for byte as it was."""
    if start > end:
        raise CoverWriteSkipped("the file's tag is damaged")
    if major != 4:
        frames = _walk_strict(data, 8, start, end)
    else:
        safe = _walk_strict(data, 7, start, end)
        plain = _walk_strict(data, 8, start, end)
        if safe is not None and plain is not None:
            frames = safe if _keys(safe) == _keys(plain) else None
        elif safe is not None:
            frames = safe
        elif plain is not None and _high_bit_size(data, start, plain) \
                and not any(f.fid in ("CHAP", "CTOC") for f in plain):
            # (Chapters are skipped: the frames inside CHAP / CTOC keep
            # their plain sizes while the rewritten tag says syncsafe, so a
            # reader would read their inner frames wrongly.)
            frames = plain
        else:
            frames = None
    if frames is None:
        raise CoverWriteSkipped("the file's tag is damaged")
    return frames


def _high_bit_size(data: bytes, start: int, frames: list[_Frame]) -> bool:
    """Whether a size field of ``frames`` (walked from ``start``) has a byte
    with the high bit set: proof the sizes aren't syncsafe."""
    pos = start
    for fr in frames:
        if any(b & 0x80 for b in data[pos + 4:pos + 8]):
            return True
        pos += 10 + len(fr.body)
    return False


def _reads_one_way(head: bytes) -> bool:
    """Whether an ID3 tag Domovoi built (no extended header) gives the same
    frames under :func:`_walk_id3`'s rules as it was built from."""
    if not head:
        return True
    try:
        _walk_id3(head, head[3], 10, len(head))
    except CoverWriteSkipped:
        return False
    return True


def _keys(frames: list[_Frame]) -> list[tuple[str, int, bytes]]:
    return [(fr.fid, fr.flags, fr.body) for fr in frames]


def _id3_frames(data: bytes) -> list[_Frame]:
    """The frames of the whole ID3v2.3/2.4 tag ``data`` (header included),
    by :func:`_walk_id3`'s rules, or :class:`CoverWriteSkipped`."""
    if len(data) < 10 or data[:3] != b"ID3" or data[3] not in (3, 4) \
            or any(b & 0x80 for b in data[6:10]):
        raise CoverWriteSkipped("the file's tag is damaged")
    major, flags = data[3], data[5]
    end = 10 + _syncsafe(data[6:10])
    if len(data) < end:
        raise CoverWriteSkipped("the file is cut short")
    start = 10
    if flags & 0x40:  # an extended header: skipped (and not written back)
        if end < 14:
            raise CoverWriteSkipped("the file's tag is damaged")
        if major == 3:
            start = 14 + struct.unpack(">I", data[10:14])[0]
        else:
            if any(b & 0x80 for b in data[10:14]):
                raise CoverWriteSkipped("the file's tag is damaged")
            start = 10 + _syncsafe(data[10:14])
    return _walk_id3(data, major, start, end)


def tag_frames(raw: bytes) -> list[tuple[str, bytes]]:
    """``(id, bytes)`` of each frame of a whole ID3 tag as a ``.tag``
    snapshot keeps it (empty for a file that had none); raises
    :class:`CoverWriteSkipped` when it doesn't read one way only."""
    if not raw:
        return []
    return [(f.fid, f.body) for f in _id3_frames(raw)]


def _parse(path: Path, kind: str) -> _Parsed:
    with open(path, "rb") as f:
        head = f.read(10)
        if kind == "id3":
            if head[:3] != b"ID3":
                return _Parsed("id3", 0, 3, [], created=True)
            major = head[3]
            if len(head) < 10 or any(b & 0x80 for b in head[6:10]):
                raise CoverWriteSkipped("the file's tag is damaged")   # not a syncsafe size
            size = _syncsafe(head[6:10])
            if size > MAX_TAG_BYTES:
                raise CoverWriteSkipped("the file's tag is too large")
            data = head + f.read(size)
            if len(data) < 10 + size:
                raise CoverWriteSkipped("the file is cut short")
            return _Parsed("id3", 10 + size, major, _id3_frames(data), raw=bytes(data))
        # FLAC
        if head[:4] != b"fLaC":
            raise CoverWriteSkipped("not a FLAC file Domovoi can write")
        f.seek(4)
        blocks: list[_Frame] = []
        raw = bytearray(b"fLaC")
        total = 4
        while True:
            h = f.read(4)
            if len(h) < 4:
                raise CoverWriteSkipped("the file is cut short")
            last, btype = h[0] & 0x80, h[0] & 0x7F
            size = int.from_bytes(h[1:4], "big")
            if btype == 127 or total > MAX_TAG_BYTES:
                raise CoverWriteSkipped("the file's metadata is damaged")
            body = f.read(size)
            if len(body) < size:
                raise CoverWriteSkipped("the file is cut short")
            total += 4 + size
            raw += h + body
            blocks.append(_Frame(str(btype), 0, body))
            if last:
                break
        if not blocks or blocks[0].fid != "0":
            raise CoverWriteSkipped("the file's metadata is damaged")
        return _Parsed("flac", total, 0, blocks, raw=bytes(raw))


def _apic_info(fr: _Frame, major: int) -> tuple[int, str, str, bytes] | None:
    """(type, mime, desc, data) of an APIC frame body; None when the frame
    is compressed / encrypted / unsynchronised (left as it is)."""
    if fr.fid != "APIC":
        return None
    if major == 4 and fr.flags & 0x000F:   # v2.4: compression, encryption, unsync, length
        if fr.flags & 0x000E:
            return None
    if major == 3 and fr.flags & 0x00C0:   # v2.3: compression / encryption
        return None
    body = fr.body[4:] if (major == 4 and fr.flags & 0x0001) else fr.body
    try:
        from domovoi.media_tags._id3 import _parse_frame

        pf = _parse_frame("APIC", body, major, 7)
    except Exception:  # noqa: BLE001
        return None
    if pf is None or not hasattr(pf, "type"):
        return None
    return int(pf.type), str(pf.mime), str(pf.desc), bytes(pf.data)


def _flac_pic_info(fr: _Frame) -> tuple[int, str, str, bytes] | None:
    if fr.fid != "6":
        return None
    try:
        from domovoi.media_tags import parse_picture

        pic = parse_picture(fr.body)
    except Exception:  # noqa: BLE001
        return None
    return int(pic.type or 0), pic.mime, pic.desc, bytes(pic.data)


def _pic_info(parsed: _Parsed, fr: _Frame) -> tuple[int, str, str, bytes] | None:
    return _apic_info(fr, parsed.version) if parsed.kind == "id3" else _flac_pic_info(fr)


def current_cover(path: Path, kind: str | None = None) -> bytes | None:
    """The file's front cover as Domovoi would write over it (type 3, else
    type 0), or None. Only for formats Domovoi writes."""
    kind = kind or writable_kind(path)
    if kind is None:
        return None
    parsed = _parse(path, kind)
    best: tuple[int, bytes] | None = None
    for fr in parsed.frames:
        info = _pic_info(parsed, fr)
        if info and info[0] in COVER_TYPES:
            rank = COVER_TYPES.index(info[0])
            if best is None or rank < best[0]:
                best = (rank, info[3])
    return best[1] if best else None


def has_any_picture(path: Path) -> bool:
    kind = writable_kind(path)
    if kind is None:
        return False
    parsed = _parse(path, kind)
    return any(_pic_info(parsed, fr) for fr in parsed.frames)


# ─── building ────────────────────────────────────────────────────────────


def _apic_body(image: bytes, mime: str) -> bytes:
    return b"\x00" + mime.encode("latin-1") + b"\x00" + bytes([FRONT]) + b"\x00" + image


def _flac_picture_body(image: bytes, mime: str) -> bytes:
    w, h = image_size(image) or (0, 0)
    m = mime.encode("ascii")
    return (struct.pack(">I", FRONT) + struct.pack(">I", len(m)) + m + struct.pack(">I", 0)
            + struct.pack(">IIII", w, h, 24, 0) + struct.pack(">I", len(image)) + image)


#: Paddings tried, in order, until the tag reads one way only (a v2.4 tag's
#: plain-integer reading can otherwise land in the padding).
_PADDINGS = (PADDING, 1024, 4096, 512, 8192, 0)


def _id3_bytes(parsed: _Parsed, frames: list[_Frame]) -> bytes:
    if parsed.created and not frames:
        return b""
    major = parsed.version
    body = bytearray()
    for fr in frames:
        size = _to_syncsafe(len(fr.body)) if major == 4 else struct.pack(">I", len(fr.body))
        body += fr.fid.encode("ascii") + size + struct.pack(">H", fr.flags) + fr.body
    for pad in _PADDINGS:
        whole = bytes(body) + b"\x00" * pad
        head = b"ID3" + bytes((major, 0, 0)) + _to_syncsafe(len(whole)) + whole
        if _reads_one_way(head):
            return head
    raise CoverWriteSkipped("Domovoi couldn't lay out a tag that reads one way only")


def _flac_bytes(frames: list[_Frame]) -> bytes:
    blocks = [fr for fr in frames if fr.fid != "1"] + [_Frame("1", 0, b"\x00" * PADDING)]
    out = bytearray(b"fLaC")
    for i, fr in enumerate(blocks):
        if len(fr.body) >= 1 << 24:
            raise CoverWriteSkipped("a picture is too large for a FLAC block")
        last = 0x80 if i == len(blocks) - 1 else 0
        out += bytes((last | int(fr.fid),)) + len(fr.body).to_bytes(3, "big") + fr.body
    return bytes(out)


def _head_bytes(parsed: _Parsed, frames: list[_Frame]) -> bytes:
    return _id3_bytes(parsed, frames) if parsed.kind == "id3" else _flac_bytes(frames)


# ─── the safe replace ────────────────────────────────────────────────────


def _stat_key(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_size, st.st_mtime_ns


def _check_writable(path: Path) -> None:
    if not os.access(path, os.W_OK) or not os.access(path.parent, os.W_OK):
        raise CoverWriteSkipped("the music folder is read-only for Domovoi")


def _hash_tail(path: Path, start: int) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(start)
        while True:
            chunk = f.read(_COPY_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _write_copy(path: Path, head: bytes, skip: int) -> Path:
    """A new file beside ``path``: ``head``, then ``path``'s bytes from
    ``skip`` on (the audio), synced, with ``path``'s mode."""
    _sweep_stale_copies(path.parent)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".domovoi-tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out, open(path, "rb") as src:
            out.write(head)
            src.seek(skip)
            while True:
                chunk = src.read(_COPY_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        _unlink(tmp)
        raise
    try:
        import shutil

        shutil.copymode(path, tmp)
    except OSError:
        pass
    return tmp


#: A copy of Domovoi's left beside a music file (a crash or a power cut
#: mid-write) is removed by the next write in that folder after this long.
STALE_COPY_SEC = 24 * 3600


def _sweep_stale_copies(folder: Path) -> None:
    """Remove Domovoi's own ``.<name>.<random>.domovoi-tmp`` copies older
    than :data:`STALE_COPY_SEC` in ``folder`` (regular files only; never
    a link, never anything else)."""
    import stat
    import time

    cutoff = time.time() - STALE_COPY_SEC
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return
    for e in entries:
        if not (e.name.startswith(".") and e.name.endswith(".domovoi-tmp")):
            continue
        try:
            st = e.stat(follow_symlinks=False)
            if stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff:
                os.unlink(e.path)
        except OSError:
            continue


def _unlink(p: Path) -> None:
    try:
        p.unlink()
    except OSError:
        pass


def _read_head(target: Path, length: int) -> bytes:
    with open(target, "rb") as f:
        return f.read(length)


def _comparable(kind: str, frames: list[_Frame]) -> list[tuple[str, int, bytes]]:
    # FLAC's padding block is remade on every write; it holds nothing.
    return _keys([fr for fr in frames if not (kind == "flac" and fr.fid == "1")])


def _check_frames(target: Path, kind: str, frames: list[_Frame]) -> None:
    """``target``'s tag holds exactly ``frames`` (ids, flags and bytes, in
    order), else :class:`CoverWriteSkipped`."""
    try:
        got = _parse(target, kind).frames
    except CoverWriteSkipped as e:
        raise CoverWriteSkipped("the written copy's tag didn't read back") from e
    if _comparable(kind, got) != _comparable(kind, frames):
        raise CoverWriteSkipped("the written copy didn't keep the file's tags")


def _put_back(path: Path, raw: bytes, written_len: int, audio_hash: str) -> None:
    """Make ``raw`` the file's head again (the audio after ``written_len``),
    through the same verified copy and rename."""
    tmp = _write_copy(path, raw, written_len)
    try:
        if _read_head(tmp, len(raw)) != raw or _hash_tail(tmp, len(raw)) != audio_hash:
            raise CoverWriteSkipped("Domovoi couldn't put the file's original tag back")
        os.replace(tmp, path)
    except BaseException:
        _unlink(tmp)
        raise


def _replace_head(path: Path, parsed: _Parsed, frames: list[_Frame], stat_before: tuple[int, int],
                  expect_cover: bytes | None, *, head: bytes | None = None,
                  expect_names: tuple[Any, Any, Any] | None = None,
                  ) -> tuple[int, int]:
    """Write ``frames`` as the file's tag / metadata (or, with ``head``,
    exactly those bytes: Undo's whole original tag) through a verified copy
    and an atomic rename; returns the new (size, mtime_ns). The library's
    reader must find the same title, artist and album after as before, or
    ``expect_names`` when given (the names repair, ``cover_art_names``;
    :data:`ANY_NAME` in it skips that one: the frame check alone decides)."""
    from domovoi import media_tags

    exact = head is not None
    if head is None:
        head = _head_bytes(parsed, frames)
    try:
        before = media_tags.read(path)
    except Exception as e:  # noqa: BLE001 — TagError, a budget: the file isn't read safely
        raise CoverWriteSkipped("Domovoi can't read the file's tags") from e
    audio_hash = _hash_tail(path, parsed.head_len)
    tmp = _write_copy(path, head, parsed.head_len)
    try:
        # Read the copy back: it must parse, keep the length and the audio,
        # hold exactly the frames meant (every frame of the original but
        # the covers taken out), and the cover that was meant.
        try:
            after = media_tags.read(tmp)
        except Exception as e:  # noqa: BLE001
            raise CoverWriteSkipped("the written copy didn't read back; the file was left as it was") from e
        if after is None or (before is not None and after.kind != before.kind):
            raise CoverWriteSkipped("the written copy didn't read back; the file was left as it was")
        if before is not None and before.duration and after.duration is not None \
                and abs(before.duration - after.duration) > 0.5:
            raise CoverWriteSkipped("the written copy's length differs; the file was left as it was")
        if _hash_tail(tmp, len(head)) != audio_hash:
            raise CoverWriteSkipped("the written copy's audio differs; the file was left as it was")
        if exact:
            if _read_head(tmp, len(head)) != head:
                raise CoverWriteSkipped("the written copy's tag differs; the file was left as it was")
        else:
            try:
                _check_frames(tmp, parsed.kind, frames)
            except CoverWriteSkipped as e:
                raise CoverWriteSkipped(f"{e}; the file was left as it was") from e
            # A second opinion: the library's own reader must find the same
            # title, artist and album in the copy as in the file (or the
            # names a repair means to write).
            if not _names_match(expect_names if expect_names is not None else _names(before),
                                _names(after)):
                raise CoverWriteSkipped("the written copy's names read differently; "
                                        "the file was left as it was")
        if expect_cover is not None and current_cover(tmp, parsed.kind) != expect_cover:
            raise CoverWriteSkipped("the written copy lacks the cover; the file was left as it was")
        if _stat_key(path) != stat_before:
            raise CoverWriteSkipped("the file changed while Domovoi was writing; left as it is")
        os.replace(tmp, path)
    except BaseException:
        _unlink(tmp)
        raise
    # The file IS written from here on: a check that can't read it now
    # (an OSError) doesn't make it "not written".
    if not exact:
        # Once more, in place: should the file's frames or names differ
        # after all, its original tag goes back and the write is refused.
        try:
            _check_frames(path, parsed.kind, frames)
            try:
                now = media_tags.read(path)
            except OSError:
                raise
            except Exception as e:  # noqa: BLE001
                raise CoverWriteSkipped("the written file's tags don't read") from e
            if not _names_match(expect_names if expect_names is not None else _names(before),
                                _names(now)):
                raise CoverWriteSkipped("the written file's names read differently")
        except CoverWriteSkipped as e:
            _put_back(path, parsed.raw, len(head), audio_hash)
            raise CoverWriteSkipped(f"{e}; the original tag was put back") from e
        except OSError as e:
            log.warning("cover art: written, but the check in place couldn't read the file: %s",
                        e.strerror or e)
    try:
        return _stat_key(path)
    except OSError:
        return stat_before[0] - parsed.head_len + len(head), stat_before[1]


#: In ``expect_names``: any value (a field the reader may fill from an
#: ID3v1 tag at the end of the file once its ID3v2 frame is gone).
ANY_NAME = object()


def _names_match(expected: tuple[Any, ...], got: tuple[Any, ...]) -> bool:
    return all(e is ANY_NAME or e == g for e, g in zip(expected, got, strict=True))


def _names(f: Any) -> tuple[str | None, str | None, str | None]:
    """Title, artist and album as the library's tag reader finds them."""
    tags = getattr(f, "tags", None) if f is not None else None
    if tags is None:
        return None, None, None
    return (tags.first("TIT2", "title", "\xa9nam", "Title"),
            tags.first("TPE1", "artist", "\xa9ART", "Artist"),
            tags.first("TALB", "album", "\xa9alb", "Album"))


# ─── snapshots ───────────────────────────────────────────────────────────


def _frame_json(parsed: _Parsed, fr: _Frame) -> dict[str, Any]:
    info = _pic_info(parsed, fr)
    return {
        "id": fr.fid, "flags": fr.flags, "body": base64.b64encode(fr.body).decode("ascii"),
        "type": info[0] if info else None, "mime": info[1] if info else None,
        "desc": info[2] if info else None,
    }


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        _unlink(Path(tmp))
        raise


def read_snapshot(path: str | os.PathLike[str] | None) -> dict[str, Any] | None:
    if not path:
        return None
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def tag_snapshot_path(snapshot_path: str | os.PathLike[str]) -> Path:
    """Where the file's whole original tag is kept, beside its snapshot."""
    return Path(snapshot_path).with_suffix(".tag")


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def original_tag(snapshot_path: str | os.PathLike[str] | None, *,
                 even_if_stale: bool = False) -> bytes | None:
    """The file's whole original tag as the snapshot keeps it (checked
    against the hash recorded with it), or None: a snapshot from before
    1.5.0, a missing or altered ``.tag`` file, or (unless
    ``even_if_stale``) one Undo may no longer put back because the tag was
    changed after Domovoi's write."""
    snap = read_snapshot(snapshot_path)
    if not snap or not snap.get("original_tag_sha256"):
        return None
    if snap.get("original_tag_usable") is False and not even_if_stale:
        return None
    try:
        data = tag_snapshot_path(snapshot_path).read_bytes()  # type: ignore[arg-type]
    except OSError:
        return None
    return data if _sha(data) == snap["original_tag_sha256"] else None


@dataclass
class WriteResult:
    size: int
    mtime_ns: int
    had_art: bool
    created_tag: bool
    snapshot_path: str


def write_front_cover(path: Path, image: bytes, *, snapshot_path: Path,
                      expect_stat: tuple[int, int] | None = None,
                      only_if_missing: bool = False) -> WriteResult:
    """Make ``image`` the file's front cover (module docstring). Raises
    :class:`CoverWriteSkipped` when the file is left as it was: a format
    Domovoi doesn't write, a read-only folder, a file that changed since
    ``expect_stat`` (size, mtime_ns) or during the write, a copy that
    didn't verify, the same picture already there, or (``only_if_missing``)
    art already there. The first snapshot at ``snapshot_path`` is kept."""
    path = Path(path)
    mime = sniff_image(image)
    if mime is None or len(image) > MAX_IMAGE_BYTES:
        raise CoverWriteSkipped("the picture isn't a JPEG or PNG Domovoi writes")
    kind = writable_kind(path)
    if kind is None:
        raise CoverWriteSkipped("Domovoi doesn't write pictures into this kind of file")
    _check_writable(path)
    stat_before = _stat_key(path)
    if expect_stat is not None and tuple(expect_stat) != stat_before:
        raise CoverWriteSkipped("the file changed since Domovoi read it")
    parsed = _parse(path, kind)
    keep: list[_Frame] = []
    removed: list[_Frame] = []
    existing: bytes | None = None
    for fr in parsed.frames:
        info = _pic_info(parsed, fr)
        if info and info[0] in COVER_TYPES:
            removed.append(fr)
            if existing is None or info[0] == FRONT:
                existing = info[3]
        else:
            keep.append(fr)
    if only_if_missing and (removed or any(_pic_info(parsed, fr) for fr in keep)):
        raise CoverWriteSkipped("the file already has art")
    if existing is not None and same_picture(existing, image):
        raise CoverWriteSkipped("same")
    snap = read_snapshot(snapshot_path)
    raw_sha = _sha(parsed.raw)
    if snap is None or snap.get("undone"):
        # The first write (or the first since an Undo): keep what the file
        # is about to lose, and its whole tag as it is now.
        _write_bytes(tag_snapshot_path(snapshot_path), parsed.raw)
        snap = {
            "format": parsed.kind, "version": parsed.version, "created_tag": parsed.created,
            "had_art": bool(removed), "frames": [_frame_json(parsed, fr) for fr in removed],
            "original_tag_sha256": raw_sha,
        }
    elif raw_sha != (snap.get("written_tag_sha256") or snap.get("original_tag_sha256")):
        # The tag isn't what Domovoi left (someone edited it since, or it
        # was written before 1.5.0): the kept original no longer fits it,
        # and putting it back would undo those edits. Undo goes back to
        # putting the pictures back only.
        snap["original_tag_usable"] = False
    new_frame = _Frame("APIC", 0, _apic_body(image, mime)) if kind == "id3" else \
        _Frame("6", 0, _flac_picture_body(image, mime))
    # The picture goes in front of the others (players show the first).
    frames = [new_frame, *keep] if kind == "id3" else [keep[0], new_frame, *keep[1:]]
    # The pictures (and tag) the file is about to lose are on disk before the
    # file changes; the picture being written is "pending" until it is in.
    snap["pending_sha256"] = _sha(image)
    _write_json(Path(snapshot_path), snap)
    size, mtime = _replace_head(path, parsed, frames, stat_before, image)
    # What Domovoi left: its picture, and the tag, so Undo can tell the tag
    # hasn't changed since.
    snap["written_sha256"] = snap.pop("pending_sha256")
    try:
        snap["written_tag_sha256"] = _sha(_parse(path, kind).raw)
    except (OSError, CoverWriteSkipped):
        pass     # Undo then puts the pictures back only
    try:
        _write_json(Path(snapshot_path), snap)
    except OSError:
        pass     # Undo still knows the picture as "pending"
    return WriteResult(size, mtime, bool(snap.get("had_art")), bool(snap.get("created_tag")),
                       str(snapshot_path))


def undo(path: Path, snapshot_path: str | os.PathLike[str]) -> tuple[int, int]:
    """Put the file back as it was before Domovoi's first cover write: its
    whole original tag when the tag is still exactly what Domovoi wrote,
    else the picture Domovoi wrote out and the saved pictures back in.
    Raises :class:`CoverWriteSkipped` when that can't be done safely."""
    path = Path(path)
    snap = read_snapshot(snapshot_path)
    if snap is None:
        raise CoverWriteSkipped("Domovoi has no record of the file's original pictures")
    kind = writable_kind(path)
    if kind is None or kind != snap.get("format"):
        raise CoverWriteSkipped("the file is no longer one Domovoi wrote")
    _check_writable(path)
    stat_before = _stat_key(path)
    parsed = _parse(path, kind)
    whole = original_tag(snapshot_path)
    if whole is not None and snap.get("written_tag_sha256") == _sha(parsed.raw):
        result = _replace_head(path, parsed, [], stat_before, None, head=whole)
    else:
        result = _undo_pictures(path, parsed, snap, stat_before)
    snap["undone"] = True
    try:
        _write_json(Path(snapshot_path), snap)
    except OSError:
        pass
    return result


def _undo_pictures(path: Path, parsed: _Parsed, snap: dict[str, Any],
                   stat_before: tuple[int, int]) -> tuple[int, int]:
    kind = parsed.kind
    # Domovoi's picture: the one recorded as written, or one whose write
    # went in but whose record couldn't be saved after it ("pending").
    written = {snap.get("written_sha256"), snap.get("pending_sha256")} - {None}
    keep = []
    for fr in parsed.frames:
        info = _pic_info(parsed, fr)
        if info and info[0] == FRONT and _sha(info[3]) in written:
            continue
        keep.append(fr)
    restored = [_Frame(str(f["id"]), int(f.get("flags") or 0), base64.b64decode(f["body"]))
                for f in snap.get("frames") or []]
    if kind == "id3":
        frames = [*restored, *keep]
        if snap.get("created_tag") and not frames:
            parsed.created = True
    else:
        frames = [keep[0], *restored, *keep[1:]]
    return _replace_head(path, parsed, frames, stat_before, None)


__all__ = [
    "CoverWriteSkipped",
    "WriteResult",
    "check_cover_image",
    "current_cover",
    "has_any_picture",
    "image_size",
    "original_tag",
    "same_picture",
    "sniff_image",
    "tag_frames",
    "tag_snapshot_path",
    "undo",
    "writable_kind",
    "write_front_cover",
]


# ─── Domovoi's own copies (formats it doesn't write) ─────────────────────


def cover_cache_dir() -> Path:
    from domovoi.config import settings

    return Path(settings.cover_art_dir).expanduser() / "cache"


def cover_cache_path(track_id: int, mime: str) -> Path:
    return cover_cache_dir() / f"{int(track_id)}{'.png' if mime == 'image/png' else '.jpg'}"


def cover_cache_file(track_id: int) -> tuple[Path, os.stat_result, str] | None:
    """Domovoi's own copy of a track's cover, ``(path, stat, mime)``, or
    None (blocking: a stat or two)."""
    for ext, mime in ((".jpg", "image/jpeg"), (".png", "image/png")):
        p = cover_cache_dir() / f"{int(track_id)}{ext}"
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size > 0:
            return p, st, mime
    return None


def remove_cached_cover(track_id: int) -> bool:
    removed = False
    for ext in (".jpg", ".png"):
        try:
            (cover_cache_dir() / f"{int(track_id)}{ext}").unlink()
            removed = True
        except OSError:
            pass
    return removed
