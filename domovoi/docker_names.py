"""One house's Docker names (1.6.0, SDK 1.27; docs/PLUGIN_DEVELOPMENT.md,
"Docker names").

Two Domovoi houses on one machine (a second core for testing, the Windows
installer's distro next to a dev core) must not fight over Docker names.
Before 1.6.0 every container, volume, compose project and network had one
fixed, machine-wide name (``domovoi-tor``, ``domovoi-mpd-kitchen``,
``domovoi-romm``...).

**The house's identity.** A uuid4 ``instance_id`` in ``house_identity``
(V106), made once on the first boot that finds none and never changed. Its
first :data:`SUFFIX_LEN` hex digits are the house's *suffix*. A copy lives
in the house's data folder (:func:`identity_file`): a database that lost
the row (a pre-1.6.0 dump restored) gets the same identity back from it,
and a database whose identity differs from the copy is said on Settings →
System → Health. The same file lists the bare names this house owns, for
``scripts/linux/uninstall.sh``.

**Names.** :func:`docker_name` turns a base into ``<base>-<suffix>``, for a
container, a volume, a compose project or a network alike. Every Docker
object the core creates also carries the label ``org.domovoi.house=<suffix>``
(:func:`labels`, :func:`label_args`); plugins get the same through
``ctx.docker_name`` / ``ctx.docker_labels``.

**Adoption on upgrade.** An existing house keeps every object it has, as it
is: nothing is renamed, recreated or moved. Bare-named objects that are
demonstrably this house's are *adopted*: their bases keep the bare name for
good, and :func:`docker_name` answers the bare name for them. One decision
per group, recorded once in ``docker_adoptions`` and never changed:

* the core's own Friend Houses containers (Tor, listener, fast transfer):
  ours when one of them mounts this house's ``friend-houses`` folder;
  declined only when every one there clearly mounts another folder; when a
  mount's source can't be read (Docker Desktop's WSL bind-mount form)
  nothing is recorded and Friend Houses stays stopped, with a Health line
  (:func:`adopt_core_legacy`);
* a plugin's groups: the plugin decides (``ctx.adopt_legacy(bases, ours)``).

The music players need no record: ``mpd_rooms.container_name`` names each
room's container (domovoi/mpd_provisioner.py).

**A copy of a house.** A backup restored on the same machine as the house it
came from has that house's identity. At boot, a container labelled with this
house's suffix that mounts ANOTHER house's ``friend-houses`` folder means
this house is the copy: it takes a new identity before it creates anything
(:func:`check_copy`), drops the copied adoption decisions, renames its
rooms' players to the new suffix, and says so.

**Ownership.** The container guard, plugin uninstall and purge act only on
objects that carry this house's label or whose names this house adopted
(:func:`owns`).

**Unknown identity: fail closed.** In the running core (:func:`boot`) the
identity is *required*: until it is read and checked, :func:`docker_name`,
:func:`labels`, :func:`decide` raise :class:`IdentityUnknown` and
:func:`owns` says no, so nothing is created, adopted, stopped or purged
under a guessed name; the boot keeps retrying and Health says why. Outside
the core (tests, tools, stub mode) nothing is required: with no identity
the names are the bare bases, as before 1.6.0.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import posixpath
import re
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

log = logging.getLogger(__name__)

#: The label every Docker object of this house carries: ``<suffix>``.
HOUSE_LABEL = "org.domovoi.house"
#: The house's home stamp: a short hash of its data folder (the realpath of
#: ~/.domovoi) and a per-install salt kept in docker-names.txt, and the
#: folder itself. A container with this house's suffix but another stamp
#: was made by another copy of this house (:func:`check_home_copy`).
HOME_LABEL = "org.domovoi.home"
HOME_DIR_LABEL = "org.domovoi.home-dir"
HOME_STAMP_LEN = 12
#: Docker objects every house on one machine shares, deliberately, and none
#: removes: Friend Houses' network (domovoi/friend_houses/tor_runtime.py;
#: the installers' firewall is keyed to it and its bridge).
SHARED_NAMES = frozenset({"domovoi-fh"})
#: The owner of the core's own adoption records.
CORE = "core"
#: Hex digits of the instance id that make the suffix.
SUFFIX_LEN = 8
#: The copy of the identity in the house's data folder.
IDENTITY_FILE_NAME = "docker-names.txt"

#: The core's Friend Houses containers: one group (one decision).
FH_GROUP = "friend-houses"
FH_BASES = ("domovoi-tor", "domovoi-fh-torclient", "domovoi-fh-listener", "domovoi-fh-direct")
# Where those containers mount the house's friend-houses folder (exactly
# these, with a path boundary: /var/lib/fhem is not one).
FH_MOUNT_PREFIX = "/var/lib/fh"
FH_DESTS = ("/var/lib/fh", "/var/lib/fh-listener", "/var/lib/fh-direct/out", "/var/lib/fh-direct/in")
# A house's friend-houses folder, in any house's home.
_FH_FOLDER_RE = re.compile(r"/\.domovoi/friend-houses(?:/|\Z)")

# A Docker object name (containers, volumes, networks; compose projects are
# stricter, lower case, and a plugin passes those already lowered).
_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,110}\Z")
_GROUP_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}\Z")
_SLUG_OWNER_RE = re.compile(r"^plugin:[a-z0-9][a-z0-9_-]{0,63}\Z")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_SUFFIXED_RE = re.compile(r"-[0-9a-f]{%d}\Z" % SUFFIX_LEN)
# Docker Desktop's WSL bind mounts report an opaque source
# (/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/<distro>/<hash>):
# which folder it is can't be told from it.
_OPAQUE_PREFIXES = ("/run/desktop/mnt/host/wsl/", "/mnt/wsl/")

RETRY_FIRST_SEC = 10.0
# At most a minute between tries (a Docker check is cheap; music and Friend
# Houses shouldn't lag minutes after a reboot), and at once when the core
# sees Docker answer (:func:`docker_answered`).
RETRY_MAX_SEC = 60.0
PROBLEM_EVERY_SEC = 3600.0
ADOPT_WAIT_SEC = 30.0


class DockerUnavailable(RuntimeError):
    """Docker didn't answer, so whether a legacy object exists is unknown."""


class IdentityUnknown(RuntimeError):
    """The house's identity isn't known yet: no Docker object may be named,
    created, adopted, stopped or purged (the message says why)."""


@dataclass
class _State:
    instance_id: str | None = None
    # (owner, group) -> (adopted, bases)
    decisions: dict[tuple[str, str], tuple[bool, tuple[str, ...]]] = field(default_factory=dict)
    # The running core needs the identity before any Docker work.
    required: bool = False
    # The copy check ran (or there is no Docker to check).
    verified: bool = False
    problem: str | None = None
    fh_problem: str | None = None
    copy_problem: str | None = None
    # The copy_problem is the "another house's files AND one that can't be
    # placed" kind (a real doubt), not a lone mount it can't read (Docker
    # Desktop's WSL sources always are): only then does it hold back the
    # rooms' unstamped and moved-folder players (:func:`player_refusal`).
    copy_doubt: bool = False
    home_problem: str | None = None
    # The data folder this house moved from at this boot (it is gone; the
    # identity file travelled with the house): its Friend Houses mounts
    # there are a move, not another house's (:func:`check_copy`).
    moved_from: str | None = None
    # A soft line while containers stamped for a data folder this house
    # moved away from remain: (old folder, its stamp, the note).
    move_note: tuple[str, str, str] | None = None
    move_watch: Any = None
    # The minute look at the home stamps (:func:`_home_watch_loop`): in a
    # running core with Docker always, elsewhere while a doubt is open.
    home_watch: Any = None
    # The work after a doubt settles on the minute look (doubt_settled).
    settle_task: Any = None
    # The running core booted with Docker: its rooms are made here (never
    # in tests or tools, which settle a doubt without touching Docker).
    runs_rooms: bool = False
    # The identity file couldn't be written (its path and why).
    write_problem: str | None = None
    # This house took a new identity this run (a copy of another): said.
    notice: str | None = None
    # Older players of this house's rooms it couldn't place (room -> line).
    room_problems: dict[str, str] = field(default_factory=dict)
    # The suffix this house had before `new-identity` (from the file).
    former_suffix: str | None = None
    # The core proved this house is a copy of another on this machine and
    # gave it a new identity (house_identity.found_copy_at): no plugin may
    # adopt a bare name here (those objects are the original's).
    found_copy: bool = False
    # Where the original is, and the identity this house had before its own
    # (house_identity.found_copy_from / found_copy_iid; None: not known).
    found_copy_from: str | None = None
    found_copy_iid: str | None = None
    # Rooms held back until their older player is settled (room -> line),
    # their current player names, and the retry.
    room_holds: dict[str, str] = field(default_factory=dict)
    room_hold_names: dict[str, str] = field(default_factory=dict)
    room_retry: Any = None
    # When `new-identity` ran (epoch): an older player started after it was
    # started by the other copy of the house, which still uses it. 0 or
    # None: unknown (an earlier build wrote 0).
    former_at: float | None = None
    # Rooms whose data still has to be copied after a new identity (room ->
    # the source volume; None: only an admin can say). Kept in the identity
    # file: such a room stays held, even once its older player is gone,
    # until the copy is done and recorded, or an admin releases it.
    pending_rooms: dict[str, str | None] = field(default_factory=dict)
    # This house's home stamp and data folder (None: not known: tests, tools).
    home: str | None = None
    home_dir: str | None = None
    home_salt: str | None = None
    # When this folder became a house (epoch seconds): a container made by
    # another copy before then is the original's (:func:`check_home_copy`).
    home_since: float | None = None
    wake: Any = None
    retry: Any = None
    last_said: dict[str, float] = field(default_factory=dict)


_STATE = _State()
_LOCK: asyncio.Lock | None = None


def _lock() -> asyncio.Lock:
    global _LOCK
    if _LOCK is None:
        _LOCK = asyncio.Lock()
    return _LOCK


def _say(key: str, message: str, *args: Any) -> None:
    """An ERROR (so a line on Health's recent problems), at most hourly."""
    now = time.monotonic()
    if now - _STATE.last_said.get(key, -PROBLEM_EVERY_SEC) >= PROBLEM_EVERY_SEC:
        _STATE.last_said[key] = now
        log.error(message, *args)


# ─── reading (sync, cheap: the guard's resolvers call these) ──────────────

def loaded() -> bool:
    return _STATE.instance_id is not None


def ready() -> bool:
    """The identity is known and checked: Docker work may go on."""
    return loaded() and (_STATE.verified or not _STATE.required)


def problems() -> list[tuple[str, str]]:
    """Every line this house's Docker names put on Health, as ``(tone,
    text)``: ``"err"`` needs attention, ``"warn"`` is a soft line (a moved
    data folder, a player that can't be placed). Read by the house check
    (domovoi/house_check.py, ``/v1/house-check``: Settings → System → Health,
    Home's card, the voice)."""
    out: list[tuple[str, str]] = []
    if _STATE.required and not ready():
        out.append(("err", _STATE.problem or "Domovoi doesn't know this house's Docker identity "
                    "yet, so it makes, starts or removes no container until it does."))
    # Said once, on the line that holds everything back (DKR-4): Friend
    # Houses is stopped meanwhile (fh_stop_ready).
    holder = _STATE.home_problem or (_STATE.copy_problem if _STATE.copy_doubt else None)
    for text in (_STATE.fh_problem, _STATE.copy_problem, _STATE.home_problem, _STATE.write_problem):
        if text:
            out.append(("err", text + FH_WAITS if text == holder else text))
    if _STATE.notice:
        out.append(("warn", _STATE.notice))
    for text in _STATE.room_problems.values():
        out.append(("warn", text))
    for text in _STATE.room_holds.values():
        out.append(("err", text))
    try:
        from domovoi import mpd_provisioner

        out += [("err", text) for text in mpd_provisioner.port_problems()]
        out += [("err", text) for text in mpd_provisioner.ownership_problems()]
        out += [("warn", text) for text in mpd_provisioner.later_notes()]
    except Exception:  # noqa: BLE001 — Health never fails on this
        pass
    if _STATE.move_note:
        out.append(("warn", _STATE.move_note[2]))
    return out


#: Added to the line that holds everything back while a copy question is open.
#: The owner's answer (2026-12-06): privacy first, the Tor container is stopped.
FH_WAITS = (" Until this is settled, Friend Houses stays stopped and so does its Tor container, "
            "even if that container is the other copy's.")


def problem() -> str | None:
    """The first of :func:`problems` (None: nothing)."""
    found = problems()
    return found[0][1] if found else None


def instance_id() -> str | None:
    return _STATE.instance_id


def suffix() -> str | None:
    """The house's suffix (8 hex digits), or None before :func:`load`."""
    iid = _STATE.instance_id
    return iid.replace("-", "")[:SUFFIX_LEN] if iid else None


def require() -> str | None:
    """The suffix; raises :class:`IdentityUnknown` in the running core while
    it isn't known. None only where nothing is required (tests, tools)."""
    if _STATE.required and not ready():
        raise IdentityUnknown(_STATE.problem or "this house's Docker identity isn't known yet")
    return suffix()


def valid_base(base: Any) -> bool:
    return isinstance(base, str) and bool(_NAME_RE.match(base))


def adopted_bases(owner: str | None = None) -> frozenset[str]:
    """The bases ``owner`` adopted (None: every owner's)."""
    return frozenset(
        b for (o, _), (adopted, bases) in _STATE.decisions.items()
        if adopted and (owner is None or o == owner) for b in bases
    )


def adoptable() -> bool:
    """Whether a plugin may adopt a bare name in this house at all: False in
    a house the core proved to be a copy of another on this machine
    (:func:`decide` declines there). Read-only, for a plugin to ask before
    it makes any mark of its own in Docker."""
    return not _STATE.found_copy


def decision(owner: str, group: str) -> bool | None:
    """True adopted, False declined, None not decided yet (or unknown)."""
    d = _STATE.decisions.get((owner, group))
    return None if d is None else d[0]


def recorded_bases(owner: str) -> frozenset[str]:
    """Every base ``owner`` named in a decision, adopted or not."""
    return frozenset(b for (o, _), (_, bases) in _STATE.decisions.items() if o == owner for b in bases)


def docker_name(base: str, owner: str = CORE) -> str:
    """The name this house uses for ``base``: the bare base when ``owner``
    adopted it, else ``<base>-<suffix>``. Raises :class:`IdentityUnknown`
    while the running core doesn't know its identity; the bare base where
    nothing requires one (tests, tools)."""
    if not valid_base(base):
        raise ValueError(f"not a Docker name: {base!r}")
    sfx = require()
    if sfx is None or base in adopted_bases(owner):
        return base
    if base.endswith("-" + sfx):
        return base
    return f"{base}-{sfx}"


def labels() -> dict[str, str]:
    """``{org.domovoi.house: <suffix>}`` and, once known, the home stamp
    (``org.domovoi.home``, ``org.domovoi.home-dir``); raises like
    :func:`docker_name` (empty where nothing requires an identity)."""
    sfx = require()
    if not sfx:
        return {}
    out = {HOUSE_LABEL: sfx}
    if _STATE.home and _STATE.home_dir:
        out[HOME_LABEL] = _STATE.home
        out[HOME_DIR_LABEL] = _STATE.home_dir
    return out


def label_args() -> list[str]:
    """:func:`labels` as ``docker run`` flags (containers only: see
    :func:`volume_label_args` for volumes)."""
    return [a for k, v in labels().items() for a in ("--label", f"{k}={v}")]


def volume_labels() -> dict[str, str]:
    """The labels a VOLUME gets: ``{org.domovoi.house: <suffix>}`` only,
    never anything that can change. A volume's labels can't be changed after
    it is made, and compose, finding an existing volume whose labels differ
    from its file, asks to recreate it (data lost; with ``-y`` it deletes
    it, under a terminal it hangs). The home stamp changes when the data
    folder moves, so it goes on containers (made again freely), never on a
    volume. Raises like :func:`labels`."""
    sfx = require()
    return {HOUSE_LABEL: sfx} if sfx else {}


def volume_label_args() -> list[str]:
    """:func:`volume_labels` as ``docker volume create`` flags."""
    return [a for k, v in volume_labels().items() for a in ("--label", f"{k}={v}")]


def owns(name: str, object_labels: dict[str, str] | None = None, *, owner: str | None = None) -> bool:
    """Whether a Docker object is this house's to stop, remove or judge: it
    carries this house's label, or its name is one ``owner`` adopted (None:
    any owner). An object labelled for another house is never ours, even
    under an adopted name; nothing is ours while the identity is unknown."""
    if _STATE.required and not ready():
        return False
    if name in SHARED_NAMES:
        return False                 # every house's: no house removes it
    house = (object_labels or {}).get(HOUSE_LABEL)
    sfx = suffix()
    if house:
        return sfx is not None and house == sfx
    return name in adopted_bases(owner)


def foreign(object_labels: dict[str, str] | None) -> bool:
    """The object is labelled as ANOTHER house's (unlabelled: not foreign)."""
    house = (object_labels or {}).get(HOUSE_LABEL)
    sfx = suffix()
    return bool(house) and sfx is not None and house != sfx


def unresolved() -> bool:
    """Whether a copy question is open that could make this house share
    names with another copy of itself: the home stamp check couldn't tell
    (:func:`check_home_copy`), or Friend Houses' check found another house's
    files AND one it can't place (:func:`check_copy`; a lone mount it can't
    read, as Docker Desktop's always are, is not one)."""
    return bool(_STATE.home_problem or (_STATE.copy_problem and _STATE.copy_doubt))


def create_refusal() -> str | None:
    """Why this house must not CREATE a container right now (DKR-4: an
    unresolved copy made a missing player under the original's name, with
    its own folder and music), in words, or None. A clean house and an
    older core's (legacy) house create as before."""
    if _STATE.required and not ready():
        return "this house's Docker identity isn't known yet"
    if unresolved():
        return ("Domovoi can't tell yet whether this house is a copy of another Domovoi on this "
                "machine, and the name may be the other copy's")
    return None


def player_refusal(object_labels: dict[str, str] | None) -> str | None:
    """Why a room's music player with these labels must NOT be stopped,
    removed, made again or started by this house, in words, or None when it
    is provably this house's own (DKR-4: a restored copy whose ownership
    was unclear remade the original's running player for its own music
    folder). Provably its own:

    * stamped with this house's home stamp (made by this house, here);
    * stamped for a data folder this house moved away from (the stamp is
      this install's salt over that folder), while nothing is unclear;
    * unstamped and not labelled for another house (an older core's bare
      player, recorded in ``mpd_rooms``), while nothing is unclear.

    Never anything while the running core doesn't know its identity, nor,
    while a copy check is unclear (:func:`check_copy`,
    :func:`check_home_copy`: Health says which container and what to do),
    anything but a player with this house's own stamp."""
    if _STATE.required and not ready():
        return "this house's Docker identity isn't known yet"
    found = object_labels or {}
    house = str(found.get(HOUSE_LABEL) or "")
    stamp = str(found.get(HOME_LABEL) or "")
    home_dir = str(found.get(HOME_DIR_LABEL) or "")
    if house and house != suffix():
        return f"it is labelled for another house ({house})"
    if stamp and _STATE.home and stamp == _STATE.home:
        return None
    if home_dir and _STATE.home_dir and not opaque(home_dir):
        # Made for THIS data folder (an identity file lost or rewritten
        # gives a new salt, so an own player's older stamp no longer
        # matches): this house's, as check_home_copy and classify_player say.
        if host_path(_real(home_dir) or home_dir) == host_path(_STATE.home_dir):
            return None
    if unresolved():
        return ("Domovoi can't tell yet whether this house is a copy of another Domovoi on this "
                "machine, and this player doesn't carry this house's own home stamp")
    if stamp:
        if _STATE.home_salt and home_dir and stamp == home_stamp(home_dir, _STATE.home_salt):
            return None                  # this house's, from the folder it moved away from
        return f"it was made from another data folder ({home_dir or 'not named'})"
    return None


def strip_suffix(name: str) -> str:
    """``name`` without this house's ``-<suffix>`` (for showing a room)."""
    sfx = suffix()
    return name[: -len(sfx) - 1] if sfx and name.endswith("-" + sfx) else name


def plugin_owner(slug: str) -> str:
    return f"plugin:{slug}"


def plugin_declared_name(slug: str, base: str) -> str:
    """The name the guard expects for a plugin's manifest-declared container
    ``base`` when its resolver doesn't say: a plugin that recorded a decision
    naming ``base`` uses :func:`docker_name`; one that never did is an older
    plugin whose bare names are its own, exactly as before 1.6.0."""
    owner = plugin_owner(slug)
    if not valid_base(base) or base not in recorded_bases(owner):
        return base
    return docker_name(base, owner)


# ─── the identity file in the house's data folder ────────────────────────

def identity_file() -> Path:
    from domovoi.admin_auth import CONFIG_DIR

    return CONFIG_DIR / IDENTITY_FILE_NAME


def read_identity_file(path: Path | None = None) -> tuple[str | None, list[str]]:
    """``(instance_id, own names)`` from the file (``(None, [])`` without one)."""
    p = path or identity_file()
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None, []
    iid, own = None, []
    for line in lines:
        key, _, value = line.strip().partition(" ")
        if key == "instance_id" and _UUID_RE.match(value.strip()):
            iid = value.strip()
        elif key == "own" and valid_base(value.strip()):
            own.append(value.strip())
    return iid, own


def read_home(path: Path | None = None) -> tuple[str | None, str | None, float | None]:
    """``(salt, folder, since)`` the identity file records for the home stamp."""
    p = path or identity_file()
    salt = folder = None
    since = None
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None, None, None
    for line in lines:
        key, _, value = line.strip().partition(" ")
        value = value.strip()
        if key == "home_salt" and re.fullmatch(r"[0-9a-f]{32}", value):
            salt = value
        elif key == "home_dir" and value:
            folder = value
        elif key == "home_since":
            try:
                since = float(value)
            except ValueError:
                pass
        elif key == "former_suffix" and re.fullmatch(r"[0-9a-f]{%d}" % SUFFIX_LEN, value):
            _STATE.former_suffix = value
        elif key == "former_at":
            try:
                _STATE.former_at = float(value) or None
            except ValueError:
                pass
        elif key == "pending_room":
            src, _, room = value.partition(" ")
            if room.strip():
                _STATE.pending_rooms[room.strip()] = None if src == "-" else src
    return salt, folder, since


def home_stamp(home_dir: str, salt: str) -> str:
    import hashlib

    return hashlib.sha256(f"{home_dir}\n{salt}".encode("utf-8")).hexdigest()[:HOME_STAMP_LEN]


def _set_home(file: Path | None, *, old_folder: str = "other") -> None:
    """This house's data folder (resolved) and stamp; the salt from the
    identity file, or a new one (written with it).

    The file records the folder it was written in. Found in another folder:

    * ``old_folder="gone"`` (that folder no longer exists): the house MOVED,
      the file travelled with it. The salt and ``home_since`` are kept: the
      salt only has to be this install's own, and the stamp already hashes
      the folder's real path, so a copy made into any other folder never
      matches this house's stamp whatever the salt; keeping it means a move
      changes nothing but the folder part, and lets the next check tell the
      old folder's containers for this house's own (:func:`check_home_copy`).
    * anything else (the old folder still exists: the original of a copy, or
      something that can't be placed): a new salt and ``home_since`` from
      now, so the original's containers count as made before this one.
      When that folder holds this same identity (``"ours"``), :func:`load`
      also takes a new identity at once."""
    p = file or identity_file()
    here = os.path.realpath(str(p.parent))
    salt, folder, since = read_home(p)
    moved = bool(salt) and since is not None and folder not in (None, here) and old_folder == "gone"
    _STATE.moved_from = str(folder) if moved else None
    if moved:
        log.info("docker names: the data folder moved from %s to %s; the room players are "
                 "being remade for the new folder", folder, here)
    elif not salt or folder != here or since is None:
        # A new house here, or a file from a folder that is still there (a
        # restored copy): a stamp of its own, from now.
        salt, since = uuid.uuid4().hex, float(int(time.time()))
    _STATE.home_dir = here
    _STATE.home_salt = salt
    _STATE.home_since = since
    _STATE.home = home_stamp(here, salt)


def _folder_presence(folder: str | Path) -> str:
    """``"there"``, ``"gone"`` (it does not exist: ``FileNotFoundError`` or
    ``NotADirectoryError``), or ``"cant_look"`` (no permission, an I/O error,
    anything else). ``os.path.exists`` answers False for all three, which
    reads a folder this house's account may not look into as moved away
    (R8M-ROOT-1): "can't look" is never "gone"."""
    try:
        os.stat(folder)
    except (FileNotFoundError, NotADirectoryError):
        return "gone"
    except (OSError, ValueError):
        return "cant_look"
    return "there"


async def _is_gone(folder: str | Path) -> bool:
    """True only when ``folder`` is looked at and does not exist. A timeout
    or a folder this account can't look into is not gone."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(_folder_presence, folder),
                                      timeout=OTHER_FILE_TIMEOUT_SEC) == "gone"
    except asyncio.TimeoutError:
        return False


async def _old_folder_state(file: Path | None) -> str:
    """Where the identity file says it was written: ``"here"``, ``"gone"``
    (no such folder any more: a move), ``"ours"`` (it exists and holds this
    house's identity: the original of a copy), or ``"other"``."""
    p = file or identity_file()
    _, folder, _ = read_home(p)
    here = os.path.realpath(str(p.parent))
    if not folder or folder == here:
        return "here"
    try:
        presence = await asyncio.wait_for(asyncio.to_thread(_folder_presence, folder),
                                          timeout=OTHER_FILE_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        return "other"
    if presence == "gone":
        return "gone"
    if presence == "cant_look":
        return "other"          # a folder this account may not look into is not a move (R8M-ROOT-1)
    if (_real(folder) or folder) == here:
        return "here"
    old_iid = await read_other_identity(Path(folder) / IDENTITY_FILE_NAME)
    return "ours" if old_iid is not None and old_iid == _STATE.instance_id else "other"


#: The most of another folder's docker-names.txt that is read.
OTHER_FILE_MAX = 64 * 1024
OTHER_FILE_TIMEOUT_SEC = 5.0


def _read_other_sync(path: Path) -> str | None:
    """Another house's docker-names.txt, read with care: a regular file
    only (never a FIFO or a device, which could block or never end), at most
    :data:`OTHER_FILE_MAX` bytes. None when it isn't one or can't be read."""
    import stat

    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            return None
        with open(path, "rb") as f:
            return f.read(OTHER_FILE_MAX).decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return None


async def read_other_identity(path: Path) -> str | None:
    """The instance id in another folder's docker-names.txt; read off the
    event loop with a short timeout (a network path can't stall the boot).
    None when there is none, or it can't be read in time."""
    try:
        text = await asyncio.wait_for(asyncio.to_thread(_read_other_sync, path),
                                      timeout=OTHER_FILE_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        log.warning("docker names: %s took too long to read; not taken as proof of anything", path)
        return None
    for line in (text or "").splitlines():
        key, _, value = line.strip().partition(" ")
        if key == "instance_id" and _UUID_RE.match(value.strip()):
            return value.strip()
    return None


def write_identity_file(extra_own: Iterable[str] = (), path: Path | None = None) -> None:
    """Write the identity and every bare name this house owns (adopted
    bases, its rooms' older players and volumes). Best effort, atomic."""
    iid = _STATE.instance_id
    if iid is None or (path is None and not _STATE.required):
        return
    p = path or identity_file()
    own = sorted(set(adopted_bases()) | {n for n in extra_own if valid_base(n)})
    text = ("# This house's Docker identity and the bare-named Docker objects it owns\n"
            "# (domovoi/docker_names.py). Written by the core; read by uninstall.sh.\n"
            f"instance_id {iid}\nsuffix {suffix()}\n"
            + (f"home_salt {_STATE.home_salt}\nhome_dir {_STATE.home_dir}\n"
               f"home_since {_STATE.home_since:.0f}\n" if _STATE.home_salt else "")
            + (f"former_suffix {_STATE.former_suffix}\nformer_at {_STATE.former_at or 0:.0f}\n"
               if _STATE.former_suffix else "")
            + "".join(f"pending_room {src or '-'} {room}\n"
                      for room, src in sorted(_STATE.pending_rooms.items()))
            + "".join(f"own {n}\n" for n in own))
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, p)
        _STATE.write_problem = None
    except OSError as e:
        # Once, as an ERROR, and on Health while it lasts: without the file
        # the home stamp's salt changes every boot, and so would every
        # stamped object.
        _STATE.write_problem = (f"This house's Docker names file {p} can't be written ({e}): its "
                                "home stamp changes on every start until it can.")
        _say(f"write:{p}", "%s", _STATE.write_problem)


_EXTRA_OWN: set[str] = set()


def note_own(names: Iterable[str]) -> None:
    """Bare names this house owns without a decision (its rooms' older
    players and volumes), for the identity file."""
    _EXTRA_OWN.update(n for n in names if valid_base(n))


# ─── the database ─────────────────────────────────────────────────────────

def _session() -> Any:
    from domovoi.db.session import session_scope

    return session_scope()


async def load(session_factory: Callable[[], Any] | None = None, *,
               file: Path | None = None) -> str:
    """Read the instance id and every recorded decision. With no row: the
    data folder's copy when there is one (a database that lost the row),
    else a new uuid4. Returns the suffix. Raises when the database can't be
    read."""
    from sqlalchemy import text

    factory = session_factory or _session
    # The data folder's copy: the running core's (or a file a test names);
    # never the developer's own folder from a test run.
    file_iid = read_identity_file(file)[0] if (file is not None or _STATE.required) else None
    async with _lock():
        async with factory() as s:
            had = (await s.execute(text("SELECT instance_id FROM house_identity WHERE id = 1"))).scalar()
            if had is None:
                await s.execute(
                    text("INSERT INTO house_identity (id, instance_id) VALUES (1, :iid) "
                         "ON CONFLICT (id) DO NOTHING"),
                    {"iid": file_iid or str(uuid.uuid4())},
                )
            iid = (await s.execute(text("SELECT instance_id FROM house_identity WHERE id = 1"))).scalar()
            mark = (await s.execute(text(
                "SELECT found_copy_at IS NOT NULL, found_copy_from, found_copy_iid "
                "FROM house_identity WHERE id = 1"))).first()
            found_copy = bool(mark and mark[0])
            rows = (await s.execute(text("SELECT owner, grp, adopted, bases FROM docker_adoptions"))).all()
        _STATE.instance_id = str(iid)
        _STATE.found_copy = found_copy
        _STATE.found_copy_from = (mark[1] or None) if found_copy else None
        _STATE.found_copy_iid = (mark[2] or None) if found_copy else None
        _STATE.decisions = {(str(o), str(g)): (bool(a), tuple(b or ())) for o, g, a, b in rows}
    folder_state = "here"
    if file is not None or _STATE.required:
        folder_state = await _old_folder_state(file)
        _set_home(file, old_folder=folder_state)
    if had is None and file_iid and str(iid) == file_iid:
        log.warning("docker names: the database had no house identity; %s's copy (%s) was put back",
                    file or identity_file(), suffix())
    elif had is not None and file_iid and str(had) != file_iid:
        _say("mismatch", "This house's Docker identity (%s) is not the one its data folder "
             "remembers (%s): its database may come from another house or an older backup. "
             "Containers named for the other one are not this house's any more.",
             suffix(), file_iid.replace("-", "")[:SUFFIX_LEN])
    if folder_state == "ours":
        # R8-DOCKER-1: the identity file names another folder that still
        # exists and holds this same identity, so the house in THAT folder
        # is the original and this one is its copy (a move leaves the old
        # folder gone; the original's own file names its own folder). Take
        # an identity of our own now, before any container is looked at, so
        # a copy never shares the original's names even when the original
        # has no labelled container to prove it.
        old = suffix()
        await reidentify(session_factory, file=file, copy=True,
                         copy_from=read_home(file)[1], former_iid=_STATE.instance_id)
        _STATE.notice = ("This house was a copy of the Domovoi in another data folder (same "
                         f"identity), so it took a Docker identity of its own ({suffix()}); "
                         "its rooms' music players are made anew.")
        _say("home-copy", "This house is a copy of another Domovoi on this machine (the data "
             "folder its identity file came from still exists with the same identity). It now "
             "has a Docker identity of its own (%s, was %s), so the two never share a "
             "container; its rooms' music players are made anew.", suffix(), old)
    write_identity_file(_EXTRA_OWN, file)
    sfx = suffix()
    assert sfx is not None
    return sfx


async def ensure_loaded(session_factory: Callable[[], Any] | None = None) -> str:
    """:func:`load` unless it already ran. Returns the suffix."""
    sfx = suffix()
    return sfx if sfx is not None else await load(session_factory)


async def decide(owner: str, group: str, bases: Iterable[str], adopted: bool,
                 session_factory: Callable[[], Any] | None = None) -> bool:
    """Record ``owner``'s decision about ``group`` once; returns the decision
    that stands (an earlier one wins: a decision is never changed). Raises
    :class:`IdentityUnknown` while the identity isn't known."""
    from sqlalchemy import text

    if owner != CORE and not _SLUG_OWNER_RE.match(owner or ""):
        raise ValueError(f"bad owner {owner!r}")
    if not isinstance(group, str) or not _GROUP_RE.match(group):
        raise ValueError(f"bad group {group!r}")
    names = tuple(dict.fromkeys(bases))
    if not names or not all(valid_base(b) for b in names):
        raise ValueError("adopt_legacy needs one or more Docker names")
    require()
    known = _STATE.decisions.get((owner, group))
    if known is not None:
        return known[0]
    if adopted and owner != CORE and _STATE.found_copy:
        # This house was proved a copy of another on this machine: the
        # bare-named objects its restored settings point at are the
        # original's, never this house's (R8-DOCKER-1 follow-on). Declined,
        # and recorded so, for good. The core's own Friend Houses decision
        # has a real test of its own (which folder the containers mount).
        log.warning("docker names: %s asked to adopt %s, but this house is a copy of another "
                    "Domovoi on this machine: declined (those are the original's)", owner, group)
        adopted = False
    factory = session_factory or _session
    async with _lock():
        async with factory() as s:
            await s.execute(
                text("INSERT INTO docker_adoptions (owner, grp, adopted, bases) "
                     "VALUES (:o, :g, :a, :b) ON CONFLICT (owner, grp) DO NOTHING"),
                {"o": owner, "g": group, "a": bool(adopted), "b": list(names)},
            )
            row = (await s.execute(
                text("SELECT adopted, bases FROM docker_adoptions WHERE owner = :o AND grp = :g"),
                {"o": owner, "g": group},
            )).first()
        stored = (bool(row[0]), tuple(row[1] or ())) if row else (bool(adopted), names)
        _STATE.decisions[(owner, group)] = stored
    if stored[0]:
        log.info("docker names: %s adopted %s as they are (%s)", owner, group, ", ".join(stored[1]))
        write_identity_file(_EXTRA_OWN)
    return stored[0]


async def wait_ready(timeout: float | None = None) -> None:
    """Wait (at most ``timeout``, default :data:`ADOPT_WAIT_SEC`) for the
    identity; raises :class:`IdentityUnknown` if it still isn't known."""
    deadline = time.monotonic() + (ADOPT_WAIT_SEC if timeout is None else timeout)
    while _STATE.required and not ready() and time.monotonic() < deadline:
        await asyncio.sleep(0.5)
    require()


# ─── "This is the house now": undoing a copy mark ────────────────────────

class CopyMarkRefused(RuntimeError):
    """:func:`clear_copy_mark` won't, and why (in words an admin reads)."""


def _original_data_folder(copy_from: str | None) -> str | None:
    """The data folder the recorded place means: the folder itself, or, for
    the Friend Houses folder a check saw mounted, the folder holding it."""
    if not copy_from:
        return None
    path = copy_from.rstrip("/\\")
    if re.search(r"[/\\]friend-houses(?:[/\\].*)?\Z", path):
        path = re.split(r"[/\\]friend-houses(?:[/\\]|\Z)", path)[0]
    return path or None


def _look_at_original_sync(folder: str) -> tuple[str, str | None]:
    """``(state, why)`` for the recorded folder, examined strictly. Only three
    answers mean the original is gone: the folder does not exist, its
    identity file holds another identity, or the folder is readable and has
    no identity file. Anything that can't be examined (no permission, a file
    that isn't a regular one or can't be read, one without a readable
    identity) is ``"cant_look"``, never ``"gone"`` (Security, R8F-DOCKER-1b:
    a copy running under another account than its original must not read
    the original as gone)."""
    import stat

    try:
        st = os.stat(folder)
    except FileNotFoundError:
        return "gone", None
    except PermissionError:
        return "cant_look", "this house's account isn't allowed to look into it"
    except OSError as e:
        return "cant_look", f"it can't be read ({type(e).__name__})"
    if not stat.S_ISDIR(st.st_mode):
        return "cant_look", "it isn't a folder"
    path = Path(folder) / IDENTITY_FILE_NAME
    try:
        names = os.listdir(folder)
    except PermissionError:
        return "cant_look", "this house's account isn't allowed to look into it"
    except OSError as e:
        return "cant_look", f"it can't be read ({type(e).__name__})"
    if IDENTITY_FILE_NAME not in names:
        return "gone", None                  # readable, and no Domovoi identity in it
    try:
        fst = os.stat(path)
        if not stat.S_ISREG(fst.st_mode):
            return "cant_look", f"its {IDENTITY_FILE_NAME} isn't a regular file"
        with open(path, "rb") as f:
            text = f.read(OTHER_FILE_MAX).decode("utf-8", errors="replace")
    except PermissionError:
        return "cant_look", f"this house's account isn't allowed to read its {IDENTITY_FILE_NAME}"
    except (OSError, ValueError) as e:
        return "cant_look", f"its {IDENTITY_FILE_NAME} can't be read ({type(e).__name__})"
    iid = None
    for line in text.splitlines():
        key, _, value = line.strip().partition(" ")
        if key == "instance_id" and _UUID_RE.match(value.strip()):
            iid = value.strip()
            break
    if iid is None:
        return "cant_look", f"its {IDENTITY_FILE_NAME} names no identity Domovoi can read"
    if _STATE.found_copy_iid and iid == _STATE.found_copy_iid:
        return "here", None
    return "gone", None                      # it holds another identity


async def _original_state() -> tuple[str, str | None]:
    """``("here" | "gone" | "cant_look" | "unknown", why)``: the original's
    recorded folder, looked at off the event loop with a short timeout (a
    timeout is "cant_look"). ``"unknown"``: no folder was recorded."""
    folder = _original_data_folder(_STATE.found_copy_from)
    if folder is None:
        return "unknown", None
    try:
        return await asyncio.wait_for(asyncio.to_thread(_look_at_original_sync, folder),
                                      timeout=OTHER_FILE_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        return "cant_look", "it took too long to answer"


async def _original_still_there() -> bool | None:
    """True when the original is there OR its folder can't be examined (the
    careful answer); False when it is gone; None when no folder was
    recorded."""
    state, _ = await _original_state()
    return None if state == "unknown" else state != "gone"


async def copy_status() -> dict[str, Any]:
    """What Settings -> System shows about the copy mark: ``marked``,
    ``folder`` (the other house's, or None), ``original_here`` (True: still
    there; False: gone; None: not known), ``open_question`` (a copy
    question is open), and ``can_clear``."""
    marked = _STATE.found_copy
    state, why = await _original_state() if marked else ("unknown", None)
    here = None if state == "unknown" else state != "gone"
    open_q = unresolved()
    return {
        "marked": marked,
        "folder": _original_data_folder(_STATE.found_copy_from) if marked else None,
        "original_here": here,
        # True: Domovoi couldn't examine the folder (``cant_look_why`` says
        # why); then it refuses, as for "still there".
        "cant_look": state == "cant_look",
        "cant_look_why": why,
        "open_question": open_q,
        "can_clear": marked and here is not True and not open_q,
    }


async def clear_copy_mark(session_factory: Callable[[], Any] | None = None, *,
                          who: str = "an admin") -> dict[str, Any]:
    """The admin's "This is the house now": the house was MOVED (copied
    away, the old folder left), not copied. Clears the mark and the plugins'
    DECLINED decisions (a plugin's adopted rows and the core's own stay), so
    a plugin asks again; the identity stays. Raises :class:`CopyMarkRefused`
    when the house isn't marked, a copy question is open, or the original
    is still where it was recorded (letting a live copy adopt the original's
    servers would share them). Returns ``{"cleared": n, "folder",
    "folder_known"}``; ``n`` is the declined rows dropped."""
    from sqlalchemy import text

    require()
    if not _STATE.found_copy:
        raise CopyMarkRefused("This house isn't marked as a copy of another one.")
    if unresolved():
        raise CopyMarkRefused("Domovoi can't yet tell whether this house is a copy of another "
                              "Domovoi on this machine (see Health). Settle that first.")
    folder = _original_data_folder(_STATE.found_copy_from)
    state, why = await _original_state()
    if state == "here":
        raise CopyMarkRefused(f"The other house is still in {folder}. Remove or rename that "
                              "folder first.")
    if state == "cant_look":
        raise CopyMarkRefused(f"Domovoi can't look into {folder} ({why}), so it can't tell the "
                              "other house is gone. Remove or rename that folder, or let this "
                              "house's account read it, then try again.")
    factory = session_factory or _session
    async with _lock():
        async with factory() as s:
            await s.execute(text(
                "UPDATE house_identity SET found_copy_at = NULL, found_copy_from = NULL, "
                "found_copy_iid = NULL WHERE id = 1"))
            gone = (await s.execute(text(
                "DELETE FROM docker_adoptions WHERE owner LIKE 'plugin:%' AND adopted = false "
                "RETURNING owner, grp"))).all()
        for owner, grp in gone:
            _STATE.decisions.pop((str(owner), str(grp)), None)
        _STATE.found_copy = False
        _STATE.found_copy_from = None
        _STATE.found_copy_iid = None
    when = time.strftime("%Y-%m-%d %H:%M")
    log.warning("docker names: %s said this is the house now (%s): the copy mark is cleared, %d "
                "declined plugin decision(s) dropped; plugins decide again at their next start",
                who, when, len(gone))
    _STATE.notice = (f"On {when} {who} said this is the house now, not a copy"
                     f"{f' of the one in {folder}' if folder else ''}. Plugins decide again "
                     "whether to use their existing servers when Domovoi next starts.")
    return {"cleared": len(gone), "folder": folder, "folder_known": folder is not None}


async def forget_owner(owner: str, session_factory: Callable[[], Any] | None = None) -> None:
    """Drop ``owner``'s decisions (a plugin uninstalled with its data
    purged: what it adopted is gone)."""
    from sqlalchemy import text

    if owner == CORE:
        raise ValueError("the core's decisions are never forgotten")
    require()
    factory = session_factory or _session
    async with _lock():
        async with factory() as s:
            await s.execute(text("DELETE FROM docker_adoptions WHERE owner = :o"), {"o": owner})
        for key in [k for k in _STATE.decisions if k[0] == owner]:
            del _STATE.decisions[key]
    write_identity_file(_EXTRA_OWN)


# ─── Docker (read-only looks, and one removal) ────────────────────────────

def host_path(path: str | Path) -> str:
    """A bind source as one comparable form: forward slashes, lower case on
    Windows forms, Docker Desktop's ``/run/desktop/mnt/host/c/...`` and
    WSL's ``/mnt/c/...`` read as ``c:/...``."""
    raw = str(path or "").strip().replace("\\", "/")
    m = re.match(r"^(?:/run/desktop/mnt/host|/mnt|/host_mnt)/([a-zA-Z])(/.*)?\Z", raw)
    if m:
        raw = f"{m.group(1)}:{m.group(2) or '/'}"
    m = re.match(r"^([a-zA-Z]):(/.*)?\Z", raw)
    if m:
        return (m.group(1).lower() + ":" + posixpath.normpath(m.group(2) or "/")).lower()
    if not raw.startswith("/"):
        return ""
    return posixpath.normpath(raw)


def opaque(path: str | Path) -> bool:
    """A bind source whose host folder can't be told (Docker Desktop's WSL
    bind-mount form, or not a path at all)."""
    raw = str(path or "").strip().replace("\\", "/")
    return not host_path(raw) or raw.startswith(_OPAQUE_PREFIXES)


def _real(path: str | Path) -> str | None:
    """``path`` with its links resolved, when it is a local path that exists
    (None otherwise)."""
    try:
        raw = str(path or "")
        if raw and os.path.exists(raw):
            return os.path.realpath(raw)
    except (OSError, ValueError):
        pass
    return None


def _under_plain(p: str, f: str) -> bool:
    return bool(p and f) and (p == f or p.startswith(f.rstrip("/") + "/"))


def under(path: str, folder: str | Path) -> bool:
    """``path`` (a bind source as Docker reports it) is ``folder`` or inside
    it. Both are also compared with their links resolved: a home that is a
    symlink, or was moved and linked back, whose Docker reports the resolved
    path still reads as this house's folder."""
    if opaque(path):
        return False
    paths = {host_path(path)}
    real_path = _real(path)
    if real_path:
        paths.add(host_path(real_path))
    folders = {host_path(folder)}
    real_folder = _real(folder)
    if real_folder:
        folders.add(host_path(real_folder))
    return any(_under_plain(p, f) for p in paths for f in folders)


Mounts = list[tuple[str, str]]
InspectMounts = Callable[[str], Awaitable["Mounts | None"]]
ListNames = Callable[[list[str]], Awaitable[list[str]]]
Remove = Callable[[str], Awaitable[None]]


async def _docker(*args: str, timeout: float = 20.0) -> tuple[int, str, str]:
    kwargs: dict = {}
    if sys.platform == "win32":  # pragma: no cover
        import subprocess

        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, **kwargs,
        )
    except OSError as e:
        raise DockerUnavailable(f"docker {args[0]}: {e}") from None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        try:
            await asyncio.wait_for(proc.wait(), timeout=10.0)
        except asyncio.TimeoutError:
            pass
        raise DockerUnavailable(f"docker {args[0]} took longer than {int(timeout)} s") from None
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


async def docker_mounts(name: str) -> Mounts | None:
    """``[(source, destination)]`` of container ``name``'s mounts; None when
    there is no such container. Raises :class:`DockerUnavailable` when
    Docker doesn't answer (then nothing may be decided)."""
    rc, out, err = await _docker("inspect", "--type", "container", "-f", "{{json .Mounts}}", "--", name)
    if rc != 0:
        if "No such" in err:
            return None
        raise DockerUnavailable(err.strip()[:200] or f"docker inspect exited {rc}")
    try:
        mounts = json.loads(out or "[]") or []
    except ValueError:
        raise DockerUnavailable("docker inspect gave no readable answer") from None
    return [(str(m.get("Source") or ""), str(m.get("Destination") or ""))
            for m in mounts if isinstance(m, dict)]


async def docker_names_where(filters: list[str]) -> list[str]:
    """Names of the containers ``docker ps -a`` lists with these filters."""
    args = ["ps", "-a"]
    for f in filters:
        args += ["--filter", f]
    rc, out, err = await _docker(*args, "--format", "{{.Names}}")
    if rc != 0:
        raise DockerUnavailable(err.strip()[:200] or f"docker ps exited {rc}")
    return [n.strip() for n in out.splitlines() if valid_base(n.strip())]


async def docker_remove(name: str) -> None:
    rc, _, err = await _docker("rm", "-f", "--", name, timeout=60.0)
    if rc != 0 and "No such" not in err:
        raise DockerUnavailable(err.strip()[:200] or f"docker rm exited {rc}")


def fh_root() -> Path:
    from domovoi.admin_auth import CONFIG_DIR

    return CONFIG_DIR / "friend-houses"


def _fh_dest(dest: str) -> bool:
    d = posixpath.normpath(dest or "/")
    return any(d == x or d.startswith(x + "/") for x in FH_DESTS)


def _fh_mounts(mounts: Mounts | None) -> Mounts:
    return [(s, d) for s, d in (mounts or []) if _fh_dest(d)]


def classify(src: str, folder: str | Path) -> str:
    """A Friend Houses mount source: ``"ours"`` (this house's folder),
    ``"other"`` (clearly ANOTHER house's friend-houses folder: a readable
    path ending in ``.domovoi/friend-houses``), or ``"uncertain"`` (a form
    that can't be read, or a folder that isn't recognisably a house's)."""
    if opaque(src):
        return "uncertain"
    if under(src, folder):
        return "ours"
    return "other" if _FH_FOLDER_RE.search(host_path(src)) else "uncertain"


# ─── the core's own legacy objects ────────────────────────────────────────

async def adopt_core_legacy(
    *,
    inspect: InspectMounts | None = None,
    root: Path | None = None,
    session_factory: Callable[[], Any] | None = None,
) -> str:
    """Decide, once, whether the bare-named Friend Houses containers an older
    core made are this house's:

    * one of them mounts this house's ``friend-houses`` folder at
      ``/var/lib/fh...``: adopted, all three keep their bare names;
    * none there, or every one there clearly mounts another folder:
      declined, suffixed names from now on (the Tor keys, in the folder,
      are untouched either way);
    * one mounts a folder whose source can't be read (Docker Desktop's WSL
      bind-mount form): nothing is recorded, Friend Houses stays stopped
      and Health says what to do (never a second Tor on the same keys);
    * Docker doesn't answer: nothing is recorded; tried again later.

    Returns ``"adopted"``, ``"declined"``, ``"decided"`` (already),
    ``"uncertain"`` or ``"unknown"``."""
    if decision(CORE, FH_GROUP) is not None:
        return "decided"
    look = inspect or docker_mounts
    folder = root or fh_root()
    ours = False
    uncertain: list[str] = []
    try:
        for base in FH_BASES:
            kinds = {classify(src, folder) for src, _ in _fh_mounts(await look(base))}
            if "ours" in kinds:
                ours = True
                break
            if "uncertain" in kinds:
                uncertain.append(base)
    except DockerUnavailable as e:
        log.warning("docker names: Friend Houses' containers not checked yet (%s); "
                    "tried again before they start", e)
        return "unknown"
    if not ours and uncertain:
        _STATE.fh_problem = (
            f"An older Friend Houses container ({', '.join(uncertain)}) is on this machine, but "
            "Docker doesn't say which folder it uses, so Domovoi can't tell whether it is this "
            "house's. Friend Houses stays off until that's settled. If this machine runs only one "
            f"Domovoi, remove it (docker rm -f {' '.join(uncertain)}): its keys are kept in this "
            "house's own folder, and Domovoi makes a new one.")
        _say("fh-uncertain", "%s", _STATE.fh_problem)
        return "uncertain"
    _STATE.fh_problem = None
    stood = await decide(CORE, FH_GROUP, FH_BASES, ours, session_factory)
    return "adopted" if stood else "declined"


async def remove_fh_orphans(
    *,
    list_names: ListNames | None = None,
    inspect: InspectMounts | None = None,
    remove: Remove | None = None,
    root: Path | None = None,
) -> list[str]:
    """Friend Houses containers named for ANOTHER suffix that mount this
    house's folder: left by this house under an identity it no longer has
    (a lost row, an old dump). They use this house's keys, so they are this
    house's: removed, so a second Tor never runs on the same keys. Returns
    the names removed. Raises :class:`DockerUnavailable`."""
    sfx = suffix()
    if sfx is None:
        return []
    names = list_names or docker_names_where
    look = inspect or docker_mounts
    rm = remove or docker_remove
    folder = root or fh_root()
    removed: list[str] = []
    for base in FH_BASES:
        for name in await names([f"name=^/?{base}-"]):
            rest = name[len(base):]
            if not _SUFFIXED_RE.fullmatch(rest) or rest == f"-{sfx}":
                continue
            if any(under(src, folder) for src, _ in _fh_mounts(await look(name))):
                await rm(name)
                removed.append(name)
                log.warning("docker names: removed %s, this house's container from an earlier "
                            "identity (it used this house's Friend Houses keys)", name)
    return removed


async def check_copy(
    *,
    inspect: InspectMounts | None = None,
    root: Path | None = None,
    session_factory: Callable[[], Any] | None = None,
    file: Path | None = None,
) -> bool:
    """Whether this house is a copy of another on the same machine (a backup
    restored next to the house it came from). Only this house's own Friend
    Houses containers are looked at (the three names with its suffix), and
    only their Friend Houses mounts (exact destinations). A copy is when
    they clearly use ANOTHER house's friend-houses folder (a readable path
    ending in ``.domovoi/friend-houses``) and none uses this house's: then a
    new identity is taken before anything is created (:func:`reidentify`).
    A source that can't be read or isn't recognisably a house's folder
    proves nothing: a Health line, no new identity. Returns True when it
    took one. Raises :class:`DockerUnavailable`."""
    sfx = suffix()
    if sfx is None:
        return False
    look = inspect or docker_mounts
    folder = root or fh_root()
    seen: dict[str, list[tuple[str, str]]] = {"ours": [], "other": [], "uncertain": []}
    moved_fh = (Path(_STATE.moved_from) / "friend-houses") if _STATE.moved_from else None
    for base in FH_BASES:
        name = f"{base}-{sfx}"
        for src, _ in _fh_mounts(await look(name)):
            kind = classify(src, folder)
            if (kind == "other" and moved_fh is not None and under(src, moved_fh)
                    and await _is_gone(str(_STATE.moved_from))):
                # This house's own folder before a move (gone, and the
                # identity file came from it with its salt): not a copy.
                kind = "ours"
            seen[kind].append((name, src))
    _STATE.copy_doubt = False
    if seen["ours"] or not seen["other"]:
        if seen["uncertain"] and not seen["ours"]:
            name, src = seen["uncertain"][0]
            _STATE.copy_problem = (
                f"Domovoi can't tell which house's files its container {name} uses ({src}), so it "
                "can't rule out that this house is a copy of another Domovoi on this machine. It "
                "carries on as it is. If this house was restored from another's backup on the "
                f"same machine, remove that container (docker rm -f {name}).")
            _say("copy-uncertain", "%s", _STATE.copy_problem)
        else:
            _STATE.copy_problem = None
        return False
    if seen["uncertain"]:
        name, src = seen["uncertain"][0]
        _STATE.copy_doubt = True
        _STATE.copy_problem = (
            f"Domovoi's container {name} uses another house's files, and {src}, which it can't "
            "place: it can't tell whether this house is a copy of another Domovoi on this "
            "machine, so it changes nothing. If this house was restored from another's backup "
            f"on the same machine, remove that container (docker rm -f {name}).")
        _say("copy-uncertain", "%s", _STATE.copy_problem)
        return False
    name, src = seen["other"][0]
    old = sfx
    await reidentify(session_factory, file=file, copy=True, copy_from=src,
                     former_iid=_STATE.instance_id)
    _STATE.copy_problem = None
    _STATE.notice = (f"This house was a copy of the Domovoi whose files are in {src}, so it took a "
                     f"Docker identity of its own ({suffix()}); its rooms' music players are made "
                     "anew.")
    _say("copy", "This house is a copy of another Domovoi on this machine (its container %s "
         "belongs to the house whose files are in %s). It now has a Docker identity of its "
         "own (%s, was %s), so the two never share a container; its rooms' music players "
         "and Friend Houses are made anew.", name, src, suffix(), old)
    return True


async def reidentify(session_factory: Callable[[], Any] | None = None, *,
                     file: Path | None = None, new: str | None = None,
                     keep_volumes: dict[str, str] | None = None,
                     former: str | None = None, copy: bool = False,
                     copy_from: str | None = None,
                     former_iid: str | None = None) -> str:
    """A new identity: a new uuid (``new``: this one), no adoption decisions
    (they named the old identity's objects), and every room's player named
    for the new suffix. ``keep_volumes`` (room -> volume): rooms whose old
    player was this house's own keep its volume (recorded in
    ``mpd_rooms.volume_name``; a volume can't be renamed); every other room
    gets the new suffix's volume (a copy never takes the original's).
    ``former``: the suffix before (``new-identity``), kept in the identity
    file so an unstamped player under it is never taken for another
    house's. ``copy``: the core proved this house a copy of another on this
    machine (the automatic paths, never ``new-identity`` by hand): it is
    marked so for good, and no plugin adopts a bare name here again
    (:func:`decide`); ``copy_from`` (where the original is) and
    ``former_iid`` (the identity this house had before) are recorded with
    the mark, the first sighting winning (:func:`clear_copy_mark` looks
    there). Returns the new suffix."""
    from sqlalchemy import text

    keep = dict(keep_volumes or {})
    factory = session_factory or _session
    new = new or str(uuid.uuid4())
    new_sfx = new.replace("-", "")[:SUFFIX_LEN]
    async with _lock():
        async with factory() as s:
            await s.execute(text("UPDATE house_identity SET instance_id = :iid WHERE id = 1"),
                            {"iid": new})
            if copy:
                await s.execute(text(
                    "UPDATE house_identity SET found_copy_at = coalesce(found_copy_at, now()), "
                    "found_copy_from = coalesce(found_copy_from, :f), "
                    "found_copy_iid = coalesce(found_copy_iid, :i) WHERE id = 1"),
                    {"f": copy_from or None, "i": former_iid or None})
                mark = (await s.execute(text(
                    "SELECT found_copy_from, found_copy_iid FROM house_identity WHERE id = 1"))).first()
            await s.execute(text("DELETE FROM docker_adoptions"))
            rooms = [str(r[0]) for r in (await s.execute(text("SELECT room_id FROM mpd_rooms"))).all()]
            if rooms:
                from domovoi import mpd_provisioner

                for room in rooms:
                    await s.execute(
                        text("UPDATE mpd_rooms SET container_name = :n, volume_name = :v "
                             "WHERE room_id = :r"),
                        {"n": f"{mpd_provisioner._bare_container_name(room)}-{new_sfx}",
                         "v": keep.get(room), "r": room},
                    )
        _STATE.instance_id = new
        _STATE.decisions = {}
        if copy:
            _STATE.found_copy = True
            _STATE.found_copy_from = (mark[0] or None) if mark else None
            _STATE.found_copy_iid = (mark[1] or None) if mark else None
        if former:
            _STATE.former_suffix = former
            _STATE.former_at = float(int(time.time()))
    _EXTRA_OWN.clear()
    # What this process remembers of the rooms' players named them for the
    # old identity: forgotten, so nothing starts an old player.
    from domovoi import mpd_provisioner

    mpd_provisioner.forget_container_names()
    for room, volume in keep.items():
        mpd_provisioner.note_volume(room, volume)
    write_identity_file((), file)
    return new_sfx


async def _note_room_names(session_factory: Callable[[], Any] | None = None) -> None:
    """The rooms' players (and volumes) made by an older core, under bare
    names: this house's, for the identity file (the uninstall)."""
    from sqlalchemy import text

    from domovoi import mpd_provisioner

    factory = session_factory or _session
    async with factory() as s:
        rows = (await s.execute(text("SELECT room_id, container_name FROM mpd_rooms"))).all()
    sfx = suffix()
    for room, container in rows:
        if container and not (sfx and str(container).endswith("-" + sfx)):
            note_own([str(container), mpd_provisioner._volume_name(str(room), str(container))])


async def fh_ready() -> None:
    """Before Friend Houses creates, starts, stops or asks about a
    container: the house knows its identity and whether its legacy
    containers are adopted, so it never makes a second Tor on the same keys
    and never reports "stopped" for a container it didn't look at. Raises
    :class:`IdentityUnknown` or :class:`DockerUnavailable` while it can't
    know. Where nothing is required (tests, tools): nothing to wait for."""
    if not _STATE.required and not loaded():
        return
    require()
    if unresolved():
        # Its containers' names may be the other copy's: none is made,
        # started, stopped or removed until that is settled (DKR-4).
        raise DockerUnavailable(create_refusal() or "this house may be a copy of another")
    if decision(CORE, FH_GROUP) is not None:
        return
    outcome = await adopt_core_legacy()
    if outcome == "unknown":
        raise DockerUnavailable("Docker isn't answering, so the Friend Houses containers' names "
                                "aren't known yet")
    if outcome == "uncertain":
        raise DockerUnavailable(_STATE.fh_problem or "the Friend Houses containers' names aren't known")


async def fh_stop_ready() -> None:
    """Before Friend Houses STOPS a container: as :func:`fh_ready`, except
    that an open copy question doesn't hold the stop back. The owner's
    answer (2026-12-06), privacy first: while Domovoi can't tell whether
    this house is a copy of another, its Tor is always stopped, under this
    house's name for it, even though that container may be the other
    copy's (whose Friend Houses then stops too until it is settled; Health
    says so). Only a stop: nothing is made, started or removed meanwhile."""
    if not _STATE.required and not loaded():
        return
    require()
    if unresolved():
        return
    await fh_ready()


# ─── boot ─────────────────────────────────────────────────────────────────

def _docker_present() -> bool:
    return shutil.which("docker") is not None


async def settle(*, use_docker: bool) -> bool:
    """One go at knowing the house's names: read the identity, check this
    house isn't a copy, decide about the core's legacy containers, write the
    identity file. True when the identity is known and checked."""
    if not loaded():
        try:
            await load()
        except Exception as e:  # noqa: BLE001 — retried
            _STATE.problem = ("Domovoi can't read this house's Docker identity from its database "
                              f"({str(e)[:160]}), so it makes, starts or removes no container until "
                              "it can. It keeps trying.")
            _say("load", "%s", _STATE.problem)
            return False
    if not _STATE.verified:
        if use_docker and _docker_present():
            try:
                if not await check_copy():
                    await check_home_copy()
            except DockerUnavailable as e:
                _STATE.problem = ("Docker isn't answering, so Domovoi can't yet check this house's "
                                  f"containers ({str(e)[:160]}); it makes none until it can.")
                _say("verify", "%s", _STATE.problem)
                return False
        _STATE.verified = True
    _STATE.problem = None
    if use_docker and _docker_present():
        try:
            await adopt_core_legacy()
            await remove_fh_orphans()
        except Exception as e:  # noqa: BLE001 — tried again before Friend Houses starts
            log.warning("docker names: the core's legacy containers not settled yet: %s", e)
        try:
            await settle_room_players()
        except Exception as e:  # noqa: BLE001 — the warm still goes on; said below if it can't bind
            log.warning("docker names: the rooms' older players not settled: %s", e)
    try:
        await _note_room_names()
    except Exception as e:  # noqa: BLE001
        log.warning("docker names: the rooms' older names not read: %s", e)
    write_identity_file(_EXTRA_OWN)
    return True


# ─── a copy of a house without Friend Houses (the home stamp) ─────────────

Rows = list[tuple[str, str, str, "float | None"]]
ListStamped = Callable[[str], Awaitable[Rows]]


def parse_created(text: str) -> float | None:
    """``docker ps``'s CreatedAt (``2026-12-04 10:11:12 +0000 UTC``) as epoch
    seconds; None when it isn't that shape."""
    from datetime import datetime

    m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)? ([+-]\d{4})", (text or "").strip())
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S %z").timestamp()
    except ValueError:
        return None


async def docker_stamped(sfx: str) -> Rows:
    """``[(name, home stamp, home dir, created)]`` of the containers labelled
    with suffix ``sfx``. Raises :class:`DockerUnavailable`."""
    rc, out, err = await _docker(
        "ps", "-a", "--filter", f"label={HOUSE_LABEL}={sfx}", "--format",
        '{{.Names}}|{{.Label "' + HOME_LABEL + '"}}|{{.CreatedAt}}|{{.Label "' + HOME_DIR_LABEL + '"}}')
    if rc != 0:
        raise DockerUnavailable(err.strip()[:200] or f"docker ps exited {rc}")
    rows: Rows = []
    for line in out.splitlines():
        name, _, rest = line.partition("|")
        stamp, _, rest = rest.partition("|")
        created, _, home_dir = rest.partition("|")
        if valid_base(name.strip()):
            rows.append((name.strip(), stamp.strip(), home_dir.strip(), parse_created(created)))
    return rows


async def check_home_copy(
    *,
    list_stamped: ListStamped | None = None,
    session_factory: Callable[[], Any] | None = None,
    file: Path | None = None,
    may_reidentify: bool = True,
) -> bool:
    """A copy of this house on the same machine, found without Friend Houses
    (a Windows core never runs it): a container with this house's suffix
    whose home stamp is another data folder's. It counts only when it is
    clear: the stamp is well formed, it names a folder that is not this
    house's, that folder exists and its docker-names.txt holds THIS house's
    identity (the original house lives there), the container was made
    BEFORE this folder became a house (the original's, not one a copy made
    later), and no container carries this house's own stamp (a house that
    already made its own is the original). Then a new identity
    (:func:`reidentify`). Unstamped containers (made before the stamp, the
    older houses' bare ones) are ignored; anything else that doesn't match
    is a Health line, never an action. Returns True when it took one.
    Raises :class:`DockerUnavailable`."""
    sfx = suffix()
    if sfx is None or not _STATE.home or not _STATE.home_dir:
        return False
    rows = await (list_stamped or docker_stamped)(sfx)
    clear: tuple[str, str] | None = None
    unsure: tuple[str, str] | None = None
    # Every container that holds the doubt, not only the first: the line
    # names them all, so removing the one it named clears it.
    doubts: list[tuple[str, str]] = []
    mine = host_path(_STATE.home_dir)
    own_stamped = any(stamp == _STATE.home for _, stamp, _, _ in rows)
    since = _STATE.home_since
    moved: tuple[str, str] | None = None
    for name, stamp, home_dir, created in rows:
        if not stamp or stamp == _STATE.home:
            continue                      # unstamped, or made here
        if not re.fullmatch(r"[0-9a-f]{%d}" % HOME_STAMP_LEN, stamp) or opaque(home_dir):
            unsure = unsure or (name, home_dir or "?")
            doubts.append((name, home_dir or "?"))
            continue
        other = _real(home_dir) or home_dir
        if host_path(other) == mine:
            continue                      # this folder: a reinstall here, same house
        other_iid = await read_other_identity(Path(other) / IDENTITY_FILE_NAME)
        older = created is not None and since is not None and created < since
        if other_iid is not None and other_iid == _STATE.instance_id and older and not own_stamped:
            clear = clear or (name, other)
            doubts.append((name, home_dir))   # holds it too, while no new identity is taken
        elif (other_iid is None and _STATE.home_salt
              and stamp == home_stamp(home_dir, _STATE.home_salt)
              and await _is_gone(home_dir)):
            # This house's own stamp for a folder that is gone: the data
            # folder moved (the salt travelled with it). The container is
            # made again for the new folder; nothing to tell anyone.
            moved = moved or (name, home_dir)
        else:
            unsure = unsure or (name, home_dir)
            doubts.append((name, home_dir))
    if clear and not may_reidentify:
        # The minute look of a running core: a new identity is only ever
        # taken at boot, before anything is made. The doubt stays said,
        # naming what holds it NOW (DKR-4c re-run: the line kept a container
        # removed a minute before, because the original's docker-names.txt
        # was readable again and this branch returned before rewriting it).
        _STATE.home_problem = doubt_line(doubts)
        return False
    if clear:
        name, other = clear
        old = sfx
        await reidentify(session_factory, file=file, copy=True, copy_from=other,
                         former_iid=_STATE.instance_id)
        _STATE.home_problem = None
        _STATE.notice = (f"This house was a copy of the Domovoi in {other} (same identity), so it "
                         f"took a Docker identity of its own ({suffix()}); its rooms' music "
                         "players are made anew.")
        _say("home-copy", "This house is a copy of another Domovoi on this machine: its "
             "container %s was made by the house whose files are in %s, which has this house's "
             "identity. It now has a Docker identity of its own (%s, was %s), so the two never "
             "share a container; its rooms' music players are made anew.",
             name, other, suffix(), old)
        return True
    if moved and not unsure and (may_reidentify or _STATE.move_note is None):
        log.info("docker names: the data folder moved from %s to %s; the room players are being "
                 "remade for the new folder (%s first)", moved[1], _STATE.home_dir, moved[0])
        # Also a soft line on Health while the old folder's containers
        # remain: a plain move clears it within minutes, but a copy of this
        # house running from another folder (the original renamed, or on a
        # disk that isn't mounted) looks the same from here, and two houses
        # with one identity remake each other's players.
        old_stamp = next((stamp for n, stamp, d, _ in rows if (n, d) == moved), "")
        _STATE.move_note = (moved[1], old_stamp, (
            f"This house's data folder moved from {moved[1]} to {_STATE.home_dir}; its room "
            "players are being remade. If a copy of this house is running from another folder, "
            "give one of them a new identity (docs/LINUX_HOST.md, \"A copy of a house on the "
            "same machine\")."))
        _start_move_watch()
    if unsure:
        _STATE.home_problem = doubt_line(doubts or [unsure])
        _say("home-unsure", "%s", _STATE.home_problem)
        _start_home_watch()
    else:
        if _STATE.home_problem is not None:
            log.warning("docker names: the doubt about this house's containers is settled; "
                        "missing room players are made now")
            _STATE.home_problem = None
            if not unresolved():
                _start_settled()
        _STATE.home_problem = None
    return False


def doubt_line(doubts: list[tuple[str, str]]) -> str:
    """The Health line of the home-stamp doubt, naming EVERY container that
    holds it (``[(name, its data folder)]``)."""
    names = [n for n, _ in doubts]
    rm = " ".join(names)
    if len(doubts) == 1:
        name, where = doubts[0]
        which = f"Domovoi's container {name} was made from another data folder ({where})"
        check = f"Check which house {name} serves. If it is this house's own"
        remove = f"remove it (docker rm -f {rm})"
    else:
        listed = "; ".join(f"{n} ({w})" for n, w in doubts)
        which = (f"Domovoi's containers {listed} were made from another data folder")
        check = "Check which house each serves. If they are this house's own"
        remove = f"remove them all (docker rm -f {rm})"
    return (
        f"{which} than this house's, and Domovoi can't tell whether this house is a copy of "
        "another Domovoi on this machine, so until that is settled it changes and makes no "
        "container (rooms whose music player is missing stay without one). "
        f"{check}, left from a data folder this house moved away from, {remove}: Domovoi looks "
        "again every minute and goes on by itself. If this house is a copy of the one in that "
        "folder, stop this house's core and give it a Docker identity of its own (python -m "
        "domovoi.docker_names new-identity; docs/LINUX_HOST.md, \"A copy of a house on the "
        "same machine\").")


def _start_settled() -> None:
    """The doubt settled in a running core: the room players it held back
    (domovoi/mpd_provisioner.py doubt_settled), in the background."""
    if not _STATE.runs_rooms:
        return                       # tests, tools: nothing runs rooms
    if _STATE.settle_task is not None and not _STATE.settle_task.done():
        return
    from domovoi import mpd_provisioner

    try:
        _STATE.settle_task = asyncio.get_running_loop().create_task(mpd_provisioner.doubt_settled())
    except RuntimeError:
        pass


MOVE_RECHECK_SEC = 60.0


async def recheck_move(list_stamped: ListStamped | None = None) -> bool:
    """The soft move line: still any container stamped for the old folder?
    Clears the line when none is left. True while it stays."""
    note = _STATE.move_note
    sfx = suffix()
    if note is None or sfx is None:
        return False
    rows = await (list_stamped or docker_stamped)(sfx)
    if any(stamp == note[1] for _, stamp, _, _ in rows):
        return True
    _STATE.move_note = None
    log.info("docker names: no container of the old data folder %s is left", note[0])
    return False


async def _move_watch_loop() -> None:
    while _STATE.move_note is not None:
        await asyncio.sleep(MOVE_RECHECK_SEC)
        try:
            await recheck_move()
        except Exception as e:  # noqa: BLE001 — looked at again next time
            log.debug("docker names: the old folder's containers not looked at: %s", e)


async def _home_watch_loop() -> None:
    """Look at the home stamps again every minute: in a running core with
    Docker always, elsewhere while the doubt is open. An admin who removed
    the container a doubt names needn't restart the core, and a doubt that
    appears while the house runs (another copy made a container under this
    house's names) is noticed within a minute, not at the next boot. When
    the question opens or settles, Friend Houses is told at once: it goes
    dark while it is open (the owner's answer, 2026-12-06), and starts
    again once it is settled."""
    while _STATE.home_problem is not None or _STATE.runs_rooms:
        await asyncio.sleep(MOVE_RECHECK_SEC)
        if not ready():
            continue                       # the boot's own check comes first
        was = unresolved()
        try:
            await check_home_copy(may_reidentify=False)
        except Exception as e:  # noqa: BLE001 — looked at again next time
            log.debug("docker names: the home stamps not looked at again: %s", e)
        if unresolved() != was:
            _tell_friend_houses()


def _tell_friend_houses() -> None:
    """The copy question opened or settled: Friend Houses reconciles now
    (it stops its Tor while the question is open, and starts again after)."""
    try:
        from domovoi.friend_houses import service

        service.schedule_reconcile()
    except Exception as e:  # noqa: BLE001 — its own retry looks again within minutes
        log.debug("docker names: Friend Houses not told about the copy question: %s", e)


def _start_home_watch() -> None:
    if _STATE.home_watch is not None and not _STATE.home_watch.done():
        return
    try:
        _STATE.home_watch = asyncio.get_running_loop().create_task(_home_watch_loop())
    except RuntimeError:
        pass


def _start_move_watch() -> None:
    if _STATE.move_watch is not None and not _STATE.move_watch.done():
        return
    try:
        _STATE.move_watch = asyncio.get_running_loop().create_task(_move_watch_loop())
    except RuntimeError:
        pass


def core_answers(port: int, host: str = "127.0.0.1", timeout: float = 1.0) -> bool:
    """Whether something answers on this house's core port (its core runs)."""
    import socket

    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


async def _room_renames(new_sfx: str) -> list[tuple[str, str, str]]:
    """``[(room, its player now, its player after)]``."""
    from sqlalchemy import text

    from domovoi import mpd_provisioner

    async with _session() as s:
        rows = (await s.execute(text(
            "SELECT room_id, container_name FROM mpd_rooms ORDER BY room_id"))).all()
    return [(str(r), str(c), f"{mpd_provisioner._bare_container_name(str(r))}-{new_sfx}")
            for r, c in rows]


async def new_identity_cli(argv: list[str] | None = None, *, file: Path | None = None,
                           port: int | None = None, stdin: Any = None,
                           out: Callable[[str], None] = print,
                           inspect: Inspected | None = None,
                           copy: Callable[..., Awaitable[None]] | None = None) -> int:
    """``python -m domovoi.docker_names new-identity [--yes] [--core-is-stopped]``:
    give THIS house a new Docker identity (two copies of one house running:
    run it on one of them). Its rooms' players are renamed for the new suffix
    and made anew at its next start; the other house's containers are left
    alone. Returns the exit code.

    The house's core must be stopped: a core still running keeps the old
    suffix in memory and would strand its players. So it refuses while the
    core's port (``settings.core_port`` on 127.0.0.1) answers (the core keeps
    no lock or pid file); ``--core-is-stopped`` overrides that check when it
    can't tell (another program on the port). It says what it will do and
    asks, unless ``--yes``; with no terminal to ask at and no ``--yes``, it
    refuses."""
    import argparse

    ap = argparse.ArgumentParser(prog="python -m domovoi.docker_names")
    ap.add_argument("command", choices=["new-identity"])
    ap.add_argument("--yes", action="store_true", help="don't ask")
    ap.add_argument("--core-is-stopped", action="store_true",
                    help="skip the check that this house's core isn't running")
    ns = ap.parse_args(argv)
    if port is None:
        from domovoi.config import settings

        port = int(settings.core_port)
    if not ns.core_is_stopped and core_answers(port):
        out(f"Refused: this house's core is running (something answers on 127.0.0.1:{port}). Stop it "
            "first (sudo systemctl stop domovoi-core), then run this again. If that port is "
            "another program's and the core is stopped, add --core-is-stopped.")
        return 2
    p = file or identity_file()
    old = await load(file=p)
    new = str(uuid.uuid4())
    new_sfx = new.replace("-", "")[:SUFFIX_LEN]
    rooms = await _room_renames(new_sfx)
    look = inspect or docker_player
    plan: list[tuple[str, str, str, str, str | None]] = []   # room, now, after, kind, volume
    docker_ok = True
    for room, now, after in rooms:
        try:
            info = await look(now)
        except DockerUnavailable:
            docker_ok = False
            info = None
        if info is None:
            plan.append((room, now, after, "absent" if docker_ok else "unknown", None))
            continue
        kind, _why = classify_player(info)
        plan.append((room, now, after, kind, info.get("volume")))
    out(f"This house's Docker identity goes from {old} to {new_sfx}.")
    if not plan:
        out("It has no room players.")
    for room, now, after, kind, volume in plan:
        if kind == "ours":
            out(f"  {room}: its player {now} is this house's: stopped now, and its data "
                f"({volume or 'its volume'}) copied into a new volume for {after}; the old player is "
                "removed and the old volume left to the other copy of this house. At the next start "
                f"{after} is made on the new volume, with the room's queue and playlists. If the copy "
                "fails, the room stays off (its data untouched) and the next start tries again.")
        elif kind == "other":
            out(f"  {room}: {now} belongs to another copy of this house: left alone. At the next "
                f"start a new player {after} is made, with a new, empty volume.")
        elif kind == "unclear":
            out(f"  {room}: Domovoi can't tell whose {now} is: left alone (Health says so). A new "
                f"player {after} is made at the next start, but it can't take the room's ports "
                f"while {now} runs.")
        elif kind == "absent":
            out(f"  {room}: no player now; a new one, {after}, is made at the next start.")
        else:
            out(f"  {room}: Docker isn't answering, so {now} is looked at at the next start "
                f"(this house's: removed, keeping its volume; otherwise left alone).")
    out("The other house's containers are left alone.")
    if not ns.yes:
        stream = stdin if stdin is not None else sys.stdin
        if not (hasattr(stream, "isatty") and stream.isatty()):
            out("Refused: there is no terminal to confirm at. Run it again with --yes.")
            return 2
        out("Type yes to go on: ")
        answer = stream.readline()
        if not answer:
            # End of input at once (Windows counts NUL as a terminal): no
            # one to ask.
            out("Refused: there is no terminal to confirm at (no answer could be read). Run it "
                "again with --yes.")
            return 2
        if answer.strip().lower() != "yes":
            out("Stopped; nothing was changed.")
            return 1
    from domovoi import mpd_provisioner

    keep: dict[str, str] = {}
    for room, now, after, kind, volume in plan:
        if kind != "ours":
            continue
        await _docker("stop", "-t", "10", "--", now, timeout=40.0)
        if not volume:
            continue
        target = mpd_provisioner.derived_volume_name(room, after)
        try:
            stopped = await look(now)
            if stopped is not None and stopped.get("running"):
                raise DockerUnavailable(f"{now} didn't stop")
            await (copy or copy_volume)(volume, target, house=new_sfx)
            again = await look(now)
            if again is not None and (again.get("running") or str(again.get("started_at") or "")
                                      != str((stopped or {}).get("started_at") or "")):
                # Started again during the copy (the other copy of this
                # house): the copy is discarded, never used.
                await _docker("volume", "rm", "--", target, timeout=60.0)
                raise DockerUnavailable(f"{now} was started again during the copy (the other copy "
                                        "of this house uses it); the copy was discarded")
        except DockerUnavailable as e:
            _STATE.pending_rooms[room] = volume
            out(f"  {room}: its data couldn't be copied ({e}); the room stays off, its old player "
                "stopped and its data untouched, and the next start tries again (Health says so).")
            continue
        rc, _, err = await _docker("rm", "-f", "--", now, timeout=60.0)
        if rc != 0 and "No such" not in err:
            out(f"  {room}: {now} couldn't be removed ({err.strip()[:120]}); it is looked at again "
                "at the next start.")
        keep[room] = target
    await reidentify(file=p, new=new, keep_volumes=keep, former=old)
    out(f"Done: this house's new Docker suffix is {new_sfx}. Start its core again.")
    return 0


# ─── a room's older players (after a new identity) ───────────────────────

Inspected = Callable[[str], Awaitable["dict[str, Any] | None"]]


async def docker_player(name: str) -> dict[str, Any] | None:
    """``{"labels": {...}, "volume": <its /var/lib/mpd volume>}`` of a
    container (None: no such container). Raises :class:`DockerUnavailable`."""
    rc, out, err = await _docker(
        "inspect", "--type", "container", "-f",
        "{{json .Config.Labels}}|{{json .Mounts}}|{{.State.Running}}|{{.State.StartedAt}}", "--", name)
    if rc != 0:
        if "No such" in err:
            return None
        raise DockerUnavailable(err.strip()[:200] or f"docker inspect exited {rc}")
    labels_raw, _, rest = out.strip().partition("|")
    mounts_raw, _, rest = rest.partition("|")
    running_raw, _, started = rest.partition("|")
    try:
        labels = json.loads(labels_raw or "{}") or {}
        mounts = json.loads(mounts_raw or "[]") or []
    except ValueError:
        raise DockerUnavailable("docker inspect gave no readable answer") from None
    volume = next((str(m.get("Name")) for m in mounts if isinstance(m, dict)
                   and m.get("Type") == "volume" and m.get("Destination") == "/var/lib/mpd"
                   and m.get("Name")), None)
    return {"labels": labels if isinstance(labels, dict) else {}, "volume": volume,
            "running": running_raw.strip() == "true", "started_at": started.strip()}


def classify_player(info: dict[str, Any]) -> tuple[str, str]:
    """Whose an older player of one of this house's rooms is: ``("ours",
    why)`` (stamped for this house's own data folder), ``("other", why)``
    (stamped for another folder, or labelled for another house that isn't
    this house's former self), or ``("unclear", why)``."""
    labels = info.get("labels") or {}
    stamp = str(labels.get(HOME_LABEL) or "")
    home_dir = str(labels.get(HOME_DIR_LABEL) or "")
    house = str(labels.get(HOUSE_LABEL) or "")
    # (Two dev lanes sharing one data folder look like one house here; not a
    # production setup.)
    if stamp and _STATE.home and stamp == _STATE.home:
        return "ours", "it carries this house's home stamp"
    if home_dir and _STATE.home_dir and not opaque(home_dir):
        resolved = _real(home_dir) or home_dir
        if host_path(resolved) == host_path(_STATE.home_dir):
            return "ours", "it was made for this house's data folder"
        return "other", f"it was made for another data folder ({home_dir})"
    if house and house != suffix() and house != _STATE.former_suffix:
        return "other", f"it is labelled for another house ({house})"
    if not house:
        return "unclear", "it carries no house label (made before 1.6.0)"
    return "unclear", "it carries no home stamp to tell which copy of this house made it"


def _room_olds(names_found: list[str], bare: str, current: str, other_bares: set[str]) -> list[str]:
    """The older players of ONE room among ``names_found``: exactly its bare
    name, or its bare name and one 8-hex suffix; never the room's current
    player, nor a name that is (or is under) another room's bare name (a room
    whose id itself ends in -<8 hex>)."""
    pattern = re.compile(re.escape(bare) + r"(?:-[0-9a-f]{%d})?\Z" % SUFFIX_LEN)
    out = []
    for n in names_found:
        if n == current or not pattern.match(n):
            continue
        if any(n == ob or (n.startswith(ob + "-") and _SUFFIXED_RE.fullmatch(n[len(ob):]))
               for ob in other_bares if ob != bare):
            continue
        out.append(n)
    return out


async def copy_volume(old: str, new: str, *, house: str, image: str | None = None) -> None:
    """Copy a room's data volume ``old`` into a new volume ``new`` (labelled
    for ``house``), keeping owners and times: a one-off container of the
    music player image, no network, only the rights to copy with owners.
    Raises :class:`DockerUnavailable` when anything fails (the caller then
    doesn't switch the room)."""
    from domovoi.config import settings

    img = image or settings.mpd_image_tag
    rc, _, err = await _docker("volume", "create", "--label", f"{HOUSE_LABEL}={house}", new, timeout=30.0)
    if rc != 0:
        raise DockerUnavailable(f"creating the volume {new} failed: {err.strip()[:200]}")
    cname = f"domovoi-mpd-volcopy-{house or 'x'}-{uuid.uuid4().hex[:8]}"
    try:
        rc, _, err = await _copy_run(cname, old, new, house, img)
    except DockerUnavailable:
        # Timed out: the copy may still be running; never two on one volume.
        await _docker("rm", "-f", "--", cname, timeout=60.0)
        raise
    if rc != 0:
        await _docker("rm", "-f", "--", cname, timeout=60.0)
        raise DockerUnavailable(f"copying the volume {old} into {new} failed: {err.strip()[:200]}")


async def _copy_run(cname: str, old: str, new: str, house: str, img: str) -> tuple[int, str, str]:
    return await _docker(
        "run", "--rm", "--name", cname, "--pull", "never", "--network", "none", "--user", "0:0",
        "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE", "--cap-add", "FOWNER",
        "--security-opt", "no-new-privileges", "--memory", "128m", "--pids-limit", "32",
        "--label", "org.domovoi.owner=core", "--label", "org.domovoi.role=room-player-volume-copy",
        "--label", f"{HOUSE_LABEL}={house}",
        "-v", f"{old}:/from:ro", "-v", f"{new}:/to",
        "--entrypoint", "cp", img, "-a", "/from/.", "/to/",
        timeout=600.0,
    )


def held_containers() -> set[str]:
    """The current player names of rooms held back (:func:`settle_room_players`):
    the music provisioner makes none of them until the hold is lifted."""
    return set(_STATE.room_hold_names.values())


def _hold(room: str, current: str, why: str, *, say: bool = True) -> None:
    """Hold a room: none of its players is made or started until lifted."""
    _STATE.room_hold_names[room] = current
    _STATE.room_holds[room] = why
    if say:
        _say(f"room-hold:{room}:{why[:40]}", "%s", why)


def _lift(room: str) -> bool:
    was = room in _STATE.room_hold_names
    _STATE.room_hold_names.pop(room, None)
    _STATE.room_holds.pop(room, None)
    return was


def _copy_command(src: str, target: str) -> str:
    from domovoi.config import settings

    return (f"docker run --rm --network none -v {src}:/from:ro -v {target}:/to "
            f"--entrypoint cp {settings.mpd_image_tag} -a /from/. /to/")


def _started_epoch(started: str) -> float | None:
    from datetime import datetime

    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", started or "")
    if not m or started.startswith("0001-"):
        return None
    try:
        from datetime import timezone

        return datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


async def settle_room_players(
    *,
    list_names: ListNames | None = None,
    inspect: Inspected | None = None,
    session_factory: Callable[[], Any] | None = None,
    copy: Callable[..., Awaitable[None]] | None = None,
) -> dict[str, list[tuple[str, str]]]:
    """At boot (and again until every room is settled), before the rooms'
    players start: a room's older players of THIS house (what is left after
    ``new-identity``) are dealt with before the new player binds the room's
    ports. A room with no older player of this house is never inspected,
    held or touched by this step: the owner's house, with its bare players
    and no new identity, goes on exactly as before.

    For a room with one: the room is HELD first (none of its players is
    made or started, :func:`held_containers`), then the older player is
    stopped, its data COPIED into the room's volume under the current name
    (the other copy of the house keeps the old volume), the volume recorded
    in ``mpd_rooms.volume_name``, the older player removed, and the hold
    lifted: only then is the room warmed. Anything unexpected keeps the hold
    (a Health line, retried with the backoff):

    * the copy fails, or Docker doesn't answer;
    * the older player runs again, or started after ``new-identity`` (the
      other copy of the house uses it: never fought over);
    * no older player of the former suffix and the room's volume already
      exists (a partial earlier copy: never recorded as done).

    Another copy's older players are left alone; one that can't be placed
    is left alone with a Health line. Returns ``{"ours"|"other"|"unclear"|
    "held": [(room, container)]}``."""
    from sqlalchemy import text

    from domovoi import mpd_provisioner
    from domovoi.config import settings

    factory = session_factory or _session
    names = list_names or docker_names_where
    look = inspect or docker_player
    do_copy = copy or copy_volume
    found: dict[str, list[tuple[str, str]]] = {"ours": [], "other": [], "unclear": [], "held": []}
    async with factory() as s:
        rows = (await s.execute(text(
            "SELECT room_id, container_name, volume_name, control_port, http_port "
            "FROM mpd_rooms ORDER BY room_id"))).all()
    bares = {mpd_provisioner._bare_container_name(str(r[0])) for r in rows}
    former = _STATE.former_suffix
    try:
        listed = await names([f"name=^/?{re.escape(settings.mpd_container_prefix)}"])
    except DockerUnavailable as e:
        # Nothing can be told now. Rooms that may still wait for their data
        # after a new identity (one with no recorded volume) are held; every
        # other room, and every room of a house that never took a new
        # identity, goes on as before.
        for row in rows:
            if former and not row[2]:
                _hold(str(row[0]), str(row[1] or ""),
                      f"The music player for the room {row[0]} waits: after this house took a new "
                      f"Docker identity its data may still be on its older player's volume, and "
                      f"Docker isn't answering ({str(e)[:120]}), so nothing is made yet. Check that "
                      "Docker is running; Domovoi tries again by itself.")
                found["held"].append((str(row[0]), str(row[1] or "")))
        if _STATE.room_holds:
            _start_room_retry()
        return found
    problems_now: dict[str, str] = {}
    released: list[tuple[str, int, int, str]] = []
    for row in rows:
        room, current, recorded = str(row[0]), str(row[1] or ""), (str(row[2]) if row[2] else None)
        ctrl, http = int(row[3] or 0), int(row[4] or 0)
        bare = mpd_provisioner._bare_container_name(room)
        olds = _room_olds(listed, bare, current, bares)
        pending = room in _STATE.pending_rooms and not recorded
        if recorded and room in _STATE.pending_rooms:
            del _STATE.pending_rooms[room]           # done (or released by an admin)
        if not olds:
            if pending:
                if await _settle_pending(room, current, factory=factory, do_copy=do_copy):
                    released.append((room, ctrl, http, current))
                else:
                    found["held"].append((room, current))
            elif _lift(room):
                released.append((room, ctrl, http, current))
            continue
        ours: list[tuple[str, dict[str, Any]]] = []
        for old in olds:
            try:
                info = await look(old)
            except DockerUnavailable as e:
                if former and old.endswith("-" + former):
                    _hold(room, current,
                          f"The music player for the room {room} waits: its older player {old} "
                          f"(this house's, before its new Docker identity) can't be looked at "
                          f"({str(e)[:120]}). Check that Docker is running; Domovoi tries again "
                          "by itself.")
                    found["held"].append((room, current))
                continue
            if info is None:
                continue
            kind, why = classify_player(info)
            found[kind].append((room, old))
            if kind == "ours":
                ours.append((old, info))
            elif kind == "other":
                log.info("docker names: room %s's older player %s is left alone: %s", room, old, why)
            else:
                problems_now[room] = (
                    f"An older music player for the room {room}, {old}, is still on this "
                    f"machine, and Domovoi can't tell whose it is ({why}), so it left it alone. "
                    f"While it runs it may hold the room's ports, and the room's player {current} "
                    f"can't take them. If it is this house's (check with docker inspect {old}), "
                    f"remove it: docker rm -f {old}.")
        if not ours:
            if pending:
                if await _settle_pending(room, current, factory=factory, do_copy=do_copy):
                    released.append((room, ctrl, http, current))
                else:
                    found["held"].append((room, current))
            elif room not in _STATE.room_holds or not (former and any(o.endswith("-" + former) for o in olds)):
                if _lift(room):
                    released.append((room, ctrl, http, current))
            continue
        # From here the room is HELD until everything below succeeds.
        _hold(room, current, f"The music player for the room {room} is being moved to its new "
              "volume.", say=False)
        try:
            outcome = await _settle_one(room, current, recorded, ours, former=former, look=look,
                                        do_copy=do_copy, factory=factory)
        except Exception as e:  # noqa: BLE001 — held; the other rooms go on
            outcome = (f"The music player for the room {room} waits: its data couldn't be moved to "
                       f"its new volume ({str(e).strip()[:160] or type(e).__name__}). Check that "
                       "Docker is running and has room; Domovoi tries again by itself.")
        if outcome is None:
            _lift(room)
            released.append((room, ctrl, http, current))
        else:
            _hold(room, current, outcome)
            found["held"].append((room, current))
    _STATE.room_problems = problems_now
    for text_ in problems_now.values():
        _say(f"room-old:{text_[:60]}", "%s", text_)
    write_identity_file(_EXTRA_OWN)
    if released:
        mpd_provisioner.schedule_warm_retry(released)
    if _STATE.room_holds:
        _start_room_retry()
    return found


async def _settle_pending(room: str, current: str, *, factory: Callable[[], Any],
                          do_copy: Callable[..., Awaitable[None]]) -> bool:
    """A room still waiting for its data after a new identity, with no older
    player of this house left: copy from the recorded source volume when it
    is there (it is the data), record and lift; else stay held with an exact
    line. True when released."""
    from sqlalchemy import text

    from domovoi import mpd_provisioner

    src = _STATE.pending_rooms.get(room)
    target = mpd_provisioner.derived_volume_name(room, current)
    release = f"python -m domovoi.docker_names release-room {room}"
    _hold(room, current, f"The music player for the room {room} is being moved to its new volume.",
          say=False)
    try:
        if src is None:
            why = (f"The music player for the room {room} waits: Domovoi can't tell where its data "
                   f"is, so it makes no player for it. If its data is in a volume, copy it: "
                   f"{_copy_command('<that volume>', target)}; then, with the core stopped, run "
                   f"{release} (also to start it with an empty volume).")
        elif not await _volume_exists(src):
            why = (f"The music player for the room {room} waits: its data was in the volume {src}, "
                   "which is gone (removed by hand, or by the other copy of this house), so Domovoi "
                   f"makes no player for it. To start it with an empty volume, stop the core and "
                   f"run {release}.")
        else:
            await do_copy(src, target, house=suffix() or "")
            async with factory() as s:
                await s.execute(text("UPDATE mpd_rooms SET volume_name = :v WHERE room_id = :r"),
                                {"v": target, "r": room})
            mpd_provisioner.note_volume(room, target)
            _STATE.pending_rooms.pop(room, None)
            _lift(room)
            log.warning("docker names: room %s's data copied from %s to %s", room, src, target)
            return True
    except Exception as e:  # noqa: BLE001 — held, tried again
        why = (f"The music player for the room {room} waits: its data couldn't be copied from {src} "
               f"({str(e).strip()[:160] or type(e).__name__}). Check that Docker is running and has "
               "room; Domovoi tries again by itself.")
    _hold(room, current, why)
    return False


async def release_room_cli(argv: list[str], *, port: int | None = None, stdin: Any = None,
                           out: Callable[[str], None] = print, file: Path | None = None) -> int:
    """``python -m domovoi.docker_names release-room ROOM [--yes]
    [--core-is-stopped]``: an admin's word that a room held after a new
    identity may start on the volume its name gives (an empty one unless its
    data was copied there by hand). The core must be stopped."""
    import argparse

    from sqlalchemy import text

    from domovoi import mpd_provisioner

    ap = argparse.ArgumentParser(prog="python -m domovoi.docker_names")
    ap.add_argument("command", choices=["release-room"])
    ap.add_argument("room")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--core-is-stopped", action="store_true")
    ns = ap.parse_args(argv)
    if port is None:
        from domovoi.config import settings

        port = int(settings.core_port)
    if not ns.core_is_stopped and core_answers(port):
        out(f"Refused: this house's core is running (something answers on 127.0.0.1:{port}). Stop it "
            "first, then run this again.")
        return 2
    p = file or identity_file()
    await load(file=p)
    async with _session() as s:
        row = (await s.execute(text("SELECT container_name FROM mpd_rooms WHERE room_id = :r"),
                               {"r": ns.room})).first()
    if row is None:
        out(f"There is no room {ns.room}.")
        return 2
    target = mpd_provisioner.derived_volume_name(ns.room, str(row[0]))
    out(f"The room {ns.room} starts on the volume {target} (empty unless its data was copied there).")
    if not ns.yes:
        stream = stdin if stdin is not None else sys.stdin
        if not (hasattr(stream, "isatty") and stream.isatty()):
            out("Refused: there is no terminal to confirm at. Run it again with --yes.")
            return 2
        out("Type yes to go on: ")
        answer = stream.readline()
        if not answer:
            # End of input at once (Windows counts NUL as a terminal): no
            # one to ask.
            out("Refused: there is no terminal to confirm at (no answer could be read). Run it "
                "again with --yes.")
            return 2
        if answer.strip().lower() != "yes":
            out("Stopped; nothing was changed.")
            return 1
    async with _session() as s:
        await s.execute(text("UPDATE mpd_rooms SET volume_name = :v WHERE room_id = :r"),
                        {"v": target, "r": ns.room})
    _STATE.pending_rooms.pop(ns.room, None)
    write_identity_file(_EXTRA_OWN, p)
    out(f"Done: the room {ns.room} is released. Start the core again.")
    return 0


async def _settle_one(room: str, current: str, recorded: str | None,
                      ours: list[tuple[str, dict[str, Any]]], *, former: str | None,
                      look: Inspected, do_copy: Callable[..., Awaitable[None]],
                      factory: Callable[[], Any]) -> str | None:
    """One held room with older players of this house: None when settled
    (the hold may be lifted), else the Health line it stays held with."""
    from sqlalchemy import text

    from domovoi import mpd_provisioner

    target = recorded or mpd_provisioner.derived_volume_name(room, current)
    if not recorded:
        src_old = next((o for o, info in ours
                        if former and (info.get("labels") or {}).get(HOUSE_LABEL) == former), None)
        if src_old is None:
            if await _volume_exists(target):
                _STATE.pending_rooms[room] = None
                return (f"The music player for the room {room} waits: its older player "
                        f"{ours[0][0]} isn't of this house's former name, and the room's volume "
                        f"{target} already exists (perhaps from an earlier copy that didn't "
                        "finish), so Domovoi won't guess which holds the room's data. To use the "
                        f"older player's data, run: {_copy_command(str(ours[0][1].get('volume')), target)} "
                        "then restart Domovoi.")
            src_old = ours[0][0]
        info = dict(ours)[src_old]
        src = info.get("volume")
        # From here, until the copy is recorded, the room waits for this
        # source, whatever becomes of the older player.
        _STATE.pending_rooms[room] = str(src) if src else None
        started_before = _started_epoch(str(info.get("started_at") or ""))
        if info.get("running") and (not _STATE.former_at or started_before is None
                                    or started_before > _STATE.former_at):
            # Started again after the new identity: the other copy of this
            # house uses it. Never stopped from here.
            return (f"The music player for the room {room} waits: its older player {src_old} is "
                    "running, and was (or may have been) started again after this house took its "
                    "new Docker identity, so the other copy of this house may be using it, and "
                    "Domovoi won't stop it. Stop that copy's "
                    f"core, then restart this one; or copy the room's data by hand: "
                    f"{_copy_command(str(src), target)}")
        cur = await look(current) if current else None
        if cur is not None:
            # Made on the wrong (empty) volume by an earlier failed step.
            await _docker("stop", "-t", "10", "--", current, timeout=40.0)
            await _docker("rm", "-f", "--", current, timeout=60.0)
        await _docker("stop", "-t", "10", "--", src_old, timeout=40.0)
        after_stop = await look(src_old)
        if after_stop is not None and after_stop.get("running"):
            return (f"The music player for the room {room} waits: its older player {src_old} "
                    "didn't stop, so its data can't be copied safely. Check Docker; Domovoi tries "
                    "again by itself.")
        stopped_at = str((after_stop or {}).get("started_at") or "")
        if src and src != target:
            await do_copy(src, target, house=suffix() or "")
            again = await look(src_old)
            if again is not None and (again.get("running")
                                      or str(again.get("started_at") or "") != stopped_at):
                # Started again during the copy (the other copy of this
                # house): the copy is discarded, never recorded.
                await _docker("volume", "rm", "--", target, timeout=60.0)
                return (f"The music player for the room {room} waits: its older player {src_old} "
                        "was started again while its data was being copied, so the other copy of "
                        "this house is using it; the copy was discarded. Stop that copy's core, "
                        "then restart this one.")
        async with factory() as s:
            await s.execute(text("UPDATE mpd_rooms SET volume_name = :v WHERE room_id = :r"),
                            {"v": target, "r": room})
        mpd_provisioner.note_volume(room, target)
        _STATE.pending_rooms.pop(room, None)
        recorded = target
    for old, _info in ours:
        rc, _, err = await _docker("rm", "-f", "--", old, timeout=60.0)
        if rc != 0 and "No such" not in err:
            raise DockerUnavailable(f"removing {old} failed: {err.strip()[:160]}")
        log.warning("docker names: room %s's older player %s was this house's: removed; its data "
                    "is on %s", room, old, recorded)
    return None


async def _volume_exists(name: str) -> bool:
    rc, _, err = await _docker("volume", "inspect", "--", name, timeout=20.0)
    if rc == 0:
        return True
    if "no such volume" in err.lower() or "No such" in err:
        return False
    raise DockerUnavailable(err.strip()[:200] or f"docker volume inspect exited {rc}")


async def _room_retry_loop() -> None:
    delay = RETRY_FIRST_SEC
    while _STATE.room_holds:
        await asyncio.sleep(delay)
        delay = next_delay(delay)
        try:
            await settle_room_players()
        except Exception as e:  # noqa: BLE001 — tried again
            log.warning("docker names: the held rooms not settled yet: %s", e)


def _start_room_retry() -> None:
    if _STATE.room_retry is not None and not _STATE.room_retry.done():
        return
    try:
        _STATE.room_retry = asyncio.get_running_loop().create_task(_room_retry_loop())
    except RuntimeError:
        pass


def next_delay(delay: float) -> float:
    """The wait before the next try: doubling, at most :data:`RETRY_MAX_SEC`."""
    return min(delay * 2, RETRY_MAX_SEC)


def docker_answered() -> None:
    """The core just heard Docker answer (the container guard's look): a
    retry waiting for it goes now instead of at its next turn."""
    wake = _STATE.wake
    if wake is not None and _STATE.required and not ready():
        wake.set()


async def _retry_loop(use_docker: bool) -> None:
    delay = RETRY_FIRST_SEC
    _STATE.wake = asyncio.Event()
    try:
        while not await settle(use_docker=use_docker):
            _STATE.wake.clear()
            try:
                await asyncio.wait_for(_STATE.wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            delay = next_delay(delay)
    finally:
        _STATE.wake = None
    log.info("docker names: this house's suffix is %s", suffix())


async def boot(*, use_docker: bool) -> None:
    """At the core's start, before the music players warm, Friend Houses
    reconciles or any plugin loads. From here the identity is REQUIRED:
    until it is known and checked no Docker object is named. Never raises;
    retries in the background while it can't (Health says why)."""
    _STATE.required = True
    _STATE.runs_rooms = bool(use_docker)
    if use_docker and _docker_present():
        _start_home_watch()                # a copy question can open while the house runs
    if await settle(use_docker=use_docker):
        log.info("docker names: this house's suffix is %s", suffix())
        return
    if _STATE.retry is None or _STATE.retry.done():
        _STATE.retry = asyncio.get_running_loop().create_task(_retry_loop(use_docker))


# ─── tests ────────────────────────────────────────────────────────────────

def set_for_tests(instance: str | None,
                  decisions: dict[tuple[str, str], tuple[bool, tuple[str, ...]]] | None = None,
                  *, required: bool = False, verified: bool = True,
                  home: str | None = None, home_dir: str | None = None) -> None:
    """Set the identity (None: unloaded) and decisions without a database."""
    _STATE.instance_id = instance
    _STATE.decisions = dict(decisions or {})
    _STATE.required = required
    _STATE.verified = verified
    _STATE.problem = None
    _STATE.fh_problem = None
    _STATE.copy_problem = None
    _STATE.copy_doubt = False
    _STATE.found_copy = False
    _STATE.found_copy_from = None
    _STATE.found_copy_iid = None
    _STATE.home_problem = None
    _STATE.moved_from = None
    _STATE.home = home
    _STATE.home_dir = home_dir
    _STATE.home_salt = None
    _STATE.home_since = None
    _STATE.move_note = None
    _STATE.write_problem = None
    _STATE.notice = None
    _STATE.room_problems = {}
    _STATE.former_suffix = None
    _STATE.room_holds = {}
    _STATE.room_hold_names = {}
    _STATE.former_at = None
    _STATE.pending_rooms = {}
    if _STATE.room_retry is not None and not _STATE.room_retry.done():
        _STATE.room_retry.cancel()
    _STATE.room_retry = None
    if _STATE.move_watch is not None and not _STATE.move_watch.done():
        _STATE.move_watch.cancel()
    _STATE.move_watch = None
    if _STATE.home_watch is not None and not _STATE.home_watch.done():
        _STATE.home_watch.cancel()
    _STATE.home_watch = None
    if _STATE.settle_task is not None and not _STATE.settle_task.done():
        _STATE.settle_task.cancel()
    _STATE.settle_task = None
    _STATE.runs_rooms = False
    _STATE.last_said = {}
    _EXTRA_OWN.clear()


def reset_for_tests() -> None:
    set_for_tests(None)


if __name__ == "__main__":  # pragma: no cover — an admin's command
    if len(sys.argv) > 1 and sys.argv[1] == "release-room":
        sys.exit(asyncio.run(release_room_cli(sys.argv[1:])))
    sys.exit(asyncio.run(new_identity_cli()))
