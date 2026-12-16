"""Photos for a friend house: rebuilt from pixels at both ends (1.6.0, P2).

Design note 1.6.0/FRIEND-SHARES.md sections 1.3 and 1.4. Pure code: no
database, no network. Pillow only (the house already uses it).

**At the sender** (:func:`prepare`), on the trusted side, nothing is sent
from the original file's bytes:

1. decode (only the house's library formats, by content; refused past the
   40-megapixel cap by the header), take the first frame, apply the EXIF
   orientation;
2. convert to sRGB (the ICC profile is applied, then dropped);
3. "make smaller": the long side scaled to :data:`RESIZE_LONG_SIDE`;
4. encode fresh: JPEG quality 88 (smaller) or 95 (full size); a picture
   with transparency stays PNG;
5. write exactly one piece of metadata: the **date taken** (EXIF
   DateTimeOriginal and its offset, to the minute), only when the photo had
   a real EXIF date (owner question 11). Nothing else: no GPS, no camera or
   serial, no maker notes, no embedded thumbnail, no XMP or IPTC, no text
   chunks or comments;
6. name it by its date (``2026-08-14 1532.jpg``), never by its file name.

**At the receiver** (:func:`encode_pixels`): the friend's file is decoded
only in the decode-only container (only raw pixels come out); core checks
the buffer is exactly width x height x channels and encodes the stored
file itself from those pixels, with the date from the signed offer when it
is sane (:func:`sane_date`), and nothing else.

:func:`hashlist_digest` is the SHA-256 of a file's chunk-hash list (1 MiB
chunks), as the fast-transfer helper computes it (transfer.js hashList).
"""

from __future__ import annotations

import hashlib
import io
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Any

RESIZE_LONG_SIDE = 2048
QUALITY_RESIZED = 88
QUALITY_FULL = 95
CHUNK = 1024 * 1024
YEAR_MIN = 1900
#: EXIF tags: the Exif IFD pointer, DateTimeOriginal, OffsetTimeOriginal.
_EXIF_IFD = 0x8769
_DTO = 36867
_OTO = 36881
def count(n: int, one: str, many: str) -> str:
    """``1 photo``, ``3 photos``: every sentence that counts says it right."""
    return f"{n} {one if n == 1 else many}"


#: Why a photo is left out of a share, in the sheet's words (singular and
#: plural: "1 photo came ... so it won't", "3 photos came ... so they won't").
def received_left_out(n: int, one: str = "photo", many: str = "photos") -> str:
    return (f"{count(n, one, many)} came from a friend's house, so "
            f"{'it' if n == 1 else 'they'} won't be sent.")


def heic_left_out(n: int) -> str:
    return f"{count(n, 'photo', 'photos')} {'is' if n == 1 else 'are'} in a format that can't be sent yet."


def too_big_left_out(n: int) -> str:
    """Over what a friend's house can take at full size (its decoder's
    64 MiB): "Make photos smaller" sends them."""
    return (f"{count(n, 'photo', 'photos')} {'is' if n == 1 else 'are'} too big to send at full size. "
            f"Tick \u201cMake photos smaller\u201d to send {'it' if n == 1 else 'them'}.")


class PhotoRefused(ValueError):
    """Not a photo this house can rebuild (a HEIC without its JPEG copy, a
    broken or too-large file)."""


@dataclass(frozen=True)
class Prepared:
    data: bytes
    mime: str             # image/jpeg | image/png
    ext: str              # jpg | png
    width: int
    height: int
    taken: int            # unix seconds, 0: no EXIF date
    offset_min: int       # the date's UTC offset in minutes


def _exif_date(im: Any) -> tuple[int, int]:
    """(unix seconds, 0) of the photo's EXIF DateTimeOriginal, to the minute,
    as the instant it was (the camera's UTC offset is read to find it and
    never kept); (0, 0) when it has none or it isn't a real date."""
    try:
        exif = im.getexif()
        sub = exif.get_ifd(_EXIF_IFD)
        raw = sub.get(_DTO) or exif.get(_DTO)
        off = sub.get(_OTO) or exif.get(_OTO)
    except Exception:  # noqa: BLE001 — unreadable EXIF is no date
        return 0, 0
    if not isinstance(raw, str):
        return 0, 0
    try:
        naive = datetime.strptime(raw.strip()[:19], "%Y:%m:%d %H:%M:%S").replace(second=0)
    except ValueError:
        return 0, 0
    offset = 0
    if isinstance(off, str) and len(off.strip()) == 6 and off.strip()[0] in "+-":
        try:
            sign = 1 if off.strip()[0] == "+" else -1
            hh, mm = int(off.strip()[1:3]), int(off.strip()[4:6])
            offset = sign * (hh * 60 + mm)
        except ValueError:
            offset = 0
    if abs(offset) > 900:
        offset = 0
    when = naive.replace(tzinfo=timezone(timedelta(minutes=offset)))
    taken = int(when.timestamp())
    # The instant only (UTC): the zone the camera was in is not what the
    # sheet says goes, so it stays here (R8M-FRIEND-8).
    return (taken, 0) if sane_date(taken) else (0, 0)


def sane_date(taken: int, *, now: float | None = None) -> bool:
    """A date taken worth keeping: not in the future (a day's slack for
    time zones), not before 1900."""
    if not taken:
        return False
    lo = int(datetime(YEAR_MIN, 1, 1, tzinfo=timezone.utc).timestamp())
    return lo <= taken <= int(now if now is not None else time.time()) + 86400


def _exif_bytes(taken: int, offset_min: int) -> bytes | None:
    """An EXIF block holding only DateTimeOriginal and its offset."""
    if not taken:
        return None
    from PIL import Image

    tz = timezone(timedelta(minutes=offset_min))
    local = datetime.fromtimestamp(taken, tz)
    exif = Image.Exif()
    ifd = exif.get_ifd(_EXIF_IFD)
    ifd[_DTO] = local.strftime("%Y:%m:%d %H:%M:00")
    sign = "+" if offset_min >= 0 else "-"
    ifd[_OTO] = f"{sign}{abs(offset_min) // 60:02d}:{abs(offset_min) % 60:02d}"
    return exif.tobytes()


def _to_srgb(im: Any) -> Any:
    """The pixels in sRGB: an embedded ICC profile is applied, then
    dropped (the new file carries none)."""
    icc = im.info.get("icc_profile")
    if not icc:
        return im
    try:
        from PIL import ImageCms

        src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        dst = ImageCms.createProfile("sRGB")
        mode = "RGBA" if im.mode == "RGBA" else "RGB"
        out = ImageCms.profileToProfile(im.convert(mode), src, dst, outputMode=mode)
        return out if out is not None else im
    except Exception:  # noqa: BLE001 — a broken profile: the pixels as they are
        return im


def _encode(img: Any, *, alpha: bool, full: bool, taken: int, offset_min: int) -> tuple[bytes, str, str]:
    buf = io.BytesIO()
    exif = _exif_bytes(taken, offset_min)
    if alpha:
        kw: dict[str, Any] = {"optimize": True}
        if exif:
            kw["exif"] = exif
        img.save(buf, "PNG", **kw)
        return buf.getvalue(), "image/png", "png"
    kw = {"quality": QUALITY_FULL if full else QUALITY_RESIZED, "optimize": True}
    if exif:
        kw["exif"] = exif
    img.save(buf, "JPEG", **kw)
    return buf.getvalue(), "image/jpeg", "jpg"


def prepare(src: str | Path | IO[bytes], *, resize: bool) -> Prepared:
    """A photo of this house, rebuilt for a friend (the module's steps).
    :class:`PhotoRefused` for anything that can't be."""
    import warnings

    from PIL import Image, ImageFile, ImageOps

    from domovoi import image_safety

    if isinstance(src, (str, Path)) and Path(src).suffix.lower() in (".heic", ".heif"):
        raise PhotoRefused("heic")
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with image_safety.open_image(src, image_safety.LIBRARY_FORMATS) as im:
                if getattr(im, "n_frames", 1) > 1:
                    im.seek(0)
                im.load()
                taken, offset = _exif_date(im)
                icc = im.info.get("icc_profile")
                frame = ImageOps.exif_transpose(im)
                if icc and "icc_profile" not in frame.info:
                    frame.info["icc_profile"] = icc
                alpha = "A" in frame.getbands() or "transparency" in frame.info
                pixels = _to_srgb(frame.convert("RGBA" if alpha else "RGB")
                                  if frame.mode not in ("RGB", "RGBA") else frame)
                if pixels.mode not in ("RGB", "RGBA"):
                    pixels = pixels.convert("RGBA" if alpha else "RGB")
        except image_safety.PictureRefused as e:
            raise PhotoRefused("too large" if e.too_large else "not a photo") from None
        except (Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise PhotoRefused("too large") from None
        except PhotoRefused:
            raise
        except Exception as e:  # noqa: BLE001 — any decoder failure is a refusal
            raise PhotoRefused(f"doesn't decode ({type(e).__name__})") from None
    # A fresh image: nothing of the original's info dict comes along.
    clean = Image.frombytes(pixels.mode, pixels.size, pixels.tobytes())
    if resize and max(clean.size) > RESIZE_LONG_SIDE:
        clean.thumbnail((RESIZE_LONG_SIDE, RESIZE_LONG_SIDE), Image.Resampling.LANCZOS)
    data, mime, ext = _encode(clean, alpha=clean.mode == "RGBA", full=not resize, taken=taken,
                              offset_min=offset)
    return Prepared(data, mime, ext, clean.size[0], clean.size[1], taken, offset)


def encode_pixels(width: int, height: int, channels: int, pixels: bytes, *, full: bool,
                  taken: int = 0, offset_min: int = 0) -> tuple[bytes, str, str]:
    """The receiver's own file from the decode-only container's pixels:
    ``(data, mime, ext)``. ValueError unless the buffer is exactly
    width x height x channels bytes of RGB or RGBA (security F5). The date
    goes in only when :func:`sane_date`."""
    from PIL import Image

    if channels not in (3, 4) or width < 1 or height < 1:
        raise ValueError("pixels are RGB or RGBA")
    if len(pixels) != width * height * channels:
        raise ValueError("the pixel buffer isn't width x height x channels")
    img = Image.frombytes("RGBA" if channels == 4 else "RGB", (width, height), bytes(pixels))
    if not sane_date(taken) or abs(offset_min) > 900:
        taken, offset_min = 0, 0
    return _encode(img, alpha=channels == 4, full=full, taken=taken, offset_min=offset_min)


def date_name(taken: int, offset_min: int, ext: str, taken_names: set[str] | None = None) -> str:
    """``2026-08-14 1532.jpg`` (the date taken, in UTC), with
    a counter on a clash; ``Photo.jpg`` with no date. Never the file name."""
    if taken:
        local = datetime.fromtimestamp(taken, timezone(timedelta(minutes=offset_min)))
        stem = local.strftime("%Y-%m-%d %H%M")
    else:
        stem = "Photo"
    name = f"{stem}.{ext}"
    n = 2
    while taken_names is not None and name.lower() in taken_names:
        name = f"{stem} ({n}).{ext}"
        n += 1
    if taken_names is not None:
        taken_names.add(name.lower())
    return name


def hashlist_digest(data: bytes | None = None, path: Path | None = None) -> bytes:
    """SHA-256 of the chunk-hash list (SHA-256 of each 1 MiB chunk; one
    empty chunk for an empty file), as transfer.js computes it."""
    hashes = []
    if path is not None:
        with open(path, "rb") as f:
            while True:
                block = f.read(CHUNK)
                if not block:
                    break
                hashes.append(hashlib.sha256(block).digest())
    else:
        raw = data or b""
        for i in range(0, len(raw), CHUNK):
            hashes.append(hashlib.sha256(raw[i:i + CHUNK]).digest())
    if not hashes:
        hashes.append(hashlib.sha256(b"").digest())
    return hashlib.sha256(b"".join(hashes)).digest()


def file_sha256(path: Path) -> bytes:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.digest()


_DEVICE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)}
                          | {f"LPT{i}" for i in range(1, 10)})
_NOT_IN_NAMES = '/<>:"|?*' + chr(92)  # and the backslash
FOLDER_NAME_MAX_BYTES = 100


def clean_folder_name(raw: str, fallback: str) -> str:
    """A folder name that may come from a friend (their house's name, their
    album's title), cleaned like a received file's name (FRIEND-SHARES 1.4
    step 4, security F6): no path separators or characters Windows refuses,
    no control or format characters (bidi overrides included), no leading
    dots, no device names, at most 100 bytes. ``fallback`` when nothing is
    left."""
    import unicodedata

    out = []
    for ch in str(raw or ""):
        if unicodedata.category(ch)[0] == "C" or ch in _NOT_IN_NAMES:
            out.append(" ")
        else:
            out.append(ch)
    name = " ".join("".join(out).split()).lstrip(". ").rstrip(". ")
    if name.split(".")[0].strip().upper() in _DEVICE_NAMES:
        name = f"_{name}"
    raw_b = name.encode("utf-8")[:FOLDER_NAME_MAX_BYTES]
    while raw_b:
        try:
            name = raw_b.decode("utf-8").rstrip(". ")
            break
        except UnicodeDecodeError:
            raw_b = raw_b[:-1]
    else:
        name = ""
    return name or fallback
