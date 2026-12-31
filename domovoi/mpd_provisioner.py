"""Lazy MPD-per-room provisioning.

The voice domovoi runs one MPD daemon per voice-satellite room so that
playback queues / current track / volume are independent across rooms (a
shared MPD has one queue and one HTTP output, so cross-room play commands
stomp on each other). Rather than declaring rooms ahead of time, this
module spins up an MPD container the first time a satellite connects for a
new ``room_id`` and persists the room → (ports, container) mapping in the
``mpd_rooms`` table so it survives server restart.

No teardown on disconnect — Pis drop WiFi, reconnect with backoff, and the
user's expectation is that music keeps going across blips. Idle MPDs cost
~20 MB RAM each so leaving them running is cheap. Containers are created
with ``--restart unless-stopped`` so they come back after host reboot.

Docker is driven via subprocess invocations of the ``docker`` CLI rather
than the SDK so we don't take a new dependency. The core already
manages postgres + flyway via ``docker compose`` so docker is assumed
available in PATH.

Port exposure: each container publishes two ports. The MPD *control* port
(container 6600) is published on ``config.MPD_CONTROL_BIND`` — IPv4
loopback — only, because its clients are the core and the web backend and
both run on this host. ``settings.mpd_host``, the address those clients
dial, is normalised to the SAME constant: an IPv4-only bind behind the
dual-stack name ``localhost`` is unreachable via ``::1`` (F-046). The HTTP
*stream* port (container 8001) is published on every IPv4 address
(:data:`STREAM_BIND`) because the satellites and listening phones pull the
audio from it over the LAN. It asks for no sign-in, so it isn't published on
IPv6, where a home network may have nothing between it and the internet. A
player made before that is made again like one with an older ``mpd.conf``,
except that a playing room is never interrupted for it
(:data:`WAITS_FOR_QUIET_FROM`). A container
that predates this split (control port published on every interface) is
recreated on its next ``_ensure_container`` pass; its data volume, and so
its library DB and playlists, carries over.

Each container also carries a label with a fingerprint of the ``mpd.conf``
it was made with (:data:`CONF_LABEL`). The file is mounted when the
container is created, so a changed ``mpd.conf`` reaches a room only when
its container is made again: the core's start does that for every room
whose label differs, one at a time, and a room playing music then is
left alone and done by the playback sweeper once it stops (see "the
settings a room's player was made with" below).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from sqlalchemy import text

from domovoi import egress
from domovoi.config import MPD_CONTROL_BIND, settings

log = logging.getLogger(__name__)

# Resolve once — the package layout has Dockerfile.mpd + mpd.conf alongside
# this module's parent directory (domovoi/). Absolute paths so
# `docker run` mount specs work from any cwd.
_PKG_DIR = Path(__file__).resolve().parent
_DOCKERFILE = _PKG_DIR / "Dockerfile.mpd"
_MPD_CONF = _PKG_DIR / "mpd.conf"
_BUILD_CONTEXT = _PKG_DIR

# pg_advisory_xact_lock id — serializes concurrent allocations across all
# domovoi instances pointing at the same DB. Released at transaction
# commit, so the lock window is just the SELECT MAX → INSERT pair.
_ALLOC_LOCK_ID = 0x4D504452_4F4F4D53  # "MPDRROOMS" in hex

# Host address the MPD control port is published on. Loopback: the only
# clients are the core and the web backend, and both run on this host.
# The HTTP stream port is deliberately NOT bound this way (satellites
# stream from it over the LAN).
#
# It lives in domovoi.config next to `mpd_host`, which is normalised to
# it, so the address we bind and the address we dial are one value. When
# they were two, this said 127.0.0.1 while mpd_host still said
# "localhost" — which resolves to ::1 first — and the dashboard's
# now-playing read timed out against a room that was playing (F-046).
_CONTROL_BIND = MPD_CONTROL_BIND

# Docker container names must be `[a-zA-Z0-9][a-zA-Z0-9_.-]*`. Replace
# anything else with `-` so `room_id = "kid's bedroom"` doesn't break
# the create call.
_DOCKER_NAME_RE = re.compile(r"[^a-zA-Z0-9_.\-]")


def _safe_segment(room_id: str) -> str:
    cleaned = _DOCKER_NAME_RE.sub("-", room_id).strip("-_.")
    return cleaned or "unknown"


# room_id -> the container name its mpd_rooms row holds. A room keeps the
# name it was made with: an older core's bare ``domovoi-mpd-<room>`` (the
# row is the record that adopts it, domovoi/docker_names.py) or, for a room
# made since 1.6.0, ``domovoi-mpd-<room>-<house suffix>``.
_room_containers: dict[str, str] = {}


def _bare_container_name(room_id: str) -> str:
    return f"{settings.mpd_container_prefix}{_safe_segment(room_id)}"


def _container_name(room_id: str) -> str:
    """The room's container: the name its row holds when this process has
    read it, else the name a NEW room gets (suffixed with the house's)."""
    known = _room_containers.get(room_id)
    if known:
        return known
    from domovoi import docker_names

    return docker_names.docker_name(_bare_container_name(room_id))


def forget_container_names() -> None:
    """The house took a new Docker identity (domovoi/docker_names.py, a
    copy of another house): every container name this process remembers
    names the original house's players. Forget them, and stop a warm retry
    that would start one."""
    global _warm_retry_task
    _room_containers.clear()
    _room_volumes.clear()
    _port_problems.clear()
    _ownership_problems.clear()
    _doubt_not_made.clear()
    _doubt_remakes.clear()
    _later_notes.clear()
    _conf_refused.clear()
    _conf_pending.clear()
    _conf_pending_since.clear()
    _conf_quiet_since.clear()
    task = _warm_retry_task
    if task is not None and not task.done():
        task.cancel()
    _warm_retry_task = None


def _note_container(room_id: str, container: str | None) -> None:
    if container:
        _room_containers[str(room_id)] = str(container)


# room_id -> the data volume its mpd_rooms row records (V107), when it isn't
# the one the player's name gives: a room whose player was made again under
# this house's new Docker identity keeps its old volume (a volume can't be
# renamed), and with it its queue, playlists and database.
_room_volumes: dict[str, str] = {}


def note_volume(room_id: str, volume: str | None) -> None:
    if volume:
        _room_volumes[str(room_id)] = str(volume)


async def _load_room_volumes() -> None:
    """Read every recorded room volume (best effort: a database without the
    column, or a test's stand-in, leaves the derived names)."""
    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            rows = (await s.execute(text(
                "SELECT room_id, volume_name FROM mpd_rooms WHERE volume_name IS NOT NULL"))).all()
        for row in rows:
            room, volume = row[0], row[1]
            if isinstance(room, str) and isinstance(volume, str):
                note_volume(room, volume)
    except Exception as e:  # noqa: BLE001
        log.debug("mpd: recorded room volumes not read: %s", e)


def derived_volume_name(room_id: str, container: str) -> str:
    """The volume a room's player named ``container`` gets when none is
    recorded: ``<prefix><room>-data`` plus the player's suffix, if any."""
    bare = f"{settings.mpd_volume_prefix}{_safe_segment(room_id)}-data"
    tail = container[len(_bare_container_name(room_id)):]
    return bare + tail if re.fullmatch(r"-[0-9a-f]{8}", tail or "") else bare


def _volume_name(room_id: str, container: str | None = None) -> str:
    """The room's data volume. A room whose container has the house's
    suffix (made since 1.6.0) has a suffixed volume too; one an older core
    made keeps its bare volume, so its playlists and state stay where they
    are. ``container`` None: the room's known container (or a new one's)."""
    from domovoi import docker_names

    recorded = _room_volumes.get(str(room_id))
    if recorded:
        return recorded
    bare = f"{settings.mpd_volume_prefix}{_safe_segment(room_id)}-data"
    name = container or _container_name(room_id)
    sfx = docker_names.suffix()
    if sfx and name.endswith("-" + sfx):
        return docker_names.docker_name(bare)
    return bare


def _house_labels() -> list[str]:
    from domovoi import docker_names

    return docker_names.label_args()


def _volume_labels() -> list[str]:
    """A volume's labels: the house's only, never the home stamp (a volume's
    labels can't change, and one that would is never made)."""
    from domovoi import docker_names

    return docker_names.volume_label_args()


async def _label_new_volume(volume_name: str) -> None:
    """Create a new room's suffixed volume with the house's label before
    the first ``-v`` creates it bare. An existing volume is left exactly as
    it is (``volume create`` of an existing name changes nothing); a refusal
    is logged, never raised (the run below still makes it)."""
    from domovoi import docker_names

    sfx = docker_names.suffix()
    if not sfx or not volume_name.endswith("-" + sfx):
        return
    try:
        rc, _, err = await _run_docker("volume", "create", *_volume_labels(), volume_name, timeout=30.0)
    except Exception as e:  # noqa: BLE001
        rc, err = 1, str(e)
    if rc != 0:
        log.warning("music player volume %s not created with the house label: %s",
                    volume_name, err.strip()[:200])


# ─── Docker subprocess helpers ────────────────────────────────────────────

async def _run_docker(
    *args: str,
    timeout: float = 60.0,
) -> tuple[int, str, str]:
    """Run ``docker <args>``. Returns (returncode, stdout, stderr)."""
    proc = await asyncio.create_subprocess_exec(
        "docker", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    rc = proc.returncode if proc.returncode is not None else -1
    return rc, (stdout or b"").decode(errors="replace"), (stderr or b"").decode(errors="replace")


async def _image_exists(tag: str) -> bool:
    rc, _, _ = await _run_docker("image", "inspect", tag, timeout=10.0)
    return rc == 0


async def _image_id(tag: str) -> str | None:
    """The local image ID ``tag`` points at (``sha256:…``), or None."""
    rc, out, _ = await _run_docker("image", "inspect", "-f", "{{.Id}}", tag, timeout=10.0)
    return (out.strip() or None) if rc == 0 else None


async def _note_image_for_guard(*, built: bool) -> None:
    """Tell the container guard which music player image the rooms run
    (docs/CONTAINER_GUARD.md): the one the core just built, or the one it
    found. Best effort — never stops provisioning."""
    try:
        from domovoi.container_guard.engine import note_mpd_image

        outcome = await note_mpd_image(await _image_id(settings.mpd_image_tag), built=built)
        log.info("music player image recorded for the container guard: %s", outcome)
    except Exception as e:  # noqa: BLE001
        log.warning("music player image not recorded for the container guard: %s", e)


def _room_hold(room_id: str, what: str):
    """Hold this room's music player for the container guard while it is
    being started, warmed or retired, and for a minute after."""
    from domovoi.container_guard import holds

    return holds.holding(
        f"room:{room_id}", f"the music player for {room_id} is {what}", settle_sec=60.0,
    )


async def _build_image(tag: str) -> None:
    log.info("building MPD image %s (first run; cached on subsequent starts)", tag)
    rc, _, err = await _run_docker(
        "build",
        "-t", tag,
        "-f", str(_DOCKERFILE),
        str(_BUILD_CONTEXT),
        timeout=600.0,
    )
    if rc != 0:
        raise RuntimeError(f"docker build failed: {err.strip()[:500]}")


async def _container_state(name: str) -> str | None:
    """Return the container's State.Status, or None if it doesn't exist."""
    rc, out, _ = await _run_docker(
        "inspect", "-f", "{{.State.Status}}", name, timeout=10.0
    )
    if rc != 0:
        return None
    return out.strip() or None


async def _control_port_host_ip(name: str) -> str | None:
    """The host address the container publishes MPD's control port on.

    ``""`` means "every interface" (a container created before the loopback
    bind existed). ``None`` means the binding could not be read — the
    container is missing, docker is unhappy, or the port isn't published —
    and callers must NOT treat that as a reason to recreate anything.
    """
    rc, out, _ = await _run_docker(
        "inspect", "-f", "{{json .HostConfig.PortBindings}}", name, timeout=10.0
    )
    if rc != 0:
        return None
    try:
        bindings = json.loads(out.strip() or "null") or {}
        entries = bindings.get("6600/tcp") or []
        if not entries:
            return None
        return str(entries[0].get("HostIp") or "")
    except (ValueError, AttributeError, TypeError):
        return None


async def _start_container(name: str) -> None:
    from domovoi import docker_names

    if name in docker_names.held_containers():
        raise RuntimeError(f"{name} is held back until its room's older player is settled")
    rc, _, err = await _run_docker("start", "--", name, timeout=30.0)
    if rc != 0:
        _note_port_problem(name, err)
        raise RuntimeError(f"docker start {name}: {err.strip()[:200]}")
    await _check_ports(name)


# container -> why its room's ports aren't published, for Health
# (docker_names.problems()). A player running without its ports is never
# left so: it is stopped and said.
_port_problems: dict[str, str] = {}


def port_problems() -> list[str]:
    return list(_port_problems.values())


def _note_port_problem(name: str, err: str) -> None:
    if "port is already allocated" in err or "address already in use" in err.lower():
        m = re.search(r"Bind for ([0-9.\[\]:]+:\d+)", err)
        where = m.group(1) if m else "one of its ports"
        _port_problems[name] = (
            f"The music player {name} can't start: {where} is already taken (often by an older "
            "player of the same room still running). Find it with docker ps, and remove the one "
            "that isn't this house's current player.")
        log.error("%s", _port_problems[name])


async def _check_ports(name: str) -> None:
    """After a start: every port the player asks for is published. One that
    runs without them (Docker started it but couldn't bind) is stopped and
    said on Health, never left silently unreachable."""
    rc, out, _ = await _run_docker("inspect", "-f", "{{json .NetworkSettings.Ports}}", "--", name,
                                   timeout=15.0)
    try:
        ports = json.loads(out) if rc == 0 else None
    except ValueError:
        ports = None
    if not isinstance(ports, dict):
        return                                  # can't tell: as before
    missing = sorted(k for k, v in ports.items() if not v)
    if not missing:
        _port_problems.pop(name, None)
        return
    await _run_docker("stop", "-t", "10", "--", name, timeout=40.0)
    _port_problems[name] = (
        f"The music player {name} started without its ports ({', '.join(missing)} not published: "
        "another container probably holds them), so it was stopped again. Find the container "
        "holding the room's ports with docker ps, and remove it if it isn't this house's current "
        "player.")
    log.error("%s", _port_problems[name])
    raise RuntimeError(f"{name} started without its ports ({', '.join(missing)})")


# ─── only this house's own players are stopped, removed, remade or started ─
#
# A restored copy of a house on the same machine shares its original's
# container names until it takes an identity of its own
# (domovoi/docker_names.py). While that is unclear, its start once removed
# the original's RUNNING player and made it again for the copy's music
# folder (DKR-4). Every path below that stops, removes, makes again or
# starts an existing container asks first: provably this house's own
# (docker_names.player_refusal) or left exactly as it is, said on Health
# (docker_names.problems()) with what an admin can do.

# container -> why it was left alone, for Health.
_ownership_problems: dict[str, str] = {}


def ownership_problems() -> list[str]:
    return list(_ownership_problems.values())


# Players whose Health line is there only because a copy question was open
# (docker_names.create_refusal): not made, or not made again. When the
# minute look settles the question (docker_names.check_home_copy) their
# lines go: the missing ones are made then (doubt_settled), a remake waits
# for the next start, as at boot.
_doubt_not_made: set[str] = set()
# name -> (room, what was held back): see _later_notes.
_doubt_remakes: dict[str, tuple[str, str]] = {}

# name -> a soft Health line: a remake the doubt held back waits for the
# next restart (the room meanwhile plays as before). Goes once it is made.
_later_notes: dict[str, str] = {}


def later_notes() -> list[str]:
    return list(_later_notes.values())


def later_line(room: str, name: str, what: str) -> str:
    """``what``: the act held back, as note_left_alone words it."""
    if what.startswith("making it again "):
        why = what[len("making it again "):]
    elif what == "moving it to the rebuilt image":
        why = "on the rebuilt image"
    else:
        why = what
    return (f"{room}'s music player ({name}) is made again at the next restart, {why}; until "
            "then it plays as before.")


async def doubt_settled() -> dict[str, list[str]]:
    """The copy question was settled while the core runs: the lines it left
    go, and every room whose player is MISSING gets one now, as a music
    command's heal would make it (:func:`_reconcile_room`: held for the
    guard, never while frozen or busy). A player that exists is left as it
    is: one that wasn't made again (another music folder, mpd.conf, image)
    is made again at the next start, as at boot, and the log says so.
    Returns ``{"made": [...], "later": [...], "failed": [...]}``; never
    raises."""
    from domovoi.db.session import session_scope

    out: dict[str, list[str]] = {"made": [], "later": [], "failed": []}
    for name in _doubt_not_made | set(_doubt_remakes):
        _ownership_problems.pop(name, None)
    _doubt_not_made.clear()
    out["later"] = sorted(_doubt_remakes)
    for name, (room, what) in _doubt_remakes.items():
        _later_notes[name] = later_line(room, name, what)
    _doubt_remakes.clear()
    if out["later"]:
        log.info("music players %s are made again at the next start (a copy question held "
                 "them back; it is settled)", ", ".join(out["later"]))
    try:
        async with session_scope() as s:
            rows = (await s.execute(text(
                "SELECT room_id, control_port, http_port, container_name FROM mpd_rooms "
                "ORDER BY created_at"))).all()
    except Exception as e:  # noqa: BLE001 — the next music command heals them
        log.warning("music players not made after the copy question was settled: %s", e)
        return out
    for room_id, ctrl, http, container in rows:
        try:
            if await _presence(str(container)):
                continue
            outcome = await _reconcile_room(str(room_id), int(ctrl), int(http), str(container))
        except Exception as e:  # noqa: BLE001 — the next music command tries again
            log.warning("music player for room=%s not made after the copy question was "
                        "settled: %s", room_id, e)
            out["failed"].append(str(room_id))
            continue
        if outcome == "created":
            log.warning("music player for room=%s made now that the copy question is settled",
                        room_id)
            out["made"].append(str(room_id))
    return out


class OwnershipUnknown(RuntimeError):
    """Docker can't say whose a container is right now (an inspect that
    failed or timed out): nothing is done to it, and the caller tries again
    later (the warm's retry, the mpd.conf sweeper, the next start)."""


async def _presence(name: str) -> bool:
    """Whether container ``name`` exists: True, False on Docker's clear "No
    such container", :class:`OwnershipUnknown` on any other answer (a
    timeout, a daemon that isn't answering): never guessed as missing."""
    try:
        rc, _, err = await _run_docker("inspect", "-f", "{{.State.Status}}", name, timeout=10.0)
    except Exception as e:  # noqa: BLE001 — a timeout says nothing
        raise OwnershipUnknown(f"Docker didn't say whether {name} exists ({str(e)[:120]})") from e
    if rc == 0:
        return True
    if "no such" in err.lower():
        return False
    raise OwnershipUnknown(f"Docker didn't say whether {name} exists ({err.strip()[:120]})")


async def _container_labels(name: str) -> dict[str, str] | None:
    """Container ``name``'s labels; None when Docker can't say."""
    rc, out, _ = await _run_docker("inspect", "-f", "{{json .Config.Labels}}", name, timeout=10.0)
    if rc != 0:
        return None
    try:
        found = json.loads(out.strip() or "null") or {}
    except ValueError:
        return None
    if not isinstance(found, dict):
        return None
    return {str(k): str(v) for k, v in found.items()}


def ownership_line(name: str, what: str, why: str) -> str:
    """The Health line for a player left alone: which, why, what to do."""
    return (
        f"Domovoi left the music player {name} exactly as it is instead of {what}: {why}. "
        "If this house is a copy of another Domovoi on this machine (restored from its backup), "
        "stop this house's core and give it a Docker identity of its own (python -m "
        "domovoi.docker_names new-identity; docs/LINUX_HOST.md, \"A copy of a house on the same "
        f"machine\"). If {name} is this house's own player, remove it (docker rm -f {name}) and "
        "Domovoi makes it again at its next start.")


def not_made_line(name: str, why: str) -> str:
    """The Health line for a room player that wasn't made."""
    return (
        f"Domovoi didn't make the music player {name}: {why}. Its room has no music until it is "
        "made. If this house is a copy of another Domovoi on this machine (restored from its "
        "backup), stop this house's core and give it a Docker identity of its own (python -m "
        "domovoi.docker_names new-identity; docs/LINUX_HOST.md, \"A copy of a house on the same "
        "machine\"); once the doubt is settled, Domovoi makes the player at its next start.")


def note_left_alone(name: str, what: str, why: str) -> None:
    _ownership_problems[name] = ownership_line(name, what, why)
    _warn_hourly(f"own:{name}", "%s", _ownership_problems[name])


async def _ours_to_touch(name: str, what: str) -> bool:
    """Whether container ``name`` is provably this house's own, so it may
    be ``what`` (stopped, removed, made again, started). When it isn't, it
    is left exactly as it is and Health says so; when Docker can't say
    whose it is, it is left alone and :class:`OwnershipUnknown` raised, so
    the caller tries again later instead of counting it done."""
    from domovoi import docker_names

    try:
        found = await _container_labels(name)
    except Exception as e:  # noqa: BLE001 — a timeout says nothing
        found = None
        _warn_hourly(f"own-unread:{name}", "docker inspect %s: %s", name, e)
    if found is None:
        _warn_hourly(f"own-unread:{name}", "music player %s left as it is instead of %s for now: "
                     "Docker can't say whose it is; tried again later", name, what)
        raise OwnershipUnknown(f"Docker can't say whose {name} is yet")
    why = docker_names.player_refusal(found)
    if why is None:
        _ownership_problems.pop(name, None)
        return True
    note_left_alone(name, what, why)
    return False


async def _pin_startup_volume(control_port: int) -> None:
    """Pin a freshly (re)started MPD daemon's mixer to the configured
    startup volume (``settings.mpd_startup_volume``, default 100%).

    The satellite's hardware mixer is the SINGLE volume control for both
    TTS and music, so MusicHandler keeps MPD at 100% to avoid double
    attenuation. MPD persists its software-mixer volume in the per-room
    state file, so a room whose data volume was wiped — or one created
    before the provisioner pinned volume — can boot at a stale/low level
    and silently attenuate music with no obvious cause. Re-asserting the
    level on every container start closes that trap without waiting for the
    user to issue a volume command.

    Best-effort by design: a slow/unreachable control port or a setvol
    failure is logged and swallowed so it can never wedge provisioning
    (non-music handlers must keep working even if MPD is unhappy)."""
    # Imported lazily to avoid a module-load cycle (clients.mpd imports
    # nothing from here, but keep the provisioner import-light).
    from domovoi.clients.mpd import RealMPDClient

    target = settings.mpd_startup_volume
    # setvol races the daemon's control-port bind on a cold start; wait for
    # MPD's greeting before trying — not a bare connect, which Docker's port
    # proxy accepts before the daemon listens (short cap — if it's not up
    # quickly the pin is skipped and the next play/volume command re-pins
    # anyway).
    if not await _wait_for_mpd(settings.mpd_host, control_port, timeout=15.0):
        log.warning(
            "MPD control port %d not up; skipping startup volume pin",
            control_port,
        )
        return
    try:
        await RealMPDClient(settings.mpd_host, control_port).set_volume(target)
        log.info("pinned MPD volume to %d%% (control port %d)", target, control_port)
    except Exception as e:
        log.warning("MPD startup volume pin on port %d failed: %s", control_port, e)


def _nested_mountpoints(music_dir: str) -> list[tuple[Path, str]]:
    """The spoken-audio folders mounted NESTED under /music, as
    ``(host path, subfolder)``, each with its placeholder folder made in
    ``music_dir`` (see below). One whose host path is missing, or whose
    placeholder can't be made, is left out (logged).

    /music is itself a read-only bind mount, and Docker cannot make a
    mountpoint inside a read-only parent, so ``music_dir/podcasts`` and
    ``music_dir/audiobooks`` must exist in the /music SOURCE: empty folders,
    the real content comes from the overlaid mount. Without them ``docker
    run`` and every later ``docker start`` fail with exit code 128::

        make mountpoint "/music/audiobooks": mkdirat ...: read-only file system

    Called before every create AND every start: a placeholder removed while
    the room ran (it looks like an empty folder in the music library, and
    the Files page deletes folders) keeps every later start failing
    otherwise. On 2026-11-11 a house's ``Music/audiobooks`` was gone; the
    rooms ran on until an update restarted the VM, then none would start
    again for 14 hours, until a recreate made the folder. A music folder
    that isn't mounted yet is root's empty mount point, so the folder
    can't be made there (the service user can't write it): the start then
    fails as before, and a later retry, once the folder is mounted, works.
    """
    found: list[tuple[Path, str]] = []
    music_root = Path(music_dir)
    for host_dir, container_sub in (
        (settings.podcasts_dir, "podcasts"),
        (settings.audiobooks_dir, "audiobooks"),
    ):
        host_path = Path(host_dir).expanduser()
        placeholder = music_root / container_sub
        try:
            # Docker Desktop on Windows refuses a bind mount whose host path
            # doesn't exist; the lifespan creates these lazily, but guard
            # here too so a stale config can't wedge MPD provisioning.
            if not host_path.exists():
                continue
            if not placeholder.is_dir():
                # No parents=True: a music folder that isn't there (not
                # mounted, a drive unplugged) is never made here.
                placeholder.mkdir(exist_ok=True)
                log.info("made %s: the mountpoint the rooms' music players mount %s on",
                         placeholder, container_sub)
        except OSError as e:
            _warn_hourly(
                f"mountpoint:{placeholder}",
                "could not create mountpoint %s for nested MPD mount; skipping %s: %s",
                placeholder, container_sub, e,
            )
            continue
        found.append((host_path, container_sub))
    return found


# key -> loop-free monotonic time of the last warning logged under it.
_WARNED_AT: dict[str, float] = {}
_WARN_EVERY_SEC = 3600.0


def _warn_hourly(key: str, msg: str, *args: object) -> None:
    """A warning that repeats (a room that won't start, polled by a
    dashboard; a placeholder that can't be made) is logged once an hour per
    key, and at debug level in between."""
    import time

    now = time.monotonic()
    last = _WARNED_AT.get(key)
    if last is None or now - last >= _WARN_EVERY_SEC:
        _WARNED_AT[key] = now
        log.warning(msg, *args)
    else:
        log.debug(msg, *args)


# ─── how a room's player runs (R7-SUPPLY2-3) ──────────────────────────────
#
# Like every other Domovoi container: no capabilities, no new privileges, a
# read-only root (MPD writes only its data volume, /var/lib/mpd, and /tmp),
# memory and process caps, and not root. It runs as the core's own account,
# the one that can read the media library (on Linux the media folders are
# the service account's, mode 0750; on WSL the drvfs mounts carry its uid),
# and its data volume is handed to that account first (_own_data_volume):
# MPD refuses to start when its database file isn't writable, and a player
# made before this ran as root, so the volume's files are root's.
#
# Bump RUN_SHAPE when these arguments change: it is part of the
# CONF_LABEL fingerprint, so every room's player is made again with them
# (the same rollout as a changed mpd.conf: at the core's start, a playing
# room once it has been quiet for CONF_QUIET_SEC).

RUN_SHAPE = "log-cap-1"
#: The shapes whose only differences from today's are where the stream port is
#: published ("hardened-1") and the log cap: a player with one is made again
#: when its room is next quiet, and never while it plays (no
#: CONF_DEADLINE_SEC). Cutting a room's music off would cost more than either
#: saves.
WAITS_FOR_QUIET_FROM = ("hardened-1", "stream-ipv4-1")
#: Where a room's stream port is published: every IPv4 address (the LAN one
#: whatever it becomes, loopback for the core's own probe, a VM's address),
#: and no IPv6 one.
STREAM_BIND = "0.0.0.0"


def stream_publish(http_port: int) -> str:
    """The ``docker run -p`` value for a room's stream port."""
    return f"{STREAM_BIND}:{int(http_port)}:8001"
#: The caps on one room's player. A large library's database and the
#: decoders fit well inside them; MPD runs a handful of threads.
RUN_MEMORY = "1g"
RUN_PIDS = "128"


def run_user() -> str:
    """``uid:gid`` a room's player runs as: the core's own (a Windows dev
    box, where Docker Desktop's mounts are readable by every uid, gets a
    fixed unprivileged one, as the Friend Houses containers do)."""
    if hasattr(os, "getuid"):
        return f"{os.getuid()}:{os.getgid()}"
    return "10001:10001"


def run_groups() -> list[int]:
    """The core's supplementary groups (its primary group is in
    :func:`run_user`): a library on a NAS or USB drive that the core reads
    through a group membership plays in the rooms too."""
    if not hasattr(os, "getgroups"):
        return []
    primary = os.getgid()
    return sorted({int(g) for g in os.getgroups() if int(g) != primary})


def hardening_args(user: str, groups: list[int] | tuple[int, ...] = ()) -> list[str]:
    """The ``docker run`` arguments that confine a room's player. A pure
    function so tests pin every one of them."""
    extra: list[str] = []
    for g in groups:
        extra += ["--group-add", str(int(g))]
    return [
        "--user", user, *extra,
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", RUN_MEMORY, "--memory-swap", RUN_MEMORY, "--pids-limit", RUN_PIDS,
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
    ]


async def _own_data_volume(image: str, volume_name: str, user: str) -> None:
    """Hand the room's data volume (database, state file, playlists,
    stickers) to ``user`` before the player that runs as it is made: a
    one-off container of the same image with only the right to change
    owners, no network, gone when done. Links are changed, never followed
    (``-h``). Raises when Docker refuses: a player that can't write its
    database would not start."""
    rc, _, err = await _run_docker(
        "run", "--rm", "--pull", "never",
        "--network", "none", "--user", "0:0",
        "--cap-drop", "ALL", "--cap-add", "CHOWN", "--security-opt", "no-new-privileges",
        "--read-only", "--memory", "64m", "--pids-limit", "16",
        "--label", "org.domovoi.owner=core", "--label", "org.domovoi.role=room-player-volume",
        *_house_labels(),
        "-v", f"{volume_name}:/var/lib/mpd",
        "--entrypoint", "chown",
        image, "-R", "-h", user, "/var/lib/mpd",
        timeout=120.0,
    )
    if rc != 0:
        raise RuntimeError(f"docker run (hand {volume_name} to {user}): {err.strip()[:300]}")


async def _create_container(
    *,
    name: str,
    image: str,
    control_port: int,
    http_port: int,
    music_dir: str,
    volume_name: str,
) -> None:
    # Spoken-audio dirs are mounted as NESTED subdirs of /music (not
    # separate roots) because MPD indexes exactly one music_directory
    # (/music, per mpd.conf). Nesting podcasts/ and audiobooks/ under it
    # lets MPD index+stream those files with zero config change, so the
    # per-room satellite playback path (prepare_filename → resume/seek)
    # works for spoken audio identically to music. Read-only like /music —
    # the web/worker processes own writes into these host dirs.
    extra_mounts: list[str] = []
    for host_path, container_sub in await asyncio.to_thread(_nested_mountpoints, music_dir):
        extra_mounts += ["-v", f"{host_path.as_posix()}:/music/{container_sub}:ro"]

    from domovoi import container_logs, docker_names

    if name in docker_names.held_containers():
        # Its room waits for its older player's data (docker_names
        # settle_room_players): never a new, empty player meanwhile.
        raise RuntimeError(f"{name} is held back until its room's older player is settled")
    # Every room player is made here (the warm, a music command's heal, the
    # warm's retry, a new room, a remake): nothing while the house can't
    # tell whether it is a copy, so it never takes another copy's name.
    why_not = docker_names.create_refusal()
    if why_not is not None:
        _ownership_problems[name] = not_made_line(name, why_not)
        _doubt_not_made.add(name)
        _warn_hourly(f"not-made:{name}", "%s", _ownership_problems[name])
        raise RuntimeError(f"{name} not made: {why_not}")
    user = run_user()
    await _label_new_volume(volume_name)
    await _own_data_volume(image, volume_name, user)
    if name in docker_names.held_containers():
        # Held while the awaits above ran (its room's data is being moved):
        # checked again right before the player is made.
        raise RuntimeError(f"{name} is held back until its room's older player is settled")
    rc, _, err = await _run_docker(
        "run", "-d",
        # The image is Domovoi's own local build: never fetch a same-named
        # one from a registry instead.
        "--pull", "never",
        "--name", name,
        "--restart", "unless-stopped",
        *hardening_args(user, run_groups()),
        *container_logs.run_args(),
        # Control port: loopback only (see module docstring). Stream port:
        # every IPv4 address — the Pis fetch the audio from it over the LAN.
        "-p", f"{_CONTROL_BIND}:{control_port}:6600",
        "-p", stream_publish(http_port),
        "-v", f"{volume_name}:/var/lib/mpd",
        # Mount music dir read-only — host path comes straight from settings,
        # forward-slashed on Windows to match docker-compose behavior.
        "-v", f"{music_dir}:/music:ro",
        *extra_mounts,
        "-v", f"{_MPD_CONF.as_posix()}:/etc/mpd.conf:ro",
        # Which mpd.conf this container was made with: a later change to
        # the file makes it again (_conf_verdict).
        "--label", f"{CONF_LABEL}={conf_fingerprint()}",
        *_house_labels(),
        image,
        timeout=60.0,
    )
    if rc != 0:
        # Docker may leave the container made but not started (a port that
        # couldn't be bound): remove it, so nothing starts it later without
        # its ports. Never when the name was already taken: that container
        # isn't the one this run made (another copy of the house may have
        # made it meanwhile).
        _note_port_problem(name, err)
        if "is already in use" not in err and "Conflict." not in err:
            await _run_docker("rm", "-f", "--", name, timeout=30.0)
        raise RuntimeError(f"docker run {name}: {err.strip()[:500]}")
    # This house made it: whatever it once left alone under this name (an
    # admin removed it, as the Health line said) is no longer said.
    _ownership_problems.pop(name, None)
    _doubt_not_made.discard(name)
    _doubt_remakes.pop(name, None)
    _later_notes.pop(name, None)        # made again: the restart it waited for came
    await _check_ports(name)


async def _ensure_container(
    *,
    name: str,
    image: str,
    control_port: int,
    http_port: int,
    music_dir: str,
    volume_name: str,
    check_music_mount: bool = False,
    room_id: str | None = None,
    check_conf: bool = False,
    conf_overdue: bool = False,
) -> None:
    """Make sure container ``name`` exists and is running. Idempotent.
    ``room_id``: the room it plays for, so a start also takes internet
    streams out of its queue under ``INTERNET_ACCESS=never``
    (:func:`_after_start`). ``check_conf``: a container made with another
    ``mpd.conf`` is made again, or, while its room plays, left for later
    (:func:`_conf_verdict`); only the core's start and the sweeper's retry
    ask for it."""
    from domovoi import docker_names

    if name in docker_names.held_containers():
        # Its room waits for its older player's data (docker_names
        # settle_room_players): neither made nor started meanwhile.
        raise RuntimeError(f"{name} is held back until its room's older player is settled")
    state = await _container_state(name)
    # Whether the existing container is provably this house's own: asked
    # once, only before something would stop, remove, remake or start it
    # (the Health line names the first of those it was kept from).
    owned: dict[str, bool] = {}

    async def ours(what: str) -> bool:
        if "v" not in owned:
            owned["v"] = await _ours_to_touch(name, what)
        return owned["v"]

    async def remake_ok(what: str) -> bool:
        # A remake removes and then MAKES: never begun while this house may
        # make nothing (the running player is left as it is, still playing).
        if not await ours(what):
            return False
        why_not = docker_names.create_refusal()
        if why_not is not None:
            note_left_alone(name, what, why_not)
            _doubt_remakes[name] = (room_id or name, what)
            return False
        return True

    if state is not None:
        host_ip = await _control_port_host_ip(name)
        if (host_ip is not None and host_ip != _CONTROL_BIND
                and await remake_ok("making it again with its control port on this machine only")):
            # Created by an older provisioner that published the control
            # port on every interface. Port bindings can't be edited in
            # place, so recreate it; the named data volume survives, so the
            # room's library DB, playlists and stored queue come back.
            # One-time: the replacement publishes on loopback and never
            # trips this branch again.
            log.warning(
                "MPD container %s publishes its control port on %r; "
                "recreating it bound to %s (data volume kept)",
                name, host_ip or "0.0.0.0", _CONTROL_BIND,
            )
            rc, _, err = await _run_docker("rm", "-f", name, timeout=30.0)
            if rc != 0:
                raise RuntimeError(f"docker rm -f {name}: {err.strip()[:200]}")
            state = None
    if state is not None and check_music_mount:
        # The music folder is bound when the container is CREATED: one made
        # on another music_dir (Settings changed it, then a restart) would
        # go on playing the old folder. Recreate it on today's (volume kept).
        # Only at the core's start (warm_known_rooms), never on the
        # on-demand or healing paths, which leave a running player alone.
        source = await _music_mount_source(name)
        why = None
        if source is not None and not _same_dir(source, music_dir):
            why = f"plays {source}, but the music folder is now {music_dir}"
        else:
            # The same for the nested spoken-audio mounts: on the Windows
            # install the podcasts folder moved from inside the distro to
            # /srv/media/podcasts (2026-11-11), and a player made before
            # would go on serving the old one at /music/podcasts.
            nested = await _nested_mount_sources(name)
            for host_path, sub in await asyncio.to_thread(_nested_mountpoints, music_dir):
                had = nested.get(f"/music/{sub}")
                if had is not None and not _same_dir(had, host_path.as_posix()):
                    why = f"has {had} at /music/{sub}, but that folder is now {host_path.as_posix()}"
                    break
        if why is not None and await remake_ok("making it again for the new music folder"):
            log.warning("MPD container %s %s; recreating it (data volume kept)", name, why)
            rc, _, err = await _run_docker("rm", "-f", name, timeout=30.0)
            if rc != 0:
                raise RuntimeError(f"docker rm -f {name}: {err.strip()[:200]}")
            state = None
    if state is not None and check_conf and room_id is not None:
        verdict, had = await _conf_verdict(room_id, name, state, control_port,
                                           overdue=conf_overdue)
        if verdict == "recreate":
            try:
                if not await remake_ok("making it again with the new mpd.conf"):
                    verdict = "not-ours"
            except OwnershipUnknown:
                verdict = "defer: Docker can say whose the player is"
        if verdict == "not-ours":
            _conf_refused[room_id] = had or ""
            _conf_pending.pop(room_id, None)    # not this house's to remake: never retried
            _conf_quiet_since.pop(room_id, None)
            _conf_pending_since.pop(room_id, None)
        elif verdict == "recreate":
            await _stop_and_remove(name)
            state = None
            _conf_pending.pop(room_id, None)
            _conf_quiet_since.pop(room_id, None)
            _conf_pending_since.pop(room_id, None)
            log.warning(
                "music player for room=%s made again with the new mpd.conf (%s -> %s); "
                "queue and data volume kept", room_id, had or "unlabelled", conf_fingerprint(),
            )
        elif verdict.startswith("defer"):
            _conf_pending_since.setdefault(room_id, time.monotonic())
            if room_id not in _conf_pending:
                log.warning("music player for room=%s has an older mpd.conf; it is made again "
                            "once %s", room_id, verdict.partition(":")[2].strip())
            _conf_pending[room_id] = (int(control_port), int(http_port), name)
    if state == "running":
        return
    if state is None:
        await _create_container(
            name=name,
            image=image,
            control_port=control_port,
            http_port=http_port,
            music_dir=music_dir,
            volume_name=volume_name,
        )
    else:
        # exited / paused / created — bring it back up. Configuration changes
        # (volume / port) would require a recreate, but the only field that
        # ever changes between starts is the image tag, which we keep stable.
        # The nested mounts' placeholders first: one removed since the
        # container was made fails the start (_nested_mountpoints).
        if not await ours("starting it"):
            raise RuntimeError(f"{name} is not provably this house's own player: left as it is")
        await asyncio.to_thread(_nested_mountpoints, music_dir)
        await _start_container(name)
    # The container was just created or (re)started — re-assert the mixer
    # volume so a room booting from wiped/stale MPD state isn't silently
    # attenuated. Only runs when we actually start something (the early
    # return above skips already-running daemons, leaving their live volume
    # — possibly a user's deliberate setvol — untouched).
    await _after_start(room_id, control_port)


# ─── the settings a room's player was made with ───────────────────────────
#
# mpd.conf is bind-mounted when a room's container is CREATED, so a house
# that already has its rooms keeps the old settings until each container is
# made again. Every container carries CONF_LABEL, a fingerprint of the file
# it was made with (none: made before 1.4.0). When the label differs from
# today's file:
#
# * the core's start (warm_known_rooms) makes the container again, one room
#   at a time, when its player is not playing: stopped first with `docker
#   stop`, so MPD writes its state file (queue, song, place) on the way out,
#   then removed; the new one mounts the same named data volume
#   (/var/lib/mpd: state file, database, playlists, stickers), so the room
#   comes back with its queue;
# * a room that is playing (or whose player can't say) is left as it is and
#   noted in _conf_pending; the playback sweeper (every few seconds) makes
#   at most one such room again per tick once its player has been stopped
#   or paused for CONF_QUIET_SEC on every look (a play starts paused until
#   the speaker says it is ready, and a person may resume a pause: neither
#   is a quiet room);
# * only a room player Domovoi made (room_player_problem: Domovoi's image,
#   the provisioner's mounts and restart policy, nothing risky), never
#   while a tamper incident freezes risky operations, never while another
#   operation holds the room; the room is held for the container guard
#   while it is made again (and the minute after), so the guard sees the
#   new container (same name, same image) as the room's player.

#: The label on every room's container: the :func:`conf_fingerprint` of the
#: mpd.conf it was created with.
CONF_LABEL = "domovoi.mpd-conf"

#: room_id -> (control port, http port, container): rooms whose player has
#: an older mpd.conf and was playing (or couldn't be checked) when its turn
#: came.
_conf_pending: dict[str, tuple[int, int, str]] = {}

#: room_id -> monotonic time the sweeper first saw that pending room's
#: player not playing, since when it has not played.
_conf_quiet_since: dict[str, float] = {}

#: How long a pending room's player must have been quiet before the sweeper
#: makes it again.
CONF_QUIET_SEC = 60.0

#: room_id -> monotonic time the room was first left for later.
_conf_pending_since: dict[str, float] = {}

#: How often the sweeper looks for a player made with older settings that
#: neither the start's warm nor its retry got to judge (Docker late or not
#: answering then, a player the container guard started).
OLDER_SCAN_SEC = 600.0
_older_scan_at: float | None = None
#: room_id -> the label of a player Domovoi won't make again (not one it
#: made, or not this house's): not queued again while it keeps that label.
_conf_refused: dict[str, str] = {}

#: The longest a room that never goes quiet keeps an older mpd.conf (or
#: older run arguments, R7-SUPPLY2-3): past it the sweeper makes it again
#: while it plays (its music stops once and its queue and place come back).
#: Counted from when this core first left it for later.
CONF_DEADLINE_SEC = 6 * 3600.0

#: How long `docker stop` lets MPD write its state file before Docker kills it.
STOP_GRACE_SEC = 15


def conf_fingerprint(run_shape: str | None = None) -> str:
    """A short fingerprint of today's mpd.conf (line endings aside, so a
    Windows checkout matches a Linux one) and of how the player is run
    (:data:`RUN_SHAPE`, and the account and groups it runs as: a player
    made before the core joined a NAS's group is made again with it)."""
    data = _MPD_CONF.read_bytes().replace(b"\r\n", b"\n")
    shape = f"{run_shape or RUN_SHAPE}|{run_user()}|{','.join(map(str, run_groups()))}"
    return hashlib.sha256(data + b"\0run:" + shape.encode()).hexdigest()[:16]


def _may_interrupt(had: str | None) -> bool:
    """Whether a player labelled ``had`` may be made again while it plays,
    once CONF_DEADLINE_SEC has passed."""
    return had not in {conf_fingerprint(shape) for shape in WAITS_FOR_QUIET_FROM}


async def _conf_label(name: str) -> str | None:
    """The :data:`CONF_LABEL` container ``name`` was made with, ``""``
    when it has none, None when docker can't say (then nothing is
    recreated on its word)."""
    rc, out, _ = await _run_docker("inspect", "-f", "{{json .Config.Labels}}", name, timeout=10.0)
    if rc != 0:
        return None
    try:
        labels = json.loads(out.strip() or "null") or {}
    except ValueError:
        return None
    if not isinstance(labels, dict):
        return None
    return str(labels.get(CONF_LABEL) or "")


async def _room_playing(control_port: int) -> bool | None:
    """Whether the player on ``control_port`` is playing; None when it
    can't say (not answering), which counts as playing."""
    from domovoi.clients.mpd import RealMPDClient

    try:
        state = await asyncio.wait_for(
            RealMPDClient(settings.mpd_host, int(control_port)).state(), timeout=5.0)
    except Exception:  # noqa: BLE001
        return None
    return state == "play"


async def _conf_verdict(room_id: str, name: str, state: str, control_port: int, *,
                        overdue: bool = False) -> tuple[str, str | None]:
    """What to do about container ``name``'s mpd.conf, and the label it
    has: ``"keep"`` (today's, or docker can't say), ``"recreate"``,
    ``"defer: <when>"`` (playing, frozen, can't be checked: try again
    later) or ``"refused"`` (not a room player Domovoi made: logged, left
    alone)."""
    had = await _conf_label(name)
    if had is None or had == conf_fingerprint():
        return "keep", had
    incident = await frozen_by()
    if incident is not None:
        return f"defer: risky operations are no longer frozen ({incident})", had
    obs = await _inspect_room(name)
    if obs is None:
        return "keep", had
    try:
        image_ids = await _trusted_image_ids()
    except Exception as e:  # noqa: BLE001 — no proof it's ours
        return f"defer: its image can be checked ({str(e)[:120]})", had
    problem = room_player_problem(obs, image_ids)
    if problem is not None:
        _warn_hourly(f"conf:{room_id}", "container %s for room=%s keeps its older mpd.conf: %s",
                     name, room_id, problem)
        return "refused", had
    if overdue and _may_interrupt(had):
        return "recreate", had        # past CONF_DEADLINE_SEC: made again while it plays
    if state == "running" and await _room_playing(control_port) is not False:
        return "defer: it stops playing", had
    return "recreate", had


async def _stop_and_remove(name: str) -> None:
    """Stop container ``name`` the polite way (MPD writes its state file
    on SIGTERM: queue, song and place survive), then remove it."""
    rc, _, err = await _run_docker("stop", "-t", str(STOP_GRACE_SEC), name,
                                   timeout=STOP_GRACE_SEC + 30.0)
    if rc != 0:
        log.warning("docker stop %s: %s; removing it anyway", name, err.strip()[:200])
    rc, _, err = await _run_docker("rm", "-f", name, timeout=30.0)
    if rc != 0:
        raise RuntimeError(f"docker rm -f {name}: {err.strip()[:200]}")
    _port_problems.pop(name, None)       # gone: what it couldn't bind is no longer said


def conf_pending() -> dict[str, tuple[int, int, str]]:
    """The rooms waiting to be made again with today's mpd.conf (a copy)."""
    return dict(_conf_pending)


async def queue_older_players(*, now: float | None = None) -> None:
    """Every :data:`OLDER_SCAN_SEC`, queue each room's player made with older
    settings. The first call only starts the clock: the warm is at work."""
    global _older_scan_at
    from domovoi.clients import mpd as mpd_module

    now = time.monotonic() if now is None else now
    if _older_scan_at is None or now - _older_scan_at < OLDER_SCAN_SEC:
        _older_scan_at = now if _older_scan_at is None else _older_scan_at
        return
    _older_scan_at = now
    for room_id, (ctrl, http) in list(mpd_module._room_ports.items()):
        container = _room_containers.get(room_id)
        if container and room_id not in _conf_pending and room_busy(room_id) is None:
            await _queue_if_older(room_id, ctrl, http, container)


async def retry_conf_pending() -> str | None:
    """The playback sweeper's turn: make again at most ONE room still on
    an older mpd.conf whose player has been quiet (stopped or paused) for
    :data:`CONF_QUIET_SEC`. Returns the room
    made again, or None. Never raises."""
    await queue_older_players()
    if not _conf_pending:
        return None
    fp = conf_fingerprint()
    for room_id, (ctrl, http, container) in list(_conf_pending.items()):
        try:
            if room_busy(room_id) is not None:
                continue
            had = await _conf_label(container)
            if had is None:
                continue              # gone or docker unhappy: next tick
            if had == fp:
                _conf_pending.pop(room_id, None)
                continue              # made again by someone else meanwhile
            waited = time.monotonic() - _conf_pending_since.setdefault(room_id, time.monotonic())
            # A player that can't be asked counts as playing: its stream may
            # well be serving while its control port is slow.
            overdue = waited >= CONF_DEADLINE_SEC and _may_interrupt(had)
            if not overdue:
                if await _room_playing(ctrl) is not False:
                    _conf_quiet_since.pop(room_id, None)
                    # Not silent: once an hour into the log, and so onto
                    # Settings → System → Health's recent problems.
                    if _may_interrupt(had):
                        left = CONF_DEADLINE_SEC - (time.monotonic() - _conf_pending_since[room_id])
                        later = (", or in about %d hour(s) at the latest (its music then stops "
                                 "once)" % max(1, round(left / 3600)))
                    else:
                        later = ""
                    _warn_hourly(f"conf-wait:{room_id}",
                                 "music player for room=%s isn't updated yet: it is playing. It is "
                                 "updated once it has been stopped or paused for a minute%s.",
                                 room_id, later)
                    continue
                now = asyncio.get_running_loop().time()
                quiet = _conf_quiet_since.setdefault(room_id, now)
                if now - quiet < CONF_QUIET_SEC:
                    continue
            # Judged first, holding nothing: the room is held (which the
            # container guard skips) only to remake it, and the sweeper never
            # starts a player, so a stopped one waits for its own heal and a
            # refused or frozen one is left as it is.
            state = await _container_state(container)
            if state != "running":
                continue
            verdict, _ = await _conf_verdict(room_id, container, state, ctrl, overdue=overdue)
            if verdict == "refused":
                _leave_refused(room_id, had)
                continue
            if verdict != "recreate":
                continue
            if overdue:
                log.warning("music player for room=%s has played for %d hours on an older "
                            "mpd.conf; it is made again now (its music stops once)",
                            room_id, int(CONF_DEADLINE_SEC // 3600))
            # The room's lock, as every make takes it: a retirement waits for
            # this one (and removes the new player) or has run already.
            async with _room_lock(room_id):
                if room_id not in _conf_pending:
                    continue
                with _room_hold(room_id, "being made again with the new mpd.conf"):
                    try:
                        await _ensure_container(
                            name=container, image=settings.mpd_image_tag, control_port=ctrl,
                            http_port=http, music_dir=settings.music_dir,
                            volume_name=_volume_name(room_id, container), room_id=room_id,
                            check_conf=True, conf_overdue=overdue,
                        )
                    except Exception:
                        # It may be removed and not made: the warm's retry
                        # makes a missing one and leaves a running one alone.
                        schedule_warm_retry([(room_id, ctrl, http, container)])
                        raise
            if room_id not in _conf_pending:
                _conf_quiet_since.pop(room_id, None)
                return room_id
        except Exception as e:  # noqa: BLE001 — the next tick tries again
            _warn_hourly(f"conf-retry:{room_id}",
                         "music player for room=%s not made again with the new mpd.conf: %s",
                         room_id, e)
    return None


async def _music_mount_source(name: str) -> str | None:
    """The host folder container ``name`` has at /music, or None when
    docker can't say (then nothing is recreated on its word)."""
    rc, out, _ = await _run_docker(
        "inspect", "-f", '{{range .Mounts}}{{if eq .Destination "/music"}}{{.Source}}{{end}}{{end}}', name,
        timeout=10.0,
    )
    return (out.strip() or None) if rc == 0 else None


async def _nested_mount_sources(name: str) -> dict[str, str]:
    """The host folder container ``name`` has at each mount below /music
    (``/music/podcasts``, ``/music/audiobooks``), by destination; {} when
    docker can't say (then nothing is recreated on its word). A mount it
    lacks is not "another folder" either: only a different one is."""
    rc, out, _ = await _run_docker(
        "inspect", "-f",
        '{{range .Mounts}}{{if ne .Destination "/music"}}{{.Destination}}\t{{.Source}}\n{{end}}{{end}}', name,
        timeout=10.0,
    )
    if rc != 0:
        return {}
    found: dict[str, str] = {}
    for line in out.splitlines():
        dest, sep, src = line.partition("\t")
        if sep and dest.startswith("/music/") and src.strip():
            found[dest.strip()] = src.strip()
    return found


#: How Docker Desktop names a Windows drive's folder on the host side of a
#: bind mount (``docker inspect`` .Source): /run/desktop/mnt/host/c/...,
#: older releases /host_mnt/c/....
_DESKTOP_SOURCE = re.compile(r"^/(?:run/desktop/mnt/host|host_mnt)/([A-Za-z])(/.*)?\Z")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:(/.*)?\Z")


def _mount_key(path: str) -> str | None:
    """A form two names of one folder share: a Windows folder as ``c:/...``
    (lower case: Windows doesn't tell case apart), a Linux path normalized.
    None for a Docker Desktop source of a shape this doesn't know, which
    then never counts as a different folder."""
    p = path.strip().replace("\\", "/")
    m = _DESKTOP_SOURCE.match(p)
    if m:
        p = f"{m.group(1)}:{m.group(2) or '/'}"
    elif p.startswith(("/run/desktop/", "/host_mnt/")):
        return None
    if _DRIVE_PATH.match(p):
        p = p.lower().rstrip("/") or p.lower()
        return p if len(p) > 2 else p + "/"
    return os.path.normpath(p)


def _same_dir(source: str, music_dir: str) -> bool:
    """Whether a container's /music source is ``music_dir``. Unsure counts
    as the same: a player is recreated only when the folder is surely
    another, never on every start because Docker spells it its own way."""
    a, b = _mount_key(source), _mount_key(music_dir)
    if a is None or b is None or a == b:
        return True
    try:
        return os.path.realpath(source) == os.path.realpath(music_dir)
    except OSError:
        return False


async def recreate_rooms(why: str) -> list[dict]:
    """Every room's player made again from its ``mpd_rooms`` row (same data
    volume: playlists and queue survive), so its mounts are taken afresh:
    after the media folders moved on a Windows install, where the Linux
    path stays /srv/media/music but the folder behind it changed
    (domovoi/media_folders.py). Each room is held for the container guard
    while it is replaced. A room that fails is named in the answer."""
    from domovoi import docker_names
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT room_id, control_port, http_port, container_name FROM mpd_rooms ORDER BY created_at"
        ))).all()
    out: list[dict] = []
    for room_id, ctrl, http, container in rows:
        entry = {"room": room_id, "error": None}
        try:
            async with _room_lock(room_id):
                with _room_hold(room_id, why):
                    if not await _room_recorded(room_id, container):
                        entry["error"] = "the room was retired meanwhile"
                        out.append(entry)
                        continue
                    # Removed only on a clear "this house's own"; a clear
                    # "missing" needs no removal; anything Docker can't say
                    # does nothing (the error names the room).
                    if await _presence(container):
                        if not await _ours_to_touch(container, "making it again for the moved media folders"):
                            raise RuntimeError(
                                f"{container} is not provably this house's own player: left as it is")
                        if docker_names.create_refusal() is not None:
                            note_left_alone(container, "making it again for the moved media folders",
                                            docker_names.create_refusal() or "")
                            _doubt_remakes[container] = (room_id, "making it again for the moved media folders")
                            raise RuntimeError(f"{container} not made again: this house may make nothing yet")
                        rc, _, err = await _run_docker("rm", "-f", container, timeout=30.0)
                        if rc != 0 and "No such container" not in err:
                            raise RuntimeError(f"docker rm -f {container}: {err.strip()[:200]}")
                    await _ensure_container(
                        name=container, image=settings.mpd_image_tag, control_port=int(ctrl), http_port=int(http),
                        music_dir=settings.music_dir, volume_name=_volume_name(room_id, container),
                        room_id=room_id,
                    )
        except Exception as e:  # noqa: BLE001 - the other rooms still move
            log.warning("music player for room=%s not recreated (%s): %s", room_id, why, e)
            entry["error"] = str(e)[:300]
        out.append(entry)
    if rows:
        log.info("recreated %d MPD room(s): %s", len(rows), why)
    return out


# What MPD says first on every control connection: "OK MPD <version>".
_MPD_GREETING = b"OK MPD "
# The most one connect, or one wait for the greeting, may take.
_MPD_ATTEMPT_SEC = 2.0


async def _wait_for_mpd(host: str, port: int, timeout: float, interval: float = 0.3) -> bool:
    """Poll until MPD itself answers on host:port with its ``OK MPD``
    greeting. Returns True on success, False once ``timeout`` has run out.

    A TCP connect is not enough. The control port is published through
    Docker's port proxy, which accepts a loopback connection even while
    nothing in the container listens yet (a daemon still starting, still
    scanning the library), then closes it with no bytes: a connect-only wait
    returned at once and the caller went on to a daemon that was not there.
    MPD sends its greeting as soon as it accepts a client, so reading one
    line is the whole check. Every connect and every read is bounded by
    what is left of ``timeout``, so neither a refusing port nor a frozen
    daemon (accepts, never speaks) holds the caller past it.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return False
        writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=min(_MPD_ATTEMPT_SEC, remaining),
            )
            line = await asyncio.wait_for(
                reader.readline(),
                timeout=min(_MPD_ATTEMPT_SEC, max(0.05, deadline - loop.time())),
            )
            if line.startswith(_MPD_GREETING):
                return True
        except (OSError, asyncio.TimeoutError, ValueError):
            pass
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass
        await asyncio.sleep(max(0.0, min(interval, deadline - loop.time())))


# ─── Public API ───────────────────────────────────────────────────────────

async def ensure_image() -> None:
    """Build the MPD image if it isn't already present.

    Idempotent. The build itself relies on the same ``Dockerfile.mpd`` that
    docker-compose used to consume directly. First run takes ~10–30 s; cached
    layers on every subsequent boot.

    Under ``INTERNET_ACCESS=never`` a missing image is not built: the build
    pulls ``debian:bookworm-slim`` and runs apt. It raises the way a failed
    build does, so the caller's handling is unchanged.
    """
    if await _image_exists(settings.mpd_image_tag):
        await _note_image_for_guard(built=False)
        return
    if egress.internet_turned_off():
        msg = (
            "the music container image is missing and internet access is "
            "turned off; build it while online (docs/INTERNET.md)"
        )
        log.warning(msg)
        raise RuntimeError(msg)
    from domovoi.container_guard import holds

    with holds.holding("mpd-image", "the music player image is being built", settle_sec=60.0):
        await _build_image(settings.mpd_image_tag)
    log.info("MPD image build complete")
    await _note_image_for_guard(built=True)


def rebuild_unavailable() -> str | None:
    """Why the admin's "rebuild the music player image" can't run here, in
    plain words, or None when it can. The build pulls Debian's base image
    and runs apt, so not with internet access turned off."""
    if not settings.mpd_image_tag:
        return "no music player image is configured (MPD_IMAGE_TAG)"
    if egress.internet_turned_off():
        return "internet access is turned off, and the build downloads Debian's packages"
    return None


_REBUILD_LOCK: asyncio.Lock | None = None


class RebuildBusy(RuntimeError):
    """A rebuild is already running."""


async def _container_image(name: str) -> str | None:
    """The image ID container ``name`` runs, or None (gone, docker unhappy)."""
    rc, out, _ = await _run_docker("inspect", "-f", "{{.Image}}", name, timeout=10.0)
    return (out.strip() or None) if rc == 0 else None


async def rebuild_image() -> dict:
    """The admin's "rebuild the music player image now" (Containers page).

    Builds the image exactly as the core does when it is missing
    (:func:`_build_image`), records it as the container guard's baseline
    (``built=True``: the image Domovoi built), then puts every room's
    player on it the way an update does: each room container on another
    image is removed and created again from its ``mpd_rooms`` row, with the
    same data volume (playlists and queue survive; what a room is playing
    stops). Every room, and the tag, is held for the guard from before the
    build until the last room is done (and the usual minute after): once
    the baseline moves, a room still waiting its turn runs the old image,
    which the guard would otherwise call a different image. A room that
    could not be moved is named in the answer. A tamper incident about the
    image stays open: clearing it is the admin's call. Raises
    :class:`RebuildBusy` when one is running or an update or restart is
    under way, RuntimeError when it can't run here or the build fails."""
    global _REBUILD_LOCK
    why = rebuild_unavailable()
    if why:
        raise RuntimeError(why)
    from domovoi import self_restart

    if await asyncio.to_thread(self_restart.underway):
        raise RebuildBusy(
            "an update or restart is under way; rebuild the music player image once it has finished"
        )
    # No await between this check and taking the lock below: two clicks at
    # once give one rebuild and one "already being rebuilt".
    if _REBUILD_LOCK is None:
        _REBUILD_LOCK = asyncio.Lock()
    if _REBUILD_LOCK.locked():
        raise RebuildBusy("the music player image is already being rebuilt")
    from contextlib import ExitStack

    from domovoi.container_guard import holds
    from domovoi import docker_names
    from domovoi.container_guard.engine import note_mpd_image
    from domovoi.db.session import session_scope

    async with _REBUILD_LOCK:
        tag = settings.mpd_image_tag
        async with session_scope() as s:
            rows = (await s.execute(text(
                "SELECT room_id, control_port, http_port, container_name "
                "FROM mpd_rooms ORDER BY created_at"
            ))).all()
        rooms: list[dict] = []
        with ExitStack() as stack:
            stack.enter_context(holds.holding(
                "mpd-image", "the music player image is being rebuilt", settle_sec=60.0))
            for room_id, *_ in rows:
                stack.enter_context(_room_hold(room_id, "restarting on the rebuilt image"))
            await _build_image(tag)
            image_id = await _image_id(tag)
            if not image_id:
                raise RuntimeError(f"the build finished but {tag} names no image")
            baseline = await note_mpd_image(image_id, built=True)
            log.warning("music player image rebuilt by the admin: %s (%s)", image_id[:19], baseline)
            for room_id, ctrl, http, container in rows:
                entry = {"room": room_id, "recreated": False, "error": None}
                try:
                    async with _room_lock(room_id):
                        if not await _room_recorded(room_id, container):
                            entry["error"] = "the room was retired meanwhile"
                            rooms.append(entry)
                            continue
                        running = await _container_image(container)
                        if running is not None and running != image_id:
                            if not await _ours_to_touch(container, "moving it to the rebuilt image"):
                                raise RuntimeError(
                                    f"{container} is not provably this house's own player: left as it is")
                            if docker_names.create_refusal() is not None:
                                note_left_alone(container, "moving it to the rebuilt image",
                                                docker_names.create_refusal() or "")
                                _doubt_remakes[container] = (room_id, "moving it to the rebuilt image")
                                raise RuntimeError(f"{container} not made again: this house may make nothing yet")
                            rc, _, err = await _run_docker("rm", "-f", container, timeout=30.0)
                            if rc != 0:
                                raise RuntimeError(f"docker rm -f {container}: {err.strip()[:200]}")
                            entry["recreated"] = True
                        await _ensure_container(
                            name=container, image=tag, control_port=int(ctrl), http_port=int(http),
                            music_dir=settings.music_dir, volume_name=_volume_name(room_id, container),
                            room_id=room_id,
                        )
                except Exception as e:  # noqa: BLE001 — the other rooms still move
                    log.warning("music player for room=%s not moved to the rebuilt image: %s", room_id, e)
                    entry["error"] = str(e)[:300]
                rooms.append(entry)
    return {"image_id": image_id, "baseline": baseline, "rooms": rooms}


async def warm_known_rooms() -> int:
    """Restart every previously-provisioned MPD container at startup.

    Without this, a Pi reconnecting after server restart would have
    to wait for `ensure_room` to re-spawn its container before the first
    music command works. Restarting up-front is cheap and keeps user-facing
    latency low.

    Also rebuilds the in-memory port cache in `clients.mpd._room_ports` so
    `get_mpd_client_for` and `mpd_stream_url_for` work without a DB hit on
    the request path.
    """
    from domovoi.clients import mpd as mpd_module
    from domovoi.db.session import session_scope

    rooms_warmed = 0
    await _load_room_volumes()
    async with session_scope() as session:
        result = await session.execute(
            text(
                "SELECT room_id, control_port, http_port, container_name "
                "FROM mpd_rooms ORDER BY created_at"
            )
        )
        rows = result.all()

    failed: list[tuple[str, int, int, str]] = []
    from domovoi import docker_names

    held = docker_names.held_containers()
    for room_id, ctrl, http, container in rows:
        mpd_module._room_ports[room_id] = (int(ctrl), int(http))
        _note_container(room_id, container)
        if container in held:
            # Started by docker_names once its older player is settled.
            log.info("music player for room=%s waits for its older player to be settled", room_id)
            continue
        try:
            # Every make takes the room's lock and re-checks its row inside it
            # (_room_lock): a purge in the first seconds after boot either waits
            # for this warm (and removes what it made) or runs first.
            async with _room_lock(room_id):
                if not await _room_recorded(room_id, container):
                    log.info("music player for room=%s not warmed: the room is no longer recorded "
                             "as %s", room_id, container)
                    mpd_module._room_ports.pop(room_id, None)    # retired meanwhile
                    continue
                with _room_hold(room_id, "starting"):
                    await _ensure_container(
                        name=container,
                        image=settings.mpd_image_tag,
                        control_port=int(ctrl),
                        http_port=int(http),
                        music_dir=settings.music_dir,
                        volume_name=_volume_name(room_id, container),
                        check_music_mount=True,
                        room_id=room_id,
                        check_conf=True,
                    )
            rooms_warmed += 1
        except Exception as e:
            log.warning("failed to warm MPD for room=%s: %s", room_id, e)
            failed.append((str(room_id), int(ctrl), int(http), str(container)))
    if rows:
        log.info("warmed %d/%d MPD rooms", rooms_warmed, len(rows))
    if failed:
        schedule_warm_retry(failed)
    return rooms_warmed


# ─── self-heal: rooms whose player stopped and stayed stopped ─────────────
#
# ``--restart unless-stopped`` does not cover a start that FAILS: when the
# Docker daemon restores its containers at boot and one won't start (a
# nested mount's placeholder folder gone from the music folder, see
# _nested_mountpoints; a music folder not mounted yet), Docker records exit
# code 128 and never tries that container again (2026-11-11: every room of
# a house stayed down for 14 hours after an update restarted its WSL VM,
# its Music/audiobooks placeholder gone). Each start below remakes the
# placeholders first. Three places start such a room again, all through
# start_stopped_room: the core's start (a bounded retry, in the background,
# of the rooms its warm couldn't start), a music command that can't reach
# its room's player (clients/mpd.py, once, then the command again) and the
# container guard (engine.py, one start with backoff before it reports the
# room). Every one of them:
#
# * starts only a STOPPED container: never recreates one that exists (a
#   running one is left as it is, whatever it mounts);
# * starts only a container that is a room player Domovoi made: Domovoi's
#   music player image (the guard's recorded baseline), no privileged mode,
#   host namespaces or Docker socket, the provisioner's restart policy and
#   mounts (container_guard.detect.room_player_shape); started by its ID,
#   so the container judged is the one started;
# * starts only this house's own player (docker_names.player_refusal: not
#   another house's or another copy's, nothing unstamped while a copy check
#   is unclear); anything else is left as it is, said on Health;
# * refuses while a tamper incident freezes risky operations, and when the
#   freeze can't be read (fails closed);
# * leaves a room alone while another operation holds it (a warm, a retire,
#   the image rebuild).

# When the start's background retry looks again at the rooms its warm could
# not start: about ten minutes in all, then the guard takes over.
WARM_RETRY_DELAYS: tuple[float, ...] = (10.0, 20.0, 40.0, 80.0, 160.0, 300.0)
# How long after one self-heal attempt for a room a music command may try
# another: a dashboard polling a dead room doesn't run `docker start` every
# few seconds.
HEAL_COOLDOWN_SEC = 60.0
# After a start, the internet-off purge asks the room this many times, this
# far apart, while its daemon comes up.
PURGE_TRIES = 3
PURGE_RETRY_SEC = 2.0

_warm_retry_task: asyncio.Task | None = None
_heal_last: dict[str, float] = {}
_heal_tasks: dict[str, asyncio.Future] = {}
# Post-start work running in the background: referenced here so the event
# loop's weak reference isn't the only one (a task can vanish mid-run).
_BACKGROUND: set[asyncio.Task] = set()


def reset_self_heal() -> None:
    """Forget cooldowns and in-flight heals (tests)."""
    global _warm_retry_task
    _heal_last.clear()
    _heal_tasks.clear()
    _ROOM_LOCKS.clear()
    _ownership_problems.clear()
    _doubt_not_made.clear()
    _doubt_remakes.clear()
    _later_notes.clear()
    _conf_pending.clear()
    _conf_quiet_since.clear()
    _conf_pending_since.clear()
    _warm_retry_task = None
    _WARNED_AT.clear()


async def frozen_by() -> str | None:
    """Why the self-heal must not start anything right now, in words, or
    None: an open tamper incident (``"incident #12"``), or a freeze state
    that can't be read. Fails CLOSED, as the HTTP freeze does for the open
    channels (container_guard/freeze.py): a start needs only Docker, not
    the database."""
    try:
        from domovoi.container_guard import store
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            rows = await store.frozen_by(s)
    except Exception as e:  # noqa: BLE001 — fail closed
        return f"the freeze state can't be read ({str(e)[:120]})"
    return f"incident #{rows[0].get('id')}" if rows else None


def room_busy(room_id: str) -> str | None:
    """Another operation is working on ``room_id``'s player right now (a
    warm, a retire, a start, the image rebuild): its reason, or None."""
    from domovoi.container_guard import holds

    if _REBUILD_LOCK is not None and _REBUILD_LOCK.locked():
        return "the music player image is being rebuilt"
    running = holds._RUNNING.get(f"room:{room_id}")
    if running is not None and running[0] > 0:
        return str(running[2])
    return None


async def _inspect_room(target: str) -> Any | None:
    """``docker inspect`` of one container (by name or ID) as the guard
    reads it (container_guard.model.Observed), or None when it isn't
    there."""
    from domovoi.container_guard.docker_cli import parse_inspect

    rc, out, _ = await _run_docker("inspect", "--type", "container", "--", target, timeout=10.0)
    if rc != 0:
        return None
    found = parse_inspect(out)
    return found[0] if found else None


async def _trusted_image_ids() -> set[str]:
    """The music player images a room may run: the guard's recorded
    baseline and the build before it, or, before the guard recorded any,
    what the tag names now. Raises when it can't be read (the caller then
    starts nothing)."""
    from domovoi.container_guard import store
    from domovoi.container_guard.engine import MPD_BASELINE_KEY, MPD_PREVIOUS_KEY
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        ids = {
            (row or {}).get("value")
            for row in (await store.get_baseline(s, MPD_BASELINE_KEY),
                        await store.get_baseline(s, MPD_PREVIOUS_KEY))
        }
    ids.discard(None)
    if not ids:
        tag_id = await _image_id(settings.mpd_image_tag)
        if tag_id:
            ids.add(tag_id)
    return {str(i) for i in ids}


def room_player_problem(obs: Any, image_ids: set[str]) -> str | None:
    """Why ``obs`` must not be started as a room's music player, in words,
    or None when it is one Domovoi made (see the section comment)."""
    from domovoi.container_guard.detect import room_player_shape

    if not image_ids or obs.image_id not in image_ids:
        return "it runs another image than Domovoi's music player"
    risky = obs.security()
    if risky:
        return f"it runs with {', '.join(risky)}"
    return room_player_shape(obs)


async def start_stopped_room(
    room_id: str,
    container: str | None = None,
    *,
    why: str,
    container_id: str | None = None,
) -> str:
    """``docker start`` a provisioned room's music player that exists but
    isn't running, by its ID, held for the container guard while it starts.
    Never creates or recreates anything. Returns what it found and did:
    ``"started"``, ``"running"`` (nothing to do), ``"missing"``,
    ``"frozen"``, ``"busy"`` (another operation holds the room),
    ``"refused"`` (not a room player Domovoi made: logged), or the state it
    leaves alone (``"paused"``, ``"restarting"``, ``"removing"``). Raises
    RuntimeError when Docker refuses the start (its words: a bind mount
    whose source is missing, a port another program holds). The caller runs
    :func:`_after_start` (or schedules it)."""
    target = container_id or container or _container_name(room_id)
    busy = room_busy(room_id)
    if busy is not None:
        log.info("music player for room=%s not started: %s", room_id, busy)
        return "busy"
    incident = await frozen_by()
    if incident is not None:
        _warn_hourly(f"frozen:{room_id}",
                     "music player for room=%s not started: %s (risky operations are frozen "
                     "until an admin clears it)", room_id, incident)
        return "frozen"
    obs = await _inspect_room(target)
    if obs is None:
        return "missing"
    if obs.running or obs.paused or obs.restarting or obs.status == "removing":
        return "paused" if obs.paused else ("restarting" if obs.restarting else
                                            "running" if obs.running else obs.status)
    try:
        image_ids = await _trusted_image_ids()
    except Exception as e:  # noqa: BLE001 — no proof it's ours: don't start it
        _warn_hourly(f"refused:{room_id}",
                     "music player for room=%s not started: its image can't be checked (%s)",
                     room_id, e)
        return "refused"
    problem = room_player_problem(obs, image_ids)
    if problem is not None:
        _warn_hourly(f"refused:{room_id}",
                     "container %s (%s) for room=%s not started: %s",
                     obs.name, obs.id[:12], room_id, problem)
        return "refused"
    from domovoi import docker_names

    whose = docker_names.player_refusal(obs.labels)
    if whose is not None:
        note_left_alone(obs.name.lstrip("/"), "starting it", whose)
        return "refused"
    with _room_hold(room_id, "starting again"):
        await asyncio.to_thread(_nested_mountpoints, settings.music_dir)
        await _start_container(obs.id)
    log.warning("music player for room=%s was %s; started it again (%s)",
                room_id, obs.status, why)
    return "started"


async def _after_start(room_id: str | None, control_port: int) -> None:
    """What every start of a room's player is followed by, wherever it
    came from: the mixer pinned to the startup volume (which waits for
    MPD's greeting), then, under ``INTERNET_ACCESS=never``, internet
    streams taken out of the room's queue (MPD resumes whatever its state
    file holds; mpd_internet.purge_room), and under every answer an
    internet entry that isn't relayed rewritten or removed
    (relay_queue.check_room), asked a few times while the daemon comes up.
    Never raises."""
    await _pin_startup_volume(control_port)
    if room_id is None:
        return
    from domovoi import relay_queue
    from domovoi.clients.mpd import RealMPDClient

    client = RealMPDClient(settings.mpd_host, control_port)
    for attempt in range(1, PURGE_TRIES + 1):
        try:
            # The never-purge, then (every answer) internet entries that
            # aren't relayed rewritten or removed (L20).
            await relay_queue.check_room(room_id, client)
            return
        except Exception as e:  # noqa: BLE001 — a daemon still starting
            if attempt == PURGE_TRIES:
                log.warning("internet off: couldn't check room=%s's music queue after "
                            "its start: %s", room_id, e)
                return
            await asyncio.sleep(PURGE_RETRY_SEC)


def schedule_after_start(room_id: str, control_port: int) -> asyncio.Task:
    """:func:`_after_start` in the background (the guard's check doesn't
    wait for MPD's greeting), kept referenced until it ends."""
    task = asyncio.get_running_loop().create_task(_after_start(room_id, control_port))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return task


async def _reconcile_room(room_id: str, ctrl: int, http: int, container: str) -> str:
    """One more go at a room the start's warm couldn't start, or one a
    music command found down. A MISSING container is created as the warm
    does; a stopped one is started by :func:`start_stopped_room` (all its
    checks); a running one is left exactly as it is: never recreated here,
    whatever it mounts or binds (that is the warm's call, at the core's
    next start). Returns ``"created"``, ``"started"``, ``"running"``, ``"retired"`` (no longer recorded: nothing made) or
    what :func:`start_stopped_room` said (``"frozen"``, ``"busy"``,
    ``"refused"``, ...); raises when Docker refuses."""
    busy = room_busy(room_id)
    if busy is not None:
        return "busy"
    incident = await frozen_by()
    if incident is not None:
        return "frozen"
    obs = await _inspect_room(container)
    if obs is None:
        # The room's lock from the re-check of its row through the docker run:
        # a retirement waits for this make (and then removes the new player) or
        # runs first (and the re-check finds no row). Never an orphan.
        async with _room_lock(room_id):
            with _room_hold(room_id, "being created again"):
                if await _container_state(container) is not None:
                    return "running"          # appeared meanwhile: someone else's start
                if not await _room_recorded(room_id, container):
                    # Retired (or renamed) since the caller read its rooms: a
                    # player made now would hold ports the allocator may hand
                    # to another room.
                    log.info("music player for room=%s not made: the room is no longer recorded "
                             "as %s", room_id, container)
                    return "retired"
                await _create_container(
                    name=container, image=settings.mpd_image_tag, control_port=ctrl,
                    http_port=http, music_dir=settings.music_dir,
                    volume_name=_volume_name(room_id, container),
                )
        await _after_start(room_id, ctrl)
        return "created"
    if obs.running:
        await _queue_if_older(room_id, ctrl, http, container)
        return "running"
    outcome = await start_stopped_room(
        room_id, container, why="it hadn't started with the core", container_id=obs.id)
    if outcome == "started":
        await _after_start(room_id, ctrl)
        await _queue_if_older(room_id, ctrl, http, container)
    return outcome


def _leave_refused(room_id: str, label: str) -> None:
    _conf_refused[room_id] = label
    _conf_pending.pop(room_id, None)
    _conf_pending_since.pop(room_id, None)
    _conf_quiet_since.pop(room_id, None)


async def _queue_if_older(room_id: str, ctrl: int, http: int, container: str) -> None:
    """A player the start's warm never looked at, made with older settings:
    left for the sweeper, which makes it again once its room is quiet."""
    try:
        had = await _conf_label(container)
    except Exception as e:  # noqa: BLE001 — never fails the heal it follows
        log.debug("player settings of room=%s unread: %s", room_id, type(e).__name__)
        return
    if had is None or had == conf_fingerprint() or _conf_refused.get(room_id) == had:
        return
    _conf_pending_since.setdefault(room_id, time.monotonic())
    _conf_pending[room_id] = (int(ctrl), int(http), container)


# room_id -> its lock: held by whatever MAKES the room's player (from the
# re-check of its mpd_rooms row through the docker run: the warm, its retry,
# a heal, doubt_settled, ensure_room, the moved media folders' and the image
# rebuild's remakes) and by its
# retirement (remove_room), so the two never interleave (DKR-4d re-run: a
# retire between the re-check and the run left an orphan player holding the
# room's ports). Nothing holding one takes another: a make and a retire
# call only the docker and database helpers, never each other, and the
# guard's and a heal's starts (start_stopped_room) take none.
_ROOM_LOCKS: dict[str, asyncio.Lock] = {}


def _room_lock(room_id: str) -> asyncio.Lock:
    lock = _ROOM_LOCKS.get(str(room_id))
    if lock is None:
        lock = _ROOM_LOCKS[str(room_id)] = asyncio.Lock()
    return lock


async def _room_recorded(room_id: str, container: str) -> bool:
    """Whether ``mpd_rooms`` still records ``room_id`` with this player,
    read right before one is made. Raises when the database can't say (the
    caller makes nothing then, and tries again)."""
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        stored = (await s.execute(
            text("SELECT container_name FROM mpd_rooms WHERE room_id = :r"), {"r": room_id}
        )).scalar()
    return stored is not None and str(stored) == str(container)


async def retry_warm(
    rooms: list[tuple[str, int, int, str]],
    delays: tuple[float, ...] = WARM_RETRY_DELAYS,
) -> list[str]:
    """Look again, after each of ``delays``, at the rooms the start's warm
    couldn't start, until each runs or the delays run out. Logs every
    outcome; returns the rooms still down at the end (the container guard
    reports those). A room it may not start (frozen, busy, not Domovoi's)
    is asked again at the next delay."""
    pending = list(rooms)
    for attempt, delay in enumerate(delays, start=1):
        if not pending:
            break
        await asyncio.sleep(delay)
        still: list[tuple[str, int, int, str]] = []
        for room in pending:
            room_id, ctrl, http, container = room
            try:
                outcome = await _reconcile_room(room_id, ctrl, http, container)
            except Exception as e:  # noqa: BLE001 — try again after the next delay
                log.warning(
                    "music player for room=%s still won't start (try %d of %d): %s",
                    room_id, attempt, len(delays), e,
                )
                still.append(room)
                continue
            if outcome in ("started", "created"):
                log.warning("music player for room=%s %s on try %d after the core's start",
                            room_id, outcome, attempt)
            elif outcome == "retired":
                continue                      # retired meanwhile: nothing left to start
            elif outcome != "running":
                log.warning("music player for room=%s not started (%s; try %d of %d)",
                            room_id, outcome, attempt, len(delays))
                still.append(room)
        pending = still
    if pending:
        log.warning(
            "music players still down after the start's retries: %s (the container guard reports them)",
            ", ".join(r[0] for r in pending),
        )
    return [r[0] for r in pending]


def schedule_warm_retry(rooms: list[tuple[str, int, int, str]]) -> asyncio.Task | None:
    """Run :func:`retry_warm` in the background (never awaited by the
    start). One at a time: a second warm while one runs leaves it be."""
    global _warm_retry_task
    if _warm_retry_task is not None and not _warm_retry_task.done():
        return _warm_retry_task
    try:
        _warm_retry_task = asyncio.get_running_loop().create_task(retry_warm(rooms))
    except RuntimeError:  # no loop: nothing to schedule on
        return None
    log.info("music players %s didn't start with the core; trying again in the background",
             ", ".join(r[0] for r in rooms))
    return _warm_retry_task


async def heal_room(room_id: str) -> bool:
    """A music command couldn't reach ``room_id``'s player: start it again
    if its container is stopped (or create it when it is missing), then
    wait for MPD's greeting. True when it did and the player now answers,
    so the caller tries its command once more. At most one attempt per room
    per :data:`HEAL_COOLDOWN_SEC`; commands arriving while one runs share
    it. Never raises."""
    task = _heal_tasks.get(room_id)
    if task is None or task.done():
        loop = asyncio.get_running_loop()
        last = _heal_last.get(room_id)
        if last is not None and loop.time() - last < HEAL_COOLDOWN_SEC:
            return False
        _heal_last[room_id] = loop.time()
        task = loop.create_task(_heal(room_id))
        _heal_tasks[room_id] = task
    try:
        return bool(await asyncio.shield(task))
    except Exception:  # noqa: BLE001 — _heal never raises; belt and braces
        return False


async def _heal(room_id: str) -> bool:
    from domovoi.clients import mpd as mpd_module

    ports = mpd_module._room_ports.get(room_id)
    if ports is None:
        return False
    ctrl, http = ports
    try:
        outcome = await _reconcile_room(room_id, int(ctrl), int(http), _container_name(room_id))
    except Exception as e:  # noqa: BLE001
        _warn_hourly(f"heal:{room_id}",
                     "music player for room=%s could not be started for a music command: %s",
                     room_id, e)
        return False
    if outcome not in ("started", "created"):
        return False
    log.warning("music player for room=%s was down; %s it for a music command", room_id, outcome)
    # _after_start pinned the volume, which waited for the greeting; wait
    # once more, briefly, in case that wait gave up early.
    return await _wait_for_mpd(settings.mpd_host, int(ctrl), timeout=5.0)


class RetireRefused(RuntimeError):
    """A room's retirement refused before anything changed: ``kind`` is
    ``"not_ours"`` (its player isn't provably this house's own: Health says
    why to an admin) or ``"docker"`` (Docker didn't answer: try again)."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


RETIRE_NOT_OURS = ("Not retired: its music player isn't provably this house's own (an admin can "
                   "see why in Health).")
RETIRE_DOCKER = ("Not retired: Docker isn't answering about its music player. Nothing changed; "
                 "try again.")


async def remove_room(room_id: str) -> dict[str, bool]:
    """Retire a room's MPD instance: remove its container, drop its
    ``mpd_rooms`` row, and release the ports back to the pool.

    The VOLUME is deliberately kept. It holds that ROOM's music state -
    playlists, stored queue - which belongs to the kitchen rather than to
    whichever Pi happened to be sitting in it, and a replacement satellite
    for the same room should inherit it. Deleting it is irreversible and
    nobody has asked for it.

    All or nothing (DKR-4): the container is removed only when it is
    provably this house's own, and the row only once the container is gone
    (or Docker clearly says there is none). Otherwise it raises
    :class:`RetireRefused` before anything changed, so the caller (the
    satellite purge, which calls this FIRST) changes nothing either: no row
    is kept behind for a retired room. A refusal because Docker didn't
    answer is a Health line until a retirement of that room gets through.
    """
    from domovoi.db.session import session_scope

    removed_container = False
    name = _container_name(room_id)
    try:
        async with session_scope() as s:
            stored = (await s.execute(
                text("SELECT container_name FROM mpd_rooms WHERE room_id = :r"), {"r": room_id}
            )).scalar()
        if stored:
            name = str(stored)
    except Exception as e:  # noqa: BLE001 — the name this process knows (still judged below)
        log.warning("mpd: room %s's container name not read: %s", room_id, e)

    def docker_down(why: str) -> RetireRefused:
        _ownership_problems[name] = (
            f"Domovoi couldn't retire the room {room_id}: Docker didn't answer about its music "
            f"player {name} ({why[:120]}), so nothing was removed and the room is still set up. "
            "Check that Docker is running, then retire the room again.")
        log.error("%s", _ownership_problems[name])
        return RetireRefused("docker", RETIRE_DOCKER)

    # The same lock a make holds (_reconcile_room, ensure_room): a make
    # under way finishes first, and its player is removed here.
    async with _room_lock(room_id):
        with _room_hold(room_id, "being removed"):
            try:
                present = await _presence(name)
                if present and not await _ours_to_touch(name, "removing it with its room"):
                    raise RetireRefused("not_ours", RETIRE_NOT_OURS)
            except OwnershipUnknown as e:
                raise docker_down(str(e)) from e
            if present:
                try:
                    rc, _, err = await _run_docker("rm", "-f", name)
                except Exception as e:  # noqa: BLE001 — a timeout says nothing
                    rc, err = 1, str(e)
                if rc != 0 and "no such" not in err.lower():
                    raise docker_down(err.strip() or f"docker rm exited {rc}")
                removed_container = True
            _ownership_problems.pop(name, None)

            async with session_scope() as s:
                result = await s.execute(
                    text("DELETE FROM mpd_rooms WHERE room_id = :r"), {"r": room_id}
                )
                removed_row = bool(result.rowcount)
            # And this process's own memory of it. Left behind, the next connect
            # of a room with the same id took the cached ports, started a
            # container and wrote no mpd_rooms row - so the next retire found no
            # row, left that container running, and the ports looked free to
            # the allocator (2026-10-13, found by the Windows satellite's e2e).
            from domovoi.clients import mpd as mpd_module

            mpd_module._room_ports.pop(room_id, None)
            mpd_module._clients.pop(room_id, None)
            _room_volumes.pop(room_id, None)
            _port_problems.pop(name, None)
            _later_notes.pop(name, None)
            _room_containers.pop(room_id, None)
            _conf_pending.pop(room_id, None)
            _conf_quiet_since.pop(room_id, None)
            _conf_pending_since.pop(room_id, None)
    log.info(
        "mpd: retired room=%s (container=%s row=%s)",
        room_id, removed_container, removed_row,
    )
    return {"container": removed_container, "row": removed_row}


async def ensure_room(room_id: str) -> tuple[int, int]:
    """Provision (or reuse) the MPD daemon for ``room_id`` — see
    :func:`_ensure_room`; held for the container guard while it runs."""
    # A retirement waits for this, as for any make (_room_lock).
    async with _room_lock(room_id):
        with _room_hold(room_id, "starting"):
            return await _ensure_room(room_id)


async def _ensure_room(room_id: str) -> tuple[int, int]:
    """Provision (or reuse) the MPD daemon for ``room_id``.

    Returns ``(control_port, http_port)``. Idempotent — concurrent calls for
    the same room collapse via the advisory lock + UNIQUE constraint. After
    the function returns, the control port is verified reachable (or a
    warning is logged if the wait timed out — handlers will surface a
    "music player unreachable" message in that case).

    Container start happens AFTER the DB transaction commits so we don't
    hold the row lock across a slow `docker run` (image pull / volume
    create can take seconds on first call).
    """
    from domovoi.clients import mpd as mpd_module
    from domovoi.db.session import session_scope

    cached = mpd_module._room_ports.get(room_id)
    container = _container_name(room_id)
    music_dir = settings.music_dir
    volume = _volume_name(room_id, container)

    if cached is not None:
        ctrl, http = cached
        try:
            await _ensure_container(
                name=container,
                image=settings.mpd_image_tag,
                control_port=ctrl,
                http_port=http,
                music_dir=music_dir,
                volume_name=volume,
                room_id=room_id,
            )
        except Exception as e:
            log.warning("ensure_container for room=%s failed: %s", room_id, e)
        return ctrl, http

    # Allocate atomically. Any racing connect for the same room hits the
    # advisory lock, then sees the existing row and exits the IF branch.
    async with session_scope() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": _ALLOC_LOCK_ID},
        )
        existing = (await session.execute(
            text(
                "SELECT control_port, http_port, container_name "
                "FROM mpd_rooms WHERE room_id = :r"
            ),
            {"r": room_id},
        )).first()
        if existing is not None:
            ctrl, http = int(existing[0]), int(existing[1])
            if len(existing) > 2 and existing[2]:
                # The room keeps the name it was made with (an older
                # core's bare one included): never renamed.
                container = str(existing[2])
                volume = _volume_name(room_id, container)
            await session.execute(
                text(
                    "UPDATE mpd_rooms "
                    "SET last_connected_at = NOW() "
                    "WHERE room_id = :r"
                ),
                {"r": room_id},
            )
        else:
            ports_row = (await session.execute(
                text(
                    "SELECT "
                    "  COALESCE(MAX(control_port), :base_ctrl - 1) + 1, "
                    "  COALESCE(MAX(http_port),    :base_http - 1) + 1 "
                    "FROM mpd_rooms"
                ),
                {
                    "base_ctrl": settings.mpd_port_base_control,
                    "base_http": settings.mpd_port_base_http,
                },
            )).first()
            ctrl, http = int(ports_row[0]), int(ports_row[1])
            await session.execute(
                text(
                    "INSERT INTO mpd_rooms "
                    "  (room_id, control_port, http_port, container_name) "
                    "VALUES (:r, :ctrl, :http, :name)"
                ),
                {"r": room_id, "ctrl": ctrl, "http": http, "name": container},
            )
            log.info(
                "provisioned MPD room=%s control=%d http=%d",
                room_id, ctrl, http,
            )

    # Container start is outside the transaction — slow operation, no DB
    # state involved. ensure_container is idempotent so a concurrent
    # provisioning that won the row race already started the container;
    # this call no-ops in that case.
    await _ensure_container(
        name=container,
        image=settings.mpd_image_tag,
        control_port=ctrl,
        http_port=http,
        music_dir=music_dir,
        volume_name=volume,
        room_id=room_id,
    )
    if not await _wait_for_mpd(
        settings.mpd_host, ctrl, timeout=settings.mpd_provision_timeout_sec
    ):
        log.warning(
            "MPD control port %d for room=%s didn't answer within %.1fs",
            ctrl, room_id, settings.mpd_provision_timeout_sec,
        )

    mpd_module._room_ports[room_id] = (ctrl, http)
    _note_container(room_id, container)
    return ctrl, http
