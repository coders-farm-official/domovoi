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
* **Due for its monthly refresh** (:data:`MAX_AGE_DAYS` since the last
  refresh, the image otherwise right): rebuilt WITH ``--pull --no-cache``,
  so apt runs again and Debian's security updates land (audit R6 FH-13).
  Only when the internet answer allows it; under "never", or when the
  download fails, the current image is KEPT and the house says so in its
  log, once: a refresh that couldn't download never leaves the house
  without the program. A failed refresh isn't tried again for
  :data:`REFRESH_RETRY_SEC`, remembered in a small file in the core's
  config folder (:data:`STATE_NAME`), so a core restart doesn't retry at
  once.
* **The refresh's age** is its own label, :data:`REFRESHED_LABEL`, set by a
  refresh and carried over by a cached build (from the image it replaces,
  else the file), never the new image's Created time: a cached build after
  an input change can bring back an old apt layer, and the refresh would
  come too early, or, with the Created time new, too late. A replaced image
  with neither a label nor a record (built before 1.6.0) carries ITS
  Created time; "now" is only for a first build with nothing before it
  (Testing r24: stamped "now", its first refresh could come 30 days late).

Under "never" these images don't run (Friend Houses goes dark), so a build
there is refused with a log line only, never a page sentence. A restart
never rebuilds by itself.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from domovoi.friend_houses.tor_runtime import DockerFailed

log = logging.getLogger(__name__)

MAX_AGE_DAYS = 30
REFRESH_RETRY_SEC = 6 * 3600.0
#: The image label with the time of its last refresh (ISO 8601, UTC).
REFRESHED_LABEL = "org.domovoi.refreshed-at"
#: In the core's config folder: per image, the last refresh and the last
#: failed one. Small, rewritten whole; unreadable counts as empty.
STATE_NAME = "image-refresh.json"

_HOLD_LOGGED: set[tuple[str, Any]] = set()


def internet_allowed() -> bool:
    from domovoi import egress

    return egress.internet_allowed()


def _state_path() -> Path:
    from domovoi.admin_auth import CONFIG_DIR

    return Path(CONFIG_DIR) / STATE_NAME


def _load() -> dict[str, dict[str, Any]]:
    try:
        doc = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _save(doc: dict[str, dict[str, Any]]) -> None:
    path = _state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        log.warning("the image refresh record couldn't be written (%s)", type(e).__name__)


def _record(what: str, **fields: Any) -> None:
    doc = _load()
    entry = doc.get(what) if isinstance(doc.get(what), dict) else {}
    for k, v in fields.items():
        if v is None:
            entry.pop(k, None)
        else:
            entry[k] = v
    doc[what] = entry
    _save(doc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else t.replace(tzinfo=timezone.utc)


def refreshed_at(label: Any, created: datetime | None) -> datetime | None:
    """When an image was last refreshed: its label, else (an image from
    before the label) its Created time."""
    return parse_time(label) or created


def refresh_due(last: datetime | None, now: datetime | None = None) -> bool:
    if last is None:
        return True
    return ((now or datetime.now(timezone.utc)) - last).days >= MAX_AGE_DAYS


def age_days(last: datetime | None, now: datetime | None = None) -> int | None:
    return None if last is None else ((now or datetime.now(timezone.utc)) - last).days


def build_flags(*, refresh: bool) -> list[str]:
    """The ``docker build`` flags for a build of that kind."""
    return ["--pull", "--no-cache"] if refresh else []


def label_args(stamp: str) -> list[str]:
    return ["--label", f"{REFRESHED_LABEL}={stamp}"]


def carried(what: str, previous: Any, previous_created: datetime | None = None) -> str:
    """The refresh time a cached build carries: the replaced image's label,
    else the recorded last refresh, else the replaced image's Created time
    (an image from before the label), else now (a first build)."""
    for value in (previous, _load().get(what, {}).get("refreshed_at")):
        t = parse_time(value)
        if t is not None:
            return _iso(t)
    if isinstance(previous_created, datetime):
        t = previous_created if previous_created.tzinfo is not None else previous_created.replace(tzinfo=timezone.utc)
        return _iso(t)
    return _iso(datetime.now(timezone.utc))


def _hold(what: str, key: Any, message: str, *args: Any) -> None:
    """A refresh that waits: said once per reason (then at debug)."""
    if (what, key) in _HOLD_LOGGED:
        log.debug(message, *args)
        return
    _HOLD_LOGGED.add((what, key))
    log.info(message, *args)


async def build(what: str, run: Callable[..., Awaitable[str]], *, current: str | None = None,
                refresh: bool = False, last_refresh: datetime | None = None, previous_label: Any = None,
                previous_created: datetime | None = None, now: datetime | None = None) -> str:
    """The image ID to use. ``run(refresh=..., refreshed_at=...)`` builds
    (with that :data:`REFRESHED_LABEL`) and returns the new ID, raising
    :class:`DockerFailed`. ``current``: the image that is right except that
    its refresh is due (``last_refresh``: when it last was). Otherwise a
    cached build carrying ``previous_label`` (the replaced image's label;
    ``previous_created``: its Created time, see :func:`carried`).
    ``what``: words for the log."""
    now = now or datetime.now(timezone.utc)
    if refresh and current:
        days = age_days(last_refresh, now)
        if not internet_allowed():
            _hold(what, "never", "%s: the image is %s days old; its refresh needs the internet, which this "
                  "house's internet setting doesn't allow, so the current image is kept", what, days)
            return current
        failed = parse_time(_load().get(what, {}).get("failed_at"))
        if failed is not None and (now - failed).total_seconds() < REFRESH_RETRY_SEC:
            _hold(what, _iso(failed), "%s: the image is %s days old; the last refresh failed at %s, next try "
                  "after %s", what, days, _iso(failed), _iso(failed + timedelta(seconds=REFRESH_RETRY_SEC)))
            return current
        log.info("refreshing %s: it is %s days old (the monthly refresh: Debian's updates)", what, days)
        stamp = _iso(now)
        try:
            image_id = await run(refresh=True, refreshed_at=stamp)
        except DockerFailed as e:
            _record(what, failed_at=_iso(now))
            log.warning("%s: the monthly refresh of its image failed (%s); the current image is kept and "
                        "the refresh is tried again after %s", what, str(e)[:200],
                        _iso(now + timedelta(seconds=REFRESH_RETRY_SEC)))
            return current
        _record(what, refreshed_at=stamp, failed_at=None)
        return image_id
    if not internet_allowed():
        # Friend Houses doesn't run under "never"; a build here would download.
        raise DockerFailed(f"building {what} needs the internet, which this house's setting doesn't allow")
    return await run(refresh=False, refreshed_at=carried(what, previous_label, previous_created))


def reset() -> None:
    """Tests: forget the once-only log lines."""
    _HOLD_LOGGED.clear()


__all__: list[Any] = ["MAX_AGE_DAYS", "REFRESHED_LABEL", "build", "build_flags", "carried", "label_args",
                      "refresh_due", "refreshed_at", "reset"]
