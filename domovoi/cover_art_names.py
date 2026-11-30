"""Putting a title, artist and album back into MP3 files the cover check
lists (a one-off repair, owner decision 2026-11-30).

**Why it exists.** From 1.3.0 until 1.5.0 the cover writer could drop the
frames of an MP3's ID3 tag after the first frame id it didn't know
(R7-MEDIA2-3); ``domovoi/cover_art_check.py`` lists the files Domovoi
wrote a cover into whose tag now lacks a name the library still has. This
module writes those names back from the library. It is the only place
Domovoi writes names into a file, and only as this repair: it runs from
the check's list (Music → Tools → Cover art → Check files), for the files
the admin ticks, behind one confirmation. There is no setting that writes
tags in general; the standing rule (2026-11-14) that tags stay in the
database is unchanged.

**What it writes.** Into an MP3 the check listed, only the names the
check said the tag lacks, and only title (``TIT2``), artist (``TPE1``)
and album (``TALB``), never a year, genre or id. Each is a new text frame
(UTF-16 with a byte-order mark in a v2.3 tag, UTF-8 in a v2.4 tag, flags
0) appended after the existing frames. An existing frame is never
replaced or joined: a field whose frame is there at all (even empty, and
for the artist also a ``TPE2`` with text) is left alone. Text is the
library's value, stripped, with no NUL or other control character, at
most :data:`MAX_TEXT` characters; anything else is not written. Some of
these names may never have been in the file's tag (the library also names
songs from the file name and from song recognition); the confirmation
says so, with the check's "lost / never / can't tell" counts.

**How it is made safe.** Through the cover writer's own machinery
(``domovoi/cover_art_writer.py``): the tag must walk strictly to its end
(:func:`cover_art_writer._walk_id3`) or the file is skipped byte for byte;
the new tag is every current frame, byte for byte and in order, plus the
new ones; it is written to a copy beside the file, read back (every frame,
the audio hash, the length, and the library's reader finding exactly the
expected title, artist and album), the file must not have changed since it
was read, then one rename; read once more in place, and on any difference
the previous tag is put back and the file is reported as skipped.

**Undo.** Before the write, the file's whole current tag is kept as
``~/.domovoi/cover_art/originals/<track>-<hash>.names.tag`` with a
``.names.json`` beside it (the run, the frames added, the tag's hash
before and after; the same folder as the cover snapshots, which these
names never collide with). :func:`undo_names` puts the kept tag back
exactly when the file's tag is still what the repair wrote; otherwise
(a tagger changed it since) it takes out only the frames the repair added
whose bytes still match, and keeps everything else; when neither is
possible it refuses. A record still marked pending whose file's tag is
the one it was about to replace (a run that stopped between the record and
the rename) is stale: it blocks nothing, and Undo drops it. Every file of
one run shares a run id, so a whole run
can be undone (:func:`run_snapshots`). Cover Undo and names Undo are
independent: each restores a whole tag only when the file's tag is
exactly what it wrote. (The library's own ``library_tag_changes`` history
is not used: this repair changes no library row, only files.)
"""

from __future__ import annotations

import base64
import hashlib
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from domovoi import cover_art_writer as cw
from domovoi.cover_art_check import FIELDS, _has_text, originals_dir

#: The names this repair writes, and the frame each goes into.
WRITTEN: dict[str, str] = {"title": "TIT2", "artist": "TPE1", "album": "TALB"}
#: Longest name written, in characters.
MAX_TEXT = 1024
#: Seconds between two files of a run (a paced job, like the check).
PACE_SEC = 0.2
#: Most files one run takes (the check lists at most this many).
MAX_FILES = 1000

_SUFFIX = ".names.json"


def names_snapshot_path(track_id: int, file_path: str, folder: Path | None = None) -> Path:
    """Where a file's names snapshot is kept (beside the cover snapshots)."""
    h = hashlib.sha256(str(file_path).encode("utf-8")).hexdigest()[:16]
    return (folder or originals_dir()) / f"{int(track_id)}-{h}{_SUFFIX}"


def clean_value(value: Any) -> str | None:
    """The text written for a name, or None when it can't be: not text,
    empty, too long, or holding a control character (a NUL would split the
    frame into several values)."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not v or len(v) > MAX_TEXT or any(ord(c) < 32 or ord(c) == 127 for c in v):
        return None
    return v


def text_body(value: str, version: int) -> bytes:
    """An ID3 text frame's body: UTF-8 in a v2.4 tag, UTF-16 with a BOM in
    a v2.3 one (v2.3 has no UTF-8)."""
    if version == 4:
        return b"\x03" + value.encode("utf-8")
    return b"\x01" + value.encode("utf-16")


@dataclass
class NamesResult:
    fields: list[str]
    size: int
    mtime_ns: int
    snapshot_path: str


def put_names(path: Path, names: dict[str, str], *, snapshot_path: Path,
              run_id: str, track_id: int, expect_file_key: str | None = None) -> NamesResult:
    """Append the ``names`` (``{"title" | "artist" | "album": text}``) the
    file's tag has no frame for (module docstring). Raises
    :class:`cover_art_writer.CoverWriteSkipped` when the file is left as it
    was. Blocking.

    ``expect_file_key``: the file as the check that listed it read it
    (``cover_art_check.file_key``). When given, a file whose size,
    modification time or tag differs now is left alone: it was replaced or
    changed since the check, and the names were meant for the file that
    was listed (R7F-MEDIA-1)."""
    from domovoi import media_tags

    path = Path(path)
    if cw.writable_kind(path) != "id3":
        raise cw.CoverWriteSkipped("Domovoi puts names back only into MP3 files it can write")
    cw._check_writable(path)
    old = cw.read_snapshot(snapshot_path)
    stat_before = cw._stat_key(path)
    parsed = cw._parse(path, "id3")          # the strict walk, or skipped
    if expect_file_key is not None:
        from domovoi.cover_art_check import file_key_of

        if file_key_of(stat_before[0], stat_before[1], parsed.raw) != expect_file_key:
            raise cw.CoverWriteSkipped("the file changed since the check; check the files again")
    if old is not None and not old.get("undone") and not _stale(old, parsed):
        raise cw.CoverWriteSkipped("names were put back into this file already; undo that first")
    try:
        before = cw._names(media_tags.read(path))
    except Exception as e:  # noqa: BLE001 — TagError, a budget: not read safely
        raise cw.CoverWriteSkipped("Domovoi can't read the file's tags") from e
    expected = list(before)
    new: list[cw._Frame] = []
    fields: list[str] = []
    for i, field in enumerate(("title", "artist", "album")):
        if field not in names:
            continue
        fid = WRITTEN[field]
        if any(fr.fid == fid for fr in parsed.frames) or _has_text(parsed.frames, FIELDS[field]):
            continue                          # never replaced, never doubled
        value = clean_value(names[field])
        if value is None:
            continue
        new.append(cw._Frame(fid, 0, text_body(value, parsed.version)))
        fields.append(field)
        expected[i] = value
    if not new:
        raise cw.CoverWriteSkipped("the file has these names already")
    before_sha = cw._sha(parsed.raw)
    snap: dict[str, Any] = {
        "kind": "names", "track_id": int(track_id), "file_path": str(path), "run_id": run_id,
        "at": time.time(), "fields": fields,
        "added": [{"id": f.fid, "body": base64.b64encode(f.body).decode("ascii")} for f in new],
        "before_tag_sha256": before_sha, "pending": True,
    }
    snapshot_path = Path(snapshot_path)
    cw._write_bytes(cw.tag_snapshot_path(snapshot_path), parsed.raw)
    cw._write_json(snapshot_path, snap)
    try:
        size, mtime = cw._replace_head(path, parsed, [*parsed.frames, *new], stat_before, None,
                                       expect_names=(expected[0], expected[1], expected[2]))
    except BaseException:
        # Left as it was (the usual case): no record. Changed after all
        # (the put-back itself failed): the record stays, for Undo.
        try:
            now_sha = cw._sha(cw._parse(path, "id3").raw)
        except (OSError, cw.CoverWriteSkipped):
            now_sha = None
        if now_sha == before_sha:
            cw._unlink(snapshot_path)
            cw._unlink(cw.tag_snapshot_path(snapshot_path))
        raise
    snap.pop("pending", None)
    try:
        snap["written_tag_sha256"] = cw._sha(cw._parse(path, "id3").raw)
    except (OSError, cw.CoverWriteSkipped):
        pass                                  # Undo then takes out the added frames only
    try:
        cw._write_json(snapshot_path, snap)
    except OSError:
        pass
    return NamesResult(fields, size, mtime, str(snapshot_path))


def _stale(snap: dict[str, Any], parsed: Any) -> bool:
    """A record left by a run that stopped between the record and the
    rename (a crash, a power cut): still ``pending``, and the file's tag is
    exactly the one it was about to replace, so nothing was written."""
    return bool(snap.get("pending")) and snap.get("before_tag_sha256") == cw._sha(parsed.raw)


def _kept_tag(snapshot_path: Path, snap: dict[str, Any]) -> bytes | None:
    try:
        data = cw.tag_snapshot_path(snapshot_path).read_bytes()
    except OSError:
        return None
    return data if cw._sha(data) == snap.get("before_tag_sha256") else None


def undo_names(path: Path, snapshot_path: Path) -> list[str]:
    """Take the names the repair added out of the file again (module
    docstring); returns the fields taken out. Raises
    :class:`cover_art_writer.CoverWriteSkipped` when that can't be done
    safely. Blocking."""
    from domovoi import media_tags

    path = Path(path)
    snapshot_path = Path(snapshot_path)
    snap = cw.read_snapshot(snapshot_path)
    if snap is None or snap.get("kind") != "names" or snap.get("undone"):
        raise cw.CoverWriteSkipped("Domovoi put no names into this file")
    if cw.writable_kind(path) != "id3":
        raise cw.CoverWriteSkipped("the file is no longer one Domovoi wrote")
    cw._check_writable(path)
    stat_before = cw._stat_key(path)
    parsed = cw._parse(path, "id3")
    if _stale(snap, parsed):
        # Nothing was written: the record goes, and so does the run's claim.
        cw._unlink(snapshot_path)
        cw._unlink(cw.tag_snapshot_path(snapshot_path))
        raise cw.CoverWriteSkipped("Domovoi put no names into this file (its run stopped first)")
    added = [(str(a["id"]), base64.b64decode(a["body"])) for a in snap.get("added") or []]
    kept = _kept_tag(snapshot_path, snap)
    fields = list(snap.get("fields") or [])
    if kept is not None and snap.get("written_tag_sha256") == cw._sha(parsed.raw):
        cw._replace_head(path, parsed, [], stat_before, None, head=kept)
    else:
        left = list(added)
        keep: list[cw._Frame] = []
        removed: list[str] = []
        for fr in parsed.frames:
            if (fr.fid, fr.body) in left:
                left.remove((fr.fid, fr.body))
                removed.append(fr.fid)
            else:
                keep.append(fr)
        if not removed:
            raise cw.CoverWriteSkipped("the names Domovoi added are no longer in the file")
        try:
            before = cw._names(media_tags.read(path))
        except Exception as e:  # noqa: BLE001
            raise cw.CoverWriteSkipped("Domovoi can't read the file's tags") from e
        # The reader takes a field's first frame; ours came last, so with
        # another frame of that id still there its value stays. With none
        # left the reader may fall back to an ID3v1 tag at the end of the
        # file, so that field is left to the frame check (every frame, ids
        # and bytes, exactly as meant).
        expected = [cw.ANY_NAME if (fid in removed and not any(f.fid == fid for f in keep)) else v
                    for v, fid in zip(before, ("TIT2", "TPE1", "TALB"), strict=True)]
        if not keep and kept == b"":
            parsed.created = True             # the file had no tag: none again
        cw._replace_head(path, parsed, keep, stat_before, None,
                         expect_names=(expected[0], expected[1], expected[2]))
        by_id = {v: k for k, v in WRITTEN.items()}
        fields = [by_id[f] for f in removed if f in by_id]
    snap["undone"] = True
    snap["undone_at"] = time.time()
    try:
        cw._write_json(snapshot_path, snap)
    except OSError:
        pass
    return fields


def run_snapshots(run_id: str | None = None, folder: Path | None = None) -> list[tuple[Path, dict[str, Any]]]:
    """``(snapshot path, record)`` of every names snapshot (of ``run_id``
    only, when given), oldest first."""
    folder = folder or originals_dir()
    out: list[tuple[Path, dict[str, Any]]] = []
    try:
        paths = sorted(folder.glob(f"*{_SUFFIX}"))
    except OSError:
        return out
    for p in paths:
        snap = cw.read_snapshot(p)
        if not snap or snap.get("kind") != "names":
            continue
        if run_id is not None and snap.get("run_id") != run_id:
            continue
        # The record must be the one its name says (track id and path hash).
        if p != names_snapshot_path(int(snap.get("track_id") or 0), str(snap.get("file_path")), folder):
            continue
        out.append((p, snap))
    out.sort(key=lambda x: (x[1].get("at") or 0, x[0].name))
    return out


def list_runs(folder: Path | None = None) -> list[dict[str, Any]]:
    """The runs, newest first: ``{run_id, at, files, undone}``."""
    runs: dict[str, dict[str, Any]] = {}
    for _p, snap in run_snapshots(None, folder):
        rid = str(snap.get("run_id") or "")
        r = runs.setdefault(rid, {"run_id": rid, "at": snap.get("at"), "files": 0, "undone": 0})
        r["files"] += 1
        r["undone"] += 1 if snap.get("undone") else 0
        if snap.get("at") is not None and (r["at"] is None or snap["at"] < r["at"]):
            r["at"] = snap["at"]
    return sorted(runs.values(), key=lambda r: -(r["at"] or 0))


# ─── the plan (what the confirmation shows, and what a run writes) ───────


def plan_digest(files: list[dict[str, Any]]) -> str:
    """A hash of exactly what a run would write (file, path, names): the
    confirmation sends it back, and a run whose plan differs is refused."""
    import json

    # The file's key too: the confirmation is bound to the file the check
    # read, not only to its path (R7F-MEDIA-1).
    body = [[f["track_id"], f["path"], sorted(f["names"].items()), f.get("file_key")]
            for f in files]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False).encode("utf-8")).hexdigest()


def plan(result: dict[str, Any] | None, track_ids: Iterable[int]) -> dict[str, Any]:
    """What a run would write for ``track_ids``, from the check's
    ``result`` (``cover_art_check.check``): only files it listed, only
    the title, artist and album it said the tag lacks, with the library's
    value. ``files`` in the check's order (group, folder, path); counts per
    folder, per group, in total; ``left_out`` with a reason each."""
    from domovoi.cover_art_check import GROUPS

    items = (result or {}).get("items") or []
    by_id = {int(it["track_id"]): it for it in items}
    wanted = list(dict.fromkeys(int(t) for t in track_ids))
    chosen = set(wanted)
    files: list[dict[str, Any]] = []
    left_out: list[dict[str, Any]] = []
    for it in items:
        tid = int(it["track_id"])
        if tid not in chosen:
            continue
        if not str(it["path"]).lower().endswith(".mp3"):
            left_out.append({"track_id": tid, "path": it["path"], "reason": "not an MP3 file"})
            continue
        if it.get("problem"):
            left_out.append({"track_id": tid, "path": it["path"], "reason": "its tag doesn't read"})
            continue
        names = {}
        blocked = set(it.get("empty_frames") or [])
        for n in it.get("missing") or []:
            v = clean_value((it.get("library") or {}).get(n)) if n in WRITTEN else None
            if v is not None and n not in blocked:
                names[n] = v
        if not names:
            left_out.append({"track_id": tid, "path": it["path"], "reason": (
                "its tag has an empty frame for that name, which Domovoi doesn't replace"
                if blocked else "no title, artist or album to put back")})
            continue
        info = it.get("names") or {}
        files.append({
            "track_id": tid, "path": it["path"], "folder": it["folder"],
            "file_key": it.get("file_key"),
            "group": it.get("group") or "unknown", "names": names,
            "name_groups": {n: (info.get(n) or {}).get("group", "unknown") for n in names},
        })
    for tid in wanted:
        if tid not in by_id:
            left_out.append({"track_id": tid, "path": None, "reason": "not in the check's list"})
    folders: dict[str, int] = {}
    groups = {g: 0 for g in GROUPS}
    name_groups = {g: 0 for g in GROUPS}
    for f in files:
        folders[f["folder"]] = folders.get(f["folder"], 0) + 1
        groups[f["group"]] = groups.get(f["group"], 0) + 1
        for g in f["name_groups"].values():
            name_groups[g] = name_groups.get(g, 0) + 1
    return {
        "digest": plan_digest(files),
        "files": files, "total": len(files), "names": sum(len(f["names"]) for f in files),
        "folders": [{"folder": k, "count": v} for k, v in folders.items()],
        "groups": groups, "name_groups": name_groups,
        # Names that may never have been in the file's tag.
        "maybe_new": name_groups.get("never", 0) + name_groups.get("unknown", 0),
        "left_out": left_out,
    }


__all__ = [
    "MAX_FILES",
    "MAX_TEXT",
    "PACE_SEC",
    "WRITTEN",
    "NamesResult",
    "clean_value",
    "list_runs",
    "names_snapshot_path",
    "plan",
    "plan_digest",
    "put_names",
    "run_snapshots",
    "text_body",
    "undo_names",
]
