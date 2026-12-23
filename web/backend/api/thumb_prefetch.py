"""Make the newest photos' grid thumbnails before anyone asks for them.

A thumbnail used to be made only when a tile first asked, so the first look
at Photos waited for the paced worker to read forty photos, one at a time
(``media_thumbs``). This feeds the same worker, at its lowest priority, with
the ``m`` thumbnails of the :data:`NEWEST` newest photos the catalogue lists,
so the page is ready when it is opened, and again for what a later walk adds.

It must never be felt. The house this was paced for freezes under heavy
reads (media_thumbs, "Why"), so: one picture at a time, only while the worker
has nothing to do and no page has asked for a picture for
:data:`QUIET_SEC`, at most :data:`BYTES_PER_MIN` of reading, and never past
the worker's own voice-turn wait and budget. Older photos are still made
when scrolled to, as before. The same loop deletes the face tiles' cached
pictures that no face has any more (``faces.sweep_crops``).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

from sqlalchemy import text

from domovoi import executors
from domovoi.config import settings as core_settings
from domovoi.friend_houses import received_files
from domovoi.media_understanding import faces
from web.backend.api import images as images_api
from web.backend.api import media_thumbs
from web.backend.db import session_scope

log = logging.getLogger(__name__)

#: How many of the newest photos are made ahead: about fifty screenfuls.
NEWEST = 2000
#: The size the Photos grid draws.
SIZE = "m"
#: Reading spent ahead of anyone asking, on average.
BYTES_PER_MIN = 40 * 1024 * 1024
#: How long no page may have asked for a picture before the next one.
QUIET_SEC = 20.0
#: After the web process starts, and between looks at the catalogue.
FIRST_WAIT_SEC = 120.0
EVERY_SEC = 900.0
#: Between two photos that needed no work (a ``stat()`` each).
LOOK_GAP_SEC = 0.05

_NEWEST_SQL = text(
    "SELECT library_id, rel_path, size_bytes, mtime FROM media_items "
    "WHERE kind = 'image' AND missing_since IS NULL AND paired_jpeg_id IS NULL "
    "ORDER BY coalesce(taken_at, to_timestamp(mtime)) DESC, id DESC LIMIT :n")


async def newest() -> list[tuple[str, str, int, float]]:
    async with session_scope() as s:
        rows = (await s.execute(_NEWEST_SQL, {"n": NEWEST})).all()
    return [(str(r[0]), str(r[1]), int(r[2]), float(r[3])) for r in rows]


class Prefetcher:
    """One pass over the newest photos at a time; :attr:`seen` keeps a
    photo already looked at from being looked at again until it changes."""

    def __init__(self, *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                 candidates: Callable[[], Awaitable[list[tuple[str, str, int, float]]]] = newest) -> None:
        self.sleep = sleep
        self.candidates = candidates
        self.seen: set[tuple[str, str, int, float]] = set()

    async def _wait_until_quiet(self) -> None:
        while not media_thumbs.WORKER.quiet_for(QUIET_SEC):
            await self.sleep(QUIET_SEC / 4)

    async def offer(self, library_id: str, rel: str) -> int | None:
        """Queue one photo's thumbnail if it has none; the bytes it will
        read (0: nothing to do; None: its drive isn't there, look again
        next pass)."""
        from web.backend.api.files_security import build_libraries, safe_join

        lib = (await media_thumbs.libraries(build_libraries)).get(library_id)
        if lib is None or not lib.present:
            return None

        def look() -> tuple[Path, str, int] | None:
            target = safe_join(lib.root_path, rel)
            if target.suffix.lower() not in images_api.IMAGE_EXTENSIONS or not target.is_file():
                return None
            base, _version, nbytes = images_api.thumb_source(library_id, lib.root_path, target)
            return target, base, nbytes

        try:
            found = await asyncio.to_thread(look)
        except Exception as e:  # noqa: BLE001 — one odd path never stops the pass
            log.debug("thumb prefetch: skipped a photo (%s)", type(e).__name__)
            return 0
        if found is None:
            return 0
        target, base, nbytes = found
        folder = Path(core_settings.image_thumbs_dir).expanduser() / SIZE
        out, mark = folder / f"{base}.webp", folder / f"{base}.none"
        if out.is_file() or mark.is_file():
            return 0

        async def make() -> media_thumbs.Outcome:
            if out.is_file():      # a tile asked first
                return "ok"
            # A picture received from a friend house is never opened here (F2).
            return await received_files.unless_received(
                lib.id, lib.root_path, target,
                lambda: executors.run("pictures", images_api._write_thumb, target, out,
                                      images_api.THUMB_SIZES[SIZE]))

        cost = min(nbytes, media_thumbs.THUMB_READ_CAP)
        queued = media_thumbs.WORKER.enqueue(
            media_thumbs.Job(key=f"thumb:{base}", run=make, est_bytes=cost, sentinel=mark),
            background=True)
        return cost if queued else 0

    async def pass_once(self) -> int:
        """Offer every newest photo not looked at yet; how many were queued."""
        rows = await self.candidates()
        self.seen &= set(rows)
        queued = 0
        for row in rows:
            if row in self.seen:
                continue
            await self._wait_until_quiet()
            cost = await self.offer(row[0], row[1])
            if cost is not None:
                self.seen.add(row)
            if cost:
                queued += 1
                await self.sleep(cost * 60.0 / BYTES_PER_MIN)
            else:
                await self.sleep(LOOK_GAP_SEC)
        return queued

    async def run(self) -> None:
        await self.sleep(FIRST_WAIT_SEC)
        while True:
            try:
                async with session_scope() as s:
                    await faces.sweep_crops(s)
            except Exception as e:  # noqa: BLE001 — the next look tries again
                log.warning("thumb prefetch: face picture sweep failed: %s", type(e).__name__)
            try:
                n = await self.pass_once()
                if n:
                    log.info("thumb prefetch: queued %d thumbnails", n)
            except Exception as e:  # noqa: BLE001 — the database away is not the end
                log.warning("thumb prefetch: pass failed: %s", type(e).__name__)
            await self.sleep(EVERY_SEC)


_task: asyncio.Task[None] | None = None


def start() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.get_running_loop().create_task(Prefetcher().run(), name="thumb-prefetch")


async def stop() -> None:
    global _task
    task, _task = _task, None
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
