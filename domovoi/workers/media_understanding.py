"""Media understanding (V078): the catalogue walker and the runner.

* ``media_catalog`` (poll): looks every ``media_catalog_interval_sec``
  whether a walk is due (hourly, or after "Rescan") and walks Pictures and
  Videos by ``stat()`` (domovoi/media_understanding/catalog.py), with
  understanding on or off (1.6.0: Photos' Timeline is built on it).
* ``media_understanding`` (long run): chat videos first, then library work
  in its windows, voice first (domovoi/media_understanding/runner.py).
  It replaced the 1.4.0 ``chat_video`` worker, whose jobs it runs. Its
  analysers: the fingerprint, then the photos' and videos' (media_understanding/photos.py,
  videos.py).

Both skipped under stubs (the tests drive them directly). Core-internal.
"""

from __future__ import annotations

import asyncio

from domovoi.workers.base import LongRunWorker, Worker


class MediaCatalogWorker(Worker):
    name = "media_catalog"
    enabled_setting = None
    interval_setting = "media_catalog_interval_sec"
    stub_suppressed = True

    def __init__(self, catalog=None) -> None:
        self._catalog = catalog

    async def tick(self) -> None:
        from domovoi.db.session import session_scope
        from domovoi.media_understanding.catalog import Catalog

        if self._catalog is None:
            self._catalog = Catalog()
        # The walk runs whatever "Understand photos and videos" says (1.6.0,
        # PHOTOS-ORGANIZE Q1, provisional): it only lists the files by
        # stat(), and Photos' Timeline, Favorites and Albums are built on it.
        await self._catalog.tick(session_scope)


class MediaUnderstandingWorker(LongRunWorker):
    name = "media_understanding"
    enabled_setting = None
    stub_suppressed = True

    def __init__(self, runner=None) -> None:
        self._runner = runner

    async def run(self, shutdown: asyncio.Event) -> None:
        from domovoi.media_understanding import faces, geocode, photos, videos
        from domovoi.media_understanding.runner import Runner

        photos.install()     # slice 2: the photo date, caption and text analysers
        videos.install()     # slice 3: scan, faces hook, transcript, frames, summary
        # Faces (slice 4): the photo analyser and its housekeeping (model
        # fetch on opt-in, the nightly re-group). Inert while faces are off.
        faces.install()
        # Places (slice 7): the town list's fetch on opt-in, and naming the
        # positions kept before it came. Inert while locations are off.
        geocode.install()
        await (self._runner or Runner()).run_forever(shutdown)
