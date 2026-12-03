"""Where a backup may go (and be read from): a folder or another drive the
admin picks.

:func:`check_folder` is the one gate every route goes through: an
absolute path to an existing folder this server can write (or read, for a
restore), resolved through links, never inside ``~/.domovoi`` (it would
back itself up and be replaced by a restore), never a system folder.
:func:`places` suggests folders: removable drives (``/media``,
``/run/media``, ``/mnt`` mounts, and what psutil marks removable) and a
folder in the server's home. The whole feature is admin-only (the
security tier at the routes), which is the existing rule for removable
drives.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from . import contents as c

#: Folders a backup never goes into or comes from.
_SYSTEM = ("/proc", "/sys", "/dev", "/etc", "/usr", "/bin", "/sbin", "/boot", "/lib", "/lib64",
           "/var/lib/docker", "/var/lib/postgresql", "/snap")
#: A free-space margin on top of the estimate.
MARGIN_BYTES = 256 * 1024 * 1024
MARGIN_FRACTION = 0.02


class Refused(ValueError):
    """A request refused with one plain reason, before anything started."""


def check_folder(value: object, *, write: bool = True) -> Path:
    if not isinstance(value, str) or not value.strip() or len(value) > 1024 or "\x00" in value:
        raise Refused("choose a folder")
    p = Path(value.strip())
    if not p.is_absolute():
        raise Refused("give the folder's full path")
    try:
        real = Path(os.path.realpath(p))
    except OSError:
        raise Refused("that folder can't be opened") from None
    if not real.is_dir():
        raise Refused("that folder doesn't exist (is the drive plugged in?)")
    r = os.path.normcase(str(real))
    if sys.platform != "win32":
        if r == "/" or any(c.within(r, s) for s in _SYSTEM) or (c.within(r, "/run") and not c.within(r, "/run/media")):
            raise Refused("that is a system folder: choose a folder or drive of your own")
    home = os.path.normcase(os.path.realpath(c.home_dir()))
    if c.within(r, home):
        raise Refused("that folder is inside Domovoi's own settings folder: choose another")
    if write and not os.access(real, os.W_OK | os.X_OK):
        raise Refused("Domovoi can't write in that folder")
    if not write and not os.access(real, os.R_OK | os.X_OK):
        raise Refused("Domovoi can't read that folder")
    return real


def free_bytes(folder: Path) -> int | None:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None


def needed_bytes(estimate: int) -> int:
    return int(estimate * (1 + MARGIN_FRACTION)) + MARGIN_BYTES


def label_for(folder: Path) -> str:
    """The folder as the page shows it (its full path; a drive's mount
    point already names the drive)."""
    return str(folder)[:300]


def _mounts() -> list[str]:
    out = []
    try:
        import psutil

        for part in psutil.disk_partitions(all=False):
            mp = part.mountpoint
            if "removable" in (part.opts or "") or mp.startswith(("/media/", "/run/media/", "/mnt/")):
                out.append(mp)
    except Exception:  # noqa: BLE001 - suggestions only
        pass
    return out


def places() -> list[dict[str, Any]]:
    """Suggested folders, each {path, label, kind, free}."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for mp in _mounts():
        if mp in seen:
            continue
        seen.add(mp)
        try:
            check_folder(mp)
        except Refused:
            continue
        out.append({"path": mp, "label": label_for(Path(mp)), "kind": "drive", "free": free_bytes(Path(mp))})
    home_folder = Path.home() / "Domovoi backups"
    out.append({"path": str(home_folder), "label": "This server (same disk: copy the file somewhere else too)",
                "kind": "server", "free": free_bytes(Path.home()), "make": not home_folder.exists()})
    return out
