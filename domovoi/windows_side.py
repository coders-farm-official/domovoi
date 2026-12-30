"""The Windows side of a Windows install, as the Linux side sees it, and the
one "Update Domovoi" across both (design note WINDOWS-ONE-UPDATE-2026-10-22;
docs/WINDOWS_HOST.md, "Updates and the release channel").

A Windows install is two halves. The Linux side (this checkout, inside the
WSL distro) updates as on any Linux server: Settings > About & updates
pulls, and the update unit applies, as root. The Windows side (DomovoiHost,
the tray icon, the satellite Setup this server hands out) changes only when
a newer ``DomovoiSetup.exe`` repairs the install. This module joins them:

* **What runs there.** DomovoiHost writes ``/var/lib/domovoi-windows/side.json``
  as root (``windows/common/WindowsSide.cs``): its version and build commit,
  and how the last Setup's bring-up went (``setup``: ``ok``, or ``failed``
  with provision.sh's step and error, for the card). It writes it before
  and after every bring-up attempt, whatever the result, and again whenever
  what it last wrote isn't its own build's report (2026-11-16: a failed
  provisioning left the file at 1.2.0 under 1.2.1 programs, and the tray
  downloaded and refused the 1.2.1 Setup on every "Update Domovoi").
  :func:`read_side` believes the file only while root owns it and its
  folder and nobody else can write either, so the service user, the core,
  the dashboard and the plugins can't fake it. No file: a Linux-only
  install, with no Windows rows and no Windows step.
* **Which report is authoritative.** side.json, always. The tray also says
  its version on every poll (``?tray=``, :func:`note_tray`), but any
  process on the PC can send that over loopback: believed, a higher one
  would hide a needed Windows step (an update skipped), and a lower one
  would ask for a step that isn't needed. So the tray's word is shown on
  the card and never decides ``step_needed``. A side.json that lags behind
  the programs is the tray's to see through: it compares the target with
  its own build (``Updater.cs`` WindowsStep.AlreadyCurrent), answers "the
  Windows side is current" without a download, and still runs the Linux
  part; it can't be talked into a downgrade, since a Setup that isn't newer
  than the tray itself is never run (``SetupCheck``).
* **What the Linux side expects.** The newest release tag the RUNNING code
  includes (:func:`target_release`; on ``stable`` without ``-rc`` tags): the
  Windows side updates on releases only. On ``main`` the Linux side follows
  every commit while the Windows side follows the latest release.
* **The step.** Needed when that release is newer than the Windows side,
  internet access isn't ``never`` (the Setup comes from the release on
  GitHub, an admin-started download like the pull) and the tray hasn't said
  that release has no signed Setup. An admin asks for it from the dashboard
  (:func:`make_request`); the tray on the PC polls :func:`tray_state` over
  loopback (``GET /v1/windows/update``), runs it behind one UAC prompt, and
  reports with :func:`record_result` (``POST /v1/windows/update/result``).
  The tray's poll is also how the card knows a tray is there at all
  (:func:`note_tray`, memory only).
* **The tray's own "Update Domovoi".** It has no admin password, so its
  Linux part is authorised by the UAC prompt instead: the elevated helper
  leaves a request in ``C:\\ProgramData\\Domovoi\\host\\in`` (administrators
  only), and DomovoiHost runs ``python -m domovoi.windows_side linux-update``
  here as the service user: :func:`linux_update`, the dashboard's own steps
  in its order.

**A Mac install** (the macOS installer runs this Linux side in a Lima VM;
mac-installer PLAN 4.8, 4.12) has a host side too: the root helper on the
Mac writes ``/var/lib/domovoi-mac/side.json`` inside the VM, the same
fields plus ``"kind": "mac"``. :func:`read_host_side` reads either file
(the Windows one first, so a Windows install reads exactly as before) and
says which kind it is; the Version card names the row "Mac side". The Mac
side changes only from a release's signed ``DomovoiSetup-mac.pkg``.

* A Mac side that says ``"updates": 1`` in its file has the updater
  (``mac/Sources/DomovoiMacKit/MacUpdate.swift``): the same step as on
  Windows, the same request, claim and result, through its own loopback
  routes (``/v1/mac/update``, :func:`agent_state` ``"mac"``). The Domovoi
  app on the Mac polls them, downloads the release's package, its manifest
  and both signatures, checks them against the release key the install
  pinned, and the root helper checks its own copy again and installs it
  behind one administrator prompt.
* One without it (an install from before the updater) gets no step: when
  the release the Linux side includes is newer, ``why_not`` is
  ``mac_by_hand`` and the card says that, when that release includes
  ``DomovoiSetup-mac.pkg``, it is opened on the Mac. The core knows release
  tags (``git describe``), not what a release carries, so the card never
  says to download it.

The Windows tray's routes stay the Windows tray's (a Mac side is no Windows
side to them), and the Mac's routes answer only on a Mac. The state files
below are shared (an install has one host side): the folder keeps its
Windows name.

The contract for ``/var/lib/domovoi-mac`` (docs/LINUX_HOST.md, "ARM and
VMs"): the folder is ``root:root`` ``0755`` and ``side.json`` and
``lan.json`` are root's and not writable by group or others, else
:func:`_read_side_doc` (and ``lan_address``) ignore the file with a
warning, and the core falls back silently (no Mac side on the card, the
VM's own address for satellites). Anyone in the ``docker`` group can get
around that (a container can write the folder as root); the container
guard is the backstop.

Files (the core's home, ``~/.domovoi/windows_update``; both processes run as
the service user): ``request.json`` (the admin's request; a second press
while one waits joins it), ``seen.json`` (when a tray first said it
noticed that request, for the card's words), ``claim-<id>.json`` (the one tray that took it:
the hash of its token, made with O_EXCL so two signed-in accounts can't
both run it), ``result.json`` (the tray's last outcome), ``unsigned.json``
(releases the claiming tray found no signed Setup for), ``tray.json`` (when
a tray last polled, so a core restart doesn't forget it) and
``core-boot.json`` (the commit the core runs, for the tray's Linux part's
rollback baseline).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any

log = logging.getLogger(__name__)

SIDE_FILE = "/var/lib/domovoi-windows/side.json"
#: Where another host's side reports itself (a Mac's; "kind" names it).
HOST_SIDE_FILE = "/var/lib/domovoi-mac/side.json"
#: The kinds the host-side file may name. Windows keeps its own file.
HOST_KINDS = ("mac",)
_SIDE_MAX_BYTES = 4096
_STATE_MAX_BYTES = 64 * 1024

#: The tray's outcomes (windows/tray/Updater.cs Outcome); the Mac app's are
#: the same words (mac/Sources/DomovoiMacKit/MacUpdate.swift MacOutcome).
OUTCOMES = (
    "ok", "nothing_new", "declined", "download_failed", "no_signed_setup", "bad_signature",
    "not_newer", "no_key", "repair_failed", "linux_failed", "internet_off", "not_installed", "failed",
)

#: How recently the tray must have polled to count as running (it polls
#: every 30 s).
TRAY_FRESH_SEC = 120

_VERSION_RE = re.compile(r"^v?([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})(?:-([0-9A-Za-z.]{1,40}))?(?:\+[0-9A-Za-z.]*)?\Z")
_TAG_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.]{1,40})?\Z")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}\Z")
# provision.sh's step ids (windows/common/Provision.cs ProvisionLine.StepId).
_STEP_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}\Z")
_AT_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
_ID_RE = re.compile(r"^[0-9a-f]{16}\Z")
# A Windows path the tray names for a log: a drive, then no control or
# reserved characters.
_LOG_RE = re.compile(r'^[A-Za-z]:\\[^<>"|?*\x00-\x1f]{1,250}\Z')
# A log the Mac helper names: in Domovoi's own root-only folders.
_MAC_LOG_RE = re.compile(r'^/Library/(?:Logs|Application Support)/Domovoi/[^\x00-\x1f]{1,200}\Z')

# Seconds since the epoch; module attributes so the tests can move them.
_now = time.time
_TRAY: dict[str, Any] = {}


# ─── versions ───────────────────────────────────────────────────────────


def valid_version(v: object) -> bool:
    return isinstance(v, str) and bool(_VERSION_RE.match(v))


def _ident(a: str, b: str) -> int:
    ma, mb = re.match(r"^([A-Za-z]*)([0-9]*)\Z", a), re.match(r"^([A-Za-z]*)([0-9]*)\Z", b)
    if ma and mb:
        if ma.group(1) != mb.group(1):
            return -1 if ma.group(1) < mb.group(1) else 1
        na, nb = ma.group(2), mb.group(2)
        if not na or not nb:
            return (len(na) > len(nb)) - (len(na) < len(nb))
        return (int(na) > int(nb)) - (int(na) < int(nb))
    return (a > b) - (a < b)


def compare_versions(a: str, b: str) -> int:
    """<0, 0, >0 the way SemVer orders releases: 1.0.0-rc2 < 1.0.0-rc10 <
    1.0.0 < 1.0.1 (``windows/common/ReleaseSignature.cs`` ReleaseVersion,
    the same rules). Raises ValueError for something that isn't one."""
    x, y = _VERSION_RE.match(a or ""), _VERSION_RE.match(b or "")
    if not x or not y:
        raise ValueError(f"not a version: {a if not x else b}")
    for i in (1, 2, 3):
        c = (int(x.group(i)) > int(y.group(i))) - (int(x.group(i)) < int(y.group(i)))
        if c:
            return c
    px, py = x.group(4), y.group(4)
    if px is None and py is None:
        return 0
    if px is None:
        return 1
    if py is None:
        return -1
    ix, iy = px.split("."), py.split(".")
    for i in range(min(len(ix), len(iy))):
        c = _ident(ix[i], iy[i])
        if c:
            return c
    return (len(ix) > len(iy)) - (len(ix) < len(iy))


# ─── the Windows side DomovoiHost reported ──────────────────────────────


def side_file() -> Path:
    return Path(os.environ.get("DOMOVOI_WINDOWS_SIDE_FILE") or SIDE_FILE)


def host_side_file() -> Path:
    return Path(os.environ.get("DOMOVOI_HOST_SIDE_FILE") or HOST_SIDE_FILE)


def _root_only(st: os.stat_result) -> bool:
    """Owned by root and writable by nobody else. Where there are no POSIX
    owners (a Windows development box) nothing is root's, so nothing
    passes; the tests replace this."""
    if not hasattr(os, "getuid"):
        return False
    return st.st_uid == 0 and not (st.st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def _read_setup(doc: object) -> dict | None:
    """side.json's ``setup``: ``{result, version, step, error, at,
    generation}`` (``result`` ``ok`` or ``failed``), or None for none or
    anything else. Words for the card only; checked again here though root
    wrote them (the error is provision.sh's, which may quote the checkout)."""
    if not isinstance(doc, dict) or doc.get("result") not in ("ok", "failed"):
        return None
    at = doc.get("at")
    if not isinstance(at, str) or not _AT_RE.match(at):
        return None
    step = doc.get("step")
    gen = doc.get("generation")
    failed = doc["result"] == "failed"
    return {
        "result": doc["result"],
        "version": doc["version"] if valid_version(doc.get("version")) else None,
        "step": step if isinstance(step, str) and _STEP_RE.match(step) else None,
        "error": (_scrubbed(doc.get("error"), 300) or "no reason was given") if failed else None,
        "at": at,
        "generation": gen if isinstance(gen, int) and not isinstance(gen, bool) and 0 <= gen < 2**31 else 0,
    }


def read_side() -> dict | None:
    """``{version, build_commit, written_at, setup}`` as DomovoiHost last
    wrote it (``setup``: :func:`_read_setup`, None from a host before
    1.3.1), or None: no file (a Linux-only install), or one this module
    can't trust or read. Never raises."""
    doc = _read_side_doc(side_file(), "windows side")
    return {**_side_fields(doc), "setup": _read_setup(doc.get("setup"))} if doc is not None else None


def read_host_side() -> dict | None:
    """The host side of this install, with its ``kind``: ``"windows"``
    (:func:`read_side`, DomovoiHost's file) or ``"mac"`` (the Mac helper's
    ``/var/lib/domovoi-mac/side.json``, which must say ``"kind": "mac"``;
    no ``setup`` record there); None on a Linux-only install. The Windows
    file wins when both exist. Never raises."""
    win = read_side()
    if win is not None:
        return {**win, "kind": "windows"}
    doc = _read_side_doc(host_side_file(), "host side")
    if doc is None or doc.get("kind") not in HOST_KINDS:
        return None
    # "updates": 1, this Mac side has the updater (one from before it is
    # updated by hand only).
    updates = doc.get("updates")
    side = {**_side_fields(doc), "kind": doc["kind"], "updates": type(updates) is int and updates == 1}
    # "ai_engine": {"updates": 1, "version"}, this Mac side can update the
    # AI engine to that release (domovoi/ai_engine_host.py).
    engine = doc.get("ai_engine")
    if isinstance(engine, dict) and engine.get("updates") == 1 and valid_version(engine.get("version")):
        side["ai_engine"] = {"version": engine["version"].lstrip("v")}
    return side


def _side_fields(doc: dict) -> dict:
    commit = doc.get("build_commit")
    written = doc.get("written_at")
    return {
        "version": doc["version"],
        "build_commit": commit if isinstance(commit, str) and _COMMIT_RE.match(commit) else None,
        "written_at": written if isinstance(written, str) and len(written) <= 40 else None,
    }


def _read_side_doc(path: Path, what: str) -> dict | None:
    """The report at ``path`` (schema 1, a version), believed only while
    root owns it and its folder and nobody else can write either; None
    otherwise. Never raises."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    except OSError as e:
        log.warning("%s: can't open %s: %s", what, path, e)
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _root_only(st) or not _root_only(os.stat(path.parent)):
            log.warning("%s: %s isn't root's alone; not believing it", what, path)
            return None
        if st.st_size > _SIDE_MAX_BYTES:
            return None
        data = os.read(fd, _SIDE_MAX_BYTES + 1)
    except OSError as e:
        log.warning("%s: can't read %s: %s", what, path, e)
        return None
    finally:
        os.close(fd)
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != 1 or not valid_version(doc.get("version")):
        return None
    return doc


# ─── the release the Linux side includes ────────────────────────────────

_TARGET_CACHE: dict[tuple[str, str | None], tuple[float, dict | None]] = {}
#: How long a target is believed (the tray polls every 30 s; describe is
#: one local git call).
TARGET_CACHE_SEC = 300


def target_release(running_sha: str, channel: str | None) -> dict | None:
    """Blocking. ``{tag, version, commit}``: the newest release tag the
    running code includes (``git describe``), not counting release
    candidates on ``stable``; None before the first release or when git
    can't say. Cached per running commit for :data:`TARGET_CACHE_SEC`
    only: a release is tagged on a commit already on main, so a fetch CAN
    add a tag the running code includes (main runs 788c2a96, then v1.2.0
    is tagged there), and a cache kept until the restart hid that release
    from the Windows side until the next update."""
    from domovoi import git_version

    sha = (running_sha or "").removesuffix("-dirty")
    if not re.match(r"^[0-9a-f]{7,64}\Z", sha):
        return None
    key = (sha, "stable" if channel == "stable" else None)
    cached = _TARGET_CACHE.get(key)
    if cached is not None and _now() - cached[0] < TARGET_CACHE_SEC:
        return cached[1]
    args = ["describe", "--tags", "--abbrev=0", "--match", "v[0-9]*"]
    if channel == "stable":
        args += ["--exclude", "v*-*"]
    try:
        proc = git_version._run(*args, sha)
        tag = proc.stdout.strip() if proc.returncode == 0 else ""
        commit = None
        if _TAG_RE.match(tag):
            p2 = git_version._run("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
            commit = p2.stdout.strip() if p2.returncode == 0 else None
    except Exception as e:  # noqa: BLE001 — no git, a timeout: nothing known
        log.warning("windows side: can't tell which release this code includes: %s", e)
        return None
    found = None
    if _TAG_RE.match(tag):
        found = {"tag": tag, "version": tag[1:],
                 "commit": commit if commit and _COMMIT_RE.match(commit) else None}
    _TARGET_CACHE[key] = (_now(), found)
    return found


# ─── the request, the result, the tray ──────────────────────────────────


def state_dir() -> Path:
    return Path(os.environ.get("DOMOVOI_WINDOWS_UPDATE_DIR") or (Path.home() / ".domovoi" / "windows_update"))


def _read_json(name: str) -> Any:
    path = state_dir() / name
    try:
        if path.stat().st_size > _STATE_MAX_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _write_json(name: str, value: Any) -> None:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{name}.{os.getpid()}.tmp"
    tmp.write_bytes(json.dumps(value, sort_keys=True).encode("utf-8"))
    os.replace(tmp, d / name)


def _remove(name: str) -> None:
    try:
        (state_dir() / name).unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("windows side: can't remove %s: %s", name, e)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _seen_at(request_id: str) -> str | None:
    doc = _read_json("seen.json")
    if not isinstance(doc, dict) or doc.get("id") != request_id or not isinstance(doc.get("at"), str):
        return None
    return doc["at"]


def read_request() -> dict | None:
    """The admin's request, or None. ``seen_at``: when a tray on the PC
    first said it noticed this request (:func:`note_seen`), None until one
    has (a tray before 1.2.1 never says)."""
    doc = _read_json("request.json")
    if not isinstance(doc, dict) or not isinstance(doc.get("id"), str) or not _ID_RE.match(doc["id"]):
        return None
    return {"id": doc["id"], "on_this_pc": doc.get("on_this_pc") is True,
            "after_linux": doc.get("after_linux") is True,
            "at": doc.get("at") if isinstance(doc.get("at"), str) else None,
            "claimed": (state_dir() / f"claim-{doc['id']}.json").exists(),
            "seen_at": _seen_at(doc["id"])}


def note_seen(request_id: object) -> bool:
    """A tray's poll said it noticed this request (``?seen=<id>``) and is
    reminding someone at the PC about it: kept once per request, so the
    card can say "the Domovoi icon on the PC has seen it". Only for the
    request that waits now; anything else changes nothing. Any process on
    the PC can reach the poll, so this is words on the card only: it
    authorises nothing. True when it was written now."""
    if not isinstance(request_id, str) or not _ID_RE.match(request_id):
        return False
    req = read_request()
    if req is None or req["id"] != request_id or req["seen_at"] is not None:
        return False
    try:
        _write_json("seen.json", {"id": request_id, "at": _iso(_now())})
    except OSError as e:
        log.warning("windows side: can't record that the tray saw the request: %s", e)
        return False
    log.info("windows update: the tray on the PC has seen request %s", request_id)
    return True


def make_request(on_this_pc: bool, after_linux: bool = False) -> tuple[dict, bool]:
    """``(request, joined)``: a new request for the Windows step, or, while
    one is still waiting, that one (a second press, from this dashboard or
    another, joins it rather than starting a second run, and a run that was
    declined doesn't leave a queued one behind). ``after_linux``: this press
    updated the Linux side first (the card's words for a declined prompt
    follow it)."""
    pending = read_request()
    if pending is not None:
        return pending, True
    for old in state_dir().glob("claim-*.json") if state_dir().is_dir() else ():
        try:
            old.unlink()
        except OSError:
            pass
    req = {"id": secrets.token_hex(8), "on_this_pc": bool(on_this_pc), "after_linux": bool(after_linux),
           "at": _iso(_now())}
    _remove("seen.json")
    _write_json("request.json", req)
    # The outcome of the last one is history now.
    _remove("result.json")
    return {**req, "claimed": False, "seen_at": None}, False


def clear_request() -> None:
    _remove("request.json")
    _remove("seen.json")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def claim_request(request_id: object) -> str | None:
    """The one tray that runs this request: a fresh token for the first
    caller (the claim file is made with O_EXCL), None for anyone after it,
    or when there is no such request. Two signed-in accounts each run a
    tray; only one may launch."""
    req = read_request()
    if req is None or request_id != req["id"]:
        return None
    token = secrets.token_hex(16)
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(d / f"claim-{req['id']}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"sha256": _token_hash(token), "at": _iso(_now())}, f)
    return token


def _claim_ok(request_id: str, token: object) -> bool:
    doc = _read_json(f"claim-{request_id}.json")
    if not isinstance(doc, dict) or not isinstance(token, str) or not isinstance(doc.get("sha256"), str):
        return False
    return hmac.compare_digest(_token_hash(token), doc["sha256"])


#: What a result is about (windows/tray/Updater.cs StepResult.Kind):
#: ``windows`` the Windows step (a Setup run, or why none ran), ``linux``
#: only the Linux part of the tray menu's "Update Domovoi" (nothing on
#: Windows ran).
RESULT_KINDS = ("windows", "linux")


def _result_kind(kind: object, outcome: object, request_id: object, version: object) -> str:
    """The kind the tray said, or, from a tray that doesn't say (1.2.0 and
    before), what its outcome shows: an ``ok`` or ``nothing_new`` for no
    request that names no installed version is the menu's Linux part alone
    (WindowsStep.Finish gives a Setup run's ``ok`` the release's version,
    always). 2026-11-14: such a result read as "the Windows side updated"
    while it stayed at 1.1.0."""
    if kind in RESULT_KINDS:
        return kind
    if request_id is None and outcome in ("ok", "nothing_new") and not valid_version(version):
        return "linux"
    return "windows"


def _shown_log(path: object) -> object:
    """A Windows log path as the version answer may carry it. Whole only in
    Domovoi's own ProgramData folder, where the tray's Setup logs are; any
    other path is cut to its file name, so a home folder (and the account
    name in it) never leaves the PC; a path that doesn't end in a log file's
    name is dropped (a folder's name may be the account's). Anything else (a
    Mac path, None) as is."""
    if not isinstance(path, str) or not _LOG_RE.match(path):
        return path
    p = PureWindowsPath(path)
    if _in_our_folder(p):
        return path
    return _log_name(p)


def _in_our_folder(p: PureWindowsPath) -> bool:
    return (p.drive[1:] == ":" and ".." not in p.parts
            and tuple(x.lower() for x in p.parts[1:3]) == ("programdata", "domovoi"))


def _log_name(p: PureWindowsPath) -> str | None:
    """A path's log file name, or None: not a .log or .txt, or the name is
    the home folder itself."""
    if p.suffix.lower() not in (".log", ".txt"):
        return None
    if len(p.parts) >= 2 and p.parts[-2].lower() in ("users", "home", "documents and settings"):
        return None
    return p.name


# Where a path starts inside free text: a drive, a share (\\server or
# //server, WSL's \\wsl.localhost among them; not a web address), or a home
# folder of Linux, WSL's view of Windows or a Mac.
_PATH_START = (
    r"""(?:(?<![A-Za-z])[A-Za-z]:[\\/]"""
    r"""|\\\\\?\\UNC\\"""
    r"""|(?<![A-Za-z\\])\\\\(?![?.]\\)"""
    r"""|(?<![^\s"'`=(\[{<>|,;:])(?<!http:)(?<!https:)(?<!ws:)(?<!wss:)//(?=[^/\s])"""
    r"""|(?<![\w.\\/])/*(?:/mnt/[A-Za-z]|/[A-Za-z])?/(?:home|(?i:users)|var/home)/)""")
# A path runs from its start to a character no path holds, or to the next
# path's start: spaces are part of it (account names have them), so it may
# take words after the path with it, which only cuts more.
_TEXT_PATH_RE = re.compile(_PATH_START + r"""(?:(?!""" + _PATH_START + r""")[^"<>|?*:\r\n])*""")
_QUOTE_END_RE = re.compile(r"""'(?![A-Za-z])""")


def _scrub_paths(text: str | None) -> str | None:
    """The log path's rule for paths inside free text (an error message): one
    in Domovoi's ProgramData folder stays, any other becomes its log file's
    name or "(a file on the PC)"."""
    if not text:
        return text
    out: list[str] = []
    at = 0
    for m in _TEXT_PATH_RE.finditer(text):
        if m.start() < at:
            continue
        found = m.group(0)
        if m.start() and text[m.start() - 1] == "'":
            quoted = _QUOTE_END_RE.search(found)
            if quoted:
                found = found[:quoted.start()]
        found = found.rstrip(" .,;)('")
        p = PureWindowsPath(found)
        out.append(text[at:m.start()])
        out.append(found if _in_our_folder(p) else _log_name(p) or "(a file on the PC)")
        at = m.start() + len(found)
    out.append(text[at:])
    return "".join(out)


def read_result() -> dict | None:
    doc = _read_json("result.json")
    if not isinstance(doc, dict) or doc.get("outcome") not in OUTCOMES:
        return None
    out = {k: doc.get(k) for k in ("outcome", "detail", "log", "version", "at", "request_id", "tag", "after_linux")}
    out["kind"] = _result_kind(doc.get("kind"), out["outcome"], out["request_id"], out["version"])
    out["log"] = _shown_log(out["log"])  # kept whole by a core before this one
    out["detail"] = _scrubbed(out["detail"], 400)
    if out["kind"] == "linux":
        # Kept by a core before this one: the release the Linux side
        # included when it answered, which nothing on Windows ran.
        out["tag"] = None
    return out


def _unsigned() -> list[str]:
    doc = _read_json("unsigned.json")
    return [t for t in doc if isinstance(t, str) and _TAG_RE.match(t)][:50] if isinstance(doc, list) else []


def _clean_text(s: object, limit: int) -> str | None:
    if not isinstance(s, str):
        return None
    out = "".join(c for c in s if c.isprintable())[:limit].strip()
    return out or None


def _scrubbed(s: object, limit: int) -> str | None:
    """:func:`_clean_text` with paths scrubbed first, so a cut can't leave
    half of one."""
    if isinstance(s, str):
        s = re.sub(r"[\r\n\t]+", " ", s)  # dropped, they'd glue a path to a word
    out = _scrub_paths(_clean_text(s, 10_000))
    return _clean_text(out, limit)


def record_result(body: dict, target_tag: str | None, host: str = "windows") -> dict:
    """The tray's outcome of a Windows step (or of its own "Update Domovoi"):
    kept for the card. Any process on the PC can reach this route (the
    shared-PC boundary), so what it may change is held to the claim: only
    the tray that claimed a request (its token, ``claim``) may answer it,
    which ends the request, and only that answer can mark a release as
    having no signed Setup (``unsigned.json``), so a stray POST can't hide
    an update. An answer for no request (the tray menu's own run) is shown
    and changes nothing else. Only known outcomes and plain text are kept;
    the log is a Windows path from the tray, a path in Domovoi's own
    folders from the Mac app (``host`` "mac"). ``kind``
    (:data:`RESULT_KINDS`) keeps a menu run's Linux part from reading as a
    Windows result ("windows" is the host side's step, a Mac's included).
    PermissionError: a request id without its claim."""
    outcome = body.get("outcome")
    if outcome not in OUTCOMES:
        raise ValueError("unknown outcome")
    req = read_request()
    rid = body.get("request_id")
    rid = rid if isinstance(rid, str) and _ID_RE.match(rid) else None
    claimed = rid is not None and _claim_ok(rid, body.get("claim"))
    if rid is not None and not claimed:
        raise PermissionError("only the tray that claimed this request answers it")
    log_path = body.get("log")
    version = body.get("version") if valid_version(body.get("version")) else None
    kind = _result_kind(body.get("kind"), outcome, rid, version)
    answered = req is not None and req["id"] == rid
    doc = {
        "outcome": outcome,
        "detail": _scrubbed(body.get("detail"), 400),
        "log": _shown_log(log_path) if isinstance(log_path, str)
        and (_MAC_LOG_RE if host == "mac" else _LOG_RE).match(log_path) else None,
        "version": version,
        "at": _iso(_now()),
        "request_id": rid,
        # The release a Windows step was about; none for the Linux part.
        "tag": target_tag if kind == "windows" else None,
        "kind": kind,
        # Words only: the request's own flag, else the tray's (its menu
        # run's Windows part after the Linux part).
        "after_linux": bool(req["after_linux"]) if answered else (rid is None and body.get("after_linux") is True),
    }
    _write_json("result.json", doc)
    if claimed:
        # Kept (a repeated report still proves itself), marked answered: a
        # later result for no request mustn't make it look unanswered.
        _write_json(f"claim-{rid}.json", {**(_read_json(f"claim-{rid}.json") or {}), "answered": True})
    if req is not None and claimed and rid == req["id"]:
        clear_request()
    if outcome == "no_signed_setup" and target_tag and claimed:
        tags = _unsigned()
        if target_tag not in tags:
            _write_json("unsigned.json", [target_tag, *tags][:50])
    return doc


# How often a poll is written down (it comes every 30 s).
_TRAY_WRITE_SEC = 20


_TRAY_LOCK = threading.Lock()


def note_tray(version: object) -> None:
    """The tray polled: it runs, as this version. Kept in memory and, at
    most every 20 s, in tray.json, so a core restart (every update) doesn't
    make the card say nobody is signed in on the PC. Writes a file: the
    poll's route calls it in a worker thread, never on the event loop; the
    lock keeps two polls from writing the same temp file at once."""
    now = _now()
    ver = version if valid_version(version) else None
    with _TRAY_LOCK:
        last_written = _TRAY.get("written")
        _TRAY.update({"at": now, "version": ver})
        if last_written is not None and now - last_written < _TRAY_WRITE_SEC:
            return
        try:
            _write_json("tray.json", {"at": now, "version": ver})
            _TRAY["written"] = now
        except OSError as e:
            log.warning("windows side: can't record the tray's poll: %s", e)


def tray_seen() -> dict:
    at = _TRAY.get("at")
    version = _TRAY.get("version")
    if at is None:
        doc = _read_json("tray.json")
        if isinstance(doc, dict) and isinstance(doc.get("at"), (int, float)):
            at = float(doc["at"])
            version = doc.get("version") if valid_version(doc.get("version")) else None
    return {
        "running": at is not None and _now() - at < TRAY_FRESH_SEC,
        "seen_at": _iso(at) if at is not None else None,
        "version": version,
    }


def record_core_boot(sha: str) -> None:
    """The commit the core runs (git_version.boot_sha), for the tray's
    Linux part, which runs in another process: its pull records it as the
    rollback baseline, as the dashboard's pull does. Best effort."""
    if not re.match(r"^[0-9a-f]{7,64}(-dirty)?\Z", sha or ""):
        return
    try:
        _write_json("core-boot.json", {"sha": sha, "pid": os.getpid(), "at": _iso(_now())})
    except OSError as e:
        log.warning("windows side: can't record the core's commit: %s", e)


def core_boot_sha() -> str | None:
    doc = _read_json("core-boot.json")
    sha = doc.get("sha") if isinstance(doc, dict) else None
    return sha if isinstance(sha, str) and re.match(r"^[0-9a-f]{7,64}(-dirty)?\Z", sha) else None


#: A claimed step with no answer for this long is a tray that went away.
STEP_RUNNING_MAX_SEC = 60 * 60
#: How long a new Windows side may take to say how its Setup went.
SETUP_AT_WORK_MAX_SEC = 3 * 3600


def setup_at_work() -> bool:
    """Whether a newer DomovoiHost has reported itself but not yet how its
    Setup's bring-up went (``setup`` still names the version before it):
    true however Setup was started. Root's file, so nothing local fakes it."""
    side = read_side()
    setup = (side or {}).get("setup")
    if not setup or not setup.get("version") or setup["version"] == side["version"]:
        return False
    try:
        written = datetime.fromisoformat(str(side.get("written_at")).replace("Z", "+00:00"))
    except ValueError:
        return False
    # Windows wrote the time: WSL's clock can lag it a little (after sleep).
    return -600 <= _now() - written.timestamp() < SETUP_AT_WORK_MAX_SEC


def step_running() -> bool:
    """Whether a tray has claimed the Windows (Mac) step and not yet said how
    it went: its installer may still be at work."""
    d = state_dir()
    answered = (_read_json("result.json") or {}).get("request_id")
    for claim in d.glob("claim-*.json") if d.is_dir() else ():
        rid = claim.name[len("claim-"):-len(".json")]
        doc = _read_json(claim.name) or {}
        if doc.get("answered"):
            continue
        try:
            at = datetime.fromisoformat(str(doc.get("at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        # A clock that has stepped back a little doesn't end the hold.
        if rid != answered and -600 <= _now() - at.timestamp() < STEP_RUNNING_MAX_SEC:
            return True
    return False


# ─── the state, for the card and for the tray ───────────────────────────


async def _facts() -> dict:
    from domovoi import egress, git_version, self_restart

    host = await asyncio.to_thread(read_host_side)
    kind = host["kind"] if host else None
    side = {k: v for k, v in host.items() if k not in ("kind", "updates")} if host else None
    running = git_version.boot_sha()
    track = await asyncio.to_thread(git_version.tracking)
    channel = track.get("channel")
    target = await asyncio.to_thread(target_release, running, channel) if side else None
    internet = egress.policy()
    last = await asyncio.to_thread(git_version.read_last_update)
    busy = await asyncio.to_thread(self_restart.underway, last, None)
    unsigned = await asyncio.to_thread(_unsigned)
    why = None
    if side is None:
        why = "no_windows_side"
    elif internet == "never":
        why = "internet_off"
    elif target is None:
        why = "no_release"
    elif compare_versions(target["version"], side["version"]) <= 0:
        why = "up_to_date"
    elif kind == "mac" and not host.get("updates"):
        # Newer, and this Mac side has no updater to run the step: by hand.
        why = "mac_by_hand"
    elif target["tag"] in unsigned:
        why = "unsigned_release"
    request = await asyncio.to_thread(read_request)
    # "no_release" can be git not answering: no reason to drop the request.
    if request is not None and why not in (None, "no_release") and not busy:
        # Nothing left to finish (the Windows side caught up, say).
        await asyncio.to_thread(clear_request)
        request = None
    return {
        "side": side, "kind": kind, "target": target, "channel": channel, "internet": internet,
        "step_needed": why is None, "why_not": why, "busy": busy, "last": last,
        "request": request, "running_sha": running,
        "updates": bool(host and host.get("updates")),
    }


async def tray_state() -> dict:
    """``GET /v1/windows/update``: what the tray needs, and nothing more."""
    return await agent_state("windows")


async def agent_state(kind: str) -> dict:
    """What a host side's own updater needs: the Windows tray's
    (``"windows"``, ``GET /v1/windows/update``; the side under
    ``"windows"``) or the Mac app's (``"mac"``, ``GET /v1/mac/update``; under
    ``"mac"``). Another host's side is none to it: no side, no step
    (``why_not`` ``no_windows_side`` / ``no_mac_side``) and, for the Mac app,
    no request either."""
    f = await _facts()
    last = f["last"] or {}
    if kind == "mac":
        mine = f["kind"] == "mac"
    else:
        # A Mac side is no Windows side to the Windows tray.
        mine = f["kind"] in ("windows", None)
    return {
        "schema": 1,
        kind: f["side"] if mine else None,
        "target": f["target"],
        "step_needed": f["step_needed"] if mine else False,
        "why_not": f["why_not"] if mine else f"no_{kind}_side",
        "internet": f["internet"],
        "channel": f["channel"],
        "linux": {
            "busy": f["busy"],
            "last_update": {k: last.get(k) for k in ("status", "started_at", "finished_at", "error")} if f["last"] else None,
        },
        # The Windows tray has always seen the request as is.
        "request": f["request"] if mine or kind == "windows" else None,
    }


async def card_state() -> dict:
    """``windows_side`` in ``GET /v1/admin/version``: the Version card's
    host-side rows (``kind``: ``windows`` or ``mac``). ``present`` false on
    a Linux-only install (then nothing else matters)."""
    f = await _facts()
    if f["side"] is None:
        return {"present": False}
    return {
        "present": True,
        # "windows" or "mac": which host this Linux side runs under.
        "kind": f["kind"],
        "version": f["side"]["version"],
        "build_commit": f["side"]["build_commit"],
        "reported_at": f["side"]["written_at"],
        # How the last Setup on the PC went (DomovoiHost's word, root's
        # file): a failed one is said on the card with what to do.
        "setup": f["side"].get("setup"),
        "target": f["target"],
        "step_needed": f["step_needed"],
        "why_not": f["why_not"],
        # The Windows side follows releases on either channel.
        "follows": "releases",
        "request": f["request"],
        "result": await asyncio.to_thread(read_result),
        "tray": tray_seen(),
        # A Mac side's: whether it has the updater (else it updates by
        # hand only, why_not mac_by_hand). Not on a Windows card.
        **({"updates": f["updates"]} if f["kind"] == "mac" else {}),
    }


# ─── the tray's Linux part (run by DomovoiHost) ─────────────────────────

#: A mark older than this is a run that was killed, not one going on.
LINUX_UPDATE_MARK_SEC = 15 * 60
_MARK = "linux-update.json"


def linux_update_running() -> bool:
    """Whether :func:`linux_update` is at work in its own process, so the
    core starts no satellite upgrade meanwhile."""
    doc = _read_json(_MARK)
    at = doc.get("at") if isinstance(doc, dict) else None
    return isinstance(at, (int, float)) and -600 <= _now() - at < LINUX_UPDATE_MARK_SEC


def _applied_sha() -> str | None:
    """The commit the update unit last applied and saw healthy
    (apply-update.sh's applied_sha), or None."""
    from domovoi.config import settings

    try:
        text = (Path(settings.update_state_dir).expanduser() / "applied_sha").read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if _COMMIT_RE.match(text) else None


async def linux_update() -> dict:
    """:func:`_linux_update`, marked while it runs (and not at all while a
    satellite is being upgraded)."""
    from domovoi import satellite_update_all

    try:
        _write_json(_MARK, {"at": _now()})
    except OSError as e:
        log.warning("windows side: can't mark the update as running: %s", e)
    try:
        if await satellite_update_all.mid_upgrade_elsewhere():
            return {"ok": False, "started": False, "nothing_new": False,
                    "error": "a room satellite is being upgraded right now; try again in a few minutes"}
        return await _linux_update()
    finally:
        _remove(_MARK)


async def _linux_update() -> dict:
    """The dashboard's update, in its order, for an administrator of the PC
    (DomovoiHost runs this as the service user after the elevated helper's
    request): refused while the container guard holds updates or one is
    under way; then the check; a pull when behind (not while the upstream
    is the commit the update unit rolled back); then, with anything new on
    disk, the restart that starts the update unit (backup, sync, migrate,
    health check, roll back). ``{ok, started, nothing_new, error, from_sha,
    to_sha}``; never raises."""
    from domovoi import egress, git_version, off_switches, self_restart
    from domovoi.container_guard import freeze as container_freeze

    def no(error: str) -> dict:
        return {"ok": False, "started": False, "nothing_new": False, "error": error}

    # This is a process of its own: what the core holds but couldn't save.
    unsaved = off_switches.adopt_record()
    if unsaved:
        return no(f"not saved yet: {off_switches.labels(unsaved) or 'a setting'}. Free up disk space, "
                  "or update from the dashboard")
    if egress.internet_turned_off():
        return no(egress.TURNED_OFF_REASON)
    try:
        if await container_freeze.is_frozen():
            return no("the container guard is holding updates until an admin looks at its incident (Settings > Health)")
    except Exception as e:  # noqa: BLE001 — can't tell: hold, like the freeze errs
        return no(f"couldn't read the container guard's incidents: {e}")
    last = await asyncio.to_thread(git_version.read_last_update)
    if await asyncio.to_thread(self_restart.underway, last, None):
        return no("an update or restart is already under way")
    check = await git_version.commits_behind()
    if check.get("error") and not check.get("upstream"):
        return no(f"the update check failed: {check['error']}")
    from_sha = await git_version.current_sha()
    behind = int(check.get("behind") or 0)
    if behind > 0:
        # The rollback baseline the pull records is the code the CORE runs
        # (this process never booted it): what the dashboard's pull uses.
        running = await asyncio.to_thread(core_boot_sha)
        if running and git_version.boot_sha() == "unknown":
            git_version._BOOT_SHA = running
        bad = git_version._bad_sha(last)
        if bad and check.get("upstream_sha") == bad:
            return no(f"the latest commit ({bad[:7]}) failed to apply on this server and was rolled back, "
                      "so it isn't offered again; the next one upstream will be")
        pulled = await git_version.pull()
        if not pulled.get("pulled"):
            return no(f"the pull failed: {pulled.get('error') or 'unknown'}")
    to_sha = await git_version.current_sha()
    applied = await asyncio.to_thread(_applied_sha)
    head = to_sha.removesuffix("-dirty")
    if behind == 0 and (applied is None or head == applied or not _COMMIT_RE.match(head)):
        return {"ok": True, "started": False, "nothing_new": True, "error": None, "from_sha": from_sha, "to_sha": to_sha}
    res = await self_restart.restart()
    if not res.get("ok"):
        return no(f"the restart didn't start: {res.get('error') or 'unknown'}")
    # The restart fires a moment later (self_restart's delay): this process
    # waits for it before it exits.
    pending = list(getattr(self_restart, "_PENDING", ()))
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    return {"ok": True, "started": True, "nothing_new": False, "error": None, "from_sha": from_sha, "to_sha": to_sha}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["linux-update"]:
        print("usage: python -m domovoi.windows_side linux-update", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    try:
        result = asyncio.run(linux_update())
    except Exception as e:  # noqa: BLE001 — DomovoiHost reads one line, whatever happened
        result = {"ok": False, "started": False, "nothing_new": False, "error": f"the Linux update failed: {e}"}
    print(json.dumps(result), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
