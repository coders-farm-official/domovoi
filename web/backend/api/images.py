"""Library-image serving — the dashboard's ``/api/images`` surface.

Two generic endpoints over the Files media-library registry
(:mod:`files_security`):

* ``/thumb`` — Pillow-resized WebP thumbnails in four size buckets,
  cached under ``image_thumbs_dir`` with ``.none`` sentinels (the
  cover-art pattern). Used wherever the dashboard renders an image tile.
  Made by the one paced background worker the video posters use
  (``media_thumbs``): a miss answers ``204`` + ``no-store`` at once, and
  ``media_thumbs.ready`` says when the thumbnail is saved; a saved one
  carries its cache key as its ``ETag`` (``304`` on a match).
* ``/raw`` — the original, served inline: the Files tab's "Open" action
  for image rows opens this in a new tab.

Image *generation* is not a core feature — it lives in the separately
installed Image Generation plugin (Coders Farm), which manages a local
ComfyUI engine and serves its own pages/routes under
``/api/plugins/imagegen``.

Both endpoints are DEVICE tier (``require_device_media``, REV-1; R7F-WEB-2): they
serve the same libraries the Files surface lets a paired household client
browse, and a phone that can list a folder should be able to see the
thumbnails in it. Because an ``<img src>`` cannot set a header, that gate
also takes the dashboard cookie and a ``?device_token=`` query. Every
path passes the same containment the Files surface uses: the client only
ever names a ``library_id`` + relative path.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from domovoi.friend_houses import received_files
from domovoi import executors, image_safety
from domovoi.admin_auth import require_device_media
from domovoi.config import settings as core_settings
from domovoi.media_understanding import search as media_search
from web.backend.api import media_thumbs
from web.backend.api.documents import _IMAGE_EXTS
from web.backend.api.files_security import MediaLibrary, build_libraries, safe_join
from web.backend.api.inline_serve import disposition_for, inert_headers

log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/images",
    tags=["images"],
    # Both routes are loaded BY URL (<img src>, window.open): the media
    # gate, which also takes the read-only media cookie (R7F-WEB-2).
    dependencies=[Depends(require_device_media)],
)

IMAGE_EXTENSIONS: frozenset[str] = frozenset(_IMAGE_EXTS)

# Thumbnail size buckets (max edge, px). The cache is keyed by bucket so
# switching sizes never rescales in the browser.
THUMB_SIZES: dict[str, int] = {"s": 160, "m": 320, "l": 512, "xl": 768}

_CONTENT_TYPES: dict[str, str] = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".tif": "image/tiff", ".tiff": "image/tiff", ".svg": "image/svg+xml",
    ".ico": "image/x-icon", ".avif": "image/avif", ".heic": "image/heic",
}


# ─── Registry / path resolution (videos.py pattern) ─────────────────────────
async def _resolve_library(library_id: str) -> MediaLibrary:
    reg = await media_thumbs.libraries(build_libraries)
    lib = reg.get(library_id)
    if lib is not None:
        return lib
    if library_id.startswith("removable:"):
        raise HTTPException(status_code=410, detail="drive no longer present")
    raise HTTPException(status_code=404, detail=f"unknown library {library_id!r}")


def _resolve_image(lib: MediaLibrary, path: str) -> Path:
    target = safe_join(lib.root_path, path)
    if target.suffix.lower() not in IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="not an image file")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="image not found")
    return target


# ─── Raw (inline click-through) ─────────────────────────────────────────────
@router.get("/raw")
async def raw(
    library_id: str = Query(...),
    path: str = Query(...),
):
    """The original image, served inline (the Files tab's Open target).

    With one exception: an **SVG is a document a browser executes**, not a
    picture it decodes, so it comes back as a download with the inert
    headers rather than rendering on the dashboard's origin (WEB-3). Every
    other image type renders inline as before."""
    lib = await _resolve_library(library_id)
    target = _resolve_image(lib, path)
    media_type = _CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(
        target, media_type=media_type,
        filename=target.name,
        content_disposition_type=disposition_for(media_type, target.name),
        headers={
            "Cache-Control": "private, max-age=86400",
            **inert_headers(media_type, target.name),
        },
    )


# ─── Thumbnails ─────────────────────────────────────────────────────────────
def _make_thumb_outcome(src: Any, dest: Path, max_edge: int) -> media_thumbs.Outcome:
    """Pillow resize → WebP at ``dest``. Sync (the ``pictures`` pool).

    ``"failed"`` when the picture definitely can't be made — not one of the
    library picture formats, broken, too large (``PictureRefused``) or a
    decode error — which is what writes the ``.none`` mark. ``"retry"``
    when the file couldn't be READ (an ``OSError`` with an errno: a drive
    busy, asleep or gone for a moment) or Pillow is missing: never marked.
    Only the library picture formats are tried (never EPS, PostScript or
    another format that runs a program), and nothing over
    ``image_safety.MAX_IMAGE_PIXELS`` is decoded (2026-10-16 delta review
    S7)."""
    try:
        from PIL import ImageOps
    except ImportError:
        log.warning("images: Pillow not installed — thumbnails disabled")
        return "retry"
    try:
        with image_safety.open_image(src, image_safety.LIBRARY_FORMATS) as im:
            # Shrunk before it is turned (the box is square, so the result
            # is the same): a JPEG then decodes at a fraction of its size,
            # down to an eighth (thumbnail() alone stops at twice the box).
            if im.format == "JPEG":
                im.draft(None, (max_edge, max_edge))
            im.thumbnail((max_edge, max_edge))
            im = ImageOps.exif_transpose(im)
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGB")
            im.save(dest, "WEBP", quality=82)
        return "ok"
    except image_safety.PictureRefused as e:
        log.debug("images: thumb refused for %s: %s", src, e)
        outcome: media_thumbs.Outcome = "failed"
    except OSError as e:
        log.debug("images: thumb failed for %s: %s", src, e)
        # Pillow's own decode errors are OSErrors without an errno.
        outcome = "retry" if e.errno is not None else "failed"
    except Exception as e:  # noqa: BLE001 — any other decode failure ⇒ sentinel
        log.debug("images: thumb failed for %s: %s", src, e)
        outcome = "failed"
    try:
        dest.unlink(missing_ok=True)
    except (OSError, TypeError):
        pass
    return outcome


def _make_thumb(src: Any, dest: Path, max_edge: int) -> bool:
    """:func:`_make_thumb_outcome` as a yes/no (the music covers' sizes)."""
    return _make_thumb_outcome(src, dest, max_edge) == "ok"


def _write_thumb(src: Path, dest: Path, max_edge: int) -> media_thumbs.Outcome:
    """The worker's job: a thumbnail written beside ``dest`` and moved into
    place only when whole."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        outcome = _make_thumb_outcome(src, tmp, max_edge)
        if outcome == "ok":
            os.replace(tmp, dest)
        return outcome
    finally:
        tmp.unlink(missing_ok=True)


def thumb_source(library_id: str, root: Path, target: Path) -> tuple[str, str, int]:
    """``(cache key, v= words, file bytes)`` of a picture already resolved
    inside its library."""
    st = target.stat()
    rel = media_thumbs.canonical_rel(root, target)
    base = hashlib.sha1(f"{library_id}|{rel}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()
    return base, media_search.thumb_version(st.st_size, st.st_mtime), st.st_size


# An in-process caller (the core's room screens) has no socket to hear
# "ready" on: it waits this long for the worker.
_IN_PROCESS_WAIT_SEC = 20.0


@router.get("/thumb")
async def thumb(
    library_id: str = Query(...),
    path: str = Query(...),
    size: str = Query("m"),
    v: Optional[str] = Query(None, max_length=64,
                             description="The thumbnail's cache key, or the `v` a list gave with "
                                         "the file: makes the answer immutable"),
    request: Request = None,  # type: ignore[assignment]
):
    """Thumbnail in one of the size buckets, made by the paced background
    worker (``media_thumbs``, the video posters' worker). Never waits for
    Pillow: a thumbnail not made yet is queued and the answer is ``204``
    with ``Cache-Control: no-store``; the state socket's
    ``media_thumbs.ready`` names it once saved. ``204`` with a day's cache
    when the picture definitely can't be decoded (the client shows a glyph
    tile). A saved thumbnail carries its cache key as a strong ``ETag``
    (``304`` on a match), ``immutable`` when the URL's ``v`` is that key."""
    if size not in THUMB_SIZES:
        raise HTTPException(status_code=400, detail=f"size must be one of {sorted(THUMB_SIZES)}")
    inm = request.headers.get("if-none-match") if request is not None else None
    lib = await _resolve_library(library_id)
    # Keyed by the file's canonical library-relative path (resolved and
    # confined by safe_join, its on-disk case where the disk ignores case),
    # never the caller's spelling: every spelling of one picture is one
    # thumbnail (security review round 7). The in-memory row is keyed by
    # the tidied spelling, in a bounded LRU. A plain path keeps its old key.
    spelled = media_thumbs.normal_spelling(path)
    known_key = ("thumb", library_id, str(lib.root_path), spelled)
    known = media_thumbs.KNOWN.get(known_key) if spelled is not None else None
    if known is not None:
        target, both, nbytes = known
        base, _, version = both.partition("|")
    else:
        target = _resolve_image(lib, path)
        base, version, nbytes = thumb_source(library_id, lib.root_path, target)
        if spelled is not None:
            media_thumbs.KNOWN.put(known_key, target, f"{base}|{version}", nbytes)

    cache_dir = Path(core_settings.image_thumbs_dir).expanduser() / size
    webp = cache_dir / f"{base}.webp"
    sentinel = cache_dir / f"{base}.none"
    # The ETag and the queue tell the size buckets apart; the file name
    # stays the bare key, as before.
    tag = base if size == "m" else f"{base}-{size}"
    resp = media_thumbs.answer(
        key=tag, kind="thumb", out=webp, sentinel=sentinel, media_type="image/webp",
        # A list's `v=` (search.thumb_version) stands for the key.
        request_v=tag if v == version else (v if isinstance(v, str) else None), if_none_match=inm,
        # A picture received from a friend house is never opened here (F2).
        make=lambda: received_files.unless_received(
            lib.id, lib.root_path, target,
            lambda: executors.run("pictures", _write_thumb, target, webp, THUMB_SIZES[size])),
        ident={"kind": "thumb", "library_id": library_id, "path": path, "size": size},
        est_bytes=min(nbytes, media_thumbs.THUMB_READ_CAP),
    )
    if request is None and resp.status_code == 204 and not sentinel.is_file():
        deadline = time.monotonic() + _IN_PROCESS_WAIT_SEC
        while time.monotonic() < deadline and not (webp.is_file() or sentinel.is_file()):
            await asyncio.sleep(0.25)
        if webp.is_file():
            return FileResponse(webp, media_type="image/webp", headers={"Cache-Control": "no-store"})
    return resp
