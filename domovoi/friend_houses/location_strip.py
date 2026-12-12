"""Location out of pictures sent as files, without touching the pixels
(1.6.0, P3; FRIEND-SHARES.md 2.1 and 6, owner question 13).

A photo shared as a photo is rebuilt from its pixels (photo_prep). A
picture sent as a FILE goes as it is, so it would carry where it was
taken. For JPEG, PNG and WebP this removes the location and nothing a
person would see change:

* **EXIF**: the GPS block is cut out of it and its bytes zeroed. The rest
  stays (the orientation above all: the picture still shows the right way
  up). An EXIF block that can't be walked safely goes whole.
* **XMP** (which can repeat the location, and name places), **IPTC** and
  Photoshop blocks (JPEG APP13), and PNG text chunks: removed.
* The compressed picture data is copied byte for byte, and the file ends
  where the main picture ends: what a camera adds after it (a second
  picture for a multi-picture file, a motion photo's video, a gain map),
  each of which can carry its own location, doesn't go.

Formats it can't clean (HEIC, camera RAW, TIFF, videos) go as they are,
and the send sheet says "Keeps its location" before anything is sent.
Pure code: bytes in, bytes out.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import PurePosixPath

_JPEG_EXTS: frozenset[str] = frozenset({".jpg", ".jpeg", ".jpe", ".jfif", ".jif", ".mpo"})
CLEANABLE_EXTS: frozenset[str] = frozenset({*_JPEG_EXTS, ".png", ".webp"})
#: Pictures and videos that can carry a location this house can't remove.
KEEPS_LOCATION_EXTS: frozenset[str] = frozenset({
    ".heic", ".heif", ".avif", ".tif", ".tiff",
    ".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".orf", ".rw2", ".raf",
    ".srw", ".pef", ".x3f", ".3fr", ".erf", ".kdc", ".mrw", ".raw",
    ".hif", ".jxl", ".jp2", ".j2k", ".jpf", ".jpx",
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpg", ".mpeg", ".3gp", ".wmv", ".mts", ".m2ts",
})
#: The videos among those: they carry a location too, but are not pictures
#: (the faces hold looks only at pictures).
_VIDEO_EXTS: frozenset[str] = frozenset({
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpg", ".mpeg", ".3gp", ".wmv", ".mts", ".m2ts"})
#: Every extension that names a picture, cleanable or not.
PICTURE_EXTS: frozenset[str] = frozenset({*CLEANABLE_EXTS, *(KEEPS_LOCATION_EXTS - _VIDEO_EXTS), ".gif", ".bmp"})
#: ``ftyp`` brands of the picture kinds (HEIC, HEIF, AVIF).
_PICTURE_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1", b"avif", b"avis")
#: The biggest picture cleaned in memory; a bigger one goes as it is and
#: is said to keep its location.
MAX_CLEAN_BYTES = 200 * 1024 * 1024

REMOVED = "Location removed"
KEEPS = "Keeps its location"

_GPS_TAG = 0x8825
_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}


class CantClean(ValueError):
    """The file isn't what its name says, or can't be walked safely."""


def ext_of(name: str) -> str:
    return PurePosixPath(str(name).replace("\\", "/")).suffix.lower()


def sniff(head: bytes) -> str | None:
    """What a file's first bytes say it is: ``"jpeg"``, ``"png"``, ``"webp"``
    (the three this cleans), ``"other"`` (a picture or video kind it can't
    clean), or None (not a picture or video it knows)."""
    if head[:2] == b"\xff\xd8":
        return "jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if (head[4:8] == b"ftyp" or head[:4] in (b"II*\x00", b"MM\x00*", b"\x1a\x45\xdf\xa3")
            or head[:2] == b"\xff\x0a" or head[:4] == b"\xff\x4f\xff\x51"
            or head[:12] in (b"\x00\x00\x00\x0cjP  \r\n\x87\n", b"\x00\x00\x00\x0cJXL \r\n\x87\n")
            or (head[:4] == b"RIFF" and head[8:12] == b"AVI ")):
        return "other"
    return None


def is_picture(name: str, head: bytes | None = None) -> bool:
    """Whether a file is a picture: by its extension, else (an unknown or
    missing one, ``head`` the first bytes) by its content. The one test the
    location cleaner's sheet and the faces hold both use, so a file that
    is cleaned as a picture is also held as one (R8F-SHARE-4a)."""
    ext = ext_of(name)
    if ext in PICTURE_EXTS:
        return True
    if ext in _VIDEO_EXTS or head is None:
        return False
    if sniff(head) in ("jpeg", "png", "webp") or head[:4] in (b"GIF8", b"II*\x00", b"MM\x00*"):
        return True
    # JPEG XL (bare codestream and container), JPEG 2000 (codestream and
    # JP2 box), and BMP: pictures the cleaner's sniff knows as "other" (or
    # the sheet names by extension), so the hold knows them by content too
    # (Security, R8F-SHARE-4a content gap).
    if (head[:2] == b"\xff\x0a" or head[:4] == b"\xff\x4f\xff\x51"
            or head[:12] in (b"\x00\x00\x00\x0cjP  \r\n\x87\n", b"\x00\x00\x00\x0cJXL \r\n\x87\n")
            or (head[:2] == b"BM" and len(head) >= 14 and head[6:10] == b"\x00\x00\x00\x00")):
        return True
    return head[4:8] == b"ftyp" and head[8:12] in _PICTURE_BRANDS


def line_for(name: str, *, strip_on: bool, head: bytes | None = None) -> str | None:
    """What the send sheet says about a file's location, or None when it
    isn't a picture or a video. ``head`` (the file's first bytes) lets a
    picture with an unknown or missing extension be told by its content."""
    ext = ext_of(name)
    if ext in CLEANABLE_EXTS:
        return REMOVED if strip_on else KEEPS
    if ext in KEEPS_LOCATION_EXTS:
        return KEEPS
    if head is not None:
        kind = sniff(head)
        if kind in ("jpeg", "png", "webp"):
            return REMOVED if strip_on else KEEPS
        if kind == "other":
            return KEEPS
    return None


# ─── EXIF (TIFF) ──────────────────────────────────────────────────────────


def scrub_tiff_gps(tiff: bytearray) -> bool:
    """Cut the GPS block out of a TIFF/EXIF structure in place (same
    length): the GPS entry leaves IFD0 and every byte of the GPS block is
    zeroed. True when there was one. CantClean when it can't be walked."""
    n_all = len(tiff)
    if n_all < 8:
        raise CantClean("short")
    if tiff[:2] == b"II":
        e = "<"
    elif tiff[:2] == b"MM":
        e = ">"
    else:
        raise CantClean("not TIFF")

    def u16(at: int) -> int:
        if at < 0 or at + 2 > n_all:
            raise CantClean("out of bounds")
        return struct.unpack_from(e + "H", tiff, at)[0]

    def u32(at: int) -> int:
        if at < 0 or at + 4 > n_all:
            raise CantClean("out of bounds")
        return struct.unpack_from(e + "I", tiff, at)[0]

    ifd0 = u32(4)
    n = u16(ifd0)
    end = ifd0 + 2 + 12 * n
    if end + 4 > n_all:
        raise CantClean("IFD0 out of bounds")
    hit = None
    for i in range(n):
        if u16(ifd0 + 2 + 12 * i) == _GPS_TAG:
            hit = i
            break
    if hit is None:
        return False
    gps = u32(ifd0 + 2 + 12 * hit + 8)
    gn = u16(gps)
    if gps + 2 + 12 * gn + 4 > n_all:
        raise CantClean("GPS block out of bounds")
    for j in range(gn):
        at = gps + 2 + 12 * j
        typ, count = u16(at + 2), u32(at + 4)
        size = _TYPE_SIZE.get(typ, 1) * count
        if size > 4:
            off = u32(at + 8)
            if off + size > n_all:
                raise CantClean("GPS value out of bounds")
            tiff[off:off + size] = bytes(size)
    tiff[gps:gps + 2 + 12 * gn + 4] = bytes(2 + 12 * gn + 4)
    # The entry leaves IFD0: the later entries move up (offsets are from
    # the start of the TIFF, so nothing else moves), the count drops by
    # one, the next-IFD pointer follows them and the freed 12 bytes go to 0.
    start = ifd0 + 2 + 12 * hit
    tail = bytes(tiff[start + 12:end + 4])
    tiff[start:start + len(tail)] = tail
    tiff[end - 8:end + 4] = bytes(12)
    struct.pack_into(e + "H", tiff, ifd0, n - 1)
    return True


def _scrub_exif_payload(payload: bytes, prefix: bytes = b"") -> bytes | None:
    """An EXIF payload (``prefix`` + TIFF) with its GPS cut out, or None
    when it can't be walked (then the caller drops it whole)."""
    if prefix and not payload.startswith(prefix):
        return None
    tiff = bytearray(payload[len(prefix):])
    try:
        scrub_tiff_gps(tiff)
    except (CantClean, struct.error):
        return None
    return prefix + bytes(tiff)


# ─── JPEG ────────────────────────────────────────────────────────────────

_XMP_IDS = (b"http://ns.adobe.com/xap/1.0/\x00", b"http://ns.adobe.com/xmp/extension/\x00")


def _jpeg(data: bytes) -> bytes:
    if not data.startswith(b"\xff\xd8"):
        raise CantClean("not a JPEG")
    out = bytearray(b"\xff\xd8")
    i = 2
    n = len(data)
    while i < n:
        if data[i] != 0xFF:
            raise CantClean("bad marker")
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            raise CantClean("truncated")
        m = data[i]
        i += 1
        if m == 0xD9:                       # end of image (no scan): done
            out += b"\xff\xd9"
            return bytes(out)
        if m == 0x01 or 0xD0 <= m <= 0xD7:
            out += bytes([0xFF, m])
            continue
        if i + 2 > n:
            raise CantClean("truncated")
        seg_len = struct.unpack_from(">H", data, i)[0]
        if seg_len < 2 or i + seg_len > n:
            raise CantClean("bad segment length")
        payload = data[i + 2:i + seg_len]
        if m == 0xDA:                       # start of scan: the picture, up to its end (EOI)
            out += _scans(data, i - 2)
            return bytes(out)
        keep: bytes | None = payload
        if m == 0xE1:
            if payload.startswith(b"Exif\x00\x00"):
                keep = _scrub_exif_payload(payload, b"Exif\x00\x00")
            elif payload.startswith(_XMP_IDS):
                keep = None
        elif m == 0xED:                     # APP13: Photoshop blocks and IPTC
            keep = None
        if keep is not None:
            out += bytes([0xFF, m]) + struct.pack(">H", len(keep) + 2) + keep
        i += seg_len
    raise CantClean("no picture data")


def _scans(data: bytes, at: int) -> bytes:
    """From the first start-of-scan marker at ``at`` to the main picture's
    end-of-image marker, inclusive: the compressed data as it is (stuffed
    bytes and restart markers included), the tables between the scans of a
    progressive picture kept, any APPn or comment block among them dropped,
    and nothing after the end. CantClean when there is no end."""
    out = bytearray()
    n = len(data)
    j = at
    while j + 1 < n:
        if data[j] != 0xFF:
            k = data.find(b"\xff", j)
            k = n if k < 0 else k
            out += data[j:k]
            j = k
            continue
        m = data[j + 1]
        if m == 0x00 or 0xD0 <= m <= 0xD7:       # stuffing, restart: picture data
            out += data[j:j + 2]
            j += 2
            continue
        if m == 0xFF:                           # fill byte
            out += b"\xff"
            j += 1
            continue
        if m == 0xD9:                           # the main picture's end
            out += b"\xff\xd9"
            return bytes(out)
        if j + 4 > n:
            raise CantClean("truncated")
        seg_len = struct.unpack_from(">H", data, j + 2)[0]
        if seg_len < 2 or j + 2 + seg_len > n:
            raise CantClean("bad segment length")
        if not (0xE0 <= m <= 0xEF or m == 0xFE):
            out += data[j:j + 2 + seg_len]      # a scan header, its tables, a restart interval
        j += 2 + seg_len
    raise CantClean("no end of picture")


# ─── PNG ─────────────────────────────────────────────────────────────────

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_TEXT = {b"tEXt", b"zTXt", b"iTXt"}


def _png(data: bytes) -> bytes:
    if not data.startswith(_PNG_SIG):
        raise CantClean("not a PNG")
    out = bytearray(_PNG_SIG)
    i = len(_PNG_SIG)
    n = len(data)
    while i + 12 <= n:
        length = struct.unpack_from(">I", data, i)[0]
        ctype = data[i + 4:i + 8]
        if i + 12 + length > n:
            raise CantClean("bad chunk length")
        body = data[i + 8:i + 8 + length]
        i += 12 + length
        if ctype in _PNG_TEXT:
            continue
        if ctype == b"eXIf":
            cleaned = _scrub_exif_payload(body)
            if cleaned is None:
                continue
            body = cleaned
            out += struct.pack(">I", len(body)) + ctype + body + struct.pack(">I", zlib.crc32(ctype + body))
            continue
        out += data[i - 12 - length:i]
        if ctype == b"IEND":
            return bytes(out)
    raise CantClean("no IEND")


# ─── WebP ────────────────────────────────────────────────────────────────


def _webp(data: bytes) -> bytes:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise CantClean("not a WebP")
    chunks: list[tuple[bytes, bytes]] = []
    i = 12
    end = min(len(data), 8 + struct.unpack_from("<I", data, 4)[0])
    dropped_xmp = dropped_exif = False
    while i + 8 <= end:
        fourcc = data[i:i + 4]
        size = struct.unpack_from("<I", data, i + 4)[0]
        if i + 8 + size > end:
            raise CantClean("bad chunk size")
        body = data[i + 8:i + 8 + size]
        i += 8 + size + (size & 1)
        if fourcc == b"XMP ":
            dropped_xmp = True
            continue
        if fourcc == b"EXIF":
            prefix = b"Exif\x00\x00" if body.startswith(b"Exif\x00\x00") else b""
            cleaned = _scrub_exif_payload(body, prefix)
            if cleaned is None:
                dropped_exif = True
                continue
            body = cleaned
        chunks.append((fourcc, body))
    out = bytearray()
    for fourcc, body in chunks:
        if fourcc == b"VP8X" and len(body) >= 1:
            flags = body[0]
            if dropped_xmp:
                flags &= ~0x04
            if dropped_exif:
                flags &= ~0x08
            body = bytes([flags]) + body[1:]
        out += fourcc + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) & 1 else b"")
    return b"RIFF" + struct.pack("<I", 4 + len(out)) + b"WEBP" + bytes(out)


def strip(data: bytes, name: str) -> bytes:
    """``data`` without its location (by ``name``'s type, else by what the
    bytes are: JPEG, PNG or WebP). CantClean when it isn't one of those or
    can't be walked."""
    ext = ext_of(name)
    if ext in _JPEG_EXTS:
        return _jpeg(data)
    if ext == ".png":
        return _png(data)
    if ext == ".webp":
        return _webp(data)
    if ext not in KEEPS_LOCATION_EXTS:
        kind = sniff(data[:16])
        if kind == "jpeg":
            return _jpeg(data)
        if kind == "png":
            return _png(data)
        if kind == "webp":
            return _webp(data)
    raise CantClean("not a picture this can clean")
