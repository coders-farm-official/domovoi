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
A plugin installed before this record existed has none: its first load
records the folder as it is then (logged), and later loads check it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path

log = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_SKIP_DIRS = frozenset({"__pycache__"})


def records_root(installed: Path) -> Path:
    """Where the records for the plugins under ``installed`` live."""
    return Path(installed).parent / ".tree-hashes"


def _record_path(installed: Path, slug: str) -> Path:
    if not _SLUG_RE.match(slug or ""):
        raise ValueError(f"invalid plugin slug {slug!r}")
    return records_root(installed) / f"{slug}.json"


def installed_tree_hash(root: Path) -> str:
    """sha256 over ``root``: each entry's relative path and kind, a file's
    size and contents, a symlink's target (never followed). Deterministic
    across platforms (POSIX separators, sorted names). Files are read in
    blocks."""
    h = hashlib.sha256()
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        # Symlinked folders are listed in dirnames but never walked into.
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        entries = sorted([*((d, True) for d in dirnames), *((f, False) for f in filenames)])
        for name, is_dir in entries:
            path = here / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                h.update(f"L:{rel}:{os.readlink(path)}\n".encode())
            elif is_dir:
                h.update(f"D:{rel}\n".encode())
            else:
                h.update(f"F:{rel}:{path.stat().st_size}\n".encode())
                with open(path, "rb") as fh:
                    for block in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(block)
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
    from domovoi.plugins_runtime.loader import installed_root

    try:
        root = installed_root().resolve()
        return root if Path(install_dir).resolve().parent == root else None
    except OSError:
        return None


def verify(slug: str, version: str, install_dir: Path) -> str | None:
    """Hash ``install_dir`` and compare it with the record. None when it
    matches, when the folder isn't one the installer manages, or when
    there is no record yet (then this hash becomes the record). Otherwise
    the reason the plugin must not load. Blocking: run it off the event
    loop."""
    installed = checked_root(install_dir)
    if installed is None:
        return None
    now = installed_tree_hash(install_dir)
    want = recorded(installed, slug, version)
    if want is None:
        log.warning(
            "plugin %s %s: no install-time hash on record (installed before "
            "hashes were kept); recording its files as they are now", slug, version,
        )
        try:
            record(installed, slug, version, now)
        except OSError as e:
            log.warning("plugin %s: could not record its tree hash: %s", slug, e)
        return None
    if now != want:
        return (
            f"its files changed since it was installed (tree hash {now[:12]}, "
            f"installed {want[:12]}); not loaded — reinstall or upgrade it"
        )
    return None
