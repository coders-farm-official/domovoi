"""The installed plugin tree's hash: recorded at confirm, checked at load
(PLG-5).

The install pipeline hashes the staged tree at preview and again at
confirm, so what the admin approved is what gets installed. This carries
that promise past the install: the confirm records a hash of the plugin's
folder under ``installed/<slug>``, and every load (boot, enable, the
uninstall hook's cleanup-only load) hashes the folder again before any of
its code is imported or its migrations run. A folder whose files changed
since the confirm is not loaded: the plugin's status is ``load_error``
with the reason.

What it covers: the plugins the installer put in ``installed/`` (zip and
GitHub installs). Bundled plugins are git's files under the checkout and
change with every pull; a dev registration (``domovoi plugin dev``) is the
developer's working copy. Neither is checked.

What the hash reads: every file, folder and symlink under the plugin
folder by relative path, file contents included, without following
symlinks; ``__pycache__`` folders are left out, because Python writes them
there at the first import.

The record lives outside the plugin folder, one small JSON file per
plugin in ``.tree-hashes/`` beside ``installed/`` (in a house,
``~/.domovoi/plugins/.tree-hashes/<slug>.json``), keyed by version so an
upgrade that rolls back finds the previous version's hash still there.
The record is looked up by the registry row's version, never the one in
the folder's own manifest. A plugin installed before this record existed
has no record file: its first core load records the folder as it is then
(logged), and later loads check it. A record file that lacks the row's
version is a mismatch. The web process checks too, before it imports the
plugin's web module, and never records.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
from pathlib import Path

log = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}\Z")
_SKIP_DIRS = frozenset({"__pycache__"})


def installed_root() -> Path:
    """The installer's ``installed/`` folder (the same path as
    ``loader.installed_root``; kept here so the web process can check a
    tree without importing the core's loader)."""
    return Path.home() / ".domovoi" / "plugins" / "installed"


def records_root(installed: Path) -> Path:
    """Where the records for the plugins under ``installed`` live. Resolved,
    so the confirm (which writes) and every load (which reads) name the
    same folder however the path was spelled."""
    return Path(installed).resolve().parent / ".tree-hashes"


def _record_path(installed: Path, slug: str) -> Path:
    if not isinstance(slug, str) or not _SLUG_RE.fullmatch(slug):
        raise ValueError(f"invalid plugin slug {slug!r}")
    # realpath + startswith: the containment check CodeQL recognises
    # (py/path-injection), as in installer.py's bundled-manifest read.
    base = os.path.realpath(records_root(installed))
    path = os.path.realpath(os.path.join(base, slug + ".json"))
    if not path.startswith(base + os.sep):
        raise ValueError(f"plugin slug {slug!r} names a path outside the records folder")
    return Path(path)


def installed_tree_hash(root: Path) -> str:
    """sha256 over ``root``: each entry's relative path and kind, a regular
    file's size and contents, a symlink's target (never followed), and for
    anything else (a FIFO, a socket, a device) only its name and kind, so
    the walk never blocks on it. Deterministic across platforms (POSIX
    separators, sorted names). Files are read in blocks. An unreadable
    file raises ``OSError``."""
    h = hashlib.sha256()
    root = Path(root)

    def _raise(e: OSError) -> None:
        raise e

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=_raise):
        here = Path(dirpath)
        # Symlinked folders are listed in dirnames but never walked into.
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted([*dirnames, *filenames]):
            path = here / name
            rel = path.relative_to(root).as_posix()
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode):
                h.update(f"L:{rel}:{os.readlink(path)}\n".encode())
            elif stat.S_ISDIR(st.st_mode):
                h.update(f"D:{rel}\n".encode())
            elif stat.S_ISREG(st.st_mode):
                h.update(f"F:{rel}:{st.st_size}\n".encode())
                with open(path, "rb") as fh:
                    for block in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(block)
            else:
                h.update(f"O:{rel}:{stat.S_IFMT(st.st_mode)}\n".encode())
    return h.hexdigest()


def _read(installed: Path, slug: str) -> dict[str, str]:
    try:
        data = json.loads(_record_path(installed, slug).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    versions = data.get("versions") if isinstance(data, dict) else None
    if not isinstance(versions, dict):
        return {}
    return {str(k): str(v) for k, v in versions.items() if isinstance(v, str)}


def _write(installed: Path, slug: str, versions: dict[str, str]) -> None:
    path = _record_path(installed, slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"slug": slug, "versions": versions}, sort_keys=True),
                   encoding="utf-8")
    os.replace(tmp, path)


def has_record(installed: Path, slug: str) -> bool:
    """Whether a record file exists for ``slug`` at all (any version, or
    one that no longer parses)."""
    try:
        return _record_path(installed, slug).exists()
    except (OSError, ValueError):
        return False


def recorded(installed: Path, slug: str, version: str) -> str | None:
    """The hash recorded for ``slug`` at ``version``, or None."""
    return _read(installed, slug).get(version)


def record(installed: Path, slug: str, version: str, tree_hash: str) -> None:
    """Record ``tree_hash`` for ``slug`` at ``version`` (other versions'
    records stay until :func:`keep_only`)."""
    versions = _read(installed, slug)
    versions[version] = tree_hash
    _write(installed, slug, versions)


def keep_only(installed: Path, slug: str, version: str) -> None:
    """Drop every other version's record (an upgrade that went through)."""
    versions = _read(installed, slug)
    if version in versions and len(versions) > 1:
        _write(installed, slug, {version: versions[version]})


def forget(installed: Path, slug: str) -> None:
    """Remove the plugin's record (uninstall)."""
    try:
        _record_path(installed, slug).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def checked_root(install_dir: Path) -> Path | None:
    """The ``installed/`` folder ``install_dir`` sits directly in, when it
    is one the installer manages (so its tree is checked at load); None
    for a bundled plugin or a dev registration."""
    try:
        root = installed_root().resolve()
        return root if Path(install_dir).resolve().parent == root else None
    except OSError:
        return None


def verify(
    slug: str,
    version: str,
    install_dir: Path,
    *,
    installed: Path | None = None,
    record_missing: bool = True,
) -> str | None:
    """Hash ``install_dir`` and compare it with the record for ``version``.

    ``version`` is the registry row's version, never the one in the
    folder's own manifest: a manifest edited to a new version must not
    find (or make) a fresh record. ``installed`` names the ``installed/``
    folder when the caller already knows the folder is an install (the
    web process, from the row); otherwise :func:`checked_root` decides,
    and a folder outside it (bundled, dev) is not checked.

    None when it matches, or when the plugin has no record file at all (a
    plugin installed before hashes were kept): then, with
    ``record_missing``, this hash becomes its record (the core does this;
    the web process only reads). A record file without ``version`` is a
    mismatch. Otherwise the reason the plugin must not load. Blocking:
    run it off the event loop."""
    if installed is None:
        installed = checked_root(install_dir)
        if installed is None:
            return None
    try:
        now = installed_tree_hash(install_dir)
    except OSError as e:
        return (
            f"its files could not be read to check them against the install "
            f"({type(e).__name__}: {e}); not loaded"
        )
    if not has_record(installed, slug):
        if record_missing:
            log.warning(
                "plugin %s %s: no install-time hash on record (installed before "
                "hashes were kept); recording its files as they are now", slug, version,
            )
            try:
                record(installed, slug, version, now)
            except OSError as e:
                log.warning("plugin %s: could not record its tree hash: %s", slug, e)
        return clear_bytecode(install_dir)
    want = recorded(installed, slug, version)
    if want is None:
        return (
            f"its files changed since it was installed (no install-time hash "
            f"for version {version}); not loaded — reinstall or upgrade it"
        )
    if now != want:
        return (
            f"its files changed since it was installed (tree hash {now[:12]}, "
            f"installed {want[:12]}); not loaded — reinstall or upgrade it"
        )
    return clear_bytecode(install_dir)


def clear_bytecode(root: Path) -> str | None:
    """Remove every ``__pycache__`` under ``root`` (R8F-PLUGLOAD-1). The
    tree hash leaves them out because Python writes them at import, which
    means a planted ``.pyc`` whose header matches the untouched source (or
    one marked "unchecked") would run without the hash noticing. Removed
    after the hash matched and before the import, Python compiles again
    from the checked source. A symlinked ``__pycache__`` is unlinked, never
    followed. None when done; otherwise why the plugin must not load."""
    root = Path(root)
    failed: list[str] = []
    for dirpath, dirnames, _files in os.walk(root, followlinks=False):
        if "__pycache__" not in dirnames:
            continue
        dirnames.remove("__pycache__")
        cache = Path(dirpath) / "__pycache__"
        try:
            if cache.is_symlink():
                try:
                    cache.unlink()
                except (IsADirectoryError, PermissionError):
                    os.rmdir(cache)    # a Windows directory link
            else:
                shutil.rmtree(cache)
        except OSError as e:
            failed.append(f"{cache.relative_to(root).as_posix()}: {e.strerror or e}")
    if failed:
        return (
            "its compiled-code caches (__pycache__) could not be removed before "
            "loading, so code the install check can't see might run ("
            + "; ".join(failed[:3]) + "); not loaded"
        )
    return None


def placement_problem(slug: str, install_dir: Path, installed: Path) -> str | None:
    """A zip or GitHub install's folder is ``installed/<slug>`` itself:
    not a symlink, directly in ``installed`` (resolved). None when it is."""
    d = Path(install_dir)
    try:
        if d.is_symlink():
            return f"its folder {d} is a symlink; an installed plugin's folder never is; not loaded"
        if d.resolve().parent != Path(installed).resolve() or d.name != slug:
            return (
                f"its folder {d} is not {Path(installed) / slug}, where the installer "
                f"puts it; not loaded — reinstall it"
            )
    except OSError as e:
        return f"its folder {d} could not be checked ({e}); not loaded"
    return None


def check_install(
    slug: str, version: str, install_dir: Path, *, installed: Path, record_missing: bool,
) -> str | None:
    """Everything a zip or GitHub install is held to before its code
    loads, in either process: its folder is ``installed/<slug>``
    (:func:`placement_problem`), its files are the ones confirmed
    (:func:`verify`, by the registry row's ``version``, the record taken
    from beside ``installed``), and its ``__pycache__`` folders are gone
    (:func:`clear_bytecode`). None when it may load."""
    return placement_problem(slug, install_dir, installed) or verify(
        slug, version, install_dir, installed=installed, record_missing=record_missing,
    )
