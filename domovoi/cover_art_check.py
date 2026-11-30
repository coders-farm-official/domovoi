"""Which music files the cover-art writer may have stripped of tag frames.

Read-only. From 1.3.0 until 1.5.0 the writer (``domovoi/cover_art_writer.py``)
rebuilt an MP3's ID3 tag from the frames it had read, and its walk stopped
silently at the first frame id it didn't know (an old tagger's three-letter
id padded with a NUL or a space, for one) or read a v2.4 tag's sizes the
wrong way; frames after that point (title, artist, album, lyrics,
ReplayGain, chapters, anything) were gone from the file (R7-MEDIA2-3). This
lists the files Domovoi has written a cover into that show a loss it can
detect. It changes nothing: no file, no row.

**Which files.** Every track with a cover-art row that says Domovoi wrote
the file (``written_at`` set, a snapshot recorded, or the state ``written``
or ``undone``: Undo rewrote the tag the same way), plus every track a
snapshot in ``~/.domovoi/cover_art/originals`` names (``<track id>-<hash of
the path>.json``; the hash must match the track's path today).

**What it can detect.**

* Names the library still has that the file's tag lacks: title (``TIT2``),
  artist (``TPE1`` or ``TPE2``), album (``TALB``), and, when the library
  row says it read them from the file's tag (``year_source`` /
  ``genre_source`` ``tag``), year (``TDRC``, ``TYER``, ``TDOR``, ``TORY``)
  and genre (``TCON``). For an MP3 from its ID3v2 frames, each with some
  text; for a FLAC file (whose writer never had the fault) from the
  library's own tag reader. A title or artist the library got from the
  file name or from song recognition is listed too: compare with a backup
  before changing anything. (The library keeps no track number, so a lost
  ``TRCK`` is found only by the next check.)
* For a file written since 1.5.0, whose whole original tag is kept
  (``<snapshot>.tag``): every frame of the original that the file's tag no
  longer has (the replaced cover aside), by id. Writes since 1.5.0 don't
  have the fault, so this finds a later change by something else.
* NOT detectable: lyrics, ReplayGain, chapters, comments or any other
  frame lost by a write before 1.5.0. Domovoi never kept those, so only a
  backup shows whether a file had them.

**Lost, or never there** (:func:`provenance`). A name the tag lacks now
may have been lost, or may never have been in the tag: the library also
names songs from the file name and from song recognition, and it keeps no
"where did this name come from" for title, artist or album. Each missing
name is put in one of three groups, only on evidence:

* ``lost``: the ID3v2 tag had it. Proof is the kept original tag holding
  it; a year or genre the library read from this file's tag
  (``year_source`` / ``genre_source`` ``tag``); or, on a row nothing but
  the indexer ever named (no song recognition outcome that can rename:
  ``matched``, ``reviewed``, ``manual``, ``disagreed``, ``recheck``; no
  ``library_tag_changes`` history; not a plugin's song), an album (the
  indexer reads albums only from tags; any MusicBrainz recording or
  release id on the row rules this out, as the cover-art worker, the year
  fetch and the re-match fill an empty album from MusicBrainz), or a
  title or artist that the file name doesn't contain. A name the file's
  old ID3v1 tag (the 128 bytes at its end, which the library's reader
  falls back to) also holds is never put here: the library may have read
  it from there.
* ``never``: the ID3v2 tag didn't have it. Proof is the kept original tag
  lacking it, or the snapshot saying the file had no ID3v2 tag at all
  before Domovoi's first write (``created_tag``). The library got the name
  from somewhere else: the file name, song recognition, a person, or an
  ID3v1 tag.
* ``unknown``: no proof either way, with the reason: the name is in the
  file name too (the indexer may have read it from either), in the file's
  ID3v1 tag, song recognition or a person may have set it (an outcome
  above, or a ``library_tag_changes`` row: whatever the tag said before is
  not kept), the album with a MusicBrainz id on the row, a plugin added
  the song with its own names, or the tag doesn't read now.

A file is in ``lost`` when any of its names (or a frame of its kept
original tag) was lost, in ``never`` when every missing name was never
there, else in ``unknown``.

**What can be restored.** The snapshots written before 1.5.0 hold only the
pictures Domovoi took out, not the rest of the tag, so a lost frame can't
be brought back from them; restore those files from a backup. The list
says whether a picture snapshot exists (Undo can still put the pictures
back) and whether the whole original tag was kept. The title, artist and
album the library has can be written back into the listed MP3 files, as a
one-off repair (``domovoi/cover_art_names.py``).

Run on the server (it reads the music folder and the database)::

    python -m domovoi.cover_art_check            # a table
    python -m domovoi.cover_art_check --json     # everything, as JSON

and from the dashboard: Music → Tools → Cover art → **Check files**, which
runs it as one background job (``POST`` / ``GET
/api/music/library-tools/cover-art/check``, admin).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

#: The names the check looks for, and the ID3v2 frames that hold each.
FIELDS: dict[str, tuple[str, ...]] = {
    "title": ("TIT2",),
    "artist": ("TPE1", "TPE2"),
    "album": ("TALB",),
    "year": ("TDRC", "TYER", "TDOR", "TORY"),
    "genre": ("TCON",),
}
#: Most suspects returned in full (the counts cover them all).
MAX_ITEMS = 1000
#: The three groups, in the order the list shows them.
GROUPS = ("lost", "never", "unknown")
#: Library sources whose names the indexer read (from the tag, else the file
#: name); anything else is a plugin's (registered_values ``library_source``).
_INDEXED_SOURCES = (None, "", "manual", "indexed", "upload")
#: Outcomes after which song recognition or a person may have set the names.
_RENAMED_OUTCOMES = ("matched", "reviewed", "manual", "disagreed", "recheck")
#: The ID3v1 fields (offset, length in the 128-byte block) the reader falls back to.
#: The frame each name the repair writes goes into (cover_art_names.WRITTEN).
_ONE_FRAME = {"title": "TIT2", "artist": "TPE1", "album": "TALB"}
_V1_FIELDS = {"title": (3, 30), "artist": (33, 30), "album": (63, 30)}

_SNAPSHOT_NAME = re.compile(r"(\d{1,10})-([0-9a-f]{16})\.json\Z")


@dataclass
class Row:
    track_id: int
    file_path: str
    title: str | None
    artist: str | None
    album: str | None
    state: str | None
    snapshot_path: str | None
    year: str | None = None     # only when the library read it from the file's tag
    genre: str | None = None    # the same
    enrich_outcome: str | None = None
    source: str | None = None
    added_via: str | None = None
    has_mbid: bool = False       # a MusicBrainz recording or release id on the row
    tag_changes: bool = False    # library_tag_changes has a row for it

    def library(self) -> dict[str, str | None]:
        return {"title": self.title, "artist": self.artist, "album": self.album,
                "year": self.year, "genre": self.genre}


def originals_dir() -> Path:
    from domovoi.config import settings

    return Path(settings.cover_art_dir).expanduser() / "originals"


def snapshot_ids(folder: Path) -> dict[int, str]:
    """``{track id: path hash}`` of the snapshots in ``folder``."""
    out: dict[int, str] = {}
    try:
        names = [p.name for p in folder.iterdir()]
    except OSError:
        return out
    for name in names:
        m = _SNAPSHOT_NAME.match(name)
        if m:
            out[int(m.group(1))] = m.group(2)
    return out


def _path_hash(file_path: str) -> str:
    # As domovoi.workers.library_cover_art.snapshot_path_for names it.
    return hashlib.sha256(file_path.encode("utf-8")).hexdigest()[:16]


_ROWS_SQL = """
    SELECT t.id, t.file_path, t.title, t.artist, t.album,
           CASE WHEN t.year_source = 'tag' THEN t.year END AS year,
           CASE WHEN t.genre_source = 'tag' THEN t.genre END AS genre,
           t.enrich_outcome, t.source, t.added_via,
           (t.musicbrainz_recording_id IS NOT NULL OR t.musicbrainz_release_id IS NOT NULL
            OR t.musicbrainz_release_group_id IS NOT NULL) AS has_mbid,
           EXISTS (SELECT 1 FROM library_tag_changes h WHERE h.track_id = t.id) AS tag_changes,
           c.state, c.snapshot_path, c.written_at
    FROM library_tracks t
    LEFT JOIN library_cover_art c ON c.track_id = t.id
    WHERE c.written_at IS NOT NULL OR c.snapshot_path IS NOT NULL
       OR c.state IN ('written', 'undone')
       OR t.id = ANY(CAST(:ids AS int[]))
    ORDER BY t.id
"""


async def load_rows(session: Any, folder: Path | None = None) -> list[Row]:
    """The tracks Domovoi has written a cover into (module docstring)."""
    from sqlalchemy import text

    named = snapshot_ids(folder or originals_dir())
    rows = (await session.execute(text(_ROWS_SQL), {"ids": sorted(named)})).all()
    out: list[Row] = []
    for r in rows:
        tid = int(r.id)
        written = (r.written_at is not None or r.snapshot_path is not None
                   or r.state in ("written", "undone"))
        if not written and named.get(tid) != _path_hash(str(r.file_path)):
            continue     # a snapshot left from a file that has moved since
        out.append(Row(tid, str(r.file_path), r.title, r.artist, r.album, r.state, r.snapshot_path,
                       None if r.year is None else str(r.year), r.genre,
                       r.enrich_outcome, r.source, r.added_via,
                       bool(r.has_mbid), bool(r.tag_changes)))
    return out


def _has_text(frames: list[Any], ids: tuple[str, ...]) -> bool:
    # A text frame's body is an encoding byte, then the text (any NULs,
    # spaces or BOMs alone are no text).
    for fr in frames:
        if fr.fid in ids and fr.body[1:].strip(b"\x00 \xfe\xff\xef\xbb\xbf"):
            return True
    return False


def file_names(path: Path) -> tuple[set[str] | None, list[Any] | None, str | None]:
    """``(names present, the ID3 frames, problem)``: which of
    :data:`FIELDS` the file's tag holds (and, for an MP3, its frames), or
    None and why it couldn't be read. Blocking."""
    from domovoi import cover_art_writer as cw

    kind = cw.writable_kind(path)
    if kind == "id3":
        try:
            parsed = cw._parse(path, "id3")
        except cw.CoverWriteSkipped as e:
            return None, None, str(e)
        except OSError as e:
            return None, None, f"couldn't read the file: {e.strerror or e}"
        return ({name for name, ids in FIELDS.items() if _has_text(parsed.frames, ids)},
                parsed.frames, None)
    from domovoi.workers.library_indexer import _read_tags

    tags = _read_tags(path)
    if not tags:
        return None, None, "the file's tags don't read"
    return {name for name in FIELDS if tags.get(name)}, None, None


def lost_frames(snapshot_path: str | None, frames: list[Any] | None) -> list[str] | None:
    """The ids of the frames of the kept original tag (``<snapshot>.tag``,
    writes since 1.5.0) that the file's tag no longer has, byte for byte
    (the front covers aside: those are what a cover write replaces); None
    when there is no kept tag to compare with."""
    from domovoi import cover_art_writer as cw

    if not snapshot_path or frames is None:
        return None
    raw = cw.original_tag(snapshot_path, even_if_stale=True)
    if raw is None:
        return None
    try:
        before = cw.tag_frames(raw)
    except cw.CoverWriteSkipped:
        return None
    now = Counter((f.fid, f.body) for f in frames)
    lost: list[str] = []
    for fid, body in before:
        if fid == "APIC":
            continue
        if now[(fid, body)] > 0:
            now[(fid, body)] -= 1
        else:
            lost.append(fid)
    return lost


def _fold(s: str | None) -> str:
    """Letters and digits only, case folded: how a name is compared with
    the file name (the indexer's file-name reading drops separators,
    "(Official Video)" and the like, and may change case)."""
    return "".join(c for c in unicodedata.normalize("NFKC", s or "").casefold() if c.isalnum())


def _in_file_name(value: str | None, path: Path) -> bool:
    """Whether ``value`` could have come from the file's name: its letters
    and digits appear, in order and together, in the name's (or it has
    none to compare)."""
    v = _fold(value)
    return not v or v in _fold(path.stem)


def id3v1_names(path: Path) -> dict[str, str]:
    """The title, artist and album of the file's ID3v1 tag (the 128-byte
    ``TAG`` block at its end), as the library's reader reads them; empty
    when it has none. Blocking."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            if f.tell() < 128:
                return {}
            f.seek(-128, 2)
            block = f.read(128)
    except OSError:
        return {}
    if block[:3] != b"TAG":
        return {}
    out = {}
    for name, (at, n) in _V1_FIELDS.items():
        text = block[at:at + n].split(b"\x00", 1)[0].decode("latin-1").strip()
        if text:
            out[name] = text
    return out


def provenance(row: Row, name: str, path: Path, *, readable: bool,
               original: set[str] | None, created_tag: bool,
               v1: dict[str, str] | None = None) -> tuple[str, str]:
    """``(group, reason)`` for one name the file's tag lacks (module
    docstring, "Lost, or never there"). ``original``: the names the kept
    original tag holds (None: no kept tag); ``created_tag``: the snapshot
    says the file had no ID3 tag before Domovoi's first write.

    ``v1``: the file's ID3v1 names (:func:`id3v1_names`).

    Reasons: ``original_tag``, ``no_tag``, ``read_from_tag`` (year, genre,
    album), ``not_file_name`` (title, artist); for ``unknown``:
    ``unreadable``, ``plugin``, ``renamed``, ``musicbrainz`` (album),
    ``id3v1``, ``file_name``."""
    if not readable:
        return "unknown", "unreadable"
    if original is not None:
        return ("lost" if name in original else "never"), "original_tag"
    if created_tag:
        return "never", "no_tag"
    if name in ("year", "genre"):
        # Checked only when the row says it read them from this file's tag.
        return "lost", "read_from_tag"
    if row.source not in _INDEXED_SOURCES or row.added_via == "voice":
        return "unknown", "plugin"
    if row.enrich_outcome in _RENAMED_OUTCOMES or row.tag_changes:
        return "unknown", "renamed"
    if name in (v1 or {}):
        return "unknown", "id3v1"
    if name == "album":
        if row.has_mbid:
            return "unknown", "musicbrainz"
        return "lost", "read_from_tag"
    value = row.title if name == "title" else row.artist
    if _in_file_name(value, path):
        return "unknown", "file_name"
    return "lost", "not_file_name"


def _original_names(snapshot_path: str | None) -> tuple[set[str] | None, bool]:
    """(names the kept original tag holds, or None; whether the snapshot
    says the file had no ID3 tag before Domovoi's first write)."""
    from domovoi import cover_art_writer as cw

    snap = cw.read_snapshot(snapshot_path)
    created = bool(snap and snap.get("created_tag") is True and snap.get("format") == "id3")
    raw = cw.original_tag(snapshot_path, even_if_stale=True) if snap else None
    if raw is None:
        return None, created
    try:
        frames = cw._id3_frames(raw) if raw else []
    except cw.CoverWriteSkipped:
        return None, created
    return {name for name, ids in FIELDS.items() if _has_text(frames, ids)}, created


def _file_group(names: dict[str, dict[str, str]], lost: list[str]) -> str:
    groups = {v["group"] for v in names.values()}
    if lost or "lost" in groups:
        return "lost"
    if groups == {"never"}:
        return "never"
    return "unknown"


def file_key_of(size: int, mtime_ns: int, tag: bytes) -> str:
    """The fingerprint of one file as a check read it: its size, its
    modification time and the sha256 of its ID3 tag bytes."""
    return hashlib.sha256(
        f"{int(size)}:{int(mtime_ns)}:".encode("ascii") + hashlib.sha256(tag).digest()
    ).hexdigest()


def file_key(path: Path) -> str | None:
    """:func:`file_key_of` for ``path`` now, or None when it can't be read
    safely. What binds a names run to the file the check listed
    (R7F-MEDIA-1): a file replaced at the same path since is another key."""
    from domovoi import cover_art_writer as cw

    try:
        size, mtime = cw._stat_key(path)
        tag = cw._parse(path, "id3").raw if cw.writable_kind(path) == "id3" else b""
    except (OSError, cw.CoverWriteSkipped):
        return None
    return file_key_of(size, mtime, tag)


def check(rows: list[Row], *, music_root: Path | None = None,
          progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
    """The suspects among ``rows``, read from the files. Blocking: a stat
    and a tag read per file; ``progress(done, total)`` after each. Changes
    nothing."""
    from domovoi import cover_art_writer as cw

    items: list[dict[str, Any]] = []
    folders: Counter[str] = Counter()
    group_folders: Counter[tuple[str, str]] = Counter()
    groups: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    kept: Counter[str] = Counter()
    missing_files = unreadable = 0
    total = len(rows)
    for i, row in enumerate(rows):
        if progress is not None:
            progress(i, total)
        path = Path(row.file_path)
        if not path.is_file():
            missing_files += 1
            continue
        present, frames, problem = file_names(path)
        db = row.library()
        if present is None:
            unreadable += 1
            lacking: list[str] = [n for n in FIELDS if (db[n] or "").strip()]
        else:
            lacking = [n for n in FIELDS if (db[n] or "").strip() and n not in present]
        lost = lost_frames(row.snapshot_path, frames)
        if not lacking and not lost:
            continue
        original, created = _original_names(row.snapshot_path)
        v1 = id3v1_names(path) if frames is not None else {}
        names = {}
        for n in lacking:
            g, why = provenance(row, n, path, readable=present is not None,
                                original=original, created_tag=created, v1=v1)
            names[n] = {"group": g, "reason": why}
            reasons[f"{g}:{why}"] += 1
        group = _file_group(names, lost or [])
        groups[group] += 1
        rel = _relative(path, music_root)
        folder = rel.rsplit("/", 1)[0] if "/" in rel else "."
        folders[folder] += 1
        group_folders[(group, folder)] += 1
        snap = row.snapshot_path
        has_tag = bool(snap) and cw.original_tag(snap, even_if_stale=True) is not None
        has_pictures = bool(snap) and Path(snap).is_file()
        kept["original_tag" if has_tag else "pictures" if has_pictures else "none"] += 1
        items.append({
            "track_id": row.track_id, "path": rel, "folder": folder, "group": group,
            "missing": lacking, "names": names,
            # Names whose frame is there but empty: the repair never
            # replaces a frame, so it can't fill these.
            "empty_frames": [n for n in lacking if n in _ONE_FRAME and frames is not None
                             and any(fr.fid == _ONE_FRAME[n] for fr in frames)],
            "lost_frames": lost or [], "problem": problem,
            "library": {n: db[n] for n in lacking}, "state": row.state,
            "picture_snapshot": has_pictures, "original_tag": has_tag,
            # The file as this check read it (R7F-MEDIA-1).
            "file_key": file_key(path),
        })
    if progress is not None:
        progress(total, total)
    # Group, then folder, then path: a cut at MAX_ITEMS drops whole tails,
    # never rows from the middle of a folder that is shown.
    order = {g: i for i, g in enumerate(GROUPS)}
    items.sort(key=lambda it: (order[it["group"]], it["folder"], it["path"]))
    return {
        "checked": total, "suspects": len(items), "missing_files": missing_files,
        "unreadable": unreadable,
        "groups": {g: groups.get(g, 0) for g in GROUPS},
        "reasons": dict(sorted(reasons.items())),
        "kept": {k: kept.get(k, 0) for k in ("original_tag", "pictures", "none")},
        "folders": [{"folder": f, "count": n} for f, n in sorted(folders.items(), key=lambda x: (-x[1], x[0]))],
        "group_folders": [{"group": g, "folder": f, "count": n} for (g, f), n in sorted(
            group_folders.items(), key=lambda x: (order[x[0][0]], x[0][1]))],
        "items": items[:MAX_ITEMS], "truncated": len(items) > MAX_ITEMS,
    }


def _relative(path: Path, root: Path | None) -> str:
    if root is not None:
        try:
            return path.resolve(strict=False).relative_to(root).as_posix()
        except (ValueError, OSError):
            return path.name
    return path.as_posix()


async def run_check(*, relative: bool = False) -> dict[str, Any]:
    """Load the rows and check the files (in a worker thread)."""
    import asyncio

    from domovoi.config import settings
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        rows = await load_rows(s)
    root = Path(settings.music_dir).expanduser().resolve(strict=False) if relative else None
    return await asyncio.to_thread(check, rows, music_root=root)


_GROUP_WORDS = {"lost": "lost from the tag", "never": "never in the tag", "unknown": "can't tell"}


def _print_table(doc: dict[str, Any]) -> None:
    print(f"checked {doc['checked']} files Domovoi wrote a cover into; "
          f"{doc['suspects']} show a loss"
          + (f"; {doc['missing_files']} not found" if doc["missing_files"] else "")
          + (f"; {doc['unreadable']} with a tag that doesn't read" if doc["unreadable"] else ""))
    print("(lyrics, ReplayGain and other frames lost before 1.5.0 can't be detected: "
          "compare with a backup)")
    if not doc["items"]:
        return
    g = doc.get("groups") or {}
    print(f"lost from the tag: {g.get('lost', 0)}; never in the tag: {g.get('never', 0)}; "
          f"can't tell: {g.get('unknown', 0)}")
    print()
    print("by folder:")
    for f in doc["folders"]:
        print(f"  {f['count']:6d}  {f['folder']}")
    print()
    for it in doc["items"]:
        lib = it["library"]
        snap = ("whole original tag kept" if it["original_tag"]
                else "picture snapshot only" if it["picture_snapshot"] else "no snapshot")
        print(f"{it['path']}" + (f"  [{_GROUP_WORDS.get(it['group'], it['group'])}]" if it.get("group") else ""))
        if it["missing"]:
            names = ", ".join(f"{n}: {lib[n]!r}" for n in it["missing"])
            print(f"    missing {', '.join(it['missing'])} (the library has {names})")
        if it["lost_frames"]:
            print(f"    frames of the kept original tag no longer in the file: {', '.join(it['lost_frames'])}")
        print(f"    {snap}" + (f"; {it['problem']}" if it["problem"] else ""))
    if doc["truncated"]:
        print(f"... the first {MAX_ITEMS} of {doc['suspects']}; --json lists them the same way")


def _main(argv: list[str]) -> int:
    import asyncio

    ap = argparse.ArgumentParser(
        prog="python -m domovoi.cover_art_check",
        description="List music files Domovoi wrote a cover into that lost tag frames it can "
                    "detect (a title, artist, album, year or genre the library still has; any "
                    "frame of a kept original tag). Read-only.")
    ap.add_argument("--json", action="store_true", help="print the whole result as JSON")
    args = ap.parse_args(argv)
    doc = asyncio.run(run_check())
    if args.json:
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        _print_table(doc)
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
