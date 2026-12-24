"""Off switches work when domovoi/.env can't be written.

A settings save normally applies nothing unless ``.env`` took it. The one
exception is a change toward off, safer or quieter (:func:`is_off`): it
applies at once, is **held** for this run, and the admin is told it was not
saved. The core tries to save it again every :data:`RETRY_SEC`. A restart
before that succeeds reads ``.env``, so the saved value comes back.

A failed write never turns anything on: only the values below qualify.

Three settings are read from ``.env`` itself, some of it by the web process
(the internet answer: :mod:`domovoi.egress`; AI features:
:mod:`domovoi.ai_features`; "always allow internet":
:mod:`domovoi.live_env`). Those readers ask :func:`held` first. The web
process learns the held values from the core's snapshot (:func:`replace`).

Stdlib only at import time.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping

log = logging.getLogger(__name__)

#: On/off settings and the value that is the off (or quieter) one. Only
#: settings a save applies live: a restart-tier one changes nothing until a
#: restart reads ``.env`` anyway.
SAFE_BOOL: dict[str, bool] = {
    "ai_features": False,
    "announce_chime_enabled": False,
    "calls_away_enabled": False,
    "dropin_enabled": False,
    "friend_houses_enabled": False,
    "guest_queue_editing": False,
    "library_cover_art_enabled": False,
    "lookup_always_allow": False,
    "lyrics_lrclib_enabled": False,
    "lyrics_search_enabled": False,
    "lyrics_write_lrc": False,
    "music_alias_fetch_enabled": False,
    "music_choice_enabled": False,
    "music_match_enabled": False,
    "music_popularity_enabled": False,
    "music_similar_artists_enabled": False,
    "news_auto_fetch": False,
    "ollama_cold_start_notice": False,
    "quiet_hours_enabled": True,  # quiet hours ON is the quieter one
    "room_calibration_auto": False,
    "satellite_adoption_enabled": False,
    "update_auto_check": False,
    "usb_stick_wifi": False,
    "wake_word_trainer_enabled": False,
}
#: Choices from the most open to the strictest: only a move to the right.
SAFER_ORDER: dict[str, tuple[str, ...]] = {
    "dropin_accept_mode": ("auto", "confirm", "ring"),
    "home_problems_visibility": ("everyone", "summary", "admins"),
}
# The internet answer: only "never" is an off. "sometimes" is not.
_INTERNET = "internet_access"

RETRY_SEC = 30.0

# name -> the value this run holds that .env doesn't have.
_HELD: dict[str, Any] = {}
_retry_task: "asyncio.Task[None] | None" = None


def _safe(name: str, value: object) -> bool:
    """Whether ``value`` is an off, safer or quieter value of ``name``."""
    if name in SAFE_BOOL:
        return value is SAFE_BOOL[name]
    if name == _INTERNET:
        return value == "never"
    return value in SAFER_ORDER.get(name, ())[1:]


def is_off(name: str, old: object, new: object) -> bool:
    """Whether changing ``name`` from ``old`` (live now) to ``new`` only
    turns something off or makes the house safer or quieter. Asking again
    for a value already held counts too."""
    if name in _HELD and _HELD[name] == new:
        return True
    if not _safe(name, new) or old == new:
        return False
    order = SAFER_ORDER.get(name)
    if order:
        return old in order and order.index(str(new)) > order.index(str(old))
    return True


def words(name: str, value: object) -> str:
    """What the admin reads for a change that is live but not saved."""
    if name == _INTERNET:
        now, then = "The internet is off now", "it comes back on"
    elif SAFE_BOOL.get(name) is False:
        now, then = "Off now", "it comes back on"
    elif SAFE_BOOL.get(name) is True:
        now, then = "On now", "it turns off again"
    else:
        now, then = "Changed now", "the old choice comes back"
    return (f"{now}, but it couldn't be saved. Domovoi keeps trying; unless the disk problem "
            f"is fixed, {then} at the next restart.")


def held(name: str, default: Any = None) -> Any:
    """The unsaved off value of ``name``, else ``default``."""
    return _HELD.get(name, default)


def held_all() -> dict[str, Any]:
    return dict(_HELD)


def hold(name: str, value: object) -> None:
    if _safe(name, value):
        _HELD[name] = value


def release(names: Any) -> None:
    """``names`` were saved (or decided anew): nothing is held for them."""
    for name in list(names):
        _HELD.pop(name, None)


def replace(values: object) -> None:
    """The web process: hold what the core's snapshot says it holds. Only
    off values are taken."""
    _HELD.clear()
    if isinstance(values, Mapping):
        for name, value in values.items():
            hold(str(name), value)


def note_answer(changes: Mapping[str, Any], answer: object) -> None:
    """The web process, straight after it forwarded a save: hold or let go
    as the core's ``answer`` says, without waiting for the next snapshot."""
    if not isinstance(answer, Mapping):
        return
    unsaved = answer.get("off_unsaved") or []
    saved = [*(answer.get("applied") or []), *(answer.get("followed") or [])]
    release(name for name in saved if name not in unsaved)
    for name in unsaved:
        if name in SAFE_BOOL:
            hold(name, SAFE_BOOL[name])
        else:
            hold(name, "never" if name == _INTERNET else changes.get(name))


def save_held(settings: Any) -> bool:
    """One try at writing the held values. True when nothing is left to
    save. A setting changed since it was held is dropped, never written
    back over the newer value."""
    from domovoi import config_env_writer

    for name, value in held_all().items():
        if getattr(settings, name, None) != value:
            release([name])
    if not _HELD:
        return True
    try:
        config_env_writer.write_env_values(held_all())
    except Exception as e:  # noqa: BLE001 - tried again later
        log.debug("settings: still not saved: %s", e)
        return False
    log.info("settings: saved now: %s", ", ".join(sorted(_HELD)))
    _HELD.clear()
    return True


async def _retry(lock: asyncio.Lock, settings: Any) -> None:
    while _HELD:
        await asyncio.sleep(RETRY_SEC)
        async with lock:
            save_held(settings)


def schedule_retry(lock: asyncio.Lock, settings: Any) -> None:
    """Keep trying to save the held values, under the config lock."""
    global _retry_task
    if not _HELD or (_retry_task is not None and not _retry_task.done()
                     and _retry_task.get_loop() is asyncio.get_running_loop()):
        return
    _retry_task = asyncio.get_running_loop().create_task(
        _retry(lock, settings), name="settings-save-retry")
