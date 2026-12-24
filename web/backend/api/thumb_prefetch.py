"""Make the newest photos' grid thumbnails before anyone asks for them.

A thumbnail used to be made only when a tile first asked, so the first look
at Photos waited for the paced worker to read forty photos, one at a time
(``media_thumbs``). This feeds the same worker, at its lowest priority, with
the ``m`` thumbnails of the :data:`NEWEST` newest photos the catalogue lists,
so the page is ready when it is opened, and again for what a later walk adds.

It must never be felt. The house this was paced for freezes under heavy
reads (media_thumbs, "Why"), so: one picture at a time, only while the worker
has nothing to do and no page has asked for a picture for
:data:`QUIET_SEC`, at most :data:`BYTES_PER_MIN` of reading, never while the
house is busy (:func:`house_busy`: a voice turn or a room listening, a model
working, music playing in a room, a video being streamed), and on a thread of
its own at the lowest CPU priority (Linux). An admin can pause it (Settings →
Photos and videos, which also says how far it is). Older photos are still
made when scrolled to, as before.

A second loop deletes the face tiles' cached pictures that no face has any
more (``faces.sweep_crops``) and the merge-undo records past their day,
whatever the first one is doing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import HTTPException
from sqlalchemy import text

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
#: After a video was last read from here, how long it still counts as watched.
STREAM_SEC = 120.0
#: How long one look at whether the house is busy is good for.
BUSY_FOR_SEC = 10.0
#: After the web process starts, and between looks at the catalogue.
FIRST_WAIT_SEC = 120.0
EVERY_SEC = 900.0
#: Between two photos that needed no work (a ``stat()`` each).
LOOK_GAP_SEC = 0.05
#: Between two sweeps of the face pictures (the docs promise a quarter hour).
SWEEP_EVERY_SEC = 600.0
#: The setting: ``{"paused": bool}``.
SETTING_KEY = "thumb_prefetch"

_NEWEST_SQL = text(
    "SELECT library_id, rel_path, size_bytes, mtime FROM media_items "
    "WHERE kind = 'image' AND missing_since IS NULL AND paired_jpeg_id IS NULL "
    "ORDER BY coalesce(taken_at, to_timestamp(mtime)) DESC, id DESC LIMIT :n")


def _lower_priority() -> None:
    """This thread only, to the lowest CPU priority (Linux keeps a nice
    value per thread; elsewhere it is the whole process's, so left alone)."""
    if sys.platform.startswith("linux"):
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
        except OSError:
            pass


_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="thumb-prefetch", initializer=_lower_priority)


async def newest() -> list[tuple[str, str, int, float]]:
    async with session_scope() as s:
        rows = (await s.execute(_NEWEST_SQL, {"n": NEWEST})).all()
    return [(str(r[0]), str(r[1]), int(r[2]), float(r[3])) for r in rows]


async def is_paused() -> bool:
    async with session_scope() as s:
        v = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"),
                             {"k": SETTING_KEY})).scalar()
    if isinstance(v, str):
        v = json.loads(v)
    return bool(isinstance(v, dict) and v.get("paused"))


async def set_paused(paused: bool) -> None:
    async with session_scope() as s:
        await s.execute(text(
            "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"),
            {"k": SETTING_KEY, "v": json.dumps({"paused": bool(paused)})})


# ─── is the house busy ───────────────────────────────────────────────────


async def _voice() -> bool:
    """A voice turn being answered, or a room taking in what someone says."""
    from web.backend.api.chat_doc_jobs import voice_busy

    return await voice_busy()


async def _models() -> bool:
    """Anything holding or waiting for one of the house's model slots."""
    import httpx

    from web.backend.domovoi_client import domovoi_url, service_auth_headers

    async with httpx.AsyncClient(timeout=3.0) as c:
        r = await c.get(f"{domovoi_url().rstrip('/')}/v1/admin/model-slots",
                        headers=await service_auth_headers())
    if r.status_code != 200:
        return False
    queue = r.json().get("queue") or {}
    return any(n for part in ("running", "waiting") for n in (queue.get(part) or {}).values())


async def _playing() -> bool:
    """Music playing in any room."""
    from web.backend.api.music import _list_provisioned_rooms, _now_playing_for

    for room in await _list_provisioned_rooms():
        if (await _now_playing_for(room)).state == "play":
            return True
    return False


async def house_busy() -> str | None:
    """Why to wait (``"music"``, ``"video"``, ``"busy"``), or None. A check
    that can't be made doesn't hold it up: the core being away is not the
    house being busy."""
    if media_thumbs.WORKER.streamed_within(STREAM_SEC):
        return "video"
    for check, why in ((_playing, "music"), (_voice, "busy"), (_models, "busy")):
        try:
            if await check():
                return why
        except Exception as e:  # noqa: BLE001
            log.debug("thumb prefetch: couldn't check %s: %s", check.__name__, type(e).__name__)
    return None


# ─── the pass ────────────────────────────────────────────────────────────


class Prefetcher:
    """One pass over the newest photos at a time. :attr:`seen` keeps a
    photo that needs nothing more from being looked at again until it
    changes; one just queued is checked on the next pass, so a read that
    failed (a busy drive, a full disk) is tried again."""

    def __init__(self, *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                 candidates: Callable[[], Awaitable[list[tuple[str, str, int, float]]]] = newest,
                 busy: Callable[[], Awaitable[str | bool | None]] = house_busy,
                 paused: Callable[[], Awaitable[bool]] = is_paused) -> None:
        self.sleep = sleep
        self.candidates = candidates
        self.busy = busy
        self.paused = paused
        self.seen: set[tuple[str, str, int, float]] = set()
        self.queued: set[tuple[str, str, int, float]] = set()
        #: How far the pass is: ``None`` before the first one.
        self.total: int | None = None
        self.done = 0
        #: Why the house made it wait, for the settings card.
        self.waiting: str | None = None
        self._busy: tuple[float, str | None] = (float("-inf"), None)

    async def _why_busy(self) -> str | None:
        """:attr:`busy`, asked at most every :data:`BUSY_FOR_SEC`: it asks
        the core and every room."""
        now = media_thumbs.WORKER.clock()
        if now - self._busy[0] >= BUSY_FOR_SEC:
            why = await self.busy()
            self._busy = (now, why if isinstance(why, str) else ("busy" if why else None))
        return self._busy[1]

    async def _wait_until_quiet(self) -> None:
        while True:
            if not await self.paused():
                if media_thumbs.WORKER.quiet_for(QUIET_SEC):
                    self.waiting = await self._why_busy()
                    if self.waiting is None:
                        return
            await self.sleep(QUIET_SEC / 4)

    async def offer(self, library_id: str, rel: str) -> int | None:
        """Queue one photo's thumbnail if it has none; the bytes it will
        read, 0 when there is nothing to do, None when it couldn't be looked
        at (its drive isn't there, or is busy): look again next pass."""
        from web.backend.api.files_security import build_libraries, safe_join

        lib = (await media_thumbs.libraries(build_libraries)).get(library_id)
        if lib is None or not lib.present:
            return None

        def look() -> tuple[Path, str, int] | None:
            target = safe_join(lib.root_path, rel)
            if target.suffix.lower() not in images_api.IMAGE_EXTENSIONS:
                raise ValueError("not a picture")
            if not target.is_file():
                return None
            base, _version, nbytes = images_api.thumb_source(library_id, lib.root_path, target)
            return target, base, nbytes

        try:
            found = await asyncio.to_thread(look)
        except OSError:
            return None
        except (ValueError, HTTPException) as e:
            log.debug("thumb prefetch: skipped a photo (%s)", type(e).__name__)
            return 0
        if found is None:
            return None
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
                lambda: asyncio.get_running_loop().run_in_executor(
                    _pool, images_api._write_thumb, target, out, images_api.THUMB_SIZES[SIZE]))

        cost = min(nbytes, media_thumbs.THUMB_READ_CAP)
        queued = media_thumbs.WORKER.enqueue(
            media_thumbs.Job(key=f"thumb:{base}", run=make, est_bytes=cost, sentinel=mark),
            background=True)
        return cost if queued else None

    async def pass_once(self) -> int:
        """Offer every newest photo not settled yet; how many were queued."""
        rows = await self.candidates()
        keep = set(rows)
        self.seen &= keep
        self.queued &= keep
        todo = [r for r in rows if r not in self.seen]
        self.total = len(rows)
        self.done = len(rows) - sum(1 for r in todo if r not in self.queued)
        queued = 0
        for row in todo:
            await self._wait_until_quiet()
            cost = await self.offer(row[0], row[1])
            if row not in self.queued:
                self.done += 1
            if cost:
                self.queued.add(row)
                queued += 1
                await self.sleep(cost * 60.0 / BYTES_PER_MIN)
                continue
            if cost == 0:
                self.seen.add(row)
            await self.sleep(LOOK_GAP_SEC)
        return queued

    async def run(self) -> None:
        await self.sleep(FIRST_WAIT_SEC)
        while True:
            try:
                n = await self.pass_once()
                if n:
                    log.info("thumb prefetch: queued %d thumbnails", n)
            except Exception as e:  # noqa: BLE001 — the database away is not the end
                log.warning("thumb prefetch: pass failed: %s", type(e).__name__)
            await self.sleep(EVERY_SEC)


async def sweep_loop(sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep) -> None:
    while True:
        try:
            async with session_scope() as s:
                await faces.sweep_crops(s)
        except Exception as e:  # noqa: BLE001 — the next look tries again
            log.warning("thumb prefetch: face picture sweep failed: %s", type(e).__name__)
        try:                            # its own: a sweep that fails never stops this
            async with session_scope() as s:
                await faces.prune_merges(s)
        except Exception as e:  # noqa: BLE001
            log.warning("thumb prefetch: merge record clean-up failed: %s", type(e).__name__)
        await sleep(SWEEP_EVERY_SEC)


_tasks: list[asyncio.Task[None]] = []
_running: Prefetcher | None = None


def start() -> None:
    global _running
    if _tasks and not all(t.done() for t in _tasks):
        return
    _running = Prefetcher()
    loop = asyncio.get_running_loop()
    _tasks[:] = [loop.create_task(_running.run(), name="thumb-prefetch"),
                 loop.create_task(sweep_loop(), name="face-picture-sweep")]


async def stop() -> None:
    global _running
    tasks, _tasks[:] = list(_tasks), []
    _running = None
    for task in tasks:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def progress() -> dict[str, Any] | None:
    """What the settings card shows, None when there is nothing to say (not
    running, or not looked at the catalogue yet and not paused)."""
    p = _running
    if p is None:
        return None
    paused = await is_paused()
    if p.total is None and not paused:
        return None
    total = p.total or 0
    if paused and p.total is not None and p.done >= total:
        return None
    return {"paused": paused, "done": p.done, "total": total, "waiting": None if paused else p.waiting}
