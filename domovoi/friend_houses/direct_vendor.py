"""The fast-transfer helper's vendored dependencies: the pin, and the file.

The helper (``domovoi/fh_direct/``, ``TRANSPORT.md`` 1.2-1.3) needs its
JavaScript dependencies in ``node_modules``. The house never runs npm.
They come as one tar, made from the lockfile by
``scripts/dev/fh_direct_vendor.sh`` (``npm ci --ignore-scripts``, the
lockfile check, the banned-package check, a byte-for-byte reproducible
tar). CI's ``fh-direct`` job and the release workflow both run that one
script; the release attaches the tar as :data:`ASSET` and lists it in
SHA256SUMS.

**The pin.** ``domovoi/fh_direct/vendor.json`` names the tar's SHA-256 and
size, and the SHA-256 of the lockfile it was made from. It is committed in
the repo, so every checkout (and so every house) carries the hash its own
code trusts, as ``android/release.json`` does for the APKs. CI makes the
tar from the lockfile on every change and fails when it isn't the pinned
one; the release does the same before it attaches it. A pin whose
``lockfile_sha256`` isn't this checkout's lockfile is stale and trusted
for nothing. ``sha256`` null means not pinned yet: the house then has no
helper, and the page says so.

**On the house.** :func:`fetch` downloads :data:`ASSET` from this
checkout's own release on GitHub (through the outbound gate, held to the
pinned size and SHA-256) into :data:`CACHE_DIR`. :func:`verified_bytes`
is what the image build uses: the cached file, or a ``node_modules.tar``
in the checkout (CI, a developer who ran the script), and only when its
SHA-256 is the pinned one. Anything else is refused, and the helper isn't
built.

Standard library only at module level: CI runs this file as a script
(``python3 domovoi/friend_houses/direct_vendor.py check FILE``) without
installing the server.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

HELPER_ROOT = Path(__file__).resolve().parent.parent / "fh_direct"
PIN_PATH = HELPER_ROOT / "vendor.json"
LOCKFILE = HELPER_ROOT / "package-lock.json"
#: Where CI and the vendoring script leave the tar in a checkout.
IN_TREE = HELPER_ROOT / "node_modules.tar"
#: The release asset's name (SHA256SUMS takes ``[A-Za-z0-9._+-]``, no ``_``).
ASSET = "domovoi-fh-direct-modules.tar"
#: Where the house keeps the tar it downloaded (the core's own folder).
CACHE_DIR = Path("~/.domovoi/friend-houses/direct/vendor").expanduser()
#: The one place it comes from: this repo's GitHub releases.
RELEASE_DOWNLOAD = "https://github.com/coders-farm-official/domovoi/releases/download/"
#: Larger than any honest tar of this small tree; a pin above it is refused.
MAX_BYTES = 256 * 1024 * 1024

#: What the page says while this house has no helper.
NOT_YET = "Fast transfer isn't available yet: this house doesn't have the helper."
REFUSED = ("The fast-transfer helper's files don't match the ones this version of Domovoi pins, "
           "so the helper wasn't built.")
#: What the page says when this build can't download the helper: its
#: version isn't a release, or the release has no helper files.
NO_RELEASE = "Fast transfer needs the helper from a Domovoi release; this build doesn't have one."
#: Where a definite "not found" for this version's asset is remembered, so
#: the page stops offering a download that can't happen. Keyed by the tag
#: and the pin: an update (another tag or pin) asks again.
NO_RELEASE_NOTE = "no-release.json"

_SHA = re.compile(r"^[0-9a-f]{64}\Z")


class VendorError(Exception):
    """The vendored dependencies can't be used. ``missing``: there are none
    (or no pin); otherwise a file was there and refused."""

    def __init__(self, message: str, *, missing: bool) -> None:
        super().__init__(message)
        self.missing = missing


@dataclass(frozen=True)
class Pin:
    sha256: str
    size: int
    lockfile_sha256: str


def lockfile_sha256(path: Path | None = None) -> str:
    """The lockfile's SHA-256, line endings as LF (a Windows checkout may
    have converted them; npm reads either)."""
    data = (path or LOCKFILE).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def read_pin(path: Path | None = None) -> dict:
    """vendor.json, its shape checked. Raises ValueError."""
    raw = json.loads((path or PIN_PATH).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("asset") != ASSET:
        raise ValueError(f"vendor.json must name the asset {ASSET}")
    if not _SHA.match(str(raw.get("lockfile_sha256", ""))):
        raise ValueError("vendor.json: lockfile_sha256 must be 64 lower-case hex digits")
    sha, size = raw.get("sha256"), raw.get("size")
    if sha is None and size is None:
        return raw
    if not (isinstance(sha, str) and _SHA.match(sha)):
        raise ValueError("vendor.json: sha256 must be 64 lower-case hex digits, or null")
    if not (isinstance(size, int) and not isinstance(size, bool) and 0 < size <= MAX_BYTES):
        raise ValueError("vendor.json: size must be a positive number of bytes, or null")
    return raw


def pin(path: Path | None = None, lockfile: Path | None = None) -> Pin | None:
    """The pin this checkout trusts, or None: no pin yet, an unreadable
    one, or one made from another lockfile."""
    try:
        raw = read_pin(path)
        lock = lockfile_sha256(lockfile)
    except (OSError, ValueError):
        return None
    if raw.get("sha256") is None or raw["lockfile_sha256"] != lock:
        return None
    return Pin(raw["sha256"], raw["size"], raw["lockfile_sha256"])


def cached_path(p: Pin) -> Path:
    return CACHE_DIR / f"{p.sha256}.tar"


def _candidates(p: Pin) -> list[Path]:
    return [cached_path(p), IN_TREE]


def _right_size(path: Path, p: Pin) -> bool:
    try:
        return path.is_file() and path.stat().st_size == p.size
    except OSError:
        return False


def present() -> bool:
    """A tar of the pinned size is on this server (not yet hashed:
    :func:`verified_bytes` does that). Cheap enough for every page view. A
    file of another size (an old ``node_modules.tar`` left in the checkout,
    say) doesn't count, so the house downloads the pinned one; the
    checkout's own file is never deleted, only passed over."""
    p = pin()
    return p is not None and any(_right_size(c, p) for c in _candidates(p))


def _release_tag() -> str | None:
    from domovoi import android_app

    return android_app.release_tag()


def _no_release_path() -> Path:
    return CACHE_DIR / NO_RELEASE_NOTE


def _remembered_missing(tag: str, p: Pin) -> bool:
    try:
        raw = json.loads(_no_release_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(raw, dict) and raw.get("tag") == tag and raw.get("sha256") == p.sha256


def _remember_missing(tag: str, p: Pin) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _no_release_path().write_text(json.dumps({"tag": tag, "sha256": p.sha256}) + "\n", encoding="utf-8")
    except OSError:
        pass


def why_not_obtainable() -> str | None:
    """None when this build can download the pinned tar; otherwise the
    sentence the page shows instead of the controls: no pin
    (:data:`NOT_YET`), or no release to download it from (:data:`NO_RELEASE`:
    the version isn't a release's, or its release answered "not found")."""
    p = pin()
    if p is None:
        return NOT_YET
    tag = _release_tag()
    if tag is None or _remembered_missing(tag, p):
        return NO_RELEASE
    return None


def obtainable() -> bool:
    """This checkout pins a tar and names a release that may have it."""
    return why_not_obtainable() is None


def verified_bytes() -> bytes:
    """The tar's bytes, held to the pin. Raises :class:`VendorError`: no pin
    or no file (``missing``), or only files that aren't the pinned one (a
    mismatching download is deleted, so the next fetch replaces it)."""
    p = pin()
    if p is None:
        raise VendorError(NOT_YET, missing=True)
    refused = False
    for path in _candidates(p):
        try:
            if not path.is_file():
                continue
            if path.stat().st_size != p.size:
                data = None
            else:
                data = path.read_bytes()
        except OSError:
            continue
        if data is not None and hashlib.sha256(data).hexdigest() == p.sha256:
            return data
        refused = True
        if path.parent == CACHE_DIR:
            path.unlink(missing_ok=True)
    if refused:
        raise VendorError(REFUSED, missing=False)
    raise VendorError(NOT_YET, missing=True)


def asset_url(tag: str) -> str:
    return RELEASE_DOWNLOAD + tag + "/" + ASSET


def fetch() -> tuple[bool, str]:
    """Download the pinned tar from this checkout's release on GitHub.
    Blocking: run it off the event loop. ``(ok, message)``."""
    from domovoi.satellite_media import fetchers

    p = pin()
    if p is None:
        return False, NOT_YET
    dest = cached_path(p)
    if _right_size(dest, p):
        return True, "the helper's files are already here"
    dest.unlink(missing_ok=True)  # a cut-short download: replaced
    refused = fetchers._turned_off("the fast-transfer helper")
    if refused:
        return refused
    tag = _release_tag()
    if tag is None:
        return False, "this checkout names no release to download the helper from"
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        fetchers._fetch_pinned(asset_url(tag), dest, sha256=p.sha256, size=p.size)
    except Exception as e:  # noqa: BLE001 — said plainly, tried again later
        if (isinstance(e, fetchers.PinnedFetchError)
                and e.reason == fetchers.PinnedFetchError.server_answered(404)):
            _remember_missing(tag, p)  # this version's release has no helper: the page says so
        return False, f"the helper's files couldn't be downloaded from the release {tag}: {e}"
    for old in CACHE_DIR.glob("*.tar"):
        if old != dest:
            old.unlink(missing_ok=True)
    _no_release_path().unlink(missing_ok=True)
    return True, f"the helper's files were downloaded from the release {tag}"


# ─── CI and the release: check a tar against the pin ─────────────────────


def describe(path: Path) -> dict:
    data = path.read_bytes()
    return {"asset": ASSET, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
            "lockfile_sha256": lockfile_sha256()}


def check(path: Path, pin_path: Path | None = None) -> tuple[int, list[str]]:
    """Exit code and lines for ``check FILE``: 0 when FILE is the pinned
    tar, or when nothing is pinned yet (a warning, with the pin to commit);
    1 when the pin is stale (another lockfile) or names other bytes."""
    got = describe(path)
    suggestion = json.dumps(got, indent=2)
    try:
        raw = read_pin(pin_path)
    except (OSError, ValueError) as e:
        return 1, [f"::error::domovoi/fh_direct/vendor.json can't be read: {e}"]
    lines = [f"{ASSET}: sha256 {got['sha256']}, {got['size']} bytes"]
    if raw["lockfile_sha256"] != got["lockfile_sha256"]:
        return 1, lines + ["::error::package-lock.json changed since domovoi/fh_direct/vendor.json was written; "
                           "commit this as vendor.json (from a Linux CI run, never a Windows box):", suggestion]
    if raw.get("sha256") is None:
        return 0, lines + ["::warning::domovoi/fh_direct/vendor.json pins no tar yet, so no house can use the helper; "
                           "to pin this one, commit:", suggestion]
    if raw["sha256"] != got["sha256"] or raw["size"] != got["size"]:
        return 1, lines + [f"::error::not the pinned tar (vendor.json: sha256 {raw['sha256']}, {raw['size']} bytes). "
                           "The same lockfile must make the same bytes; if npm's layout changed on purpose, commit:",
                           suggestion]
    return 0, lines + ["it is the tar domovoi/fh_direct/vendor.json pins"]


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != "check":
        print("usage: direct_vendor.py check FILE", file=sys.stderr)
        return 2
    code, lines = check(Path(argv[2]))
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
