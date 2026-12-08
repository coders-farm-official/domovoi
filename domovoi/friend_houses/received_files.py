"""The received mark on files (1.6.0, P3; V113 ``friend_received_files``).

Design note 1.6.0/FRIEND-SHARES.md 1.7 and 2.4, security design read F1
and F2. A file in Files that came from a friend house, or that Files made
from one, has a row here, keyed by its library (the real id: Documents
and Other are one folder) and its path inside it.

**What it does, wherever the file is moved:**

* every send path leaves it out (``409 received_item`` when only marked
  items were named): Files "Send to a friend", album shares, one-off
  photos (:func:`domovoi.friend_houses.shares.pick` reads it too);
* while the row says the bytes are the friend's (``rebuilt`` false), the
  house's own readers stay away (:func:`raw` and :func:`raw_rels`, read by
  the thumbnails, the video posters, the media catalogue, reading aloud,
  printing, the music indexer and the Documents editor's server-side
  parsers). A person who opens it gets it through their own browser.

**Keeping it right** (Files calls these after each write): a move follows
(:func:`follow_move`), a delete drops (:func:`drop`), a zip, an import or
an extract of a marked file gets its own row (:func:`derive`,
:func:`derive_tree`, :func:`derive_into`). Only "Make my own copy" makes a
file with no row: it is a courtesy, not a lock (F1), and a download and a
new upload carry no mark either.
"""

from __future__ import annotations

import unicodedata
from typing import Any, Iterable

from sqlalchemy import text

from domovoi.friend_houses import file_flags

_COLS = "id, library_id, rel_path, friend_id, friend_name, flag, rebuilt, share_id, house_key"


def _row(r: Any) -> dict[str, Any]:
    return {"id": int(r[0]), "library_id": r[1], "rel_path": r[2], "friend_id": r[3], "friend_name": r[4],
            "flag": r[5], "rebuilt": bool(r[6]), "share_id": bytes(r[7]) if r[7] is not None else None,
            "house_key": bytes(r[8]) if r[8] is not None else None}


def _norm(rel: str) -> str:
    return str(rel or "").replace("\\", "/").strip("/")


def key(rel: str) -> str:
    """How a path is compared with a mark: NFC and lower case. A volume that
    ignores case or folds Unicode (APFS on a Mac; FAT, exFAT and NTFS
    drives) opens "From X/Theirs.TXT" as the file marked "From X/theirs.txt",
    so every gate compares this way, on every volume. On one that tells them
    apart, a file named like a received one only in case is treated as
    received too: the careful side (review of a5dddfa1c, item 5)."""
    return unicodedata.normalize("NFC", _norm(rel)).lower()


#: The same comparison in SQL (an index on V113 covers it).
_KEY = "lower(normalize(rel_path, NFC))"
_ASK = "lower(normalize(CAST(:r AS text), NFC))"


async def lookup(s: Any, library_id: str, rel: str) -> dict[str, Any] | None:
    """The mark on this file (however its path is spelled), or None."""
    r = (await s.execute(text(
        f"SELECT {_COLS} FROM friend_received_files WHERE library_id = :l AND {_KEY} = {_ASK} "
        "ORDER BY rebuilt, id LIMIT 1"), {"l": library_id, "r": _norm(rel)})).first()
    return _row(r) if r is not None else None


async def lookups(s: Any, library_id: str, rels: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The marks on these files (a browse page), by the path asked."""
    rels = [_norm(x) for x in rels]
    if not rels:
        return {}
    cols = ", ".join(f"f.{c.strip()}" for c in _COLS.split(","))
    rows = await s.execute(text(
        f"SELECT x, {cols} FROM unnest(CAST(:r AS text[])) AS x JOIN friend_received_files f "
        f"ON f.library_id = :l AND lower(normalize(f.rel_path, NFC)) = lower(normalize(x, NFC)) "
        "ORDER BY f.rebuilt DESC, f.id DESC"), {"l": library_id, "r": rels})
    return {r[0]: _row(r[1:]) for r in rows}


async def under(s: Any, library_id: str, rel: str) -> list[dict[str, Any]]:
    """The marks on this file, or on every file inside this folder."""
    rel = _norm(rel)
    if not rel:
        rows = await s.execute(text(f"SELECT {_COLS} FROM friend_received_files WHERE library_id = :l"),
                               {"l": library_id})
    else:
        rows = await s.execute(text(
            f"SELECT {_COLS} FROM friend_received_files WHERE library_id = :l "
            f"AND ({_KEY} = {_ASK} OR starts_with({_KEY}, {_ASK} || '/'))"), {"l": library_id, "r": rel})
    return [_row(r) for r in rows]


def _tail(rel: str, prefix: str) -> str:
    """``rel`` (a mark's path, inside ``prefix`` however that is spelled)
    after ``prefix``: by segments, since case folding can change lengths."""
    n = len([x for x in prefix.split("/") if x])
    rest = rel.split("/")[n:]
    return ("/" + "/".join(rest)) if rest else ""


async def raw(s: Any, library_id: str, rel: str) -> bool:
    """True while this file is marked and its bytes are the friend's: the
    house's own readers stay away (F2)."""
    m = await lookup(s, library_id, rel)
    return m is not None and not m["rebuilt"]


async def raw_rels(s: Any, library_id: str) -> set[str]:
    """Every file of this library whose bytes are a friend's, as
    :func:`key` spells them (walkers skip a file when ``key(rel)`` is in it)."""
    return {key(str(r[0])) for r in await s.execute(text(
        "SELECT rel_path FROM friend_received_files WHERE library_id = :l AND NOT rebuilt"), {"l": library_id})}


async def raw_now(library_id: str, rel: str) -> bool:
    """:func:`raw` in its own session (a reader with no session at hand).
    A database that can't answer counts as marked: the reader stays away."""
    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            return await raw(s, library_id, rel)
    except Exception:  # noqa: BLE001 — no answer: the careful one
        return True


async def raw_rels_now(library_id: str) -> set[str] | None:
    """:func:`raw_rels` in its own session; None when it can't be read (the
    caller then reads nothing it can't vouch for)."""
    from domovoi.db.session import session_scope

    try:
        async with session_scope() as s:
            return await raw_rels(s, library_id)
    except Exception:  # noqa: BLE001
        return None


async def unless_received(library_id: str, root: Any, target: Any, make: Any) -> Any:
    """A thumbnail or poster maker, guarded: for a file marked as received
    whose bytes are the friend's, nothing is made in the house (``"failed"``,
    the glyph tile) and the file is never opened (F2). ``make()`` otherwise."""
    from pathlib import Path

    try:
        rel = Path(target).resolve(strict=False).relative_to(Path(root).resolve(strict=False)).as_posix()
    except (ValueError, OSError):
        rel = None
    if rel is not None and await raw_now(library_id, rel):
        return "failed"
    return await make()


async def record(s: Any, library_id: str, rel: str, *, friend_id: str | None, house_key: bytes | None,
                 friend_name: str, share_id: bytes | None, flag: str = "none", rebuilt: bool = False,
                 derived_from: int | None = None) -> int:
    """Mark a file (an arrival, or a file Files made from a marked one)."""
    return int((await s.execute(text(
        "INSERT INTO friend_received_files (library_id, rel_path, friend_id, house_key, friend_name, share_id, "
        "flag, rebuilt, derived_from) VALUES (:l, :r, :f, :h, :n, :s, :fl, :rb, :d) "
        "ON CONFLICT (library_id, rel_path) DO UPDATE SET friend_id = EXCLUDED.friend_id, "
        "house_key = EXCLUDED.house_key, friend_name = EXCLUDED.friend_name, share_id = EXCLUDED.share_id, "
        "flag = EXCLUDED.flag, rebuilt = EXCLUDED.rebuilt, derived_from = EXCLUDED.derived_from, "
        "received_at = now() RETURNING id"),
        {"l": library_id, "r": _norm(rel), "f": friend_id, "h": house_key, "n": (friend_name or "a friend")[:60],
         "s": share_id, "fl": flag if flag in file_flags.FLAGS else "none", "rb": rebuilt,
         "d": derived_from})).scalar())


async def follow_move(s: Any, src_lib: str, src_rel: str, dst_lib: str, dst_rel: str) -> int:
    """A file or folder moved (or renamed): the marks go with it."""
    src_rel, dst_rel = _norm(src_rel), _norm(dst_rel)
    if (src_lib, src_rel) == (dst_lib, dst_rel):
        return 0
    rows = await under(s, src_lib, src_rel)
    for m in rows:
        new = dst_rel + _tail(m["rel_path"], src_rel)
        # Whatever stood at the new path before has gone (a move never
        # replaces a file): its stale mark goes too.
        await s.execute(text("DELETE FROM friend_received_files WHERE library_id = :l AND rel_path = :r "
                             "AND id <> :i"), {"l": dst_lib, "r": new, "i": m["id"]})
        await s.execute(text("UPDATE friend_received_files SET library_id = :l, rel_path = :r WHERE id = :i"),
                        {"l": dst_lib, "r": new, "i": m["id"]})
    return len(rows)


async def drop(s: Any, library_id: str, rel: str) -> int:
    """A file or folder was deleted: its marks go."""
    rel = _norm(rel)
    if not rel:
        return 0
    r = await s.execute(text(
        f"DELETE FROM friend_received_files WHERE library_id = :l AND ({_KEY} = {_ASK} "
        f"OR starts_with({_KEY}, {_ASK} || '/'))"), {"l": library_id, "r": rel})
    return int(r.rowcount or 0)


def _worst(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The source row a new file takes its mark from: the worst flag."""
    return sorted(rows, key=lambda m: (file_flags.FLAGS.index(m["flag"]) if m["flag"] in file_flags.FLAGS else 0,
                                       not m["rebuilt"]), reverse=True)[0]


async def derive(s: Any, sources: list[tuple[str, str]], dst_lib: str, dst_rel: str) -> int | None:
    """A new file made from these files or folders (a zip): when any of
    them is marked, the new file is marked too, from the same friend, with
    the worst item's flag (F1). The new row's id, or None."""
    rows: list[dict[str, Any]] = []
    for lib, rel in sources:
        rows += await under(s, lib, rel)
    if not rows:
        return None
    src = _worst(rows)
    return await record(s, dst_lib, dst_rel, friend_id=src["friend_id"], house_key=src["house_key"],
                        friend_name=src["friend_name"], share_id=None, flag=src["flag"],
                        rebuilt=all(m["rebuilt"] for m in rows) and dst_rel.lower().endswith(
                            (".jpg", ".jpeg", ".png")), derived_from=src["id"])


async def derive_tree(s: Any, src_lib: str, src_rel: str, dst_lib: str, dst_rel: str) -> int:
    """A copy of a file or folder (an import): every marked file in it has
    a marked copy (F1)."""
    src_rel, dst_rel = _norm(src_rel), _norm(dst_rel)
    n = 0
    for m in await under(s, src_lib, src_rel):
        await record(s, dst_lib, dst_rel + _tail(m["rel_path"], src_rel), friend_id=m["friend_id"],
                     house_key=m["house_key"], friend_name=m["friend_name"], share_id=None, flag=m["flag"],
                     rebuilt=m["rebuilt"], derived_from=m["id"])
        n += 1
    return n


async def derive_into(s: Any, src_lib: str, src_rel: str, dst_lib: str,
                      rels: Iterable[str] | dict[str, str]) -> int:
    """Files unpacked from a marked zip (an extract): every one of them is
    marked (F1). Their bytes are the friend's, whatever the zip's flag.
    ``rels`` may map each path to its own flag (``file_flags.of_file``)."""
    m = await lookup(s, src_lib, src_rel)
    if m is None:
        return 0
    flags = rels if isinstance(rels, dict) else {r: "none" for r in rels}
    n = 0
    for rel, flag in flags.items():
        await record(s, dst_lib, rel, friend_id=m["friend_id"], house_key=m["house_key"],
                     friend_name=m["friend_name"], share_id=None, flag=flag, rebuilt=False, derived_from=m["id"])
        n += 1
    return n


def public(m: dict[str, Any] | None) -> dict[str, Any]:
    """What a browse entry says about a mark: ``from_friend`` (the friend's
    name, or None) and ``flag`` (None when there's nothing to say)."""
    if m is None:
        return {"from_friend": None, "flag": None}
    return {"from_friend": m["friend_name"], "flag": m["flag"] if m["flag"] != "none" else None,
            "flag_text": file_flags.FLAG_TEXT.get(m["flag"])}
