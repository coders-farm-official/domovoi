"""Whole-house backup and move (1.6.0, plan item 5).

One archive holds the database, ``~/.domovoi`` (secret-box key, house
identity, voice and plugin data, installed plugins), the dashboard
settings and, unless left out, the media folders; it can be sealed with a
password. Restoring it on a fresh install moves the house to a new PC.
Admin-only (routes.py). Pieces: contents (what goes in), archive (the
file), crypto (the optional password), pg (the database), places (where
it goes), jobs (back up, check, restore).

:func:`last_backup` and :func:`house_check_status` are what "Is my house
OK?" (domovoi/house_check.py) reads; :func:`register` plugs it in.
"""

from __future__ import annotations

import time
from typing import Any

from .jobs import last_backup

#: A backup older than this is worth mentioning.
STALE_DAYS = 30


async def house_check_status() -> dict[str, Any] | None:
    """The backup line of "Is my house OK?": never backed up (info), the
    last one failed (warn), older than :data:`STALE_DAYS` (warn), or when.
    None only when the record can't be read (the check then says "not set
    up")."""
    from domovoi import house_check as hc

    try:
        lb = await last_backup()
    except Exception:  # noqa: BLE001 - no table yet, no database
        return None
    if lb is None:
        return {"tone": hc.INFO, "text": "no backup yet",
                "say": "There's no backup of the house yet. An admin can make one in Settings, under Backup and move."}
    at = hc._parse_iso(lb["at"])
    ago = max(0.0, time.time() - at) if at else 0.0
    when = hc._when(ago)
    if not lb["ok"]:
        return {"tone": hc.WARN, "text": f"the last backup failed ({when})",
                "say": "The last backup didn't finish. An admin can try again in Settings, under Backup and move.",
                "problem": "the last backup didn't finish", "at": lb["at"]}
    days = int(ago // 86400)
    if days > STALE_DAYS:
        return {"tone": hc.WARN, "text": f"last backup {when}",
                "say": f"The last backup was {when}.",
                "problem": f"the last backup is {hc.number_word(days)} days old", "at": lb["at"]}
    return {"tone": hc.OK, "text": f"last backup {when}", "say": f"The last backup was made {when}.",
            "at": lb["at"]}


def register() -> None:
    """Plug the backup line into "Is my house OK?"."""
    from domovoi import house_check

    house_check.set_backup_source(house_check_status)


__all__ = ["STALE_DAYS", "house_check_status", "last_backup", "register"]
