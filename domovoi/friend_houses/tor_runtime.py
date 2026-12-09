"""Build the Tor image and run its container, through the docker CLI.

Friend Houses ("serverless messaging and friend system between households")
runs C tor in a container the core builds and starts itself, the way it
builds the music player image (domovoi/mpd_provisioner.py). Nothing is
pulled from a third-party tor image: the image is ``domovoi/Dockerfile.tor``
on a digest-pinned Debian base, and the container guard trusts exactly the
image ID the core built (:func:`domovoi.container_guard.engine.note_tor_image`).

The container:

* is named ``domovoi-tor`` (reserved: no plugin may declare it);
* runs as the core's own user, so both sides can use the unix sockets and
  key files in the folder they share (``<config dir>/friend-houses/tor``);
* has a read-only root, no capabilities, no new privileges, and caps on
  memory, processes and CPU;
* sits on its own Docker network, ``domovoi-fh``, with a fixed subnet. The
  installers add firewall rules that stop that subnet reaching the host and
  the home network (spike S1 found a container on a plain Docker network
  could open connections to the house's own ports: threat-model finding 22);
* has NO restart policy: only the core starts it, with the settings in
  force at that moment, so "never" can't be undone by Docker bringing it
  back (finding 26). Its old ``on-failure`` policy did exactly that after a
  host reboot (Testing r24: three Tor containers came back by themselves,
  before any core, with the internet answer they had before). A container
  still carrying a restart policy (made by an older Domovoi) is made again.
  A crash is the core's to notice: the service's Tor watch
  (``service.TOR_WATCH_SEC``) starts it again with the current settings,
  and stops trying after :data:`domovoi.friend_houses.service.TOR_CRASHES_MAX`
  crashes in ten minutes, saying so on the Friend Houses page.

The image is rebuilt when ``Dockerfile.tor`` changes and when it is older
than :data:`MAX_AGE_DAYS`, so Debian's security fixes for tor get in
(finding 24).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

CONTAINER = "domovoi-tor"
IMAGE_TAG = "domovoi-tor:latest"
NETWORK = "domovoi-fh"
# A fixed, unusual subnet so the installers' firewall rules can name it.
NETWORK_SUBNET = "172.31.254.0/24"
# ...and a fixed bridge name, so they can also stop it reaching the host
# itself (that traffic goes through INPUT, not Docker's DOCKER-USER chain).
NETWORK_BRIDGE = "domovoi-fh0"
DOCKERFILE = Path(__file__).resolve().parent.parent / "Dockerfile.tor"
DOCKERFILE_LABEL = "org.domovoi.dockerfile-sha256"
MAX_AGE_DAYS = 30
BUILD_TIMEOUT_SEC = 900.0


class DockerFailed(RuntimeError):
    """A docker command failed; the message is safe to show an admin."""


def container() -> str:
    """This house's name for the container (domovoi/docker_names.py): the
    bare ``domovoi-tor`` when the house adopted it from an older core, else
    ``domovoi-tor-<suffix>``."""
    from domovoi import docker_names

    return docker_names.docker_name(CONTAINER)


def _house_labels() -> list[str]:
    from domovoi import docker_names

    return docker_names.label_args()


async def _names_ready(*, stopping: bool = False) -> None:
    """The house knows these containers' names (adopted or suffixed). A
    stop also goes on while a copy question is open (privacy first:
    docker_names.fh_stop_ready)."""
    from domovoi import docker_names

    try:
        await (docker_names.fh_stop_ready() if stopping else docker_names.fh_ready())
    except (docker_names.DockerUnavailable, docker_names.IdentityUnknown) as e:
        raise DockerFailed(str(e)) from None


async def _docker(*args: str, timeout: float = 60.0, stdin: bytes | None = None) -> tuple[int, str, str]:
    kwargs: dict = {}
    if sys.platform == "win32":  # pragma: no cover
        import subprocess

        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = await asyncio.create_subprocess_exec(
        "docker", *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **kwargs,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise DockerFailed(f"docker {args[0]} took longer than {int(timeout)} s") from None
    rc = proc.returncode if proc.returncode is not None else -1
    return rc, out.decode(errors="replace"), err.decode(errors="replace")


def dockerfile_sha() -> str:
    return hashlib.sha256(DOCKERFILE.read_bytes()).hexdigest()


@dataclass(frozen=True)
class ImageInfo:
    image_id: str
    dockerfile_sha: str | None
    created: datetime | None
    #: Its last monthly refresh (image_policy.REFRESHED_LABEL), raw.
    refreshed: str | None = None

    def stale(self, *, now: datetime | None = None) -> str | None:
        """Why the image should be rebuilt, or None."""
        if self.dockerfile_sha != dockerfile_sha():
            return "Dockerfile.tor changed"
        if self.created is None:
            return "its age is unknown"
        age = (now or datetime.now(timezone.utc)) - self.created
        if age.days >= MAX_AGE_DAYS:
            return f"it is {age.days} days old"
        return None


_GO_TIME = re.compile(r"^(\S+) (\S+) ([+-]\d{2})(\d{2})(?: \S+)?\Z")
_FRACTION = re.compile(r"^(\d+)(.*)\Z", re.S)


def _parse_created(text: str) -> datetime | None:
    """An image's ``{{.Created}}``, always **timezone-aware**, or None.

    Docker prints RFC 3339 with nanoseconds, in UTC (``…45.123456789Z``)
    on most hosts, but some print local time with an offset
    (``…45.123456789-05:00``), and Go's own form
    (``2026-11-17 14:25:30.123456789 -0500 EST``) turns up too. Only the
    fraction's own digits are trimmed to microseconds: this used to count
    the offset's digits into the fraction too, which turned an offset time
    into a naive one, and :meth:`ImageInfo.stale` then failed every
    reconcile with "can't subtract offset-naive and offset-aware
    datetimes" (seen on a house, 2026-11-22). A time that still names no
    zone is taken as UTC, so the age check can never raise."""
    text = text.strip()
    if not text:
        return None
    go = _GO_TIME.match(text)
    if go:
        text = f"{go.group(1)}T{go.group(2)}{go.group(3)}:{go.group(4)}"
    if "." in text:
        head, tail = text.split(".", 1)
        m = _FRACTION.match(tail)
        if m:
            text = f"{head}.{m.group(1)[:6]}{m.group(2)}"
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


async def image_info() -> ImageInfo | None:
    rc, out, _ = await _docker(
        "image", "inspect", "-f",
        "{{.Id}}|{{index .Config.Labels \"" + DOCKERFILE_LABEL + "\"}}|{{.Created}}|"
        "{{index .Config.Labels \"org.domovoi.refreshed-at\"}}",
        IMAGE_TAG, timeout=15.0,
    )
    if rc != 0 or "|" not in out:
        return None
    image_id, sha, created, refreshed = (out.strip().split("|") + ["", "", ""])[:4]
    return ImageInfo(image_id, sha or None, _parse_created(created),
                     refreshed if refreshed and refreshed != "<no value>" else None)


async def build_image(*, refresh: bool = True, refreshed_at: str | None = None) -> str:
    """Build the image from Dockerfile.tor (no build context: the file is
    piped in). Returns the new image ID. ``refresh`` (the monthly one):
    ``--pull --no-cache``, so apt runs again, or tor stays at its first
    build's version for ever (audit R6 FH-13); otherwise Docker's cache is
    used (domovoi/friend_houses/image_policy.py)."""
    from domovoi.friend_houses import image_policy

    sha = dockerfile_sha()
    rc, _, err = await _docker(
        "build", *image_policy.build_flags(refresh=refresh), "-t", IMAGE_TAG,
        "--label", f"{DOCKERFILE_LABEL}={sha}",
        *(image_policy.label_args(refreshed_at) if refreshed_at else []), "-",
        timeout=BUILD_TIMEOUT_SEC, stdin=DOCKERFILE.read_bytes(),
    )
    if rc != 0:
        raise DockerFailed("building the Tor image failed: " + err.strip().splitlines()[-1:][0]
                           if err.strip() else "building the Tor image failed")
    info = await image_info()
    if info is None:
        raise DockerFailed("the Tor image was built but can't be found")
    log.info("built the Friend Houses Tor image %s", info.image_id[:19])
    return info.image_id


class RecordUnreadable(Exception):
    """The container guard's record of an image couldn't be read (a
    database or guard hiccup): not the same as "nothing on record"."""


async def _recorded() -> str | None:
    """The Tor image ID the container guard has on record, or None when
    there is none. A record that can't be read raises
    :class:`RecordUnreadable`: that is not "no record"."""
    try:
        from domovoi.container_guard.engine import tor_image_record

        return await tor_image_record()
    except Exception as e:  # noqa: BLE001 — told apart from "no record"
        raise RecordUnreadable(str(e) or type(e).__name__) from e


async def _adopt(image_id: str) -> None:
    log.info("the Friend Houses Tor image %s had no record: recorded as this house's", image_id[:19])
    try:
        from domovoi.container_guard.engine import note_tor_image

        await note_tor_image(image_id)
    except Exception as e:  # noqa: BLE001 — the guard is told best-effort
        log.warning("the Tor image wasn't recorded for the container guard: %s", e)


async def ensure_image() -> str:
    """The image ID to run, building or rebuilding it when needed
    (domovoi/friend_houses/image_policy.py: inputs changed or none here: a
    cached build; due for its monthly refresh, by its refreshed-at label:
    ``--pull --no-cache`` when the internet answer allows, the current
    image kept when it can't)."""
    from domovoi.friend_houses import image_policy

    what = "the Friend Houses Tor image"
    info = await image_info()
    previous, previous_created = None, None
    if info is None:
        reason = "it isn't built yet"
    elif info.dockerfile_sha != dockerfile_sha():
        reason = "Dockerfile.tor changed"
        previous, previous_created = info.refreshed, info.created
    else:
        # Reused when it is the image this house built (recorded for
        # the container guard): one that arrived under the tag some other
        # way, from a kit stick say, is never run (review round 7, G1).
        try:
            recorded = await _recorded()
        except RecordUnreadable as e:
            # Never adopt, rebuild or overwrite on a read error: nothing is
            # started or replaced, the current container stays as it is.
            log.warning("the container guard's record of the Tor image can't be read (%s): "
                        "the Tor container is left as it is", e)
            raise DockerFailed("the record of the Friend Houses Tor image can't be read, so nothing "
                               "was started or replaced; it is tried again later") from None
        if recorded is None:
            # Nothing on record at all (a house from before the record, or
            # one whose record was lost): this image is adopted once, as the
            # one this house built, and recorded; never rebuilt for it (a
            # rebuild pulls, and an offline house can't). Only an image that
            # differs from a record is rebuilt (review round 7, G1). A kit
            # can't leave one here: its archives load under their own names
            # only (apply-update.sh / provision.sh).
            await _adopt(info.image_id)
            recorded = info.image_id
        if recorded == info.image_id:
            last = image_policy.refreshed_at(info.refreshed, info.created)
            if not image_policy.refresh_due(last):
                return info.image_id
            # Right but due for its monthly refresh: kept if that can't run.
            image_id = await image_policy.build(what, build_image, current=info.image_id, refresh=True,
                                                last_refresh=last)
            if image_id != info.image_id:
                await _note_built(image_id)
            return image_id
        reason = "the image under its tag isn't the one this house built"
    log.info("building the Friend Houses Tor image: %s", reason)
    image_id = await image_policy.build(what, build_image, previous_label=previous,
                                        previous_created=previous_created)
    await _note_built(image_id)
    return image_id


async def _note_built(image_id: str) -> None:
    try:
        from domovoi.container_guard.engine import note_tor_image

        await note_tor_image(image_id)
    except Exception as e:  # noqa: BLE001 — the guard is told best-effort
        log.warning("the Tor image wasn't recorded for the container guard: %s", e)


# The network is ONE, shared by every Domovoi house on this Docker, and
# unlabelled on purpose: the installers' firewall (fh-firewall.sh) is keyed
# to its subnet and bridge, so a second network per house would run outside
# it. Each house's Tor stays isolated by its own container and keys. No
# house ever removes it (domovoi/docker_names.py SHARED_NAMES; the guard,
# plugin purges and uninstall.sh leave networks alone): another house's Tor
# may be attached, and an empty network costs nothing.
_NET_FORMAT = '{{range .IPAM.Config}}{{.Subnet}} {{end}}|{{index .Options "com.docker.network.bridge.name"}}'


async def _network_shape() -> tuple[int, str, str]:
    """(rc, subnets, bridge) of the existing network."""
    rc, out, _ = await _docker("network", "inspect", "-f", _NET_FORMAT, NETWORK, timeout=15.0)
    subnets, _, bridge = out.strip().partition("|")
    return rc, subnets.strip(), bridge.strip()


def _shape_problem(subnets: str, bridge: str) -> str | None:
    """Why an existing network isn't the one the firewall fences (None:
    it is, or Docker didn't say, which is taken as it is)."""
    if subnets and NETWORK_SUBNET not in subnets.split():
        return f"its subnet is {subnets}, not {NETWORK_SUBNET}"
    if bridge and bridge != "<no value>" and bridge != NETWORK_BRIDGE:
        return f"its bridge is {bridge}, not {NETWORK_BRIDGE}"
    return None


async def ensure_network() -> None:
    """The shared Friend Houses network: used as it is when it exists
    (another house on this Docker may have made it), made when it doesn't.
    One that two houses make at the same moment is fine: the one that loses
    finds the other's. One under the name that isn't fenced by the firewall
    (another subnet or bridge) is refused, never used."""
    rc, subnets, bridge = await _network_shape()
    if rc != 0:
        rc, _, err = await _docker(
            "network", "create", "--driver", "bridge", "--subnet", NETWORK_SUBNET,
            "-o", f"com.docker.network.bridge.name={NETWORK_BRIDGE}",
            "--label", "org.domovoi.owner=core", NETWORK, timeout=30.0,
        )
        if rc == 0:
            return
        again, subnets, bridge = await _network_shape()
        if again != 0:
            raise DockerFailed("creating the Friend Houses network failed: " + err.strip()[:200])
    why = _shape_problem(subnets, bridge)
    if why:
        raise DockerFailed(f"the Docker network {NETWORK} isn't the one Friend Houses' firewall "
                           f"fences ({why}); remove it or rename it, then try again")


def run_args(*, image_id: str, data: Path, run: Path, uid: int, gid: int) -> list[str]:
    """The ``docker run`` arguments. A pure function so tests pin them."""
    return [
        "run", "-d", "--name", container(),
        "--network", NETWORK,
        "--user", f"{uid}:{gid}",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", "256m", "--pids-limit", "128", "--cpus", "0.5",
        # No --restart: only the core starts Tor (see the module doc).
        "--label", "org.domovoi.owner=core", "--label", "org.domovoi.role=friend-houses-tor",
        *_house_labels(),
        "-v", f"{data}:/var/lib/fh", "-v", f"{run}:/run/fh",
        image_id,
    ]


async def state() -> str:
    """``running``, ``stopped`` (exists, not running) or ``absent``. Raises
    DockerFailed while the house doesn't know which name its Tor has (never
    "absent" for a container it didn't look at)."""
    await _names_ready()
    rc, out, _ = await _docker("inspect", "-f", "{{.State.Running}}", container(), timeout=15.0)
    if rc != 0:
        return "absent"
    return "running" if out.strip() == "true" else "stopped"


async def _made_for_old_folder() -> bool:
    """The container was made for a data folder this house moved away from:
    its home stamp is this house's older one (docker_names.player_refusal:
    this install's salt over that folder, or this very folder), not today's.
    It still mounts the old path, so a start makes it again for the new one
    (as the room players are), which also lets the "data folder moved" line
    on Health clear. Another copy's container, or one Docker can't say
    about, is never made again here."""
    from domovoi import docker_names

    now = docker_names.labels().get(docker_names.HOME_LABEL)
    if not now:
        return False
    rc, out, _ = await _docker("inspect", "-f", "{{json .Config.Labels}}", container(), timeout=15.0)
    if rc != 0:
        return False
    try:
        found = json.loads(out.strip() or "null") or {}
    except ValueError:
        return False
    if not isinstance(found, dict):
        return False
    stamp = str(found.get(docker_names.HOME_LABEL) or "")
    return bool(stamp) and stamp != now and docker_names.player_refusal(found) is None


async def image_current() -> bool:
    """Whether the container exists, was made from the image :func:`start`
    would run now (building it first when needed, as start does) and for
    this house's data folder as it is now. False means a start would
    recreate it, so it reads its config afresh."""
    image_id = await ensure_image()
    rc, out, _ = await _docker("inspect", "-f", "{{.Image}}", container(), timeout=15.0)
    return (rc == 0 and out.strip() == image_id and not await _made_for_old_folder()
            and not await _has_restart_policy())


async def _has_restart_policy() -> bool:
    """The container has a restart policy (an older Domovoi made it with
    ``on-failure``): Docker could start it by itself, so it is made again."""
    rc, out, _ = await _docker("inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", container(),
                               timeout=15.0)
    return rc == 0 and out.strip() not in ("", "no")


async def start(*, data: Path, run: Path) -> None:
    """Start the daemon on the current image, recreating the container when
    it was made from another one."""
    await _names_ready()
    image_id = await ensure_image()
    await ensure_network()
    rc, out, _ = await _docker("inspect", "-f", "{{.Image}}", container(), timeout=15.0)
    if rc == 0 and (out.strip() != image_id or await _made_for_old_folder() or await _has_restart_policy()):
        await remove()
        rc = 1
    if rc == 0:
        rc, _, err = await _docker("start", container(), timeout=60.0)
    else:
        uid, gid = (os.getuid(), os.getgid()) if hasattr(os, "getuid") else (10001, 10001)
        rc, _, err = await _docker(*run_args(image_id=image_id, data=data, run=run, uid=uid, gid=gid),
                                   timeout=60.0)
    if rc != 0:
        raise DockerFailed("starting the Friend Houses connection failed: " + err.strip()[:200])


async def stop() -> None:
    """Stop Tor. While the house doesn't know its Tor's name (Docker slow at
    boot, an older container it can't place) this raises, so the caller
    retries: a stop is never reported done for a container it didn't stop
    (going dark depends on it). An open copy question doesn't hold it
    back (docker_names.fh_stop_ready)."""
    await _names_ready(stopping=True)
    rc, _, err = await _docker("stop", "-t", "10", container(), timeout=40.0)
    if rc != 0 and "No such container" not in err:
        raise DockerFailed("stopping the Friend Houses connection failed: " + err.strip()[:200])


async def restart() -> None:
    await _names_ready()
    rc, _, err = await _docker("restart", "-t", "10", container(), timeout=60.0)
    if rc != 0:
        raise DockerFailed("restarting the Friend Houses connection failed: " + err.strip()[:200])


async def reload() -> None:
    """SIGHUP: tor re-reads its config and key files (no control port)."""
    await _names_ready()
    rc, _, err = await _docker("kill", "-s", "HUP", container(), timeout=15.0)
    if rc != 0:
        raise DockerFailed("reloading the Friend Houses connection failed: " + err.strip()[:200])


async def remove() -> None:
    await _names_ready()
    await _docker("rm", "-f", container(), timeout=40.0)
