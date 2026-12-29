"""The plugin install pipeline (design §3.2–§3.6, §7.4).

Two-phase zip install (stage → preview → confirm) so the §7.5 trust
warning is unskippable; GitHub-URL install funnels into the same
pipeline; enable/disable, uninstall keep/purge (with the bundled-plugin
tombstone rule), and upgrade (semver-monotonic, ledger-guarded
downgrade barrier) live here too, plus the admin HTTP surface.

Security posture (§7.4): zip safety caps + path normalization + symlink
and reserved-name rejection; pinned+hashed requirements resolved with
``pip --dry-run --report - --require-hashes --only-binary=:all:`` in a
**throwaway subprocess** so no sdist build backend (attacker code) can
run before the trust screen; the staged tree is sha256-hashed at stage
time and re-verified at confirm (TOCTOU close); staged ids are 128-bit
random. Every mutating endpoint depends on
:func:`domovoi.auth.require_admin`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import logging
import re
import secrets
import shutil
import subprocess
import sys
import time
import weakref
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from domovoi import egress, executors, net_safety
from domovoi.auth import require_admin
from domovoi.signin_first import SignInBeforeBodyRoute
from domovoi.transport_guard import PLUGIN_ZIP_MAX_BYTES
from domovoi.plugins_runtime import registry as reg
from domovoi.plugins_runtime import tree_hash
from domovoi.plugins_runtime.contracts import ContractError, friend_houses_open_routes
from domovoi.plugins_runtime import loader as _loader
from domovoi.plugins_runtime.loader import (
    LOADER,
    UninstallCleanup,
    _plain_reason,
    code_imported,
    installed_root,
)
from domovoi.plugins_runtime.lockfile import (
    LockfileError,
    LockRequirement,
    parse_lockfile,
)
from domovoi.plugins_runtime.manifest import (
    ManifestError,
    PluginManifest,
    check_web_import_hygiene,
    parse_manifest,
    uninstall_notes,
    validate_plugin_dir,
)
from domovoi.plugins_runtime.migrations import (
    MigrationChecksumError,
    MigrationError,
    PluginMigrationRunner,
    SqlLintError,
    discover_migrations,
    sql_lint,
)
from domovoi.plugins_runtime.open_endpoints import (
    OpenEndpointScanError,
    collect_marked_endpoints,
)

log = logging.getLogger(__name__)

# §7.4 caps — module-level so tests can tighten them.
MAX_ZIP_BYTES = PLUGIN_ZIP_MAX_BYTES       # compressed upload / download (100 MB)
MAX_EXTRACTED_BYTES = 500 * 1024 * 1024    # sum of uncompressed sizes
MAX_ZIP_ENTRIES = 10_000
# What the stage-time validators PARSE before the trust screen — the
# manifest and lockfile parsers, the SQL lint, the web-import AST check
# and the endpoint scan — is bounded on its own (A7-04): a 100 MB zip of
# highly compressible source can expand into one 500 MB file whose parse
# tree is many times larger than the file. Real plugins are a few hundred
# KB of source in all.
MAX_PARSED_FILE_BYTES = 2 * 1024 * 1024    # one .py / .sql / .toml / lockfile
MAX_PARSED_TOTAL_BYTES = 32 * 1024 * 1024  # all of them together
_PARSED_SUFFIXES = frozenset({".py", ".pyi", ".sql", ".toml", ".lock"})

_RESERVED_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

# The words the dashboard's trust screen shows (web/static/plugins.jsx) and
# docs/SECURITY_PRIVACY.md quotes: the browser half included.
TRUST_STATEMENT = (
    "This plugin runs with full access to your Domovoi server. It can read "
    "and modify your library, database, configuration, and anything else "
    "this machine can reach. Its dashboard pages run as part of the dashboard "
    "in every household browser that opens it, with the same access as whoever "
    "is using it — a signed-in admin session and the household token included. "
    "Only install plugins from publishers you trust."
)

_GITHUB_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?"
    r"(?:@([A-Za-z0-9_./-]+))?/?\Z"
)


class InstallError(ValueError):
    """A validation-phase rejection (HTTP 422 unless ``status`` says
    otherwise: a confirm already running for the same staged id is 409)."""

    def __init__(
        self, code: str, message: str, details: dict | None = None, *, status: int = 422
    ):
        self.code = code
        self.details = details or {}
        self.status = status
        super().__init__(message)


# ─── one lifecycle step at a time (REV-13) ──────────────────────────────────
#
# pip_install / pip_uninstall / pip_dry_run run in worker threads (A7-04), so
# the event loop no longer serialises them, and two of them at once against
# the core's site-packages is not safe: pip_install's ``newly_installed`` is a
# before/after diff of the WHOLE environment, so each concurrent run claims
# the other's new dists, and the loser's rollback (or a later uninstall)
# pip-uninstalls them from under the plugin that needs them. A double click
# on Install did exactly that. So confirm, upgrade, uninstall and the
# stage-time dry run each hold one lock for the whole step.
#
# One lock per event loop rather than one ``asyncio.Lock()`` built at import:
# the core runs a single loop, where this IS one module-level lock, but an
# asyncio lock binds to the loop it first waits on and the tests run each
# case on a fresh loop.
_LIFECYCLE_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)
# Staged ids whose confirm has started and not finished. Claimed before the
# lock is awaited (no await between the check and the claim), so a second
# confirm of the same id answers 409 at once instead of queueing to run it
# again.
_CONFIRMING: set[str] = set()


def lifecycle_lock() -> asyncio.Lock:
    """The lock confirm, upgrade, uninstall and the pip dry run share."""
    loop = asyncio.get_running_loop()
    lock = _LIFECYCLE_LOCKS.get(loop)
    if lock is None:
        lock = _LIFECYCLE_LOCKS[loop] = asyncio.Lock()
    return lock


@contextlib.asynccontextmanager
async def _confirming(staged_id: str):
    """Claim ``staged_id`` for one confirm, then hold the lifecycle lock."""
    if staged_id in _CONFIRMING:
        raise InstallError(
            "confirm_in_progress",
            "this install is already being confirmed; wait for that to finish",
            {"staged_id": staged_id},
            status=409,
        )
    _CONFIRMING.add(staged_id)
    try:
        async with lifecycle_lock():
            yield
    finally:
        _CONFIRMING.discard(staged_id)


def staging_root() -> Path:
    return Path.home() / ".domovoi" / "plugins" / ".staging"


#: How long a staged install waits for its confirm (PLG-5). The trust
#: screen is read in minutes; a day covers an admin who comes back to it.
#: After that the staging folder is removed and the confirm answers
#: ``staged_id_unknown``.
STAGING_TTL_SEC = 24 * 3600


def _staging_age(stage_dir: Path, now: float) -> float:
    """Seconds since ``stage_dir`` was staged: the ``created_at`` its
    metadata file records, else the folder's own modification time (a
    staging still extracting, or one a crash left half-written)."""
    try:
        meta = json.loads((stage_dir / ".domovoi-staging.json").read_text(encoding="utf-8"))
        created = float(meta["created_at"])
    except (OSError, ValueError, KeyError, TypeError):
        try:
            created = stage_dir.stat().st_mtime
        except OSError:
            return 0.0
    return now - created


def sweep_stale_staging(*, now: float | None = None) -> list[str]:
    """Remove staged installs older than :data:`STAGING_TTL_SEC` that
    no confirm is using: their folders under :func:`staging_root` and
    their in-memory entries. Runs at core start and before every new
    staging. A staging that is being confirmed is never touched, nor a
    fresh one (an upload extracting right now has a new folder). Returns
    the staged ids removed."""
    now = time.time() if now is None else now
    removed: list[str] = []
    for staged_id, staged in list(_STAGED.items()):
        if staged_id in _CONFIRMING:
            continue
        if now - staged.created_at > STAGING_TTL_SEC:
            _drop_staged(staged)
            removed.append(staged_id)
    root = staging_root()
    if not root.is_dir():
        return removed
    for child in root.iterdir():
        if child.name in _CONFIRMING or child.is_symlink() or not child.is_dir():
            continue
        if _staging_age(child, now) <= STAGING_TTL_SEC:
            continue
        _STAGED.pop(child.name, None)
        shutil.rmtree(child, ignore_errors=True)
        removed.append(child.name)
    if removed:
        log.info("removed %d staged plugin install(s) never confirmed", len(removed))
    return removed


def previous_root() -> Path:
    return Path.home() / ".domovoi" / "plugins" / ".previous"


def data_root() -> Path:
    return Path.home() / ".domovoi" / "plugins" / "data"


def _in_checkout(path: Path) -> bool:
    """Whether ``path`` lies in the repo's ``plugins/`` dir: git's files,
    which no install, upgrade or uninstall may move or delete (a missing
    tracked file leaves the checkout dirty, and the dashboard's pull and
    the update unit both refuse a dirty tree)."""
    try:
        return Path(path).resolve().is_relative_to(_loader.bundled_root().resolve())
    except OSError:  # pragma: no cover — unresolvable path
        return False


def _park_previous(slug: str, src: Path, version: str) -> Path:
    """Move ``src`` to a NEW ``.previous/<slug>-<version>`` (``-2``, ``-3``
    … when that name is taken) and return where it went. Never overwrites
    or deletes an existing entry."""
    root = previous_root()
    root.mkdir(parents=True, exist_ok=True)
    base = f"{slug}-{re.sub(r'[^0-9A-Za-z.+-]', '_', str(version))}"
    dest, n = root / base, 2
    while dest.exists():
        dest, n = root / f"{base}-{n}", n + 1
    shutil.move(str(src), str(dest))
    return dest


def _ships_bundled(slug: str) -> bool:
    """Whether this checkout bundles a plugin with this slug
    (``plugins/<slug>/domovoi-plugin.toml``)."""
    import os

    from domovoi.plugins_runtime.manifest import SLUG_RE

    if not SLUG_RE.match(slug or ""):
        return False
    try:
        root = os.path.realpath(_loader.bundled_root())
        manifest = os.path.realpath(os.path.join(root, slug, "domovoi-plugin.toml"))
        if not manifest.startswith(root + os.sep):
            return False
        return os.path.isfile(manifest)
    except OSError:  # pragma: no cover — unreadable checkout
        return False


def _owns_install_dir(row: Any) -> bool:
    """Whether ``row.install_dir`` is a directory the installer itself
    created, and so one an uninstall or upgrade may move or delete:
    exactly ``installed/<slug>`` under the runtime's own root (A7-05).

    Never a bundled plugin's checkout dir, never a ``dev`` registration
    (the developer's working copy, registered in place by
    ``domovoi plugin dev`` — its source, tests and ``.git``), and never
    any other path a row could name. Both sides are resolved, so a
    symlink out of ``installed/`` does not count as inside it."""
    if row.bundled or row.install_source == "dev":
        return False
    try:
        path = Path(row.install_dir).resolve()
        owned = (installed_root() / row.slug).resolve()
    except (OSError, TypeError, ValueError):
        return False
    return path == owned


def _dev_registration_refusal(slug: str, install_dir: str) -> InstallError:
    return InstallError(
        "dev_registration",
        f"plugin {slug!r} is registered in place from {install_dir} "
        f"(domovoi plugin dev) — those are the developer's files, which an "
        f"upgrade would move away; update them there and restart, or "
        f"uninstall the registration before installing a release",
        details={"slug": slug},
    )


def _bundled_refusal(slug: str) -> InstallError:
    return InstallError(
        "bundled_plugin",
        f"bundled plugins update with the core — {slug!r} ships inside the "
        f"Domovoi checkout; pull the new Domovoi version and restart (the "
        f"Version panel in Settings) instead of installing it from a zip or "
        f"GitHub",
        details={"slug": slug},
    )


# ─── zip safety (§7.4 / §3.2 step 2) ────────────────────────────────────────

def _entry_is_symlink(info: zipfile.ZipInfo) -> bool:
    return (info.external_attr >> 16) & 0o170000 == 0o120000


def validate_zip_safety(zf: zipfile.ZipFile) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise InstallError(
            "zip_too_many_entries",
            f"archive has {len(infos)} entries (cap {MAX_ZIP_ENTRIES})",
        )
    total = 0
    seen_ci: set[str] = set()
    for info in infos:
        name = info.filename
        if _entry_is_symlink(info):
            raise InstallError("zip_symlink", f"symlink entry rejected: {name!r}")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            # BZip2 and LZMA inflate a whole block before the size caps
            # below can apply.
            raise InstallError(
                "zip_compression",
                "the zip is compressed in a way Domovoi doesn't open; zip it "
                f"again with the normal compression setting ({name!r})",
            )
        if "\\" in name:
            raise InstallError(
                "zip_bad_path", f"backslash in entry path: {name!r}"
            )
        p = PurePosixPath(name)
        if p.is_absolute() or (len(name) >= 2 and name[1] == ":"):
            raise InstallError("zip_bad_path", f"absolute entry path: {name!r}")
        if ".." in p.parts:
            raise InstallError("zip_bad_path", f"'..' in entry path: {name!r}")
        if ":" in name:
            # A drive letter anywhere, or an NTFS alternate data stream
            # (``file.txt:stream``) — neither is a plugin file.
            raise InstallError("zip_bad_path", f"':' in entry path: {name!r}")
        for part in p.parts:
            if part.endswith((".", " ")):
                # Windows strips trailing dots and spaces, so the file
                # would land under a different name than the one hashed
                # and previewed.
                raise InstallError(
                    "zip_bad_path",
                    f"path component ends with a dot or space: {name!r}",
                )
            stem = part.split(".")[0].lower()
            if stem in _RESERVED_DEVICE_NAMES:
                raise InstallError(
                    "zip_reserved_name",
                    f"Windows reserved device name in path: {name!r}",
                )
        ci = name.lower().rstrip("/")
        if ci and ci in seen_ci:
            raise InstallError(
                "zip_case_collision",
                f"entries differing only by case collide on Windows: {name!r}",
            )
        seen_ci.add(ci)
        total += info.file_size
        if total > MAX_EXTRACTED_BYTES:
            raise InstallError(
                "zip_too_large",
                f"extracted size exceeds {MAX_EXTRACTED_BYTES} bytes",
            )


def _zip_root_prefix(zf: zipfile.ZipFile) -> str:
    """'' when the manifest is at the zip root; ``<dir>/`` when everything
    lives inside a single top-level directory (GitHub archive shape).
    Anything else → reject (§3.2 step 3)."""
    names = [i.filename for i in zf.infolist()]
    if "domovoi-plugin.toml" in names:
        return ""
    top_levels = {n.split("/", 1)[0] for n in names if n.strip("/")}
    if len(top_levels) == 1:
        prefix = next(iter(top_levels)) + "/"
        if f"{prefix}domovoi-plugin.toml" in names:
            return prefix
    raise InstallError(
        "zip_bad_layout",
        "domovoi-plugin.toml must be at the zip root or inside a single "
        "top-level directory",
    )


def _parsed_file_too_large(rel: str, size: int) -> InstallError:
    return InstallError(
        "plugin_file_too_large",
        f"{rel} is {size} bytes; a file the installer reads before the trust "
        f"screen (.py, .sql, .toml, lockfiles) may be at most "
        f"{MAX_PARSED_FILE_BYTES} bytes",
        details={"file": rel, "size": size, "cap": MAX_PARSED_FILE_BYTES},
    )


def check_parsed_file_sizes(zf: zipfile.ZipFile, prefix: str) -> None:
    """Refuse an archive whose source files are too big to parse safely
    (A7-04): each file the stage-time validators read is held to
    :data:`MAX_PARSED_FILE_BYTES`, and all of them together to
    :data:`MAX_PARSED_TOTAL_BYTES`. Read from the zip's own sizes (the
    extraction cannot exceed them: zipfile stops at the declared size and
    checks the CRC), before a byte is written."""
    total = 0
    for info in zf.infolist():
        name = info.filename
        if prefix and not name.startswith(prefix):
            continue
        rel = name[len(prefix):]
        if not rel or rel.endswith("/"):
            continue
        if PurePosixPath(rel).suffix.lower() not in _PARSED_SUFFIXES:
            continue
        if info.file_size > MAX_PARSED_FILE_BYTES:
            raise _parsed_file_too_large(rel, info.file_size)
        total += info.file_size
        if total > MAX_PARSED_TOTAL_BYTES:
            raise InstallError(
                "plugin_file_too_large",
                f"the archive's source files add up to more than "
                f"{MAX_PARSED_TOTAL_BYTES} bytes",
                details={"cap": MAX_PARSED_TOTAL_BYTES},
            )


def _check_declared_file_sizes(stage_dir: Path, manifest: PluginManifest) -> None:
    """The files the manifest names that the validators read whole — the
    lockfiles (any file name) and the satellite post-install script — held
    to the same per-file ceiling as the source files."""
    named = [manifest.lockfile]
    if manifest.satellite is not None:
        named += [manifest.satellite.pip_lockfile, manifest.satellite.post_install]
    for rel in named:
        if not rel:
            continue
        try:
            size = (stage_dir / rel).stat().st_size
        except (OSError, ValueError):
            continue          # missing: the layout check names it
        if size > MAX_PARSED_FILE_BYTES:
            raise _parsed_file_too_large(rel, size)


def _hash_file_into(h: Any, path: Path) -> None:
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)


def hash_tree(root: Path) -> str:
    """Deterministic sha256 over the staged tree (paths + contents).
    Files are read in blocks, so a large payload file is hashed without
    being held in memory whole."""
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            h.update(f"D:{rel}\n".encode())
        else:
            h.update(f"F:{rel}:{path.stat().st_size}\n".encode())
            _hash_file_into(h, path)
    return h.hexdigest()


# ─── pip (steps 7 + 9) ──────────────────────────────────────────────────────


def validate_lockfile(lockfile: Path) -> list[LockRequirement]:
    """§7.4 — a plugin lockfile is a pinned+hashed requirements file and
    NOTHING else. Every line is PARSED (:mod:`domovoi.plugins_runtime.
    lockfile`) into an exact ``name[extras]==version`` pin plus its
    ``--hash=`` options; anything else is refused before pip is invoked:

    * global pip options (``--no-binary``, ``--index-url``,
      ``--extra-index-url``, ``--find-links``, ``--no-index``, ``-e``,
      ``-r``, …) — they override the installer's CLI safety flags
      (``--only-binary=:all:``, the pinned index) → ``lockfile_option``;
    * direct references (``name @ https://…``, ``file://``, VCS) and
      local paths (``./vendor/x.whl``) — pip treats a hashed URL as
      pinned, which would let a lockfile fetch from any host →
      ``lockfile_requirement``;
    * anything that is not an exact pin → ``lockfile_requirement``.

    Returns the parsed requirements (the preview reports their origins).
    """
    try:
        content = lockfile.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise InstallError(
            "lockfile_unreadable", f"cannot read lockfile {lockfile.name!r}: {e}"
        )
    try:
        return parse_lockfile(content)
    except LockfileError as e:
        raise InstallError(e.code, str(e), e.details) from None


def index_url() -> str:
    """The one package index pip may talk to (``PIP_INDEX_URL`` or PyPI)."""
    import os

    return os.environ.get("PIP_INDEX_URL") or "https://pypi.org/simple"


def index_file_origins(index: str | None = None) -> set[str]:
    """``scheme://host[:port]`` origins a resolved distribution may be
    downloaded from and still count as "under the configured index": the
    index's own origin, PyPI's file host when the index is pypi.org, plus
    any extra origins the operator lists in ``DOMOVOI_PIP_FILE_ORIGINS``
    (comma-separated) for a mirror that serves files from a CDN host."""
    import os
    from urllib.parse import urlsplit

    index = index or index_url()
    origins: set[str] = set()
    parts = urlsplit(index)
    if parts.scheme and parts.netloc:
        origins.add(f"{parts.scheme}://{parts.netloc}".lower())
        if parts.hostname in ("pypi.org", "www.pypi.org"):
            origins.add("https://files.pythonhosted.org")
    for extra in (os.environ.get("DOMOVOI_PIP_FILE_ORIGINS") or "").split(","):
        extra = extra.strip()
        if extra:
            p = urlsplit(extra)
            if p.scheme and p.netloc:
                origins.add(f"{p.scheme}://{p.netloc}".lower())
    return origins


def origin_of(url: str | None) -> str | None:
    """``scheme://host[:port]`` of a download URL, or None."""
    from urllib.parse import urlsplit

    if not url:
        return None
    p = urlsplit(url)
    if not p.scheme or not p.netloc:
        return url
    return f"{p.scheme}://{p.netloc}".lower()


def _pip_run_env() -> dict[str, str]:
    """Force UTF-8 for the pip subprocess so non-ASCII package metadata
    (author names, descriptions) can't crash the Windows trust-preview.
    On Windows the child's stdio defaults to the ANSI code page (cp1252);
    a UnicodeDecodeError there would abort the dry-run before the user
    ever sees the §7.5 trust screen. Paired with ``encoding="utf-8"`` on
    the ``subprocess.run`` call itself so our side decodes UTF-8 too."""
    import os

    return {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def _pip_base_args(lockfile: Path) -> list[str]:
    # Defense-in-depth: no pip invocation may be reached with an
    # unvalidated lockfile (validated already at stage time; re-checked
    # right here so the real install can't be tricked either).
    validate_lockfile(lockfile)
    args = [
        sys.executable, "-m", "pip", "install",
        # --isolated: ignore pip.conf and PIP_* env so neither a config
        # file nor the environment can redirect the index or relax the
        # binary policy behind our back. The index below is passed on the
        # CLI (read by *us*, trusted), so it survives --isolated.
        "--isolated",
        "--require-hashes", "--only-binary=:all:",
        "-r", str(lockfile),
    ]
    if egress.internet_turned_off():
        # INTERNET_ACCESS=never: no index at all. A zip whose pinned
        # dependencies are already installed still installs ("Requirement
        # already satisfied"); anything missing fails with pip's "no
        # matching distribution", which _pip_offline_error() turns into a
        # readable internet_off refusal.
        args += ["--no-index", "--no-input"]
        return args
    # Pin the index (no implicit fallback — dependency-confusion door).
    args += ["--index-url", index_url(), "--no-input"]
    return args


# pip's words for "this requirement isn't installed and there is nowhere
# to download it from" (every pip since 20.x prints one of these).
_PIP_NOT_FOUND_MARKERS = (
    "no matching distribution found",
    "could not find a version that satisfies",
)


def _pip_offline_error(stderr: str) -> InstallError | None:
    """Under ``INTERNET_ACCESS=never``, a pip failure because a dependency
    isn't installed yet → a readable ``internet_off`` InstallError (409,
    like every other internet-off refusal, the git path's included). None
    otherwise."""
    if not egress.internet_turned_off():
        return None
    low = (stderr or "").lower()
    if not any(m in low for m in _PIP_NOT_FOUND_MARKERS):
        return None
    missing = sorted(set(re.findall(
        r"no matching distribution found for ([A-Za-z0-9_.\-\[\]=<>!~]+)",
        stderr or "", flags=re.IGNORECASE,
    )))
    what = f" ({', '.join(missing)})" if missing else ""
    return InstallError(
        "internet_off",
        f"this plugin needs the internet to download its Python packages"
        f"{what}, and {egress.TURNED_OFF_REASON}",
        {"pip": (stderr or "")[-2000:], "missing": missing},
        status=409,
    )


def _dist_key(name: str) -> str:
    """A distribution name as pip compares them (PEP 503): ``yt_dlp``,
    ``YT.dlp`` and ``yt-dlp`` are one distribution."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(req: str) -> str | None:
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", req or "")
    return _dist_key(m.group(1)) if m else None


async def _upgrade_owned_dists(existing: Any) -> frozenset[str]:
    """The distributions an upgrade of ``existing`` may move to another
    version: the ones its installed version brought (``newly_installed``)
    or pins itself, less any the core requires or another installed plugin
    declares. Without this an upgrade that bumps its own pin (a plugin
    following its upstream tool) could never install: every changed
    version reads as a conflict with the environment. A failed upgrade's
    rollback puts the old code back, not the old versions of these."""
    mine = {
        _dist_key(d["name"])
        for d in (existing.pip_report or {}).get("newly_installed", [])
        if d.get("name")
    }
    for req in ((existing.manifest or {}).get("requirements") or {}).get("python") or []:
        if (name := _requirement_name(req)) is not None:
            mine.add(name)
    if not mine:
        return frozenset()
    others: set[str] = set()
    for other in await reg.list_plugins():
        if other.slug == existing.slug or other.status == "uninstalled":
            continue
        for req in ((other.manifest.get("requirements") or {}).get("python") or []):
            if (name := _requirement_name(req)) is not None:
                others.add(name)
    return frozenset(mine - others - _core_dists())


def _core_dists() -> set[str]:
    """Every installed distribution the core needs, transitively (extras
    included: what the host installed is what it runs)."""
    from importlib import metadata as importlib_metadata

    seen: set[str] = set()
    todo = ["domovoi"]
    while todo:
        name = todo.pop()
        try:
            reqs = importlib_metadata.requires(name) or []
        except importlib_metadata.PackageNotFoundError:
            continue
        for req in reqs:
            dep = _requirement_name(req)
            if dep is not None and dep not in seen:
                seen.add(dep)
                todo.append(dep)
    return seen


def pip_dry_run(
    lockfile: Path, may_change: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """§3.2 step 7 — resolve the lockfile INERTLY in a throwaway
    subprocess. ``--only-binary=:all:`` is security-load-bearing: without
    it pip runs sdist build backends (arbitrary code) just to read
    metadata, before the trust screen.

    ``may_change``: distributions (:func:`_dist_key` form) an upgrade may
    move to another version because the plugin being upgraded owns them
    (:func:`_upgrade_owned_dists`). Any other version change is a
    conflict."""
    args = _pip_base_args(lockfile)
    args.insert(args.index("install") + 1, "--dry-run")
    args += ["--report", "-", "--quiet"]
    proc = subprocess.run(
        args, capture_output=True, text=True, encoding="utf-8",
        env=_pip_run_env(), timeout=600
    )
    if proc.returncode != 0:
        stderr = (proc.stderr or proc.stdout or "").strip()
        offline = _pip_offline_error(stderr)
        if offline is not None:
            raise offline
        if "sdist" in stderr.lower() or "--only-binary" in stderr:
            raise InstallError(
                "requirements_sdist",
                "a dependency resolves only as an sdist — publish wheels or "
                "vendor it (sdists never install; design §3.2 step 7)",
                {"pip": stderr[-2000:]},
            )
        raise InstallError(
            "requirements_unresolvable",
            f"pip dry-run failed: {stderr[-2000:]}",
        )
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        report = {"install": []}

    resolved = []
    conflicts = []
    from importlib import metadata as importlib_metadata

    allowed_origins = index_file_origins()
    for item in report.get("install", []):
        meta = item.get("metadata", {})
        name, version = meta.get("name"), meta.get("version")
        download_info = item.get("download_info") or {}
        hashed = bool((download_info.get("archive_info") or {}).get("hashes"))
        # Where pip would fetch this distribution from. The trust screen
        # shows the origin of every resolved dist and flags one that is
        # not under the configured index (§7.4 — the admin sees the
        # source, not just a name and a version).
        url = download_info.get("url")
        origin = origin_of(url)
        origin_ok = (origin in allowed_origins) if origin else None
        if origin and not origin_ok:
            log.warning(
                "plugin dry-run: %s %s would be fetched from %s, which is "
                "not under the configured index %s",
                name, version, url, index_url(),
            )
        resolved.append(
            {
                "name": name,
                "version": version,
                "hashed": hashed,
                "origin": origin,
                "origin_ok": origin_ok,
            }
        )
        if not name:
            continue
        try:
            installed_version = importlib_metadata.version(name)
        except importlib_metadata.PackageNotFoundError:
            continue
        if installed_version != version and _dist_key(name) not in may_change:
            conflicts.append(
                {
                    "package": name,
                    "installed": installed_version,
                    "requested": version,
                    "required_by": lockfile.name,
                }
            )
    if conflicts:
        raise InstallError(
            "requirements_conflict",
            "install would change the version of already-installed "
            "distribution(s)",
            {"conflicts": conflicts},
        )
    return {"resolved": resolved}


def pip_install(
    lockfile: Path, owned: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """§3.2 step 9 — the real install. Returns the pip_report persisted to
    the registry row: which dists were newly installed vs pre-existing.

    ``owned`` (an upgrade's :func:`_upgrade_owned_dists`) count as newly
    installed although they were already there: the upgraded plugin still
    owns them, so its uninstall still removes them."""
    from importlib import metadata as importlib_metadata

    before = {
        d.metadata["Name"].lower(): d.version
        for d in importlib_metadata.distributions()
        if d.metadata["Name"]
    }
    proc = subprocess.run(
        _pip_base_args(lockfile), capture_output=True, text=True,
        encoding="utf-8", env=_pip_run_env(), timeout=1800
    )
    if proc.returncode != 0:
        offline = _pip_offline_error((proc.stderr or "").strip())
        if offline is not None:
            raise offline
        raise InstallError(
            "pip_install_failed",
            f"pip install failed: {(proc.stderr or '').strip()[-2000:]}",
        )
    # distributions() re-scans sys.path, so this sees the fresh installs.
    after = {}
    for d in importlib_metadata.distributions():
        name = d.metadata["Name"]
        if name:
            after[name.lower()] = d.version
    newly = sorted(
        (set(after) - set(before)) | {n for n in after if _dist_key(n) in owned}
    )
    return {
        "newly_installed": [{"name": n, "version": after[n]} for n in newly],
        "preexisting": sorted(set(before) & set(after)),
    }


def pip_uninstall(dist_names: list[str]) -> None:
    if not dist_names:
        return
    subprocess.run(
        [sys.executable, "-m", "pip", "uninstall", "-y", *dist_names],
        capture_output=True, text=True, timeout=600,
    )


# ─── Phase A — stage & validate ─────────────────────────────────────────────

@dataclass
class StagedInstall:
    staged_id: str
    root: Path                       # staging dir containing the plugin tree
    manifest: PluginManifest
    tree_hash: str
    source_ref: str | None
    install_source: str              # 'zip' | 'github' | 'git'
    preview: dict[str, Any] = field(default_factory=dict)
    upgrade_of: str | None = None    # slug when this staging is an upgrade
    # An upgrade's _upgrade_owned_dists: what its pip install may move.
    owned_dists: frozenset[str] = frozenset()
    # time.time() at staging: STAGING_TTL_SEC counts from here.
    created_at: float = field(default_factory=time.time)


_STAGED: dict[str, StagedInstall] = {}


def _extract_and_validate(
    zf: zipfile.ZipFile, prefix: str, stage_dir: Path
) -> PluginManifest:
    """§3.2 steps 3–5, blocking: extract the archive into ``stage_dir``,
    parse and validate the manifest and layout, lint every migration and
    run the web-import tripwire. Runs in a worker thread (see
    :func:`stage_zip`); raises InstallError."""
    for info in zf.infolist():
        name = info.filename
        if prefix and not name.startswith(prefix):
            continue
        rel = name[len(prefix):]
        if not rel or rel.endswith("/"):
            continue
        target = stage_dir / PurePosixPath(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)

    # Step 4 — manifest parse + validation + layout.
    manifest_path = stage_dir / "domovoi-plugin.toml"
    if not manifest_path.is_file():
        raise InstallError("manifest_missing", "no domovoi-plugin.toml")
    try:
        manifest = parse_manifest(manifest_path.read_text(encoding="utf-8"))
    except ManifestError as e:
        raise InstallError("manifest_invalid", str(e))
    _check_declared_file_sizes(stage_dir, manifest)
    # Lockfile shape first (§7.4): a smuggled option or a non-pin
    # requirement gets its precise code (lockfile_option /
    # lockfile_requirement) before the generic layout check, which
    # parses the same file for the direct-dependency cross-check,
    # could fold it into layout_invalid. A MISSING lockfile stays a
    # layout error.
    if manifest.python_requirements:
        lock = stage_dir / (manifest.lockfile or "requirements.lock")
        if lock.is_file():
            validate_lockfile(lock)
    dir_errors = validate_plugin_dir(stage_dir, manifest)
    if dir_errors:
        raise InstallError("layout_invalid", "; ".join(dir_errors))

    # Install-time SQL lint over every migration file (§6.2).
    for mf in discover_migrations(stage_dir / manifest.migrations_dir):
        violations = sql_lint(mf.sql, manifest.slug)
        if violations:
            raise InstallError(
                "migration_lint",
                f"{mf.filename}: " + "; ".join(violations),
            )

    # Step 5 — web-entry import hygiene (AST tripwire).
    hygiene = check_web_import_hygiene(stage_dir, manifest)
    if hygiene:
        raise InstallError("web_import_hygiene", "; ".join(hygiene))
    return manifest


async def stage_zip(
    data: bytes,
    *,
    source_ref: str | None = None,
    install_source: str = "zip",
    upgrade_of: str | None = None,
    force_downgrade: bool = False,
) -> StagedInstall:
    """§3.2 Phase A, steps 2–8. Raises InstallError (→ 422) on rejection."""
    if len(data) > MAX_ZIP_BYTES:
        raise InstallError(
            "zip_too_large",
            f"That plugin file is too large: plugin zips can be up to {MAX_ZIP_BYTES // (1024 * 1024)} MB.",
        )
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise InstallError("zip_invalid", f"not a valid zip archive: {e}")

    validate_zip_safety(zf)                       # step 2
    prefix = _zip_root_prefix(zf)                 # step 3
    check_parsed_file_sizes(zf, prefix)           # A7-04, before any write

    try:
        sweep_stale_staging()                     # PLG-5: never-confirmed stagings
    except OSError as e:  # pragma: no cover — best effort
        log.warning("could not sweep old plugin stagings: %s", e)
    staged_id = secrets.token_hex(16)             # 128-bit random (step 8)
    stage_dir = staging_root() / staged_id
    stage_dir.mkdir(parents=True, exist_ok=False)
    try:
        # Steps 3–5 are disk and CPU work (up to the extraction cap, then
        # parsers): a worker thread, so the core's event loop — the
        # satellites' sockets included — keeps running while a plugin is
        # previewed (A7-04).
        manifest = await executors.run(
            "plugins", _extract_and_validate, zf, prefix, stage_dir
        )

        # Step 6 — slug collision / orphan schema.
        existing = await reg.get_plugin(manifest.slug)
        if upgrade_of is None:
            if (existing is not None and existing.status != "uninstalled"
                    and existing.bundled):
                # Not slug_exists: the dashboard re-stages that as an
                # upgrade, which a bundled plugin refuses anyway.
                raise _bundled_refusal(manifest.slug)
            if existing is not None and existing.status != "uninstalled":
                raise InstallError(
                    "slug_exists",
                    f"plugin {manifest.slug!r} is already installed — "
                    f"upgrades go through POST /v1/plugins/{manifest.slug}/upgrade",
                    # The dashboard uses this to transparently re-stage the
                    # same upload as an upgrade of that slug.
                    details={"slug": manifest.slug},
                )
            if existing is None and await reg.plugin_schema_exists(manifest.slug):
                # Two ways a schema can exist without a registry row:
                # (a) uninstall-with-keep (§3.5) — the ledger is intact and
                #     reinstall legitimately runs migration CATCH-UP; allowed.
                # (b) a purge crash left debris without a ledger — surfaced
                #     to the admin with a "purge leftovers" action; rejected.
                probe = PluginMigrationRunner(
                    manifest.slug, stage_dir / manifest.migrations_dir
                )
                if await probe.ledger_max_version() == 0:
                    raise InstallError(
                        "orphan_schema",
                        f"Postgres schema plugin_{manifest.slug} exists with no "
                        f"migration ledger and no registry row (leftover from a "
                        f"purge crash) — purge the leftovers first",
                    )
        else:
            if manifest.slug != upgrade_of:
                raise InstallError(
                    "upgrade_slug_mismatch",
                    f"archive is plugin {manifest.slug!r}, not {upgrade_of!r}",
                )
            if existing is None:
                raise InstallError(
                    "upgrade_missing", f"plugin {upgrade_of!r} is not installed"
                )
            if existing.bundled:
                raise _bundled_refusal(upgrade_of)
            cmp = _semver_cmp(manifest.version, existing.version)
            if cmp == 0:
                raise InstallError(
                    "upgrade_same_version",
                    f"version {manifest.version} is already installed",
                )
            if cmp < 0:
                # Downgrade: correctness/UX guard, forceable — EXCEPT across
                # an applied migration (hard ledger barrier, §3.6).
                runner = PluginMigrationRunner(
                    manifest.slug, stage_dir / manifest.migrations_dir
                )
                new_max = len(discover_migrations(stage_dir / manifest.migrations_dir))
                ledger_max = await runner.ledger_max_version()
                if ledger_max > new_max:
                    raise InstallError(
                        "downgrade_across_migrations",
                        f"applied migrations reach V{ledger_max:03d} but this "
                        f"version ships only V{new_max:03d} — migrations never "
                        f"run backwards; downgrade refused even with force",
                    )
                if not force_downgrade:
                    raise InstallError(
                        "downgrade_requires_force",
                        f"{manifest.version} < installed {existing.version} — "
                        f"downgrading may reintroduce vulnerabilities fixed in "
                        f"the newer version; repeat with force=true to proceed",
                    )

        # Step 7 — inert pip dry-run (only when python requirements exist).
        # Validate the lockfile FIRST: a poisoned lockfile (global pip
        # options) must fail here, before pip is ever invoked (§7.4).
        # pip, the tree hash and the endpoint scan are blocking (a
        # subprocess for up to ten minutes, a read of the whole tree):
        # worker threads, like the validators above.
        transitive: list[dict[str, Any]] = []
        owned: frozenset[str] = frozenset()
        if manifest.python_requirements:
            lock = stage_dir / (manifest.lockfile or "requirements.lock")
            validate_lockfile(lock)
            if upgrade_of is not None:
                owned = await _upgrade_owned_dists(existing)
            # Under the lifecycle lock: a dry run beside a real install
            # resolves against a half-written environment.
            async with lifecycle_lock():
                transitive = (
                    await executors.run("plugins", pip_dry_run, lock, owned)
                )["resolved"]

        tree_hash = await executors.run("plugins", hash_tree, stage_dir)   # step 8

        marked = await executors.run(
            "plugins", _collect_marked_endpoints, stage_dir, manifest
        )
        migration_count = len(
            await executors.run(
                "plugins", discover_migrations, stage_dir / manifest.migrations_dir
            )
        )
        satellite = await executors.run("plugins", _satellite_preview, stage_dir, manifest)
        preview = {
            "slug": manifest.slug,
            "name": manifest.name,
            "version": manifest.version,
            "publisher": manifest.publisher,
            "license": manifest.license,
            "description": manifest.description,
            "permissions": {**manifest.permissions, "warnings": list(manifest.warnings)},
            "requirements": {
                "direct": list(manifest.python_requirements),
                "transitive": transitive,
            },
            "handlers": [
                # corpus = the manifest's canonical example utterances —
                # the trust screen shows THOSE (what can I say?), not
                # routing internals.
                {"name": h.name, "band": h.band, "label": h.label,
                 "corpus": list(h.corpus)}
                for h in manifest.handlers
            ],
            "migration_count": migration_count,
            "capabilities": list(manifest.provides),
            # Who can call the plugin without an admin session, one list
            # per tier: open_endpoints answer with no credential at all,
            # device_endpoints to any paired household device.
            "open_endpoints": marked["open"],
            "device_endpoints": marked["device"],
            # SDK 1.19 (review D13): a plugin that talks to friend houses
            # and also answers with no sign-in gets its own flag.
            "friend_houses_open_routes": friend_houses_open_routes(manifest, marked["open"]),
            # What lands on every satellite, as root, if the admin confirms
            # (§7.5): the package list, the script, the pinned pips and the
            # size of the file payload — its own panel on the trust screen,
            # never folded into a permission flag.
            "satellite": satellite,
            # The Docker containers the plugin says it runs (SDK 1.5): the
            # container guard watches these, and a pin by digest is what
            # lets it tell a swapped image from the real one. A plugin
            # that needs Docker and declares none is not watched.
            "containers": [
                {"id": c.id, "name": c.name, "image": c.image, "pinned": c.pinned,
                 "required": c.required, "label": c.label, "allow": list(c.allow)}
                for c in manifest.containers
            ],
            "containers_unwatched": not manifest.containers and any(
                r.tool.lower() == "docker" for r in manifest.system_requirements
            ),
            "trust_statement": TRUST_STATEMENT,
        }
        staged = StagedInstall(
            staged_id=staged_id,
            root=stage_dir,
            manifest=manifest,
            tree_hash=tree_hash,
            source_ref=source_ref,
            install_source=install_source,
            preview=preview,
            upgrade_of=upgrade_of,
            owned_dists=owned,
        )
        (stage_dir / ".domovoi-staging.json").write_text(
            json.dumps(
                {
                    "staged_id": staged_id,
                    "tree_hash": tree_hash,
                    "source_ref": source_ref,
                    "install_source": install_source,
                    "upgrade_of": upgrade_of,
                    "created_at": time.time(),
                }
            ),
            encoding="utf-8",
        )
        _STAGED[staged_id] = staged
        return staged
    except BaseException:
        shutil.rmtree(stage_dir, ignore_errors=True)   # rollback: steps 1–7
        raise


def _collect_marked_endpoints(
    stage_dir: Path, manifest: PluginManifest
) -> dict[str, list[dict[str, Any]]]:
    """The install preview lists every route the plugin moved off the
    default admin gate — ``@device_endpoint`` (any paired household
    device) and ``@open_endpoint`` (no credential) — found by an AST walk
    of the staged package in a throwaway subprocess (nothing is imported;
    :mod:`domovoi.plugins_runtime.open_endpoints`). Returns
    ``{"open": [...], "device": [...]}``; each record is
    ``{method, path, module, function, process, line}``, where
    ``process`` says which mount prefix applies (``core`` →
    ``/v1/plugins/<slug>``, ``web`` → ``/api/plugins/<slug>``).

    Refuses the install (fail closed — the trust screen cannot describe
    it) when the scanner cannot read the package, and when a route
    carries BOTH markers: the runtime would refuse to load it anyway, and
    the admin should not be asked to confirm a route whose tier is a
    contradiction."""
    try:
        marked = collect_marked_endpoints(stage_dir / manifest.package_name)
    except OpenEndpointScanError as e:
        if getattr(e, "timed_out", False):
            # The house was busy, not the plugin wrong: say so, and that
            # trying again shortly is the fix.
            raise InstallError("open_endpoint_scan_busy", str(e))
        raise InstallError("open_endpoint_scan_failed", str(e))
    if marked["conflicts"]:
        where = "; ".join(
            f"{c.get('method') or '?'} {c.get('path') or '(path not a literal)'} "
            f"({c.get('module')}.{c.get('function')})"
            for c in marked["conflicts"]
        )
        raise InstallError(
            "endpoint_tier_conflict",
            f"route(s) carry both @open_endpoint and @device_endpoint: {where} "
            "— a route names one tier",
        )
    return {"open": marked["open"], "device": marked["device"]}


def _satellite_preview(
    stage_dir: Path, manifest: PluginManifest
) -> dict[str, Any] | None:
    """The ``[satellite]`` payload as the trust screen states it, or None
    when the manifest declares none. ``files_count`` / ``payload_mb`` are
    computed with the same enumeration the satellite channel serves
    (:func:`domovoi.satellite_payload.payload_files`), so the number the
    admin confirms is the number the Pis receive."""
    if manifest.satellite is None:
        return None
    from domovoi.satellite_payload import _decl_from_manifest, payload_files

    decl = _decl_from_manifest(manifest.raw) or {}
    files = payload_files(stage_dir, decl) if decl else {}
    total = 0
    for p in files.values():
        try:
            total += p.stat().st_size
        except OSError:  # pragma: no cover — vanished mid-stage
            pass
    sat = manifest.satellite
    return {
        "apt_packages": list(sat.apt_packages),
        "post_install": sat.post_install,
        "pip_requirements": list(sat.pip_requirements),
        "files_count": len(files),
        "payload_mb": round(total / (1024 * 1024), 2),
    }


def _semver_cmp(a: str, b: str) -> int:
    ta = tuple(int(x) for x in a.split("."))
    tb = tuple(int(x) for x in b.split("."))
    return (ta > tb) - (ta < tb)


# ─── GitHub install (§3.3) ─────────────────────────────────────────────────

def _ref_is_plain(ref: str) -> bool:
    """A branch, tag or commit name with no empty or dot segments, so the
    archive URL built from it names the repository the user was shown."""
    return bool(ref) and all(seg not in ("", ".", "..") for seg in ref.split("/"))


def _codeload_url(owner: str, repo: str, ref: str) -> str:
    """The archive URL from quoted parts; refuses one whose normalised path
    would leave ``/{owner}/{repo}/zip/``."""
    prefix = f"/{quote(owner, safe='')}/{quote(repo, safe='')}/zip/"
    url = f"https://codeload.github.com{prefix}{quote(ref, safe='/')}"
    if not httpx.URL(url).path.startswith(prefix):
        raise InstallError(
            "github_url_invalid",
            "expected https://github.com/<owner>/<repo>[@ref]",
        )
    return url


#: The only hosts a GitHub install talks to, redirects included
#: (docs/INTERNET.md).
_GITHUB_INSTALL_HOSTS = frozenset({"api.github.com", "codeload.github.com"})


async def _github_hosts_only(request: Any) -> None:
    """httpx request hook: every hop, redirects included, stays on the
    GitHub hosts an install uses."""
    if request.url.scheme != "https" or request.url.host not in _GITHUB_INSTALL_HOSTS:
        raise InstallError(
            "github_download_failed",
            "the download was sent to a host other than GitHub's; nothing was installed",
        )


GITHUB_UNREACHABLE_SENTENCE = (
    "Domovoi couldn't reach GitHub (no connection, no answer in time, or a "
    "certificate problem). Check the house's internet connection and try again."
)


def github_network_error(e: BaseException) -> InstallError:
    """A network failure on a GitHub fetch (connect, timeout, TLS, a
    dropped connection) as the installer's usual refusal, never a bare
    500. The egress gate's own refusal stays ``internet_off``."""
    if isinstance(e, egress.InternetTurnedOffConnectError):
        return InstallError("internet_off", egress.TURNED_OFF_REASON, status=409)
    log.info("plugin install: GitHub unreachable (%s)", type(e).__name__)
    return InstallError("github_unreachable", GITHUB_UNREACHABLE_SENTENCE)


async def download_github_zip(github_url: str) -> tuple[bytes, str]:
    """Resolve + download a repo archive with a streaming size cap.
    Returns (zip bytes, 'url@ref').

    Under ``INTERNET_ACCESS=never``: ``InstallError("internet_off")`` (409,
    the installer's envelope) before any request. The client also carries the
    egress hook, so no redirect hop can leave the house either."""
    m = _GITHUB_URL_RE.match(github_url.strip())
    if not m:
        raise InstallError(
            "github_url_invalid",
            "expected https://github.com/<owner>/<repo>[@ref]",
        )
    if egress.internet_turned_off():
        raise InstallError("internet_off", egress.TURNED_OFF_REASON, status=409)
    owner, repo, ref = m.group(1), m.group(2), m.group(3)
    if (
        not owner.strip(".")
        or not repo.strip(".")
        or (ref is not None and not _ref_is_plain(ref))
    ):
        raise InstallError(
            "github_url_invalid",
            "expected https://github.com/<owner>/<repo>[@ref]",
        )
    headers = {
        "User-Agent": "domovoi/1.6.1 (+github.com/coders-farm-official/domovoi)"
    }
    try:
        return await _download_github_archive(owner, repo, ref, github_url, headers)
    except httpx.TransportError as e:
        raise github_network_error(e) from None


async def _download_github_archive(
    owner: str, repo: str, ref: str | None, github_url: str, headers: dict[str, str]
) -> tuple[bytes, str]:
    async with egress.async_client(
        follow_redirects=True, timeout=60,
        event_hooks={"request": [_github_hosts_only]},
    ) as client:
        if not ref:
            api = f"https://api.github.com/repos/{owner}/{repo}"
            r = await client.get(api, headers=headers)
            if r.status_code != 200:
                raise InstallError(
                    "github_repo_unavailable",
                    f"could not resolve default branch ({r.status_code})",
                )
            ref = r.json().get("default_branch") or "main"
        if not _ref_is_plain(ref):
            raise InstallError(
                "github_repo_unavailable", "the repository's default branch is unusable"
            )
        url = _codeload_url(owner, repo, ref)
        buf = bytearray()
        async with client.stream(
            "GET", url, headers={**headers, **net_safety.IDENTITY_ENCODING}
        ) as resp:
            if resp.status_code != 200:
                raise InstallError(
                    "github_download_failed",
                    f"codeload returned {resp.status_code} for {url}",
                )
            try:
                async for chunk in net_safety.iter_capped(resp, MAX_ZIP_BYTES):
                    buf.extend(chunk)
            except net_safety.ResponseTooLarge:
                raise InstallError(
                    "zip_too_large",
                    f"download exceeded {MAX_ZIP_BYTES} bytes — aborted",
                ) from None
            except net_safety.UnsupportedContentEncoding:
                raise InstallError(
                    "github_download_failed",
                    f"codeload sent a compressed body for {url}",
                ) from None
    return bytes(buf), f"{github_url}@{ref}"


# ─── Phase B — confirm (§3.2 steps 9–15 + rollback matrix) ─────────────────

async def confirm_install(
    staged_id: str, *, load: bool = True, enabled: bool = True
) -> dict[str, Any]:
    """Phase B. ``load=False`` (an upgrade staged for restart, see
    :func:`confirm_upgrade`) runs every step but the hot load (13): the
    new version is installed and registered, and loads at the next
    restart. ``enabled=False`` (an upgrade of a disabled plugin) writes the
    row disabled and loads nothing.

    One lifecycle step at a time (:func:`lifecycle_lock`); a second confirm
    of the same staged id while this one runs is ``confirm_in_progress``
    (409).

    A slug whose code this process has already imported (installed,
    uninstalled, now installed again: an uninstall unloads a plugin but
    can't un-import it) is staged for the restart like an upgrade of a
    running plugin (:func:`confirm_upgrade`): everything but the hot load,
    ``restart_required: true``, and a ``LOADER.pending_restart`` marker.
    Loading it would register the CACHED old module and answer "loaded"
    for code that never ran (rc2 smoke). Dropping the cached modules
    instead is not safe: other modules, the router, the SDK and running
    tasks hold references into them."""
    async with _confirming(staged_id):
        staged = _STAGED.get(staged_id)
        slug = staged.manifest.slug if staged is not None else None
        cached = slug is not None and code_imported(slug)
        result = await _confirm_install_locked(
            staged_id, load=load and not cached, enabled=enabled
        )
        if cached and result.get("installed"):
            LOADER.stage_restart(
                slug,
                from_version=LOADER.imported_versions.get(slug) or result["version"],
                to_version=result["version"],
                reason="reinstall",
            )
        if result.get("installed") and staged is not None and _fh_permission(staged.manifest):
            # Apps with friends (§6.11): a new plugin with the permission
            # reaches no friend until an admin confirms it.
            await _fh_hook("on_plugin_new", slug)
        return result


async def _confirm_install_locked(
    staged_id: str, *, load: bool = True, enabled: bool = True
) -> dict[str, Any]:
    """:func:`confirm_install`'s body; the caller holds the lifecycle lock
    and the claim on ``staged_id``."""
    staged = _STAGED.get(staged_id)
    if staged is None:
        raise InstallError("staged_id_unknown", "unknown or expired staged_id")
    if time.time() - staged.created_at > STAGING_TTL_SEC:
        _drop_staged(staged)
        raise InstallError("staged_id_unknown", "unknown or expired staged_id")
    manifest = staged.manifest
    slug = manifest.slug

    # Step 9a — TOCTOU close: re-hash the staged tree.
    meta_file = staged.root / ".domovoi-staging.json"
    tree_now = await executors.run(
        "plugins", hash_tree_excluding, staged.root, {meta_file.name}
    )
    if tree_now != staged.tree_hash:
        _drop_staged(staged)
        raise InstallError(
            "staging_modified",
            "staged tree changed between preview and confirm — install aborted",
        )

    pip_report: dict[str, Any] | None = None
    moved_to: Path | None = None
    registry_inserted = False
    runner = PluginMigrationRunner(slug, staged.root / manifest.migrations_dir)
    # A schema that pre-exists (reinstall-after-keep, §3.5) carries user
    # data — rollback must NEVER drop it; only a brand-new schema is
    # dropped on failure (§3.2 matrix row 10). Decided per database: a
    # _test schema an earlier install left behind is not brand new.
    fresh_urls: list[str] = []

    try:
        fresh_urls = await runner.missing_schema_urls()

        # Step 9b — real pip install.
        if manifest.python_requirements:
            lock = staged.root / (manifest.lockfile or "requirements.lock")
            # Blocking for up to half an hour: off the event loop.
            pip_report = await executors.run(
                "plugins", pip_install, lock, staged.owned_dists
            )

        # Step 10 — migrations, both DBs (the runner owns fresh-install
        # both-or-neither internally).
        await _apply_migrations(runner)

        # Step 11 — move staging → installed/<slug>/.
        meta_file.unlink(missing_ok=True)
        dest = installed_root() / slug
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            raise InstallError(
                "install_dir_exists", f"{dest} already exists"
            )
        shutil.move(str(staged.root), str(dest))
        moved_to = dest
        # The tree as installed, checked at every load (PLG-5). Keyed by
        # version: an upgrade that rolls back still finds the old one's.
        tree_hash.record(
            dest.parent, slug, manifest.version,
            await executors.run("plugins", tree_hash.installed_tree_hash, dest),
        )
        # Migrations must now run from the moved dir on any later catch-up.
        runner = PluginMigrationRunner(slug, dest / manifest.migrations_dir)

        # Step 12 — registry insert (or tombstone revival for bundled).
        existing = await reg.get_plugin(slug)
        if existing is not None and existing.status == "uninstalled":
            # Revival over a tombstone. If the tombstone was a BUNDLED
            # plugin's (§3.5), we must clear bundled=True — otherwise the
            # loader's bundled-dir heal (§3.7) repoints install_dir back
            # into the repo tree and core silently runs the bundled code
            # while this manifest describes the zip/github source. A
            # zip/github install always becomes a normal non-bundled row.
            await reg.update_plugin(
                slug,
                status="ok", enabled=enabled, version=manifest.version,
                name=manifest.name, publisher=manifest.publisher,
                license=manifest.license, domovoi_api=manifest.domovoi_api,
                install_dir=str(dest), manifest=manifest.raw,
                pip_report=pip_report, install_source=staged.install_source,
                source_ref=staged.source_ref, bundled=False, last_error=None,
                # Other code than the one that ran (R7F-PLUGRUN-1).
                ran_version=None,
            )
        else:
            await reg.insert_plugin(
                slug=slug, name=manifest.name, version=manifest.version,
                publisher=manifest.publisher, license=manifest.license,
                domovoi_api=manifest.domovoi_api, enabled=enabled, bundled=False,
                install_source=staged.install_source,
                source_ref=staged.source_ref, install_dir=str(dest),
                manifest=manifest.raw, pip_report=pip_report,
            )
        registry_inserted = True

        if not (load and enabled):
            # Staged for restart: this process already imported the plugin,
            # so loading now would register the cached OLD module against
            # this manifest. Or disabled, which loads nothing either way.
            # Chat drops the unloaded plugin's tools until a load brings
            # the new ones.
            _STAGED.pop(staged_id, None)
            await _best_effort_resync()
            return {
                "installed": True, "loaded": False, "slug": slug,
                "version": manifest.version, "status": "ok",
                "enabled": enabled, "restart_required": not load,
            }

        # Step 13 — hot load + contract checks. Failure here is NOT rolled
        # back like earlier steps: status='load_error', enabled=false, files
        # + schema kept for inspection (§3.2 matrix row 13).
        try:
            await LOADER.load_plugin(
                slug=slug, install_dir=dest, manifest=manifest,
                install_source=staged.install_source,
            )
        except (ContractError, Exception) as e:
            _STAGED.pop(staged_id, None)
            return {
                "installed": True,
                "loaded": False,
                "slug": slug,
                "status": "load_error",
                "error": str(e),
                "restart_required": False,
            }

        # Step 14 — Letta/chat resync (non-fatal).
        resync_warning = None
        try:
            from domovoi.plugins_runtime.letta_resync import resync_tools

            await resync_tools()
        except Exception as e:  # noqa: BLE001 — §3.2 matrix rows 14–15
            resync_warning = f"chat tool resync failed: {e}"
            log.warning("%s", resync_warning)
        _reprime_router()

        # Step 15 (web pickup) rides the plugins_changed NOTIFY from step 12.
        _STAGED.pop(staged_id, None)
        result: dict[str, Any] = {
            "installed": True, "loaded": True, "slug": slug,
            "version": manifest.version, "status": "ok",
            "restart_required": False,
        }
        if resync_warning:
            result["warning"] = resync_warning
        return result

    except InstallError:
        await _rollback(
            staged, pip_report, fresh_urls, moved_to,
            registry_inserted, runner,
        )
        raise
    except Exception as e:
        await _rollback(
            staged, pip_report, fresh_urls, moved_to,
            registry_inserted, runner,
        )
        raise InstallError("install_failed", f"install failed: {e}") from e


async def _apply_migrations(runner: PluginMigrationRunner) -> None:
    """``runner.apply_all()`` with the runner's refusals and failures
    raised as InstallError, so every admin endpoint answers a 422 naming
    the file and the reason instead of an unhandled 500."""
    try:
        await runner.apply_all()
    except MigrationChecksumError as e:
        raise InstallError("migration_drift", str(e)) from e
    except SqlLintError as e:
        raise InstallError("migration_lint", str(e)) from e
    except MigrationError as e:
        raise InstallError("migration_failed", str(e)) from e


def hash_tree_excluding(root: Path, exclude_names: set[str]) -> str:
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.name in exclude_names:
            continue
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            h.update(f"D:{rel}\n".encode())
        else:
            h.update(f"F:{rel}:{path.stat().st_size}\n".encode())
            _hash_file_into(h, path)
    return h.hexdigest()


async def _rollback(
    staged: StagedInstall,
    pip_report: dict[str, Any] | None,
    fresh_urls: list[str],
    moved_to: Path | None,
    registry_inserted: bool,
    runner: PluginMigrationRunner,
) -> None:
    """§3.2 failure matrix, rows 9–12 (later rows don't roll back). The
    schema is dropped only on the databases where it was BRAND NEW this
    install (``fresh_urls``) — a kept schema from an earlier uninstall
    (§3.5 reinstall-after-keep) carries user data and survives."""
    slug = staged.manifest.slug
    if registry_inserted:
        try:
            await reg.delete_plugin(slug)
        except Exception:  # pragma: no cover
            log.exception("rollback: registry delete failed")
    if moved_to is not None:
        shutil.rmtree(moved_to, ignore_errors=True)
    if fresh_urls:
        try:
            await runner.drop_schema(only=fresh_urls)
        except Exception:  # pragma: no cover
            log.exception("rollback: schema drop failed")
    if pip_report:
        await executors.run(
            "plugins", pip_uninstall,
            [d["name"] for d in pip_report.get("newly_installed", [])],
        )
    _drop_staged(staged)


def _drop_staged(staged: StagedInstall) -> None:
    _STAGED.pop(staged.staged_id, None)
    shutil.rmtree(staged.root, ignore_errors=True)


# ─── apps with friends: the plugin mail service's lifecycle calls ──────────


def _fh_permission(manifest: Any) -> bool:
    perms = manifest.get("permissions") if isinstance(manifest, dict) else getattr(manifest, "permissions", None)
    return bool((perms or {}).get("friend_houses"))


async def _fh_hook(name: str, slug: str) -> None:
    """Tell Friend Houses' plugin mail service (design §6.9, §6.11). Never
    fails the lifecycle step."""
    try:
        from domovoi.friend_houses import plugin_mail

        await getattr(plugin_mail, name)(slug)
    except Exception as e:  # noqa: BLE001
        log.warning("plugin %s: apps with friends wasn't told (%s): %s", slug, name, e)


async def _fh_hook_upgrade(slug: str, old_manifest: Any, new_manifest: Any) -> None:
    """An upgrade calls neither disable nor uninstall, so it tells the
    service itself: the permission dropped is a closure (L12), gained is a
    re-confirm, kept ends handler and restart pauses (L11)."""
    had, has = _fh_permission(old_manifest), _fh_permission(new_manifest)
    if had and not has:
        await _fh_hook("on_plugin_off", slug)
    elif has and not had:
        await _fh_hook("on_plugin_new", slug)
    elif has:
        await _fh_hook("on_plugin_upgraded", slug)


# ─── enable / disable (§3.4) ────────────────────────────────────────────────

async def _revive_bundled(row: Any) -> Any:
    """The Plugins page's "reinstall" on a tombstone of a slug this
    checkout bundles: the row becomes the bundled copy again (status ok,
    the checkout's dir and manifest). None when the checkout doesn't
    bundle the slug.

    Its schema, if the uninstall kept it, carries on, so the same check as
    the boot takeover runs first: every applied migration must be a bundled
    file with the same checksum. A schema from a newer zip (a migration the
    bundled copy doesn't have) or a different chain keeps the tombstone and
    answers ``bundled_incompatible``: loading older code on a newer schema,
    or a catch-up that refuses the load, would leave the plugin broken.
    Migrations run before the row changes. When this process already
    imported the slug's code (a zip copy, say), the load waits for a
    restart, like :func:`confirm_install`."""
    slug = row.slug
    if not _ships_bundled(slug):
        return None
    home = (_loader.bundled_root() / slug).resolve()
    manifest = parse_manifest((home / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    errors = validate_plugin_dir(home, manifest)
    if errors or manifest.slug != slug:
        raise InstallError(
            "bundled_invalid",
            f"the bundled copy of {slug!r} can't be installed: "
            + ("; ".join(errors) or f"its manifest names {manifest.slug!r}"),
        )
    migrations_dir = home / manifest.migrations_dir
    problem = await _loader.bundled_migrations_problem(slug, migrations_dir)
    if problem:
        raise InstallError(
            "bundled_incompatible",
            f"the bundled {manifest.name} {manifest.version} can't take over the "
            f"data {row.name} {row.version} left: {problem}. Install "
            f"{row.name} {row.version} or newer from its zip instead",
            details={"slug": slug},
        )
    await _apply_migrations(PluginMigrationRunner(slug, migrations_dir))
    await reg.update_plugin(
        slug, status="ok", last_error=None, bundled=True,
        install_source="bundled", source_ref=None, install_dir=str(home),
        name=manifest.name, version=manifest.version,
        domovoi_api=manifest.domovoi_api, publisher=manifest.publisher,
        license=manifest.license, manifest=manifest.raw,
        ran_version=None,  # the bundled copy's code hasn't run (R7F-PLUGRUN-1)
    )
    log.info("plugin %s: reinstalled the bundled %s", slug, manifest.version)
    if code_imported(slug):
        # import_module would hand back the cached module (a zip copy's,
        # say) under the bundled manifest: load at the restart instead.
        LOADER.stage_restart(
            slug,
            from_version=LOADER.imported_versions.get(slug) or row.version,
            to_version=manifest.version,
            reason="reinstall",
        )
    if _fh_permission(manifest):
        # Like a fresh install: no friend is allowed until an admin says so.
        await _fh_hook("on_plugin_new", slug)
    return await reg.get_plugin(slug)


async def enable_plugin(slug: str) -> dict[str, Any]:
    row = await reg.get_plugin(slug)
    if row is not None and row.status == "uninstalled":
        row = await _revive_bundled(row)
    if row is None or row.status == "uninstalled":
        raise InstallError("not_installed", f"plugin {slug!r} is not installed")
    install_dir = Path(row.install_dir)
    manifest = parse_manifest(
        (install_dir / "domovoi-plugin.toml").read_text(encoding="utf-8")
    )
    # The folder is checked before its migrations run, not only before its
    # code is imported (PLG-5): files changed while it was disabled never
    # reach the database.
    problem = await LOADER.install_tree_problem(
        slug, install_dir, manifest, version=row.version,
        install_source=row.install_source,
    )
    if problem:
        LOADER.load_failures[slug] = problem
        await reg.update_plugin(slug, status="load_error", last_error=problem, enabled=False)
        return {"enabled": False, "slug": slug, "status": "load_error", "error": problem}
    # Migration catch-up on BOTH DBs (a newer version may have been copied
    # in while disabled), then load + contract checks + resync.
    runner = PluginMigrationRunner(slug, install_dir / manifest.migrations_dir)
    await _apply_migrations(runner)
    await reg.set_enabled(slug, True)
    if slug in LOADER.pending_restart:
        # Upgraded after this process imported the old code: the new
        # version loads at the restart the upgrade is waiting for.
        return {"enabled": True, "slug": slug, "restart_required": True}
    try:
        await LOADER.load_plugin(
            slug=slug, install_dir=install_dir, manifest=manifest,
            tree_checked=True,
        )
    except Exception as e:
        return {"enabled": False, "slug": slug, "status": "load_error", "error": str(e)}
    await _best_effort_resync()
    if _fh_permission(manifest):
        await _fh_hook("on_plugin_on", slug)
    return {"enabled": True, "slug": slug}


async def disable_plugin(slug: str) -> dict[str, Any]:
    """Disable ``slug``, under the lifecycle lock (the closure of its apps
    with friends must not race an install or an upgrade, §6.9)."""
    async with lifecycle_lock():
        row = await reg.get_plugin(slug)
        if row is None:
            raise InstallError("not_installed", f"plugin {slug!r} is not installed")
        await LOADER.unload_plugin(slug)
        await reg.set_enabled(slug, False)
        if _fh_permission(row.manifest):
            await _fh_hook("on_plugin_off", slug)
        await _best_effort_resync()
        return {"enabled": False, "slug": slug}


async def _best_effort_resync() -> None:
    try:
        from domovoi.plugins_runtime.letta_resync import resync_tools

        await resync_tools()
    except Exception as e:  # noqa: BLE001 — non-fatal by design
        log.warning("chat tool resync failed: %s", e)
    _reprime_router()


def _reprime_router() -> None:
    """The voice router's tool list may just have changed: have Ollama read
    the new one now, in the background, instead of during the next routed
    question (domovoi/llm_warmup.py). Never fails the lifecycle call."""
    try:
        from domovoi.llm_warmup import schedule_warm_up

        schedule_warm_up("plugin tools changed")
    except Exception as e:  # noqa: BLE001 — a warm-up is a nicety
        log.debug("router re-prime not scheduled: %s", e)


# ─── uninstall keep / purge (§3.5) ──────────────────────────────────────────

async def _forget_docker_decisions(slug: str) -> None:
    from domovoi import docker_names

    try:
        await docker_names.forget_owner(docker_names.plugin_owner(slug))
    except Exception as e:  # noqa: BLE001 — never blocks the uninstall
        log.warning("uninstall %s: its Docker name decisions weren't cleared: %s", slug, e)


async def uninstall_plugin(
    slug: str, *, data: str = "keep", cleanup: str = "run",
) -> dict[str, Any]:
    """Uninstall ``slug``, under the lifecycle lock, so its pip uninstall
    never runs beside another plugin's install (REV-13).

    ``cleanup`` (SDK 1.22): ``"run"`` (default) runs the plugin's uninstall
    hook when it has one; ``"skip"`` removes it without running it (the
    admin's choice in the uninstall dialog), reported as skipped."""
    if data not in ("keep", "purge"):
        raise InstallError("bad_request", "data must be 'keep' or 'purge'")
    if cleanup not in ("run", "skip"):
        raise InstallError("bad_request", "cleanup must be 'run' or 'skip'")
    async with lifecycle_lock():
        return await _uninstall_plugin_locked(slug, data=data, cleanup=cleanup)


async def _uninstall_plugin_locked(
    slug: str, *, data: str, cleanup: str = "run",
) -> dict[str, Any]:
    row = await reg.get_plugin(slug)
    if row is None:
        raise InstallError("not_installed", f"plugin {slug!r} is not installed")

    # 0. The plugin's own cleanup (SDK 1.22, ctx.on_uninstall): stop and
    #    remove what it runs outside the core, its containers say, while it
    #    is still loaded (enabled) or from a cleanup-only load (disabled),
    #    before its files and schema go. A failure is reported, never
    #    raised: a broken plugin must not block its own removal. A plugin
    #    without the hook skips this entirely.
    #    Not for a tombstone (status uninstalled: its cleanup ran at its
    #    uninstall, and its code is not live), and refused while an upgrade
    #    or a reinstall waits for a restart: the cached code is what this
    #    process imported before, which may not have the hook the new
    #    manifest promises, and the copy now on disk has never run (its
    #    ran_version is cleared), so its cleanup would only be skipped.
    declared = row.status != "uninstalled" and _declares_uninstall_hook(row.manifest)
    lp = LOADER.loaded.get(slug)
    has_hook = declared or bool(lp and lp.context.uninstall_callbacks)
    if cleanup == "skip":
        # The admin chose to remove it without running its cleanup: none of
        # its code runs for the hook (the unload below is a plain disable).
        result: UninstallCleanup | None = (
            UninstallCleanup(error=_SKIPPED_BY_ADMIN, skipped=True) if has_hook else None
        )
        if result is not None:
            log.warning("uninstall %s: cleanup skipped at the admin's choice", slug)
        return await _uninstall_after_cleanup(slug, row, data, result)
    if declared and slug in LOADER.pending_restart:
        step = (
            "it was installed again and that copy loads at the restart"
            if LOADER.pending_restart[slug].get("reason") == "reinstall"
            else "it was upgraded and its new code loads at the restart"
        )
        raise InstallError(
            "restart_required",
            f"Restart Domovoi first to run {_plugin_display_name(row)}'s cleanup: {step}",
            status=409,
        )
    try:
        cleanup_result = await LOADER.uninstall_cleanup(
            slug, data,
            declared=declared,
            install_dir=Path(row.install_dir),
            load_error=getattr(row, "last_error", None) if row.status == "load_error" else None,
            has_run=_has_run(row),
            ran_version=getattr(row, "ran_version", None),
            install_source=getattr(row, "install_source", None),
        )
    except Exception as e:  # noqa: BLE001 — a broken cleanup never blocks removal
        log.warning("uninstall %s: cleanup failed unexpectedly: %s", slug, e, exc_info=True)
        cleanup_result = UninstallCleanup(error=f"it failed unexpectedly: {_plain_reason(e)}")
    return await _uninstall_after_cleanup(slug, row, data, cleanup_result)


async def _uninstall_after_cleanup(
    slug: str, row: Any, data: str, cleanup: UninstallCleanup | None,
) -> dict[str, Any]:
    """Everything after the plugin's own cleanup (step 0)."""
    # 1. Full disable teardown. A staged upgrade has nothing left to finish.
    await LOADER.unload_plugin(slug)
    LOADER.pending_restart.pop(slug, None)
    if _fh_permission(row.manifest):
        await _fh_hook("on_plugin_off", slug)  # one closure for its apps with friends

    manifest = row.manifest or {}
    if isinstance(manifest.get("isolated"), dict):
        # Its decode-only container and image are the core's: they go too.
        from domovoi.plugins_runtime import isolated

        await isolated.forget(slug)
    migrations_dir = (manifest.get("assets") or {}).get("migrations_dir", "migrations")
    runner = PluginMigrationRunner(slug, Path(row.install_dir) / migrations_dir)

    # 2. Data policy.
    if data == "purge":
        await runner.drop_schema()
        shutil.rmtree(data_root() / slug, ignore_errors=True)
        # What it adopted (SDK 1.27, ctx.adopt_legacy) went with its data:
        # a reinstall decides afresh. Kept data keeps the decisions, so a
        # reinstall finds its volumes under the same names.
        await _forget_docker_decisions(slug)

    # 3. pip refcount: uninstall this plugin's pinned dists only when no
    #    other non-uninstalled plugin declares the same distribution and the
    #    dist was newly installed by THIS plugin (pip_report, §3.2 step 9).
    newly = {
        d["name"].lower()
        for d in (row.pip_report or {}).get("newly_installed", [])
    }
    if newly:
        others: set[str] = set()
        for other in await reg.list_plugins():
            if other.slug == slug or other.status == "uninstalled":
                continue
            for req in ((other.manifest.get("requirements") or {}).get("python") or []):
                others.add(req.split("==")[0].split("[")[0].lower())
        await executors.run("plugins", pip_uninstall, sorted(newly - others))

    # 4/5. Bundled → tombstone (never delete dir or row); else remove the
    #      row, and the files only when the installer put them there
    #      (installed/<slug>). A dev registration is the developer's
    #      working copy, a dir under plugins/ belongs to git, and anything
    #      else a row names is not ours to delete either.
    if row.bundled:
        await reg.tombstone_plugin(slug)
    elif row.install_source in ("zip", "github", "git") and _ships_bundled(slug):
        # A zip or GitHub install of a slug Domovoi also bundles: its files
        # go, but the row stays as a tombstone. Deleting it would let the
        # next boot register the bundled copy, undoing this uninstall.
        if _owns_install_dir(row):
            shutil.rmtree(Path(row.install_dir), ignore_errors=True)
        await reg.tombstone_plugin(slug)
    else:
        if _owns_install_dir(row):
            shutil.rmtree(Path(row.install_dir), ignore_errors=True)
        elif _in_checkout(Path(row.install_dir)):
            log.warning(
                "uninstall %s: %s is in the Domovoi checkout — row removed, "
                "files left for git", slug, row.install_dir,
            )
        else:
            log.warning(
                "uninstall %s: %s was not created by the installer (%s) — "
                "row removed, files left in place", slug, row.install_dir,
                "registered in place with `domovoi plugin dev`"
                if row.install_source == "dev"
                else "outside the installed-plugins directory",
            )
        await reg.delete_plugin(slug)
    if not row.bundled:
        tree_hash.forget(installed_root(), slug)   # its install-time hash (PLG-5)

    await _best_effort_resync()
    out: dict[str, Any] = {
        "uninstalled": True, "slug": slug, "data": data, "bundled": row.bundled,
    }
    if cleanup is not None:
        # Only for a plugin with the hook: one without answers as before.
        out["cleanup"] = {
            "ok": cleanup.ok, "error": cleanup.error, "skipped": cleanup.skipped,
        }
        if cleanup.skipped:
            out["warning"] = (
                f"{_plugin_display_name(row)}'s cleanup was skipped because "
                f"{cleanup.error}; its server may still be running"
            )
        elif not cleanup.ok:
            out["warning"] = (
                f"{_plugin_display_name(row)}'s cleanup failed: {cleanup.error}; "
                f"its server may still be running"
            )
    return out


#: The skip reason when the admin removes a plugin without its cleanup.
_SKIPPED_BY_ADMIN = "you chose to remove it without running its cleanup"


def _has_run(row: Any) -> bool:
    """Whether this version of the plugin's code has loaded on this house
    before (V091 ``ran_version``): the uninstall hook's cleanup-only load is
    never the first time its code runs. The row only, never this process's
    memory: the dashboard's dialog reads the same row, so what it says
    (cleanup runs, or not, and whether "skip" is offered) is what the core
    does (R7F-PLUGRUN-2). A record that failed to write reads as "never
    ran", the side that runs nothing."""
    version = getattr(row, "version", None)
    return bool(version) and getattr(row, "ran_version", None) == version


def _declares_uninstall_hook(manifest: dict[str, Any] | None) -> bool:
    """The stored manifest's ``[uninstall] hook = true`` (SDK 1.22)."""
    notes = uninstall_notes(manifest)
    return bool(notes and notes["hook"])


def _plugin_display_name(row: Any) -> str:
    name = getattr(row, "name", None)
    if not isinstance(name, str) or not name.strip():
        name = ((getattr(row, "manifest", None) or {}).get("plugin") or {}).get("name")
    return name if isinstance(name, str) and name.strip() else row.slug


# ─── upgrade (§3.6) ─────────────────────────────────────────────────────────

async def confirm_upgrade(staged_id: str) -> dict[str, Any]:
    """Confirm a staged UPGRADE: teardown old → move old dir to .previous →
    run the normal confirm pipeline → best-effort restore on failure.

    When this process has already imported the plugin (the usual case: it
    was running), the new code is NOT hot-loaded — ``import_module`` would
    return the cached old module, so ``register()`` would run the old code
    against the new manifest, and a new worker or handler would then fail
    the contract check and leave the plugin disabled. The upgrade is staged
    for restart instead: migrations applied, files swapped, row written,
    ``restart_required: true`` in the answer and a
    ``LOADER.pending_restart`` marker that ``/v1/admin/version`` and
    ``/v1/plugins`` report until the Domovoi services restart.

    Claims ``staged_id`` and holds the lifecycle lock for the whole swap,
    like :func:`confirm_install` (REV-13)."""
    async with _confirming(staged_id):
        return await _confirm_upgrade_locked(staged_id)


async def _confirm_upgrade_locked(staged_id: str) -> dict[str, Any]:
    staged = _STAGED.get(staged_id)
    if staged is None:
        raise InstallError("staged_id_unknown", "unknown or expired staged_id")
    if time.time() - staged.created_at > STAGING_TTL_SEC:
        # Before anything is torn down (PLG-5 staging expiry).
        _drop_staged(staged)
        raise InstallError("staged_id_unknown", "unknown or expired staged_id")
    slug = staged.upgrade_of
    if not slug:
        raise InstallError("bad_request", "staged id is not an upgrade")
    row = await reg.get_plugin(slug)
    if row is None:
        raise InstallError("upgrade_missing", f"plugin {slug!r} is not installed")

    old_dir = Path(row.install_dir)
    if row.bundled or _in_checkout(old_dir):
        # Checked again here, before anything is torn down: the upgrade
        # below MOVES the old dir and deletes it on success, and for a
        # bundled plugin that dir is <repo>/plugins/<slug>.
        _drop_staged(staged)
        raise _bundled_refusal(slug)
    if not _owns_install_dir(row):
        # Same move-then-delete, so the same rule as uninstall: a dev
        # registration (or any dir the installer did not create) is never
        # moved into .previous and deleted.
        _drop_staged(staged)
        raise _dev_registration_refusal(slug, row.install_dir)
    prev_dir = previous_root() / f"{slug}-{row.version}"
    prev_dir.parent.mkdir(parents=True, exist_ok=True)
    manifest = staged.manifest
    mig_runner = PluginMigrationRunner(
        slug, staged.root / manifest.migrations_dir
    )
    ledger_before = await _ledger_versions(mig_runner)
    # Read now: a failed confirm deletes the staged tree.
    staged_files = {
        mf.version: mf.filename
        for mf in discover_migrations(staged.root / manifest.migrations_dir)
    }
    stage_for_restart = code_imported(slug) or slug in LOADER.pending_restart

    await LOADER.unload_plugin(slug)
    old_row = row
    if old_dir.is_dir():
        if prev_dir.exists():
            shutil.rmtree(prev_dir, ignore_errors=True)
        shutil.move(str(old_dir), str(prev_dir))
    # The registry row must vanish so confirm_install's insert works; we
    # restore it on failure below.
    await reg.delete_plugin(slug)

    try:
        # A disabled plugin stays disabled: the upgrade swaps its files and
        # schema, it doesn't switch it on.
        result = await _confirm_install_locked(
            staged_id, load=not stage_for_restart, enabled=old_row.enabled
        )
        shutil.rmtree(prev_dir, ignore_errors=True)
        tree_hash.keep_only(installed_root(), slug, manifest.version)
        if stage_for_restart:
            LOADER.stage_restart(
                slug, from_version=old_row.version, to_version=manifest.version
            )
        result["upgraded_from"] = old_row.version
        await _fh_hook_upgrade(slug, old_row.manifest, manifest)
        return result
    except BaseException as e:
        # Roll back: previous dir returns, old row returns, old version
        # re-enables. Migrations that already applied STAY applied — say
        # which, per database, in the log and in the error the dashboard
        # shows (§3.6, DB rule 5).
        kept = _kept_migrations(
            ledger_before, await _ledger_versions(mig_runner), staged_files
        )
        for db, files in kept.items():
            log.error(
                "upgrade of %s failed AFTER %s applied on %s — they stay "
                "applied; the previous version must be one-version backward "
                "compatible (design §6.2 rule 5)",
                slug, ", ".join(files), db,
            )
        if prev_dir.is_dir() and not old_dir.exists():
            old_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(prev_dir), str(old_dir))
        try:
            await reg.insert_plugin(
                slug=slug, name=old_row.name, version=old_row.version,
                publisher=old_row.publisher, license=old_row.license,
                domovoi_api=old_row.domovoi_api, enabled=old_row.enabled,
                bundled=old_row.bundled, install_source=old_row.install_source,
                source_ref=old_row.source_ref, install_dir=old_row.install_dir,
                manifest=old_row.manifest, pip_report=old_row.pip_report,
            )
            # The version put back is the one that ran: keep its record, so
            # the uninstall dialog and the core agree (R7F-PLUGRUN-2).
            if getattr(old_row, "ran_version", None):
                await reg.update_plugin(slug, ran_version=old_row.ran_version)
            # Not while an earlier upgrade waits for its restart: the cached
            # module is older still than the version just put back.
            if old_row.enabled and slug not in LOADER.pending_restart:
                old_manifest = parse_manifest(
                    (old_dir / "domovoi-plugin.toml").read_text(encoding="utf-8")
                )
                await LOADER.load_plugin(
                    slug=slug, install_dir=old_dir, manifest=old_manifest,
                    registry_version=old_row.version,
                    install_source=old_row.install_source,
                )
        except Exception:  # pragma: no cover — double fault
            log.exception("upgrade rollback of %s failed", slug)
        if isinstance(e, InstallError):
            if kept:
                e.details["migrations_kept"] = kept
            raise
        raise InstallError(
            "upgrade_failed", f"upgrade failed: {e}",
            {"migrations_kept": kept} if kept else None,
        ) from e


async def _ledger_versions(runner: PluginMigrationRunner) -> dict[str, int]:
    """Highest applied migration per target database, for naming what a
    failed upgrade left applied. A database that can't be read is left out:
    the upgrade itself reports it (an unreachable ``_test`` twin fails the
    confirm with a 422 and a clean rollback, not here with a 500)."""
    out: dict[str, int] = {}
    for url in runner.database_urls:
        try:
            out[url] = await runner.ledger_max_version(url)
        except Exception as e:  # noqa: BLE001 — best effort, for the report
            log.warning("could not read %s's migration ledger: %s", runner.slug, e)
    return out


def _kept_migrations(
    before: dict[str, int], after: dict[str, int], files: dict[int, str]
) -> dict[str, list[str]]:
    """``{database name: [migration file, ...]}`` for what a failed upgrade
    applied and left applied — its migrations never roll back, and the
    previous version comes back to run against them."""
    kept: dict[str, list[str]] = {}
    for url, now in after.items():
        was = before.get(url)
        if was is None or now <= was:
            continue
        db = url.rsplit("/", 1)[-1].split("?", 1)[0]
        kept[db] = [files.get(v, f"V{v:03d}") for v in range(was + 1, now + 1)]
    return kept


# ─── the admin HTTP surface (§3.2/§7.3 gated list) ──────────────────────────

plugins_admin_router = APIRouter(tags=["plugins-admin"], route_class=SignInBeforeBodyRoute)


def _install_error_response(e: InstallError) -> HTTPException:
    # Log the rejection reason at the source — the access log's bare 422
    # says nothing, and operators read consoles before dashboards.
    log.warning("plugin install rejected: %s — %s", e.code, e)
    return HTTPException(
        status_code=getattr(e, "status", 422),
        detail={"error": {"code": e.code, "message": str(e), "details": e.details}},
    )


# ─── the container guard: the freeze, and "being worked on" ─────────────────
#
# While the guard has an open tamper incident, installs, upgrades and
# enables refuse with 423 naming it (domovoi/container_guard/freeze.py);
# disable and uninstall stay available. Every lifecycle step holds the
# plugin's containers (holds.py) while it runs and for a settle time after,
# because the plugin's own watchdog creates or recreates them in the
# minutes that follow: that is never an incident.

_LIFECYCLE_SETTLE_SEC = 300.0


def _holding_plugin(slug: str | None, what: str):
    from domovoi.container_guard import holds

    if not slug:
        return contextlib.nullcontext()
    return holds.holding(
        f"plugin:{slug}", f"the {slug} plugin is being {what}",
        settle_sec=_LIFECYCLE_SETTLE_SEC,
    )


async def _require_unfrozen(operation: str) -> None:
    from domovoi.container_guard import freeze

    await freeze.require_unfrozen(operation)


async def _read_install_body(
    request: Request,
) -> tuple[bytes | None, str | None, str | None, bool]:
    """(zip bytes, source_ref, github_url, force) from either a multipart
    form (file field ``file``) or a JSON body ({github_url, force}).
    Content-type sniffing avoids FastAPI's exclusive body-model binding."""
    content_type = (request.headers.get("content-type") or "").lower()
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("file")
        if upload is None or isinstance(upload, str):
            raise InstallError(
                "bad_request", "multipart form must carry a zip in field 'file'"
            )
        return await upload.read(), upload.filename, None, bool(form.get("force"))
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body or {}
    if not isinstance(body, dict):
        body = {}
    url = body.get("source_url") or body.get("github_url")
    return None, None, url, bool(body.get("force"))


GITHUB_LINK_SENTENCE = (
    "That is a GitHub link Domovoi can't read: use the GitHub link "
    "https://github.com/<owner>/<repo>, with @<tag> for a version."
)


def _route_link(url: Any) -> tuple[str, str]:
    """Where a plugin link goes: ``("github", canonical link)`` for any
    spelling of a github.com repo (capitals, ``:443``, a full-width name,
    ``.git``), which takes the codeload path with its repository pin and
    release checksums; ``("git", link)`` for any other host, fetched by
    :mod:`domovoi.plugins_runtime.git_source`. A github.com link that
    can't be put in the GitHub form is refused, never sent through git."""
    from domovoi.plugins_runtime import git_source

    if isinstance(url, str) and _GITHUB_URL_RE.match(url.strip()):
        return "github", url.strip()
    try:
        src = git_source.parse_source(url)
    except git_source.GitSourceError as e:
        raise InstallError(e.code, str(e), status=e.status) from None
    if src.host in ("github.com", "www.github.com"):
        canonical = "https://github.com" + src.path + (f"@{src.ref}" if src.ref else "")
        if src.port != 443 or not _GITHUB_URL_RE.match(canonical):
            raise InstallError("github_url_invalid", GITHUB_LINK_SENTENCE)
        return "github", canonical
    return "git", url


def _is_github_link(url: Any) -> bool:
    """Whether a link takes the GitHub path (see :func:`_route_link`)."""
    try:
        return _route_link(url)[0] == "github"
    except InstallError:
        return False


_GITHUB_SOURCE_PREVIEW = {
    "kind": "github", "host": "github.com", "label_kind": "known", "label": "From GitHub",
}


async def _fetch_git_source(url: str) -> Any:
    """A plugin link on any git host, fetched by the hardened git wrapper:
    its refusals in the installer's usual envelope."""
    from domovoi.plugins_runtime import git_source

    try:
        return await git_source.fetch(url)
    except git_source.GitSourceError as e:
        raise InstallError(e.code, str(e), status=e.status) from None


@plugins_admin_router.post(
    "/v1/plugins/install", dependencies=[Depends(require_admin)]
)
async def api_install(request: Request) -> dict:
    """Phase A — stage & validate a zip upload (multipart field ``file``)
    or a GitHub URL (JSON body ``{"github_url": ...}``). 423 while the
    container guard's freeze is on."""
    await _require_unfrozen("plugin_install")
    try:
        data, source_ref, github_url, _force = await _read_install_body(request)
        if data is not None:
            staged = await stage_zip(data, source_ref=source_ref)
        else:
            if not github_url:
                raise InstallError(
                    "bad_request",
                    "send a multipart zip in field 'file' or JSON "
                    "{'source_url': ...}",
                )
            kind, github_url = _route_link(github_url)
            if kind == "github":
                data, source_ref = await download_github_zip(github_url)
                staged = await stage_zip(
                    data, source_ref=source_ref, install_source="github"
                )
                await _stage_repo_pin(staged, staged.manifest.slug, source_ref, upgrade=False)
                staged.preview["source"] = dict(_GITHUB_SOURCE_PREVIEW)
            else:
                fetched = await _fetch_git_source(github_url)
                staged = await stage_zip(
                    fetched.data, source_ref=fetched.source_ref, install_source="git"
                )
                staged.preview["source"] = fetched.preview()
    except InstallError as e:
        raise _install_error_response(e)
    return {"staged_id": staged.staged_id, "preview": staged.preview}


async def _stage_repo_pin(
    staged: StagedInstall, slug: str, source_ref: str | None, *, upgrade: bool
) -> None:
    """M6: read a GitHub plugin's repository ids at staging, to pin when
    the install is confirmed (update_check.stage_pin). A refusal drops the
    staging."""
    from domovoi.plugins_runtime import update_check

    try:
        await update_check.stage_pin(staged.staged_id, slug, source_ref, upgrade=upgrade)
    except InstallError:
        _STAGED.pop(staged.staged_id, None)
        if getattr(staged, "root", None) is not None:
            _drop_staged(staged)
        raise


@plugins_admin_router.post(
    "/v1/plugins/install/{staged_id}/confirm",
    dependencies=[Depends(require_admin)],
)
async def api_confirm(staged_id: str) -> dict:
    staged = _STAGED.get(staged_id)
    upgrade = staged is not None and bool(staged.upgrade_of)
    await _require_unfrozen("plugin_upgrade" if upgrade else "plugin_install")
    slug = staged.manifest.slug if staged is not None else None
    try:
        with _holding_plugin(slug, "upgraded" if upgrade else "installed"):
            if upgrade:
                out = await confirm_upgrade(staged_id)
            else:
                out = await confirm_install(staged_id)
    except InstallError as e:
        raise _install_error_response(e)
    if slug is not None:
        # M6: the repository ids read at staging become the plugin's pin.
        from domovoi.plugins_runtime import update_check

        await update_check.record_install_pin(staged_id, slug)
    return out


@plugins_admin_router.post(
    "/v1/plugins/{slug}/enable", dependencies=[Depends(require_admin)]
)
async def api_enable(slug: str) -> dict:
    await _require_unfrozen("plugin_enable")
    try:
        with _holding_plugin(slug, "enabled"):
            return await enable_plugin(slug)
    except InstallError as e:
        raise _install_error_response(e)


@plugins_admin_router.post(
    "/v1/plugins/{slug}/disable", dependencies=[Depends(require_admin)]
)
async def api_disable(slug: str) -> dict:
    try:
        with _holding_plugin(slug, "disabled"):
            return await disable_plugin(slug)
    except InstallError as e:
        raise _install_error_response(e)


@plugins_admin_router.post(
    "/v1/plugins/{slug}/uninstall", dependencies=[Depends(require_admin)]
)
async def api_uninstall(slug: str, body: dict | None = None) -> dict:
    try:
        with _holding_plugin(slug, "uninstalled"):
            return await uninstall_plugin(
                slug,
                data=(body or {}).get("data", "keep"),
                cleanup=(body or {}).get("cleanup", "run"),
            )
    except InstallError as e:
        raise _install_error_response(e)


@plugins_admin_router.post(
    "/v1/plugins/{slug}/upgrade", dependencies=[Depends(require_admin)]
)
async def api_upgrade(request: Request, slug: str) -> dict:
    """Stage an upgrade (same two-phase flow: returns staged_id + preview;
    confirm via the shared confirm endpoint). A dev-mode plugin refuses
    (just restart), and so does a bundled one: it updates with the core.
    423 while the container guard's freeze is on."""
    await _require_unfrozen("plugin_upgrade")
    try:
        row = await reg.get_plugin(slug)
        if row is None:
            raise InstallError("not_installed", f"plugin {slug!r} is not installed")
        if row.install_source == "dev":
            raise InstallError(
                "dev_mode", "dev-mode plugins refuse upgrade — just restart"
            )
        if row.bundled:
            raise _bundled_refusal(slug)
        data, source_ref, github_url, force = await _read_install_body(request)
        install_source = "zip"
        download: dict[str, Any] | None = None
        source_preview: dict[str, Any] | None = None
        if data is None and github_url:
            kind, github_url = _route_link(github_url)
            if kind == "git" and row.install_source == "github":
                # The GitHub plugin's repository pin and checksums would be
                # left behind by a quiet switch of source (review 2026-12-09).
                raise InstallError(
                    "source_change",
                    "This plugin was installed from GitHub. To install it from "
                    "another host, uninstall it (keep its data) and install it "
                    "from the new link.")
        if data is None and github_url and kind == "git":
            fetched = await _fetch_git_source(github_url)
            data, source_ref, install_source = fetched.data, fetched.source_ref, "git"
            source_preview = fetched.preview()
        if data is None:
            if not github_url:
                raise InstallError(
                    "bad_request",
                    "send a multipart zip in field 'file' or JSON "
                    "{'source_url': ...}",
                )
            if await _wants_release_asset(request):
                # An update from the Plugins page: the release's own zip,
                # checked against its SHA256SUMS; the tag's source archive
                # only when the release doesn't attach both. A mismatch
                # stops here (update_check.download_release_asset).
                from domovoi.plugins_runtime import update_check

                try:
                    data, source_ref, download = await update_check.download_release_asset(
                        github_url, slug)
                except update_check.NoReleaseAsset as e:
                    download = {"from": "source", "reason": str(e)}
            if data is None:
                data, source_ref = await download_github_zip(github_url)
            install_source = "github"
        staged = await stage_zip(
            data, source_ref=source_ref, upgrade_of=slug, force_downgrade=force,
            install_source=install_source,
        )
        if install_source == "github":
            await _stage_repo_pin(staged, slug, source_ref, upgrade=True)
            source_preview = dict(_GITHUB_SOURCE_PREVIEW)
        if source_preview is not None:
            staged.preview["source"] = source_preview
    except InstallError as e:
        raise _install_error_response(e)
    out: dict[str, Any] = {"staged_id": staged.staged_id, "preview": staged.preview}
    if download is not None:
        out["download"] = download
    return out


async def _wants_release_asset(request: Request) -> bool:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - a multipart upload has no JSON body
        return False
    return isinstance(body, dict) and body.get("release_asset") is True
