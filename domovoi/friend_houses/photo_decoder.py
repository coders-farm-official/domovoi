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
import secrets
import struct
import sys
import tarfile
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger("domovoi.friend_houses.shares")

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent  # .../domovoi
DOCKERFILE = _PACKAGE_ROOT / "Dockerfile.fh-photos"
IMAGE_TAG = "domovoi-fh-photos:latest"
CONTAINER = "domovoi-fh-photos"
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


def run_args(image_id: str, name: str) -> list[str]:
    """The ``docker run`` arguments. Pure, so tests pin every one."""
    return [
        "run", "-i", "--rm", "--name", name,
        "--network", "none",
        "--user", "65534:65534",
        "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", MEMORY, "--memory-swap", MEMORY, "--pids-limit", "8", "--cpus", "1",
        "--log-driver", "none",
        "--label", "org.domovoi.owner=core", "--label", "org.domovoi.role=friend-photos-decoder",
        image_id,
    ]


_IMAGE: dict[str, str] = {}


async def ensure_image() -> str:
    from domovoi.friend_houses.tor_runtime import DockerFailed, _docker

    context = context_tar()
    want = hashlib.sha256(context).hexdigest()
    if _IMAGE.get("sha") == want and _IMAGE.get("id"):
        return _IMAGE["id"]
    rc, out, _ = await _docker("image", "inspect", "-f", "{{.Id}}|{{index .Config.Labels \"" + BUILD_LABEL + "\"}}",
                               IMAGE_TAG, timeout=15.0)
    if rc == 0 and "|" in out and out.strip().split("|")[1] == want:
        _IMAGE.update(sha=want, id=out.strip().split("|")[0])
        return _IMAGE["id"]
    log.info("building the friend photos decoder image")
    rc, _, err = await _docker("build", "--pull", "--no-cache", "-t", IMAGE_TAG, "--label", f"{BUILD_LABEL}={want}",
                               "-", timeout=BUILD_TIMEOUT_SEC, stdin=context)
    if rc != 0:
        raise DockerFailed("building the friend photos decoder failed")
    rc, out, _ = await _docker("image", "inspect", "-f", "{{.Id}}", IMAGE_TAG, timeout=15.0)
    if rc != 0:
        raise DockerFailed("the friend photos decoder was built but can't be found")
    _IMAGE.update(sha=want, id=out.strip())
    return _IMAGE["id"]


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
    from domovoi.friend_houses.tor_runtime import DockerFailed, _docker

    try:
        image_id = await ensure_image()
    except (DockerFailed, OSError) as e:
        raise PhotoRejected(f"no decoder ({type(e).__name__})") from None
    name = f"{CONTAINER}-{secrets.token_hex(4)}"
    kwargs: dict = {}
    if sys.platform == "win32":  # pragma: no cover
        import subprocess

        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = await asyncio.create_subprocess_exec(
        "docker", *run_args(image_id, name), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, **kwargs)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(data), TIME_LIMIT_SEC)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        await _docker("rm", "-f", name, timeout=30.0)
        raise PhotoRejected("damaged: the decoder ran over its time") from None
    if proc.returncode != 0 or len(out) < _HEAD.size:
        raise PhotoRejected("damaged")
    w, h, c = _HEAD.unpack(out[:_HEAD.size])
    return w, h, c, out[_HEAD.size:]
