"""When the Friend Houses images are built, and how (1.6.0).

Four images are built by the core from Dockerfiles on a digest-pinned
Debian base: Tor (``tor_runtime``), the listener (``listener_runtime``), the
fast-transfer helper (``direct_runtime``) and the friend photos decoder
(``photo_decoder``). One policy for all four:

* **Inputs changed, or no image** (the Dockerfile, the code or the vendored
  modules: the label each image carries): built WITHOUT ``--pull`` or
  ``--no-cache``. The base is pinned by digest, so it is pulled only when it
  isn't here, and Docker's cache keeps the apt layer when the Dockerfile's
  packages didn't change: a code change costs no download. If that build
  fails, there is no right image to fall back to: the error stands.
* **Due for its monthly refresh** (:data:`MAX_AGE_DAYS`, the image is
  otherwise right): rebuilt WITH ``--pull --no-cache``, so apt runs again
  and Debian's security updates land (audit R6 FH-13). Only when the
  internet answer allows it; under "never", or when the download fails,
  the current image is KEPT and the house says so in its log: a refresh
  that couldn't download never leaves the house without the program. A
  failed refresh isn't tried again for :data:`REFRESH_RETRY_SEC`, so
  restarts don't each start a download.
* Under "never", a build that would need the network isn't started: with
  the base image here, it is tried with no network at all (``--network
  none``: Docker's cache must have every layer); else
  :class:`NeedsDownload` with a plain sentence.

Nothing here is triggered by a restart by itself: a start reuses the
recorded image unless one of the above applies.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from domovoi.friend_houses.tor_runtime import DockerFailed

log = logging.getLogger(__name__)

MAX_AGE_DAYS = 30
REFRESH_RETRY_SEC = 6 * 3600.0
#: The page's sentence when fast transfer can't have its helper at all.
NEEDS_DOWNLOAD = ("Fast transfer needs a one-time download that this house's internet setting doesn't "
                  "allow.")

_FROM = re.compile(r"^\s*FROM\s+(\S+)", re.M | re.I)
_LAST_REFRESH_TRY: dict[str, float] = {}


class NeedsDownload(DockerFailed):
    """The image isn't here and building it needs a download the internet
    setting doesn't allow (or that failed with no network)."""


def internet_allowed() -> bool:
    from domovoi import egress

    return egress.internet_allowed()


def base_ref(dockerfile: bytes) -> str | None:
    """The first ``FROM`` of a Dockerfile (its digest-pinned base)."""
    m = _FROM.search(dockerfile.decode("utf-8", "replace"))
    return m.group(1) if m else None


def refresh_due(created: datetime | None, now: datetime | None = None) -> bool:
    if created is None:
        return True
    return ((now or datetime.now(timezone.utc)) - created).days >= MAX_AGE_DAYS


async def _base_present(ref: str) -> bool:
    from domovoi.friend_houses.tor_runtime import _docker

    rc, _, _ = await _docker("image", "inspect", "-f", "{{.Id}}", ref, timeout=15.0)
    return rc == 0


def build_flags(*, refresh: bool, offline: bool) -> list[str]:
    """The ``docker build`` flags for a build of that kind."""
    if refresh:
        return ["--pull", "--no-cache"]
    return ["--network", "none"] if offline else []


async def build(what: str, run: Callable[..., Awaitable[str]], *, dockerfile: bytes,
                current: str | None = None, refresh: bool = False, sentence: str | None = None,
                now: float | None = None) -> str:
    """The image ID to use. ``run(refresh=..., offline=...)`` builds and
    returns the new ID (raising :class:`DockerFailed`). ``current``: the
    image that is right except for its age (``refresh``). ``what``: words
    for the log ("the fast-transfer helper")."""
    now = time.monotonic() if now is None else now
    if refresh and current:
        if not internet_allowed():
            log.info("%s: the image is due for its monthly refresh, which needs the internet; this house's "
                     "internet setting doesn't allow it, so the current image is kept", what)
            return current
        last = _LAST_REFRESH_TRY.get(what)
        if last is not None and now - last < REFRESH_RETRY_SEC:
            return current
        _LAST_REFRESH_TRY[what] = now
        try:
            image_id = await run(refresh=True, offline=False)
        except DockerFailed as e:
            log.warning("%s: the monthly refresh of its image failed (%s); the current image is kept and "
                        "the refresh is tried again later", what, str(e)[:200])
            return current
        _LAST_REFRESH_TRY.pop(what, None)
        return image_id
    if not internet_allowed():
        ref = base_ref(dockerfile)
        if ref is None or not await _base_present(ref):
            raise NeedsDownload(sentence or f"{what} needs a one-time download that this house's internet "
                                "setting doesn't allow")
        try:
            return await run(refresh=False, offline=True)
        except NeedsDownload:
            raise
        except DockerFailed:
            raise NeedsDownload(sentence or f"{what} needs a one-time download that this house's internet "
                                "setting doesn't allow") from None
    return await run(refresh=False, offline=False)


def reset() -> None:
    """Tests: forget the refresh tries."""
    _LAST_REFRESH_TRY.clear()


__all__: list[Any] = ["MAX_AGE_DAYS", "NEEDS_DOWNLOAD", "NeedsDownload", "build", "build_flags", "base_ref",
                      "refresh_due", "reset"]
