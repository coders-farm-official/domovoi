"""What goes into a whole-house backup, and where each part comes back.

Members of the archive (a tar; see BACKUP-MOVE in docs/SECURITY_PRIVACY.md):

* ``domovoi-backup.json``: what this backup is (first);
* ``env/settings.json``: the dashboard settings set in the core's .env;
* ``db/domovoi.dump``: the database (``pg_dump -Fc``);
* ``home/<path>``: the server's ``~/.domovoi``, less what a new install
  downloads or makes again by itself (:data:`HOME_SKIP`);
* ``media/<kind>/<path>``: the media folders (unless left out);
* ``MANIFEST.json``: every member's size and SHA-256 (last).

Only regular files are stored: no links, devices or folders (a folder is
made again from the files' paths). Every member name is checked on the
way back in (:func:`safe_parts`), so an archive can't write outside the
place its part belongs.
"""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

HEADER = "domovoi-backup.json"
MANIFEST = "MANIFEST.json"
ENV = "env/settings.json"
DB = "db/domovoi.dump"
HOME = "home/"
MEDIA = "media/"
FORMAT = 1

#: (kind, Settings field), as Settings → Household → Media folders has them.
MEDIA_KINDS: tuple[tuple[str, str], ...] = (
    ("music", "music_dir"),
    ("videos", "videos_dir"),
    ("pictures", "pictures_dir"),
    ("documents", "documents_dir"),
    ("audiobooks", "audiobooks_dir"),
    ("podcasts", "podcasts_dir"),
)
_KIND_NAMES = {k for k, _ in MEDIA_KINDS}

#: Paths under ~/.domovoi that stay out: a new install downloads or makes
#: them again (models, thumbnails), they describe this machine rather than
#: the house (logs, run state, updates, hardware limits, host requests), or
#: they are work in progress (plugin staging, chat-video uploads, this
#: feature's own state). Matched against the path's leading parts.
HOME_SKIP: tuple[str, ...] = (
    "models", "piper_voices", "face_models", "place_names",
    "logs", "run", "update", "windows_update", "hardware_limits",
    "media_folders", "understanding", "captures", "satellite-logs",
    "support-sessions", "offline_kit", "wake_trainer", "image_thumbs",
    "video_posters", "chat_uploads/videos", "plugins/.staging",
    "plugins/.previous", "house_backup", "setup-code.txt",
    # A future-proof key "Make a new key" replaced (R8-PQ-5): a secret key no
    # longer in use stays on this machine only.
    "friend-houses/old-keys",
    # This machine's own, made again at every start (domovoi/web_hop.py).
    "web-hop-secret",
    # A waiting password reset code, good for minutes (domovoi/admin_reset.py).
    "admin-reset.json", "admin-reset.lock",
    # The record of password resets: this machine's, never written over by
    # a restore.
    "admin-reset-notice.json",
    # Off switches not saved to .env yet: this machine's (off_switches.py).
    "held-off.json",
)

_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f\\:]")
MAX_NAME = 4096


def home_dir() -> Path:
    from domovoi import admin_auth

    return Path(admin_auth.CONFIG_DIR)


def home_skipped(rel: str) -> bool:
    """Whether ``rel`` (a POSIX path under ~/.domovoi) stays out."""
    # And the copy of the settings this machine remembers: a backup's could be
    # more open than what the house chose since (remembered_settings.py).
    if rel.startswith((
        "held-unkept.", ".held.", "remembered-settings-", ".remembered.", ".admin-reset.json.",
        "admin-reset-notice.json.damaged-", ".admin-reset-notice.json.",
    )):
        return True
    for skip in HOME_SKIP:
        if rel == skip or rel.startswith(skip + "/"):
            return True
    return False


def safe_parts(rel: str) -> tuple[str, ...] | None:
    """The parts of a relative member path, or None when it is not one an
    archive may hold: empty, absolute, ``..``, ``.``, a backslash, a colon
    (a drive or a stream), a control character, or too long."""
    if not rel or len(rel) > MAX_NAME or rel.startswith("/") or _BAD_CHARS.search(rel):
        return None
    parts = tuple(PurePosixPath(rel).parts)
    if not parts or any(p in ("", ".", "..") for p in parts):
        return None
    if "/".join(parts) != rel:  # "a//b", "a/./b", a trailing slash
        return None
    return parts


def media_roots() -> list[tuple[str, Path]]:
    """This install's media folders, (kind, folder), for the kinds whose
    folder is set."""
    from domovoi.config import settings

    out = []
    for kind, field in MEDIA_KINDS:
        value = str(getattr(settings, field, "") or "").strip()
        if value:
            out.append((kind, Path(value)))
    return out


def _real(p: Path) -> str:
    return os.path.normcase(os.path.realpath(p))


def within(child: str, parent: str) -> bool:
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        return False


def walk_files(root: Path, *, skip_dirs: list[str], skip_rel=None) -> Iterator[tuple[Path, str, int]]:
    """Every regular file under ``root``: (path, relative POSIX path, size).
    Links are neither followed nor stored; ``skip_dirs`` (real, normcased
    paths) are not entered; ``skip_rel(rel)`` drops a path."""
    try:
        if not root.is_dir():
            return
    except OSError:
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            full = here / d
            if full.is_symlink():
                continue
            if any(within(_real(full), s) for s in skip_dirs):
                continue
            rel = full.relative_to(root).as_posix()
            if skip_rel is not None and skip_rel(rel):
                continue
            keep.append(d)
        dirnames[:] = keep
        for f in sorted(filenames):
            full = here / f
            rel = full.relative_to(root).as_posix()
            if skip_rel is not None and skip_rel(rel):
                continue
            if safe_parts(rel) is None:
                continue
            try:
                st = full.lstat()
            except OSError:
                continue
            import stat as _stat

            if not _stat.S_ISREG(st.st_mode):
                continue
            yield full, rel, st.st_size


def plan_media(dest_real: str | None) -> list[tuple[str, Path, list[str]]]:
    """(kind, folder, folders to skip) for each media folder that exists.
    A folder inside another kind's folder is walked as its own kind only
    (the outer walk skips it), and the destination is never walked."""
    roots = [(k, p, _real(p)) for k, p in media_roots()]
    out = []
    seen: set[str] = set()
    for kind, path, real in roots:
        if real in seen:
            continue
        seen.add(real)
        skips = [r for k2, _, r in roots if r != real and within(r, real)]
        if dest_real:
            skips.append(dest_real)
        out.append((kind, path, skips))
    return out


def home_skip_dirs(dest_real: str | None, include_media: bool) -> list[str]:
    """Real folders the ~/.domovoi walk never enters: every media folder
    (stored under ``media/`` or left out on purpose) and the destination."""
    out = [_real(p) for _, p in media_roots()]
    if dest_real:
        out.append(dest_real)
    return out


# ─── Dashboard settings in .env ───────────────────────────────────────────

def env_settings() -> dict[str, Any]:
    """The common (not Advanced) dashboard settings this house set in its
    .env: {field name: raw value}. Never paths, ports, the database or
    anything outside the editable registry."""
    from domovoi import config_env_writer, config_schema

    keys = config_env_writer.env_file_keys()
    out: dict[str, Any] = {}
    for spec in config_schema.EDITABLE_FIELDS:
        if spec.section != "common" or spec.name.upper() not in keys:
            continue
        value = config_env_writer.get_value(spec.name)
        if value is not None:
            out[spec.name] = value
    return out


def apply_env_settings(values: object) -> list[str]:
    """Write the restored settings that this Domovoi still has, as common
    settings, and that still validate. The names written."""
    from domovoi import config_env_writer, config_schema, off_switches

    if not isinstance(values, dict):
        return []
    changes: dict[str, Any] = {}
    for name, raw in values.items():
        spec = config_schema.FIELD_BY_NAME.get(name) if isinstance(name, str) else None
        if spec is None or spec.section != "common" or not isinstance(raw, (str, int, float, bool)):
            continue
        try:
            changes[name] = config_schema.coerce_and_validate(spec, raw)
        except Exception:  # noqa: BLE001 - a value this version refuses stays out
            continue
    if changes:
        config_env_writer.write_env_values(changes)
        off_switches.release(changes)  # the restored value is the newer word
    return sorted(changes)


def local_migrations() -> set[int]:
    """The migration versions this Domovoi ships (its Flyway folder)."""
    folder = Path(__file__).resolve().parents[1] / "db" / "migrations"
    out = set()
    for f in folder.glob("V*__*.sql"):
        m = re.match(r"V(\d+)__", f.name)
        if m:
            out.add(int(m.group(1)))
    return out


def domovoi_version() -> str:
    """This checkout's version (pyproject.toml, as About & updates reads
    it; the installed package's metadata can lag behind an editable
    install)."""
    try:
        from domovoi import git_version

        v = git_version._pyproject_version()
        if v:
            return v
    except Exception:  # noqa: BLE001
        pass
    try:
        from importlib.metadata import version

        return version("domovoi")
    except Exception:  # noqa: BLE001
        return "0"


def version_tuple(v: object) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(v or "").split("+")[0].split("-")[0])[:3]
    return tuple(int(n) for n in nums) or (0,)


def is_media_kind(kind: str) -> bool:
    return kind in _KIND_NAMES
