"""Run the fast-transfer helper in a container of its own.

Faster direct connections between friend houses (``TRANSPORT.md``) carry
photos and files straight between two houses over UDP. The program that
owns that UDP port, ``fh-direct`` (``domovoi/fh_direct/``, JavaScript), reads
bytes from the internet, so it runs in a box built for that one job:

* the image is ``domovoi/Dockerfile.fh-direct``, built by the core from a
  context it makes itself (:func:`context_tar`): the Dockerfile, the
  helper's sources, its lockfile, and ``node_modules.tar``, the helper's
  dependencies as the release vendored them, held to the SHA-256 this
  checkout pins (:mod:`domovoi.friend_houses.direct_vendor`: downloaded
  from the release, never ``npm install``). On the same digest-pinned Debian
  base as the Tor and listener images, with Node.js, ``upnpc`` and
  ``natpmpc`` from Debian. The container guard trusts exactly the image
  ID the core built (:func:`domovoi.container_guard.engine.note_direct_image`);
* the container needs **host networking**: UPnP discovery is multicast on
  the LAN, and a Docker bridge adds a NAT that rewrites the port the hole
  punch and port forwards rely on. That is its biggest exposure, so
  everything else is shut: a non-root user, a read-only root, every
  capability dropped, no new privileges, Docker's default seccomp, caps on
  memory (no swap), processes and CPU, no logs kept by Docker, and only
  two folders from the host: the outbox staging folder (read-only) and the
  inbox staging folder;
* core starts it with ``docker run -i --rm`` and talks to it over stdin and
  stdout, one JSON object per line (``domovoi/fh_direct/src/control.js``);
  when core goes away, stdin closes, the helper removes its router mapping
  and stops.

No pin (``domovoi/fh_direct/vendor.json`` names no tar yet), or a pinned
tar this house hasn't downloaded: the helper isn't installed,
:func:`installed` says so, and the page says fast transfer isn't available
yet rather than offering a control that can't work. Files that aren't the
pinned ones are refused, and nothing is built.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from domovoi.friend_houses import direct_vendor
from domovoi.friend_houses.tor_runtime import DockerFailed, RecordUnreadable, _docker, _parse_created

log = logging.getLogger(__name__)

CONTAINER = "domovoi-fh-direct"
IMAGE_TAG = "domovoi-fh-direct:latest"
_PACKAGE_ROOT = Path(__file__).resolve().parent.parent  # .../domovoi
DOCKERFILE = _PACKAGE_ROOT / "Dockerfile.fh-direct"
HELPER_ROOT = _PACKAGE_ROOT / "fh_direct"
#: The vendored dependencies in a checkout (made by CI from the lockfile,
#: scripts/dev/fh_direct_vendor.sh); a house downloads the release's instead.
VENDOR_TAR = direct_vendor.IN_TREE
BUILD_LABEL = "org.domovoi.build-sha256"
MAX_AGE_DAYS = 30
BUILD_TIMEOUT_SEC = 900.0

SOURCES = (
    # The notices for code compiled inside a module (libopus, BSD-3-Clause):
    # in the image at /opt/fh-direct/THIRD_PARTY_NOTICES.txt.
    "THIRD_PARTY_NOTICES.txt",
    "package.json",
    "package-lock.json",
    "src/call.js",
    "src/control.js",
    "src/link.js",
    "src/main.js",
    "src/nat.js",
    "src/opus.js",
    "src/pq.js",
    "src/probe.js",
    "src/stun.js",
    "src/transfer.js",
    "src/upnp.js",
)

OUTBOX_MOUNT = "/var/lib/fh-direct/out"
INBOX_MOUNT = "/var/lib/fh-direct/in"
MEMORY = "256m"


class NotInstalled(DockerFailed):
    """The helper's dependencies aren't on this server: none pinned, or not
    downloaded yet."""


class VendorRefused(DockerFailed):
    """The helper's dependencies are here but aren't the pinned bytes."""


def container() -> str:
    """This house's name for the container (domovoi/docker_names.py): the
    bare ``domovoi-fh-direct`` when the house adopted it from an older core, else
    ``domovoi-fh-direct-<suffix>``."""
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


def installed() -> bool:
    """A tar of the pinned size is on this server (hashed when the image is
    built; a file of another size doesn't count)."""
    return DOCKERFILE.is_file() and direct_vendor.present()


def why_not_obtainable() -> str | None:
    """None when the house can download the pinned tar, else the page's
    sentence (:func:`direct_vendor.why_not_obtainable`)."""
    if not DOCKERFILE.is_file():
        return direct_vendor.NOT_YET
    return direct_vendor.why_not_obtainable()


def obtainable() -> bool:
    """This version of Domovoi pins a tar and is a release that has it, so
    the house can download it."""
    return why_not_obtainable() is None


def vendor_bytes() -> bytes:
    """The pinned tar's bytes. :class:`NotInstalled` when there is none,
    :class:`VendorRefused` when only other bytes are here."""
    try:
        return direct_vendor.verified_bytes()
    except direct_vendor.VendorError as e:
        raise (NotInstalled if e.missing else VendorRefused)(str(e)) from None


def context_tar() -> bytes:
    """The build context, from the pinned tar (:func:`vendor_bytes`)."""
    if not DOCKERFILE.is_file():
        raise NotInstalled(direct_vendor.NOT_YET)
    return build_context(vendor_bytes())


def build_context(vendor: bytes) -> bytes:
    """The build context: the Dockerfile, ``app/<SOURCES>`` and
    ``node_modules.tar`` (``vendor``). Byte-for-byte the same for the same
    files. CI hands in the tar it just made and held to the pin."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), 0, 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))

        add("Dockerfile", DOCKERFILE.read_bytes())
        for rel in SOURCES:
            add(f"app/{rel}", (HELPER_ROOT / rel).read_bytes())
        add("node_modules.tar", vendor)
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

    def stale(self, *, want: str, now: datetime | None = None) -> str | None:
        if self.build_sha != want:
            return "the helper's code changed"
        if self.created is None:
            return "its age is unknown"
        age = (now or datetime.now(timezone.utc)) - self.created
        if age.days >= MAX_AGE_DAYS:
            return f"it is {age.days} days old"
        return None


async def image_info(ref: str = IMAGE_TAG) -> ImageInfo | None:
    """The image under ``ref``: the tag, or an image ID."""
    rc, out, _ = await _docker(
        "image", "inspect", "-f",
        "{{.Id}}|{{index .Config.Labels \"" + BUILD_LABEL + "\"}}|{{.Created}}|"
        "{{index .Config.Labels \"org.domovoi.refreshed-at\"}}",
        ref, timeout=15.0,
    )
    if rc != 0 or "|" not in out:
        return None
    image_id, sha, created, refreshed = (out.strip().split("|") + ["", "", ""])[:4]
    return ImageInfo(image_id, sha or None, _parse_created(created),
                     refreshed if refreshed and refreshed != "<no value>" else None)


def build_args(sha: str, iidfile: str | None = None, *, refresh: bool = True,
               refreshed_at: str | None = None) -> list[str]:
    """``--iidfile``: Docker writes the exact ID it built there, so the core
    records its own image even when another build moves the tag meanwhile.
    ``refresh`` (the monthly one): ``--pull --no-cache`` so apt runs again;
    otherwise Docker's cache (domovoi/friend_houses/image_policy.py)."""
    from domovoi.friend_houses import image_policy

    extra = ["--iidfile", iidfile] if iidfile else []
    return ["build", *image_policy.build_flags(refresh=refresh), "-t", IMAGE_TAG,
            "--label", f"{BUILD_LABEL}={sha}", *(image_policy.label_args(refreshed_at) if refreshed_at else []),
            *extra, "-"]


async def _note(image_id: str) -> None:
    try:
        from domovoi.container_guard.engine import note_direct_image

        await note_direct_image(image_id)
    except Exception as e:  # noqa: BLE001 — the guard is told best-effort
        log.warning("the fast-transfer helper image wasn't recorded for the container guard: %s", e)


async def _recorded() -> str | None:
    try:
        from domovoi.container_guard.engine import direct_image_record

        return await direct_image_record()
    except Exception as e:  # noqa: BLE001 — told apart from "no record"
        raise RecordUnreadable(str(e) or type(e).__name__) from e


_IMAGE_LOCK = asyncio.Lock()


async def ensure_image() -> str:
    """The image ID to run, building or rebuilding it when needed. Reused
    only when it is the image this house built (as the listener's).

    Idempotent and race-safe (Testing, 2026-12-07: two houses on one Docker
    built at the same moment and one was left on an untagged image): one
    build at a time in this core (a lock); this house's image is found by
    the ID it recorded, not by the tag (another house on the same Docker may
    have moved the tag), and a fresh build's ID comes from Docker itself
    (``--iidfile``), never from looking the tag up afterwards."""
    async with _IMAGE_LOCK:
        return await _ensure_image()


WHAT = "the fast-transfer helper image"


async def _ensure_image() -> str:
    """(domovoi/friend_houses/image_policy.py) Built when it isn't here or
    its inputs (Dockerfile, sources, the pinned modules tar) changed, from
    Docker's cache, carrying its refreshed-at label; refreshed monthly with
    ``--pull --no-cache`` when the internet answer allows, the current
    image kept when that can't run. A restart never rebuilds by itself."""
    from domovoi.friend_houses import image_policy

    context = context_tar()
    want = build_sha(context)
    try:
        recorded = await _recorded()
    except RecordUnreadable:
        raise DockerFailed("the record of the fast-transfer helper image can't be read, so nothing "
                           "was started; it is tried again later") from None
    current: ImageInfo | None = None
    previous: str | None = None
    previous_created = None
    if recorded:
        mine = await image_info(recorded)
        if mine is not None and mine.build_sha == want:
            current = mine  # this house's own build, by its ID, whatever the tag says now
        elif mine is not None:
            previous, previous_created = mine.refreshed, mine.created
        reason = "the helper's code changed" if mine is not None else "this house's image is gone"
    else:
        info = await image_info()
        if info is not None and info.build_sha == want:
            # No record yet (the guard's first sight): the current image is adopted.
            await _note(info.image_id)
            current = info
        reason = "it isn't built yet" if info is None else "the helper's code changed"

    async def run(*, refresh: bool, refreshed_at: str) -> str:
        with tempfile.TemporaryDirectory(prefix="fh-direct-build-") as tmp:
            iid = Path(tmp) / "iid"
            rc, _, err = await _docker(*build_args(want, str(iid), refresh=refresh, refreshed_at=refreshed_at),
                                       timeout=BUILD_TIMEOUT_SEC, stdin=context)
            if rc != 0:
                last = err.strip().splitlines()[-1:] if err.strip() else []
                raise DockerFailed("building the fast-transfer helper failed"
                                   + (": " + last[0][:200] if last else ""))
            try:
                image_id = iid.read_text(encoding="ascii").strip()
            except OSError:
                image_id = ""
        built = await image_info(image_id) if image_id else None
        if built is None or built.build_sha != want:
            raise DockerFailed("the fast-transfer helper was built but can't be found")
        await _note(built.image_id)
        return built.image_id

    if current is not None:
        last = image_policy.refreshed_at(current.refreshed, current.created)
        if not image_policy.refresh_due(last):
            return current.image_id
        return await image_policy.build(WHAT, run, current=current.image_id, refresh=True, last_refresh=last)
    log.info("building the fast-transfer helper image: %s", reason)
    return await image_policy.build(WHAT, run, previous_label=previous, previous_created=previous_created)


def run_args(*, image_id: str, outbox: Path, inbox: Path, port: int) -> list[str]:
    """The ``docker run`` arguments, helper arguments included. A pure
    function so tests pin every one of them. The helper runs as the fixed
    non-root user whatever user the core is (a core run as root once
    launched it as root); the staging folders are opened to it
    (:func:`domovoi.friend_houses.shares.ensure_staging`)."""
    from domovoi.container_guard.model import CORE_LAUNCHED_USER

    if not 1024 <= int(port) <= 65535:
        raise ValueError("port")
    return [
        "run", "-i", "--rm", "--name", container(),
        "--network", "host",
        "--user", CORE_LAUNCHED_USER,
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", MEMORY, "--memory-swap", MEMORY, "--pids-limit", "64", "--cpus", "1",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=8m",
        "--log-driver", "none",
        "--label", "org.domovoi.owner=core", "--label", "org.domovoi.role=friend-houses-direct",
        *_house_labels(),
        "-v", f"{outbox}:{OUTBOX_MOUNT}:ro",
        "-v", f"{inbox}:{INBOX_MOUNT}",
        image_id,
        "--port", str(int(port)),
    ]


async def remove() -> None:
    rc, _, err = await _docker("rm", "-f", container(), timeout=40.0)
    if rc != 0 and "No such container" not in err:
        raise DockerFailed("removing the old fast-transfer helper failed: " + err.strip()[:200])


async def prepare_existing() -> str:
    """As :func:`prepare`, but only this house's own build of this very
    code: nothing is built, refreshed or downloaded (the cleanup of an old
    router mapping while fast transfer is off)."""
    await _names_ready()
    recorded = await _recorded()
    info = await image_info(recorded) if recorded else None
    if info is None or info.build_sha != build_sha():
        raise NotInstalled("the helper's image isn't built")
    await remove()
    return info.image_id


async def prepare() -> str:
    await _names_ready()
    image_id = await ensure_image()
    await remove()
    return image_id
