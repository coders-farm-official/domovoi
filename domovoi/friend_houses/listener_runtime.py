"""Run the Friend Houses listener in a container of its own.

The listener (:mod:`domovoi.friend_houses.listener`) reads whatever other
houses send through Tor. Until audit R6 FH-12 it ran as a plain process
under the core's own user: a defect in it could have read anything that
user can, and reached the network. Now the core runs it in a container
built for that one job:

* the image is ``domovoi/Dockerfile.fh-listener``, built by the core from a
  context it makes itself (:func:`context_tar`): that Dockerfile and a copy
  of only the modules the listener runs, on the same digest-pinned Debian
  base as the Tor image, with Python from Debian and the core's own pinned
  ``cryptography`` (hash-locked, ``fh-listener-requirements.txt``). The
  container guard trusts exactly the image ID the core built
  (:func:`domovoi.container_guard.engine.note_listener_image`);
* the container has **no network** (``--network none``), a read-only root,
  no capabilities and no new privileges, caps on memory, processes and
  CPU, and no logs kept by Docker (an event line can hold a message);
* it sees three things from the host: the house keys and the listener's
  files (friend list, hello, open friend files), both read-only, and the
  folder its sockets live in, which the Tor container also mounts
  (``<tor run folder>/listen``, not the folder with Tor's SOCKS socket).
  With away chat (1.5.0) on, a fourth: the house's away Noise key,
  read-only; the listener's files then hold ``phones.json`` too. While
  Friend Houses is off and away chat on, the house keys aren't mounted and
  only ``away.sock`` is served;
* it runs as the core's own user so Tor (the same user) can use its
  sockets, but that user owns nothing inside the container;
* it is started with ``docker run -i --rm`` by the core, which talks to it
  over stdin and stdout exactly as it did to the process, and it ends when
  the core does: the listener stops when its stdin closes, and the core
  removes any container left behind before starting a new one.

The image is rebuilt when the Dockerfile or any of those modules change
(an update of Domovoi) and when it is older than :data:`MAX_AGE_DAYS`.
"""

from __future__ import annotations

import hashlib
import io
import logging
import tarfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from domovoi.friend_houses.tor_runtime import DockerFailed, RecordUnreadable, _docker, _parse_created

log = logging.getLogger(__name__)

CONTAINER = "domovoi-fh-listener"
IMAGE_TAG = "domovoi-fh-listener:latest"
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent  # .../domovoi
DOCKERFILE = _PACKAGE_ROOT / "Dockerfile.fh-listener"
# The hash-locked pins of cryptography (and cffi, pycparser) the image
# installs instead of Debian's (PQ-HYBRID 6.1).
REQUIREMENTS = _PACKAGE_ROOT / "fh-listener-requirements.txt"
BUILD_LABEL = "org.domovoi.build-sha256"
MAX_AGE_DAYS = 30
BUILD_TIMEOUT_SEC = 900.0

# Everything the listener imports, and nothing else of Domovoi. A test
# (test_friend_houses_listener_container.py) imports the listener with only
# these on the path, so a new import can't be forgotten here.
SOURCES = (
    "__init__.py",
    "_ed25519.py",
    "away/__init__.py",
    "away/listener.py",
    "away/wire.py",
    "crypto_backend.py",
    "friend_houses/__init__.py",
    "friend_houses/budget.py",
    "friend_houses/direct_wire.py",
    "friend_houses/envelope.py",
    "friend_houses/friend_file.py",
    "friend_houses/identity.py",
    "friend_houses/listener.py",
    "friend_houses/noise.py",
    "friend_houses/pairing.py",
    "friend_houses/plugin_wire.py",
    "friend_houses/pq.py",
    "friend_houses/session.py",
    "friend_houses/share_wire.py",
)

# Paths inside the container.
KEYS_MOUNT = "/etc/fh/house-keys.json"
AWAY_KEY_MOUNT = "/etc/fh/away-noise.key"
FILES_MOUNT = "/var/lib/fh-listener"
SOCKETS_MOUNT = "/run/fh-listen"


def container() -> str:
    """This house's name for the container (domovoi/docker_names.py): the
    bare ``domovoi-fh-listener`` when the house adopted it from an older core, else
    ``domovoi-fh-listener-<suffix>``."""
    from domovoi import docker_names

    return docker_names.docker_name(CONTAINER)


def _house_labels() -> list[str]:
    from domovoi import docker_names

    return docker_names.label_args()


async def _names_ready() -> None:
    """The house knows these containers' names (adopted or suffixed)."""
    from domovoi import docker_names

    try:
        await docker_names.fh_ready()
    except (docker_names.DockerUnavailable, docker_names.IdentityUnknown) as e:
        raise DockerFailed(str(e)) from None


def context_tar() -> bytes:
    """The build context: the Dockerfile and ``app/domovoi/<SOURCES>``.
    Byte-for-byte the same for the same files (fixed times, owners and
    order), so its hash says whether the image is current."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), 0, 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))

        add("Dockerfile", DOCKERFILE.read_bytes())
        add("requirements.txt", REQUIREMENTS.read_bytes())
        for rel in SOURCES:
            add(f"app/domovoi/{rel}", (_PACKAGE_ROOT / rel).read_bytes())
    return buf.getvalue()


def build_sha(context: bytes | None = None) -> str:
    return hashlib.sha256(context_tar() if context is None else context).hexdigest()


@dataclass(frozen=True)
class ImageInfo:
    image_id: str
    build_sha: str | None
    created: datetime | None
    #: Its last monthly refresh (image_policy.REFRESHED_LABEL), raw.
    refreshed: str | None = None

    def stale(self, *, now: datetime | None = None, want: str | None = None) -> str | None:
        """Why the image should be rebuilt, or None."""
        if self.build_sha != (want or build_sha()):
            return "the listener's code changed"
        if self.created is None:
            return "its age is unknown"
        age = (now or datetime.now(timezone.utc)) - self.created
        if age.days >= MAX_AGE_DAYS:
            return f"it is {age.days} days old"
        return None


async def image_info() -> ImageInfo | None:
    rc, out, _ = await _docker(
        "image", "inspect", "-f",
        "{{.Id}}|{{index .Config.Labels \"" + BUILD_LABEL + "\"}}|{{.Created}}|"
        "{{index .Config.Labels \"org.domovoi.refreshed-at\"}}",
        IMAGE_TAG, timeout=15.0,
    )
    if rc != 0 or "|" not in out:
        return None
    image_id, sha, created, refreshed = (out.strip().split("|") + ["", "", ""])[:4]
    return ImageInfo(image_id, sha or None, _parse_created(created),
                     refreshed if refreshed and refreshed != "<no value>" else None)


def build_args(sha: str, *, refresh: bool = True, refreshed_at: str | None = None) -> list[str]:
    """The ``docker build`` arguments (the context is piped in as a tar).
    ``refresh`` (the monthly one): ``--pull --no-cache``, so apt runs again
    (as the Tor image's); otherwise Docker's cache is used
    (domovoi/friend_houses/image_policy.py)."""
    from domovoi.friend_houses import image_policy

    return ["build", *image_policy.build_flags(refresh=refresh), "-t", IMAGE_TAG,
            "--label", f"{BUILD_LABEL}={sha}", *(image_policy.label_args(refreshed_at) if refreshed_at else []),
            "-"]


async def build_image(*, refresh: bool = True, refreshed_at: str | None = None) -> str:
    context = context_tar()
    rc, _, err = await _docker(*build_args(build_sha(context), refresh=refresh, refreshed_at=refreshed_at),
                               timeout=BUILD_TIMEOUT_SEC, stdin=context)
    if rc != 0:
        last = err.strip().splitlines()[-1:] if err.strip() else []
        raise DockerFailed("building the Friend Houses listener failed"
                           + (": " + last[0][:200] if last else ""))
    info = await image_info()
    if info is None:
        raise DockerFailed("the Friend Houses listener was built but can't be found")
    log.info("built the Friend Houses listener image %s", info.image_id[:19])
    return info.image_id


async def _recorded() -> str | None:
    """The listener image ID the container guard has on record, or None when
    there is none. A record that can't be read raises
    :class:`RecordUnreadable`: that is not "no record"."""
    try:
        from domovoi.container_guard.engine import listener_image_record

        return await listener_image_record()
    except Exception as e:  # noqa: BLE001 — told apart from "no record"
        raise RecordUnreadable(str(e) or type(e).__name__) from e


async def _adopt(image_id: str) -> None:
    log.info("the Friend Houses listener image %s had no record: recorded as this house's", image_id[:19])
    try:
        from domovoi.container_guard.engine import note_listener_image

        await note_listener_image(image_id)
    except Exception as e:  # noqa: BLE001 — the guard is told best-effort
        log.warning("the listener image wasn't recorded for the container guard: %s", e)


async def ensure_image() -> str:
    """The image ID to run, building or rebuilding it when needed
    (domovoi/friend_houses/image_policy.py: inputs changed or none here: a
    cached build; due for its monthly refresh, by its refreshed-at label:
    ``--pull --no-cache`` when the internet answer allows, the current
    image kept when it can't)."""
    from domovoi.friend_houses import image_policy

    what = "the Friend Houses listener image"
    info = await image_info()
    previous, previous_created = None, None
    if info is None:
        reason = "it isn't built yet"
    elif info.build_sha != build_sha():
        reason = "the listener's code changed"
        previous, previous_created = info.refreshed, info.created
    else:
        # Reused when it is the image this house built (recorded for
        # the container guard), never one that came under the tag another
        # way (review round 7, G1).
        try:
            recorded = await _recorded()
        except RecordUnreadable as e:
            # Never adopt, rebuild or overwrite on a read error: nothing is
            # started or replaced, the current container stays as it is.
            log.warning("the container guard's record of the listener image can't be read (%s): "
                        "the listener container is left as it is", e)
            raise DockerFailed("the record of the Friend Houses listener image can't be read, so nothing "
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
    log.info("building the Friend Houses listener image: %s", reason)
    image_id = await image_policy.build(what, build_image, previous_label=previous,
                                        previous_created=previous_created)
    await _note_built(image_id)
    return image_id


async def _note_built(image_id: str) -> None:
    try:
        from domovoi.container_guard.engine import note_listener_image

        await note_listener_image(image_id)
    except Exception as e:  # noqa: BLE001 — the guard is told best-effort
        log.warning("the listener image wasn't recorded for the container guard: %s", e)


# Past this many addresses (16,384 friends) the listener gets more memory and
# open files; every other house runs exactly as before.
MANY_SOCKETS = 256


def run_args(*, image_id: str, keys: Path | None, files: Path, sockets: Path, uid: int, gid: int,
             away_key: Path | None = None, shards: int = 1) -> list[str]:
    """The ``docker run`` arguments, listener arguments included. A pure
    function so tests pin every one of them. ``keys`` None: Friend Houses
    is off, so only away chat's socket is served (``away_key`` given)."""
    if keys is None and away_key is None:
        raise ValueError("the listener needs the house keys, the away key, or both")
    # A house that chose a very large friend limit serves hundreds of
    # sockets and reads a friend list of many megabytes: more room for it.
    memory, extra = ("192m", []) if shards <= MANY_SOCKETS else ("768m", ["--ulimit", "nofile=4096:4096"])
    mounts: list[str] = []
    listener: list[str] = ["--folder", FILES_MOUNT]
    if keys is not None:
        mounts += ["-v", f"{keys}:{KEYS_MOUNT}:ro"]
        listener += ["--keys", KEYS_MOUNT,
                     "--socket", f"{SOCKETS_MOUNT}/main.sock",
                     "--pairing-socket", f"{SOCKETS_MOUNT}/pairing.sock"]
        if shards > 1:  # main-1.sock, main-2.sock, ...: one per extra address
            listener += ["--shards", str(int(shards))]
    if away_key is not None:
        mounts += ["-v", f"{away_key}:{AWAY_KEY_MOUNT}:ro"]
        listener += ["--away-socket", f"{SOCKETS_MOUNT}/away.sock", "--away-key", AWAY_KEY_MOUNT]
    return [
        "run", "-i", "--rm", "--name", container(),
        "--network", "none",
        "--user", f"{uid}:{gid}",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", memory, "--pids-limit", "32", "--cpus", "0.5", *extra,
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=1m",
        "--log-driver", "none",
        "--label", "org.domovoi.owner=core", "--label", "org.domovoi.role=friend-houses-listener",
        *_house_labels(),
        *mounts,
        "-v", f"{files}:{FILES_MOUNT}:ro",
        "-v", f"{sockets}:{SOCKETS_MOUNT}",
        image_id,
        *listener,
    ]


async def remove() -> None:
    """Remove the container, if one was left behind (the core killed
    hard, say): there is only ever one listener."""
    rc, _, err = await _docker("rm", "-f", container(), timeout=40.0)
    if rc != 0 and "already in progress" in err:
        # A removal already under way (a restart's own): wait for it to
        # finish rather than report it (Testing r22: logged 9 times).
        import asyncio

        for _ in range(40):
            rc2, _, err2 = await _docker("inspect", "-f", "{{.Id}}", container(), timeout=15.0)
            if rc2 != 0:
                return  # gone
            await asyncio.sleep(0.5)
        return  # still going: the next start removes it
    if rc != 0 and "No such container" not in err:
        raise DockerFailed("removing the old Friend Houses listener failed: " + err.strip()[:200])


async def prepare() -> str:
    """Before each start: the current image (built if needed), and no
    container left over. Returns the image ID to run."""
    await _names_ready()
    image_id = await ensure_image()
    await remove()
    return image_id
