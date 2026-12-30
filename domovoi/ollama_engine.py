"""The AI engine (Ollama) the Models page shows, and its Update button.

Domovoi's own updates leave Ollama as it is (owner decision 2026-12-29). The
release installed here pins one it has checked (``docs/LINUX_HOST.md``);
when the running one is older, an admin's press of Update starts
``domovoi-ollama-upgrade.service`` (``scripts/linux/ollama-upgrade.sh``)
through one sudoers grant, the same way the About page starts an update.
Nothing from the request reaches it: the version and checksum are the ones
root's update wrote beside the script (``PIN_FILE``).

A Mac install's Ollama runs on the Mac: its side declares it can update it
and does so itself (``domovoi/ai_engine_host.py``).

Only an Ollama that Domovoi installed gets the button:
``scripts/linux/apply-update.sh`` (``reconcile_ollama_button``) holds to the
same signs, its unit, provision.sh's stamp and the
``DOMOVOI_MANAGE_OLLAMA_RELEASE`` opt-out.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import ai_engine_host, egress, model_place
from .config import settings
from .ollama_address import dialled

log = logging.getLogger(__name__)

PIN_DOC = Path(__file__).resolve().parents[1] / "docs" / "LINUX_HOST.md"
UNIT_FILE = Path("/etc/systemd/system/ollama.service")
STAMP_FILE = Path("/usr/local/lib/ollama/.domovoi-provision")
UPDATE_DEFAULTS = Path("/etc/default/domovoi-update")
#: "VERSION SHA ASSET ENVFILE", root's: what a press installs.
PIN_FILE = Path("/usr/local/lib/domovoi-ollama-upgrade/pin")
#: ollama-upgrade.sh's work folder (root's, readable): ``running`` (its
#: process number), ``state`` (the step), ``status`` (why the last try did
#: not work) and ``kit-ready`` ("version sha": a kit brought the file).
WORK_DIR = Path("/var/lib/domovoi-ollama-upgrade")
PROC_DIR = Path("/proc")
UPGRADE_UNIT = "domovoi-ollama-upgrade.service"

#: ``installs``: a newer checked one is here to install (the button).
READY = "ready"
#: It is being downloaded or switched now (``phase`` says which).
INSTALLING = "installing"
#: The last try did not work (``reason``); the button tries again.
FAILED = "failed"
#: It is a download and internet access is turned off (no kit brought it).
NEEDS_INTERNET = "needs-internet"
#: The button isn't set up yet: a Domovoi update or Restart puts it in.
NOT_READY = "not-ready"
#: The running one is newer than this release checked, and stays.
KEPT = "kept"
#: Domovoi did not install this Ollama, so it doesn't update it.
NOT_MANAGED = "not-managed"
#: Seen from inside a Mac's (or a container's) VM: not updated from here.
ELSEWHERE = "unknown"
#: How a VM or container names the computer it runs on.
VM_HOST_NAMES = ("host.lima.internal", "host.docker.internal")
#: The states in which the button works.
BUTTON = (READY, FAILED)

#: How long a press counts as under way on its own, before systemd and the
#: script's own marker say so.
_PRESS_GRACE_SEC = 30.0
_pressed_at = 0.0
_press_lock = asyncio.Lock()


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _lines(path: Path) -> list[str]:
    return (_read(path) or "").splitlines()


def _first(path: Path) -> str:
    return "".join(_lines(path)[:1]).strip()


def shipped() -> str | None:
    """The pinned Ollama version, or None when the document can't be read."""
    found = re.findall(r"^OLLAMA_VERSION=([0-9][0-9.]*)\r?$", _read(PIN_DOC) or "", re.M)
    return found[0] if len(found) == 1 else None


def managed() -> bool:
    """Whether the Ollama on this computer is one Domovoi installed (and may
    update when asked)."""
    if "ExecStart=/usr/local/bin/ollama serve" not in _lines(UNIT_FILE) or not _lines(STAMP_FILE):
        return False
    opted = [ln.split("=", 1)[1].strip(" \t\"'").lower() for ln in _lines(UPDATE_DEFAULTS)
             if ln.strip().startswith("DOMOVOI_MANAGE_OLLAMA_RELEASE=")]
    return not opted or opted[-1] not in ("0", "false", "no", "off")


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version.split("-")[0])[:3])


def running_upgrade() -> str | None:
    """The step the upgrade is at, or None when none is running."""
    pid = _first(WORK_DIR / "running")
    if not pid.isdigit():
        return None
    # The number alone may be another program's after a restart.
    try:
        if b"ollama-upgrade" not in (PROC_DIR / pid / "cmdline").read_bytes():
            return None
    except OSError:
        return None
    return _first(WORK_DIR / "state") or "downloading"


def _pin() -> list[str]:
    return _first(PIN_FILE).split()


def _file_on_hand() -> bool:
    """Whether an offline kit left the pinned release here."""
    pin = _pin()
    ready = _first(WORK_DIR / "kit-ready").split()
    return len(pin) >= 3 and ready == pin[:2] and (WORK_DIR / f"{pin[0]}-{pin[2]}.part").is_file()


def _systemctl() -> str | None:
    return None if sys.platform == "win32" else shutil.which("systemctl")


def _state(running: str) -> tuple[str, str | None]:
    """``(installs, reason)`` for Domovoi's own Ollama at ``running``, older
    than this release's. No subprocess: the dashboard's process can't run
    sudo (``NoNewPrivileges``), and root writes the pin only once the grant
    that starts the upgrade is in place (apply-update.sh)."""
    pin = _pin()
    if len(pin) < 3 or _numbers(pin[0]) <= _numbers(running):
        return NOT_READY, None
    said = _lines(WORK_DIR / "status")
    # A reason about another release says nothing about this one.
    reason = said[0].strip()[:200] if said and said[1:2] in ([], [""], [pin[0]]) else None
    if egress.policy() == "never" and not _file_on_hand():
        return NEEDS_INTERNET, reason
    return (FAILED, reason) if reason else (READY, None)


def describe(running: str | None) -> dict[str, Any]:
    """``{"ships", "remote", "installs", "phase", "reason", "on_hand",
    "host_side"}`` for
    the running ``version`` (None: not known). Never raises; blocking (files,
    an address lookup)."""
    ships = shipped()
    try:
        host = (urlsplit(dialled(settings.ollama_url)).hostname or "").lower()
        remote = not model_place.this_computer(host)
    except ValueError:
        host, remote = "", True
    installs = phase = reason = None
    on_hand = False
    engine = ai_engine_host.host_engine()
    if engine is not None and host in VM_HOST_NAMES:
        # The host side's Ollama, and the version its package pins.
        ships = engine["version"]
        installs, phase, reason = _host_state(running, ships)
    elif not remote and host not in VM_HOST_NAMES and (phase := running_upgrade()) is not None:
        installs = INSTALLING
        ships = (_pin() or [ships])[0]
    elif ships and running and not remote and _numbers(running) != _numbers(ships):
        if host in VM_HOST_NAMES:
            installs = ELSEWHERE
        elif not managed():
            installs = NOT_MANAGED
        elif _numbers(running) > _numbers(ships):
            installs = KEPT
        else:
            installs, reason = _state(running)
            on_hand = installs in BUTTON and _file_on_hand()
            # What the button installs, which a pull can have left behind.
            if installs != NOT_READY:
                ships = _pin()[0]
    return {"ships": ships, "remote": remote, "installs": installs, "phase": phase, "reason": reason,
            "on_hand": on_hand, "host_side": engine is not None and host in VM_HOST_NAMES}


def _host_state(running: str | None, ships: str) -> tuple[str | None, str | None, str | None]:
    """``(installs, phase, reason)`` for an Ollama the host side updates."""
    now = ai_engine_host.current()
    if now is not None and now[0] == INSTALLING:
        return INSTALLING, now[1], None
    if not running:
        # Ollama isn't answering (a failed switch can leave it so): the
        # reason is the one thing worth saying.
        if now is None:
            return None, None, None
        # A failed outcome is a button state: under "never" no press may download.
        return (NEEDS_INTERNET if egress.policy() == "never" else FAILED), None, now[1]
    if _numbers(running) == _numbers(ships):
        return None, None, None
    if _numbers(running) > _numbers(ships):
        return KEPT, None, None
    if egress.policy() == "never":
        return NEEDS_INTERNET, None, None
    return (FAILED, None, now[1]) if now is not None else (READY, None, None)


def pending() -> str | None:
    """The ``installs`` word for an upgrade that is waiting here (by
    provision.sh's stamp, for words that have no running version), else
    None."""
    stamp = _first(STAMP_FILE).split(" ")[0]
    if not managed() or not stamp:
        return None
    if running_upgrade() is not None:
        return INSTALLING
    ships = shipped()
    if not ships or _numbers(stamp) >= _numbers(ships):
        return None
    return _state(stamp)[0]


def kit_is_newer(version: str) -> bool:
    """Whether an offline kit's Ollama ``version`` is one worth bringing:
    Domovoi's own here, and older."""
    stamp = _first(STAMP_FILE).split(" ")[0]
    return managed() and bool(stamp) and _numbers(version) > _numbers(stamp)


def _start_unit() -> tuple[bool, str | None]:
    systemctl, sudo = _systemctl(), shutil.which("sudo")
    if systemctl is None or sudo is None:
        return False, "This server can't start the update."
    try:
        # The whole command is fixed: what to install is root's own file.
        proc = subprocess.run([sudo, "-n", systemctl, "--no-block", "start", UPGRADE_UNIT],
                              capture_output=True, text=True, timeout=10.0, check=False,
                              stdin=subprocess.DEVNULL, env=os.environ.copy())
    except (OSError, subprocess.TimeoutExpired) as e:
        log.error("AI engine update: could not start %s: %s", UPGRADE_UNIT, e)
        return False, "The update could not be started."
    if proc.returncode != 0:
        log.error("AI engine update: start refused (rc=%s): %s", proc.returncode, (proc.stderr or "").strip())
        return False, "The update could not be started."
    return True, None


async def start(running: str | None, domovoi_updating: bool) -> dict[str, Any]:
    """An admin's press: ``{"ok", "error", "in_progress"}``. One at a time;
    never beside a Domovoi update; only in a state that offers the button."""
    global _pressed_at
    async with _press_lock:
        host_now = ai_engine_host.current()
        if (time.monotonic() - _pressed_at < _PRESS_GRACE_SEC or running_upgrade() is not None
                or (host_now is not None and host_now[0] == INSTALLING)):
            return {"ok": False, "error": "The AI engine is already being updated.", "in_progress": True}
        if domovoi_updating:
            return {"ok": False, "error": "Domovoi is updating or restarting. Try again when it has finished.",
                    "in_progress": False}
        state = await asyncio.to_thread(describe, running)
        if state["installs"] not in BUTTON:
            return {"ok": False, "error": "There is no AI engine update to install from here.", "in_progress": False}
        # The same rule describe used: a host side's Ollama is a VM's host.
        if state["host_side"]:
            await asyncio.to_thread(ai_engine_host.new_request)
            ok, why = True, None
        else:
            ok, why = await asyncio.to_thread(_start_unit)
        if ok:
            _pressed_at = time.monotonic()
        return {"ok": ok, "error": why, "in_progress": False}
