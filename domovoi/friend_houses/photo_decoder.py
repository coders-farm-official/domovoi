"""Decode a friend's photo in a container of its own (1.6.0, P2).

Design note 1.6.0/FRIEND-SHARES.md section 1.4 and security F5. A photo
that arrived from a friend house is never decoded in the core. It goes to
a decode-only container, one photo per container:

* the image is the core's own (``domovoi/Dockerfile.fh-photos``): Debian's
  Pillow, the core's ``isolated_helper.py`` (its friend-photos profile:
  PNG, JPEG and WebP only, the pixel count read from the header and checked
  against 40 megapixels before anything is decoded, never scaled) and
  ``image_safety.py``. Built by the core from a context it makes itself;
* the container: no network, a read-only root, every capability dropped,
  no new privileges, a non-root user, a memory cap sized for a
  40-megapixel RGBA photo, few processes, no logs kept, and a time limit
  per photo (it is killed and the photo refused when it runs over);
* the bytes go in on stdin; only ``width u32, height u32, channels u8``
  and the raw pixels come out. The core checks the pixel buffer is exactly
  width x height x channels bytes, within the cap, before it encodes
  anything (:func:`check_pixels`).

Tests set :data:`DECODER` to a stand-in; nothing here ever falls back to
decoding in the core: no container, no photo.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import struct
import sys
import tarfile
from pathlib import Path
from typing import Any, Awaitable, Callable

log = logging.getLogger("domovoi.friend_houses.shares")

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent  # .../domovoi
DOCKERFILE = _PACKAGE_ROOT / "Dockerfile.fh-photos"
IMAGE_TAG = "domovoi-fh-photos:latest"
BUILD_LABEL = "org.domovoi.build-sha256"
MEMORY = "640m"
MAX_INPUT = 64 * 1024 * 1024
MAX_PIXELS = 40_000_000
TIME_LIMIT_SEC = 60.0
BUILD_TIMEOUT_SEC = 900.0
_HEAD = struct.Struct(">IIB")

RUNNER = '''"""Friend photos: decode one photo from stdin, raw pixels to stdout."""
import struct
import sys

sys.path.insert(0, "/opt/fh-photos")
import domovoi_isolated as helper  # noqa: E402

data = sys.stdin.buffer.read(64 * 1024 * 1024 + 1)
if len(data) > 64 * 1024 * 1024:
    sys.exit(3)
try:
    w, h, c, px = helper.decode_friend_photo(data)
except helper.ImageRefused:
    sys.exit(2)
sys.stdout.buffer.write(struct.pack(">IIB", w, h, c))
sys.stdout.buffer.write(px)
'''

#: ``async (bytes) -> (width, height, channels, pixels)``; tests only.
DECODER: Callable[[bytes], Awaitable[tuple[int, int, int, bytes]]] | None = None


class PhotoRejected(ValueError):
    """The photo didn't decode in the container (or no container could run)."""


class DecoderBusy(PhotoRejected):
    """No decoder container could run right now (its image still building,
    Docker busy): the photo is tried again later, never refused."""


def check_pixels(width: int, height: int, channels: int, pixels: bytes) -> None:
    """The container's answer, checked before anything is encoded (F5)."""
    if channels not in (3, 4) or width < 1 or height < 1 or width * height > MAX_PIXELS:
        raise PhotoRejected("damaged")
    if len(pixels) != width * height * channels:
        raise PhotoRejected("damaged")


def context_tar() -> bytes:
    from domovoi.plugins_runtime import isolated_helper

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), 0, 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))

        add("Dockerfile", DOCKERFILE.read_bytes())
        add("app/runner.py", RUNNER.encode("utf-8"))
        add("app/domovoi_isolated.py", Path(isolated_helper.__file__).read_bytes())
        add("app/domovoi_image_safety.py", (_PACKAGE_ROOT / "image_safety.py").read_bytes())
    return buf.getvalue()


def slot_name(slot: int) -> str:
    """The container name of one decode slot (the container guard expects
    exactly these: domovoi/container_guard/expected.py)."""
    from domovoi import docker_names
    from domovoi.container_guard.model import PHOTOS_DECODER_PREFIX

    return docker_names.docker_name(f"{PHOTOS_DECODER_PREFIX}{int(slot)}")


_SLOTS: asyncio.Queue | None = None


def _slots() -> asyncio.Queue:
    global _SLOTS
    if _SLOTS is None:
        from domovoi.container_guard.model import PHOTOS_DECODER_SLOTS

        _SLOTS = asyncio.Queue()
        for i in range(PHOTOS_DECODER_SLOTS):
            _SLOTS.put_nowait(i)
    return _SLOTS


async def _note(image_id: str) -> None:
    try:
        from domovoi.container_guard.engine import note_photos_image

        await note_photos_image(image_id)
    except Exception as e:  # noqa: BLE001 — the guard is told best-effort
        log.warning("the friend photos decoder image wasn't recorded for the container guard: %s", e)


async def _recorded() -> str | None:
    try:
        from domovoi.container_guard.engine import photos_image_record

        return await photos_image_record()
    except Exception:  # noqa: BLE001 — unreadable: build again, then record
        return None


def run_args(image_id: str, name: str) -> list[str]:
    """The ``docker run`` arguments. Pure, so tests pin every one. The same
    fixed non-root user as the fast-transfer helper."""
    from domovoi.container_guard.model import CORE_LAUNCHED_USER

    return [
        "run", "-i", "--rm", "--name", name,
        "--network", "none",
        "--user", CORE_LAUNCHED_USER,
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", MEMORY, "--memory-swap", MEMORY, "--pids-limit", "8", "--cpus", "1",
        "--log-driver", "none",
        "--label", "org.domovoi.owner=core", "--label", "org.domovoi.role=friend-photos-decoder",
        *_house_labels(),
        image_id,
    ]


def _house_labels() -> list[str]:
    from domovoi import docker_names

    return docker_names.label_args()


_IMAGE: dict[str, str] = {}


_IMAGE_LOCK = asyncio.Lock()


async def ensure_image() -> str:
    """One build at a time; this house's image by the ID it recorded (the
    tag may be another house's on a shared Docker); a build's ID from
    Docker's ``--iidfile``."""
    async with _IMAGE_LOCK:
        return await _ensure_image()


async def _ensure_image() -> str:
    import tempfile

    from domovoi.friend_houses.tor_runtime import DockerFailed, _docker

    from domovoi.friend_houses import image_policy
    from domovoi.friend_houses.tor_runtime import _parse_created

    what = "the friend photos decoder image"
    context = context_tar()
    want = hashlib.sha256(context).hexdigest()
    fmt = ("{{.Id}}|{{index .Config.Labels \"" + BUILD_LABEL + "\"}}|{{.Created}}|"
           "{{index .Config.Labels \"org.domovoi.refreshed-at\"}}")

    async def inspect(ref: str) -> tuple[str, str, Any, str | None] | None:
        rc, out, _ = await _docker("image", "inspect", "-f", fmt, ref, timeout=15.0)
        if rc != 0 or "|" not in out:
            return None
        image_id, sha, created, refreshed = (out.strip().split("|") + ["", "", ""])[:4]
        return image_id, sha, _parse_created(created), (refreshed if refreshed and refreshed != "<no value>"
                                                         else None)

    current: tuple[str, str, Any, str | None] | None = None
    previous: str | None = None
    previous_created = None
    recorded = await _recorded()
    if recorded:
        mine = await inspect(recorded)
        if mine is not None and mine[1] == want:
            current = mine
        elif mine is not None:
            previous, previous_created = mine[3], mine[2]
    if current is None:
        tagged = await inspect(IMAGE_TAG)
        if tagged is not None and tagged[1] == want and recorded in (None, tagged[0]):
            # Reused only when it is the image this house built (as the
            # helper's): none on record yet is recorded now.
            if recorded is None:
                await _note(tagged[0])
            current = tagged
    last = image_policy.refreshed_at(current[3], current[2]) if current is not None else None
    if current is not None and _IMAGE.get("sha") == want and _IMAGE.get("id") == current[0] \
            and not image_policy.refresh_due(last):
        return current[0]

    async def run(*, refresh: bool, refreshed_at: str) -> str:
        with tempfile.TemporaryDirectory(prefix="fh-photos-build-") as tmp:
            iid = Path(tmp) / "iid"
            rc, _, err = await _docker("build", *image_policy.build_flags(refresh=refresh),
                                       "-t", IMAGE_TAG, "--label", f"{BUILD_LABEL}={want}",
                                       *image_policy.label_args(refreshed_at), "--iidfile", str(iid),
                                       "-", timeout=BUILD_TIMEOUT_SEC, stdin=context)
            if rc != 0:
                # Docker's own last line, as the other three images say it.
                tail = err.strip().splitlines()[-1:] if err.strip() else []
                raise DockerFailed("building the friend photos decoder failed"
                                   + (": " + tail[0][:200] if tail else ""))
            try:
                built = iid.read_text(encoding="ascii").strip()
            except OSError:
                built = ""
        if not built:
            raise DockerFailed("the friend photos decoder was built but can't be found")
        await _note(built)
        return built

    # (domovoi/friend_houses/image_policy.py) Built when missing or its
    # inputs changed, from Docker's cache, carrying its refreshed-at label;
    # refreshed monthly with --pull --no-cache when the internet answer
    # allows, the current image kept when that can't run.
    if current is not None:
        image_id = current[0]
        if image_policy.refresh_due(last):
            image_id = await image_policy.build(what, run, current=current[0], refresh=True, last_refresh=last)
    else:
        log.info("building the friend photos decoder image")
        image_id = await image_policy.build(what, run, previous_label=previous, previous_created=previous_created)
    _IMAGE.update(sha=want, id=image_id)
    return image_id


async def decode(data: bytes) -> tuple[int, int, int, bytes]:
    """``(width, height, channels, pixels)`` of a friend's photo, decoded in
    the container and checked; :class:`PhotoRejected` for anything else."""
    if not data or len(data) > MAX_INPUT:
        raise PhotoRejected("too big")
    if DECODER is not None:
        w, h, c, px = await DECODER(data)
    else:
        w, h, c, px = await _run(data)
    check_pixels(w, h, c, px)
    return w, h, c, px


async def _run(data: bytes) -> tuple[int, int, int, bytes]:
    from domovoi.friend_houses.tor_runtime import DockerFailed

    try:
        image_id = await ensure_image()
    except (DockerFailed, OSError) as e:
        raise DecoderBusy(f"no decoder yet ({type(e).__name__})") from None
    slots = _slots()
    slot = await slots.get()
    try:
        return await _run_in(slot, image_id, data)
    finally:
        slots.put_nowait(slot)


async def _run_in(slot: int, image_id: str, data: bytes) -> tuple[int, int, int, bytes]:
    from domovoi.friend_houses.tor_runtime import _docker

    name = slot_name(slot)
    await _docker("rm", "-f", name, timeout=30.0)  # a slot a crash left behind
    kwargs: dict = {}
    if sys.platform == "win32":  # pragma: no cover
        import subprocess

        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = await asyncio.create_subprocess_exec(
        "docker", *run_args(image_id, name), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **kwargs)
    try:
        return await asyncio.wait_for(read_answer(proc, data), TIME_LIMIT_SEC)
    except asyncio.TimeoutError:
        raise PhotoRejected("damaged: the decoder ran over its time") from None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
            await _docker("rm", "-f", name, timeout=30.0)


async def read_answer(proc, data: bytes) -> tuple[int, int, int, bytes]:
    """The container's answer, read in bounds (security F5): the 9-byte
    header first, refused past :data:`MAX_PIXELS` before anything else is
    read; then exactly width x height x channels bytes; then the end of the
    stream and a clean exit. Never more than one photo's pixels in memory."""
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(data)
        await proc.stdin.drain()
        proc.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        raise PhotoRejected("damaged") from None
    try:
        head = await proc.stdout.readexactly(_HEAD.size)
    except asyncio.IncompleteReadError:
        raise PhotoRejected("damaged") from None
    w, h, c = _HEAD.unpack(head)
    if c not in (3, 4) or w < 1 or h < 1 or w * h > MAX_PIXELS:
        raise PhotoRejected("damaged")
    try:
        px = await proc.stdout.readexactly(w * h * c)
    except asyncio.IncompleteReadError:
        raise PhotoRejected("damaged") from None
    if await proc.stdout.read(1):
        raise PhotoRejected("damaged")  # more than it said: never trusted
    if await proc.wait() != 0:
        raise PhotoRejected("damaged")
    return w, h, c, px
