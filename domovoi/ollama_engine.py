"""What Settings says about the AI engine beside its version: the Ollama
release this Domovoi ships (the pin in ``docs/LINUX_HOST.md``), whether the
house talks to an Ollama on another computer, and, when the running one
differs from the pin, what becomes of it.

Only an Ollama that Domovoi installed is ever said to be installed by an
update: ``scripts/linux/apply-update.sh`` (``reconcile_ollama_release``)
holds to the same three signs, its unit, provision.sh's stamp and the
``DOMOVOI_MANAGE_OLLAMA_RELEASE`` opt-out.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import egress, model_place
from .config import settings
from .ollama_address import dialled

PIN_DOC = Path(__file__).resolve().parents[1] / "docs" / "LINUX_HOST.md"
UNIT_FILE = Path("/etc/systemd/system/ollama.service")
STAMP_FILE = Path("/usr/local/lib/ollama/.domovoi-provision")
UPDATE_DEFAULTS = Path("/etc/default/domovoi-update")

#: ``installs``: an update or Restart puts the pinned release in.
NEXT_UPDATE = "next-update"
#: The same, but it is a download and internet access is turned off.
NEEDS_INTERNET = "needs-internet"
#: The running one is newer than the pin, and stays.
KEPT = "kept"
#: Domovoi did not install this Ollama, so no update of it changes it.
NOT_MANAGED = "not-managed"
#: It can't be told from here who updates it.
UNKNOWN = "unknown"
#: How a VM or container names the computer it runs on.
VM_HOST_NAMES = ("host.lima.internal", "host.docker.internal")


def shipped() -> str | None:
    """The pinned Ollama version, or None when the document can't be read."""
    try:
        found = re.findall(r"^OLLAMA_VERSION=([0-9][0-9.]*)\r?$", PIN_DOC.read_text(encoding="utf-8"), re.M)
    except (OSError, UnicodeDecodeError):
        return None
    return found[0] if len(found) == 1 else None


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def managed() -> bool:
    """Whether the Ollama on this computer is one an update of Domovoi
    changes."""
    if "ExecStart=/usr/local/bin/ollama serve" not in _lines(UNIT_FILE) or not _lines(STAMP_FILE):
        return False
    opted = [ln.split("=", 1)[1].strip(" \t\"'").lower() for ln in _lines(UPDATE_DEFAULTS)
             if ln.strip().startswith("DOMOVOI_MANAGE_OLLAMA_RELEASE=")]
    return not opted or opted[-1] not in ("0", "false", "no", "off")


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version.split("-")[0])[:3])


def kit_is_newer(version: str) -> bool:
    """Whether an offline kit's Ollama ``version`` is one an update here
    would install: Domovoi's own, and newer than the one installed."""
    stamp = _lines(STAMP_FILE)
    return managed() and bool(stamp) and _numbers(version) > _numbers(stamp[0].split(" ")[0])


def describe(running: str | None) -> dict[str, Any]:
    """``{"ships", "remote", "installs"}`` for the running ``version``
    (None: not known). Never raises; blocking (files, an address lookup)."""
    ships = shipped()
    try:
        host = (urlsplit(dialled(settings.ollama_url)).hostname or "").lower()
        remote = not model_place.this_computer(host)
    except ValueError:
        host, remote = "", True
    installs = None
    if ships and running and not remote and _numbers(running) != _numbers(ships):
        if host in VM_HOST_NAMES:
            # A Mac's Ollama seen from inside its VM: Domovoi's own (the Mac
            # part of an update changes it) or one the Mac already had.
            installs = UNKNOWN
        elif not managed():
            installs = NOT_MANAGED
        elif _numbers(running) > _numbers(ships):
            installs = KEPT
        else:
            installs = NEEDS_INTERNET if egress.policy() == "never" else NEXT_UPDATE
    return {"ships": ships, "remote": remote, "installs": installs}
