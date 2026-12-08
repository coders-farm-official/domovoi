"""Stored file paths, moved from the backed-up house's folders to this one's.

The database names some files by their full path: every song
(``library_tracks.file_path``), audiobook and downloaded podcast episode,
the music trash, the cover-art copies, the installed plugins' folders. A
backup restored onto another PC (the "move to a new PC" case) brings those
paths along, naming the OLD house's folders, while the media files
themselves are copied into THIS house's folders. The first scan then found
every song again under this house's Music folder and listed it twice.

So a backup records its house's folders (:func:`house_roots`: the six
media folders and ``~/.domovoi``, in the header as ``roots``), and a
restore rewrites, in the restored database before it is swapped in, every
stored path under one of the old folders to the same place below this
house's folder of the same kind (:func:`rewrite`). A path already under
this house's folders (the same house, or the same layout) is left as it
is; a path under none of them is left too, and listed in the result.

A backup made before the header carried ``roots`` has them worked out
from its own contents when it holds the media (:func:`infer_roots`): a
stored path that ends with a file the backup carries names the folder it
was in. Without either, nothing is rewritten and the result says so.

Paths are compared as the scanners write them: the folder as set
(``Path(setting).expanduser()``) followed by the file's place below it,
case and all. Every host kind's core sees Linux paths (the Windows
install's WSL distro, the Mac's Linux VM), so case matters there; a
Windows path (a development checkout) is compared without case.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from . import contents as c

#: The columns that hold a full file path, (table, column). A table or
#: column an older backup doesn't have yet is skipped. Rewriting a column
#: touches only values under one of the old house's folders, so a column
#: that sometimes holds something else (a URL) is safe here.
REWRITE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("library_tracks", "file_path"),
    ("library_trash", "original_path"),
    ("library_trash", "trash_path"),
    ("library_cover_art", "snapshot_path"),
    ("library_cover_art", "cache_path"),
    ("audiobooks", "file_path"),
    ("podcast_episodes", "file_path"),
    ("podcast_subscriptions", "artwork"),
    ("plugins", "install_dir"),
    ("satellite_media_jobs", "artifact_path"),
)

#: Columns named like a path that are NOT a full path on this server (a
#: path relative to a media folder, a URL, a name, a token list, a
#: handler's route). The test that keeps :data:`REWRITE_COLUMNS` complete
#: reads the schema and wants every path-like column in one list or the
#: other.
NOT_FULL_PATHS: tuple[tuple[str, str], ...] = (
    ("audiobooks", "files"),            # [{file: name inside the book's folder, ...}]
    ("audiobooks", "artwork"),          # "embedded" | "image"
    ("collab_docs", "rel_path"),
    ("document_sessions", "rel_path"),
    ("media_items", "rel_path"),
    ("friend_share_items", "rel_path"),  # V110: inside its library_id, like media_items
    ("friend_received_files", "rel_path"),  # V113: inside its library_id, like media_items
    ("photo_parked", "rel_path"),
    ("video_positions", "rel_path"),
    ("phone_backup_files", "rel_path"),
    ("phone_backup_files", "stored_rel"),
    ("phone_backup_uploads", "rel_path"),
    ("phone_backup_uploads", "part_name"),
    ("phone_backup_devices", "person_dir"),
    ("phone_backup_devices", "device_dir"),
    ("phone_backup_folders", "dir_name"),
    ("scan_reads", "path"),             # relative to Documents
    ("scan_jobs", "path"),              # relative to Documents
    ("print_jobs", "path"),             # a library id and the path inside it
    ("printers", "ipp_path"),
    ("printers", "escl_path"),
    ("fonts", "source_path"),           # the google/fonts folder it came from
    ("fonts", "licence_file"),
    ("chat_messages", "images"),        # upload tokens
    ("conversation_log", "matched_path"),
    ("intents_log", "matched_path"),
    ("friend_houses_requests", "friend_file"),
    ("library_tracks", "file_playlists"),
    ("collab_docs", "file_sha256"),
    ("house_backups", "file_name"),
)

#: How many outside paths the result lists by name.
LIST_OUTSIDE = 20

_WIN_ABS = re.compile(r"^[A-Za-z]:[\\/]")


def _fold() -> bool:
    return os.name == "nt"


def _form(p: str | os.PathLike[str]) -> str:
    """A folder as the scanners spell its files' paths."""
    return str(Path(os.path.expanduser(str(p))))


def house_roots() -> dict[str, list[str]]:
    """This house's folders, {kind: [as set, really]} for the six media
    kinds whose folder is set and ``home`` (``~/.domovoi``). The second
    form only when a link makes it differ (a file indexed after an upload
    is stored under the real path)."""
    out: dict[str, list[str]] = {}
    for kind, path in c.media_roots():
        out[kind] = _forms(path)
    out["home"] = _forms(c.home_dir())
    return out


def _forms(path: Path) -> list[str]:
    first = _form(path)
    forms = [first]
    try:
        real = str(Path(first).resolve(strict=False))
    except (OSError, RuntimeError):
        real = first
    if real != first:
        forms.append(real)
    return forms


def clean_roots(doc: object) -> dict[str, list[str]]:
    """``roots`` from a backup's header, kept only where it is the shape
    this writes: {known kind: [absolute path strings]}."""
    out: dict[str, list[str]] = {}
    if not isinstance(doc, dict):
        return out
    for kind, forms in doc.items():
        if not (kind == "home" or c.is_media_kind(kind)) or not isinstance(forms, list):
            continue
        keep = [f for f in forms if isinstance(f, str) and _usable_root(f)][:2]
        if keep:
            out[kind] = keep
    return out


def _usable_root(p: str) -> bool:
    if not is_full_path(p) or len(p) > c.MAX_NAME:
        return False
    stripped = p.rstrip("/\\")
    return bool(stripped) and not re.fullmatch(r"[A-Za-z]:", stripped)


def is_full_path(v: str) -> bool:
    return v.startswith("/") or bool(_WIN_ABS.match(v))


def pairs(old: dict[str, list[str]], new: dict[str, list[str]]) -> list[tuple[str, str]]:
    """(old folder, new folder) for each kind both houses have, longest
    old folder first (a podcasts folder inside ``~/.domovoi`` goes with
    podcasts, not home). The same folder on both sides needs nothing."""
    out: list[tuple[str, str]] = []
    for kind, forms in old.items():
        mine = new.get(kind)
        if not mine:
            continue
        for i, was in enumerate(forms):
            now = mine[i] if i < len(mine) else mine[0]
            was, now = was.rstrip("/\\") or was, now.rstrip("/\\") or now
            if _same(was, now):
                continue
            if all(not _same(was, w) for w, _ in out):
                out.append((was, now))
    out.sort(key=lambda p: len(p[0]), reverse=True)
    return out


def _same(a: str, b: str) -> bool:
    return a.casefold() == b.casefold() if _fold() else a == b


def below(value: str, root: str) -> str | None:
    """What ``value`` has after ``root`` ("" for the folder itself, else a
    tail starting with the separator), or None when it isn't inside it."""
    root = root.rstrip("/\\") or root
    v, r = (value.casefold(), root.casefold()) if _fold() else (value, root)
    if v == r:
        return ""
    if len(v) > len(r) and v.startswith(r) and v[len(r)] in "/\\":
        return value[len(root):]
    return None


def moved(value: str, plan: list[tuple[str, str]]) -> str | None:
    """``value`` under the new folder, or None when it is under no old one."""
    for was, now in plan:
        tail = below(value, was)
        if tail is not None:
            return now + tail
    return None


def _inside_any(value: str, roots: Iterable[str]) -> bool:
    return any(below(value, r) is not None for r in roots)


async def _columns(conn: Any) -> list[tuple[str, str]]:
    rows = await conn.fetch(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND data_type IN ('text', 'character varying')")
    have = {(r["table_name"], r["column_name"]) for r in rows}
    return [tc for tc in REWRITE_COLUMNS if tc in have]


async def stored_paths(conn: Any) -> list[str]:
    """Every full path in the rewritten columns (for :func:`infer_roots`)."""
    out: list[str] = []
    for table, col in await _columns(conn):
        for r in await conn.fetch(f'SELECT "{col}" AS v FROM "{table}" WHERE "{col}" IS NOT NULL'):
            if is_full_path(r["v"]):
                out.append(r["v"])
    return out


def infer_roots(values: Iterable[str], rels: dict[str, set[str]]) -> dict[str, list[str]]:
    """The old house's folders, worked out from what its backup carries:
    ``rels`` is {kind: every member path below that kind's folder, and each
    of their parent folders}. A stored path ``<folder>/<rel>`` votes for
    ``<folder>`` as that kind's; the folder with the most votes wins (none
    on a tie)."""
    votes: dict[str, Counter] = {k: Counter() for k, s in rels.items() if s}
    if not votes:
        return {}
    for v in values:
        for i, ch in enumerate(v):
            if ch not in "/\\" or i == 0:
                continue
            tail = v[i + 1:].replace("\\", "/")
            if not tail:
                continue
            for kind, counter in votes.items():
                if tail in rels[kind]:
                    counter[v[:i]] += 1
    out: dict[str, list[str]] = {}
    for kind, counter in votes.items():
        top = counter.most_common(2)
        if top and (len(top) == 1 or top[0][1] > top[1][1]):
            out[kind] = [top[0][0]]
    return out


def add_rel(rels: dict[str, set[str]], kind: str, rel: str) -> None:
    """Note member ``rel`` (and its parent folders) under ``kind``."""
    s = rels.setdefault(kind, set())
    parts = rel.split("/")
    for n in range(1, len(parts) + 1):
        s.add("/".join(parts[:n]))


async def rewrite(conn: Any, plan: list[tuple[str, str]], new_roots: dict[str, list[str]]) -> dict[str, Any]:
    """Rewrite every stored path under an old folder in ``plan`` (inside
    the caller's transaction). Returns {moved: {table.column: n}, outside:
    [up to LIST_OUTSIDE paths left under none of this house's folders],
    outside_count,
    clashes: rows left as they were because the new path is taken}."""
    mine = [f for forms in new_roots.values() for f in forms]
    moved_by: dict[str, int] = {}
    outside: list[str] = []
    outside_count = 0
    clashes = 0
    for table, col in await _columns(conn):
        rows = await conn.fetch(
            f'SELECT ctid::text AS id, "{col}" AS v FROM "{table}" WHERE "{col}" IS NOT NULL')
        taken = {r["v"] for r in rows}
        changes: list[tuple[str, str, str]] = []
        for r in rows:
            v = r["v"]
            if not is_full_path(v):
                continue
            now = moved(v, plan)
            if now is None:
                if not _inside_any(v, mine):
                    outside_count += 1
                    if len(outside) < LIST_OUTSIDE and v not in outside:
                        outside.append(v)
                continue
            if now != v:
                changes.append((r["id"], now, v))
        leaving = {was for _, _, was in changes}
        ids: list[str] = []
        news: list[str] = []
        claimed: set[str] = set()
        for rid, now, _was in changes:
            if (now in taken and now not in leaving) or now in claimed:
                clashes += 1
                continue
            claimed.add(now)
            ids.append(rid)
            news.append(now)
        if ids:
            await conn.execute(
                f'UPDATE "{table}" AS t SET "{col}" = v.now '
                f"FROM unnest($1::text[], $2::text[]) AS v(id, now) WHERE t.ctid = v.id::tid",
                ids, news)
            moved_by[f"{table}.{col}"] = len(ids)
    return {"moved": moved_by, "outside": outside, "outside_count": outside_count, "clashes": clashes}
