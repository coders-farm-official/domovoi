"""Faces and people (1.5.0, design MEDIA-UNDERSTANDING §6; owner answers
2026-11-22). Off by default; an admin turns it on.

**What is stored.** Per face (``media_faces``): the item, the time in a
video (``at_s`` to ``end_s``: one appearance, from the first sighting to
the last; both None for a photo), the box as fractions of the picture,
the detector's quality figure, the 128-number SFace embedding (512 bytes,
float32, as voice profiles are kept) and where it is grouped. Groups
(``face_groups``) link to the same ``people`` rows voice ID uses; an
unnamed group is nobody's. Nothing leaves the server, there is no export
of any of it (backups include it, as ordinary tables), and no route ever
answers with an embedding or a centroid.

**Grouping** (:func:`assign`, as each face arrives):

1. A face that matches the denylist (``face_denylist``: people who said
   "forget my face") is not stored at all.
2. It is suggested for the closest NAMED person whose centroid (of their
   confirmed faces) is at least :data:`NAMED_MATCH` similar, unless the
   face was already said not to be them. Suggested, not confirmed.
3. Otherwise it joins the closest unnamed group at :data:`GROUP_MATCH`.
4. Otherwise it starts a new unnamed group.

Each night :func:`regroup` takes the faces nobody confirmed (the newest
:data:`REGROUP_MAX_FACES`) and does it again over that set (connected
components of the pairs above :data:`GROUP_MATCH`: a blocked neighbour
search in a short-lived child process whose maths library runs on one
thread (:mod:`~domovoi.media_understanding.regroup_worker`), pausing
while a voice turn runs; the night is marked done before it starts):
**confirmed faces never move.** A component keeps the group most of it was in, so
groups keep their ids and the household's "hide".

**Strangers.** Unnamed groups are nobody's and the household is never
asked about them (there is no "who is this?" anywhere). Groups of fewer
than :data:`SHOWN_MIN_FACES` faces aren't listed unless asked ("show
more"); hidden groups are listed for admins only.

**Training** (:mod:`web.backend.api.faces` holds the tiers): name a group
(link it to a person: an existing one or a new, face-only ``people``
row), confirm a face, "not this person" (a negative for that person,
never suggested for them again), hide, merge, split. Every one feeds the
next :func:`assign` and :func:`regroup`: centroids are recomputed, a
rejection is kept on the face, a split face is pinned where it was put.

**Forget my face** (:func:`forget_person`): every face row and group of
the person goes, and one averaged embedding tied to nobody goes on the
denylist, so new photos of them aren't grouped or suggested (as
``voice_denylist`` does for voices). Any remaining face that matches the
signature goes too. Their photos stay.

**Faces off** (:func:`delete_all`): every face and group goes; turning
faces on again starts from zero. The denylist stays: it is the people who
asked not to be learned, tied to no one, and keeping it is what makes
their "forget my face" hold if faces are turned on again.

Writes happen only while the switch is on, checked under a share lock on
the switch row in the same transaction (:func:`_faces_on_locked`), so a
face stored at the moment an admin turns faces off is deleted with the
rest rather than left behind.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import shutil
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from sqlalchemy import text

from domovoi.media_understanding import face_models, search, switches
from domovoi.media_understanding.face_engine import EMBED_DIM, FaceEngine, Found, load_picture, unit

log = logging.getLogger(__name__)

MODEL = face_models.MODEL_TAG

#: SFace's documented same-person cosine threshold is 0.363; these start a
#: margin above it (design §6: tune on real household photos before release).
NAMED_MATCH = 0.45
GROUP_MATCH = 0.40
#: The denylist is matched more loosely: a near miss is a face not learned.
DENY_MATCH = 0.363
#: Unnamed groups smaller than this are behind "show more".
SHOWN_MIN_FACES = 3
#: Video: at most one frame every 2 s gets the detector (design §2), and a
#: face seen again within 30 s of its last sighting is the same appearance
#: (one row from its first moment, ``at_s``, to its last, ``end_s``, the
#: best-quality look kept).
VIDEO_MIN_GAP_S = 2.0
APPEARANCE_GAP_S = 30.0
APPEARANCE_MATCH = 0.5
REGROUP_CHUNK = 2048

#: household_settings row for the faces bookkeeping (not a switch): the
#: model fetch's last error, whether the library was queued again for
#: faces once the models arrived, and the night of the last re-group.
STATE_KEY = "media_faces_state"

ANALYSER = "faces"
CODE_MODELS = "faces-models-missing"
CODE_TOO_LARGE = "faces-photo-too-large"
CODE_UNREADABLE = "faces-photo-unreadable"
CODE_FORMAT = "faces-format-unsupported"
#: The largest photo the face stage reads (the caption stage's cap,
#: domovoi/media_understanding/photos.py ``MAX_PHOTO_BYTES``).
MAX_FACE_PHOTO_BYTES = 80 * 1024 * 1024
#: Photo extensions the face stage decodes (``image_safety.LIBRARY_FORMATS``).
FACE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif"})


class FacesOff(Exception):
    """Faces are turned off: nothing is stored."""


class Refused(ValueError):
    """A training action that can't be done as asked (409 / 404 / 422)."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


# ─── vectors ─────────────────────────────────────────────────────────────


def to_bytes(v: np.ndarray) -> bytes:
    return np.asarray(v, dtype=np.float32).reshape(-1).tobytes()


def from_bytes(b: bytes | memoryview | None) -> np.ndarray | None:
    if b is None:
        return None
    a = np.frombuffer(bytes(b), dtype=np.float32)
    return a if a.shape == (EMBED_DIM,) else None


def mean_unit(vs: Iterable[np.ndarray]) -> np.ndarray | None:
    m = [v for v in vs if v is not None]
    if not m:
        return None
    return unit(np.mean(np.stack(m), axis=0))


# ─── bookkeeping ─────────────────────────────────────────────────────────


async def read_state(s: Any) -> dict[str, Any]:
    v = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"),
                         {"k": STATE_KEY})).scalar()
    if isinstance(v, str):
        v = json.loads(v)
    return dict(v) if isinstance(v, dict) else {}


async def write_state(s: Any, **changes: Any) -> dict[str, Any]:
    st = {**await read_state(s), **changes}
    await s.execute(text(
        "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS JSONB)) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"),
        {"k": STATE_KEY, "v": json.dumps(st)})
    return st


async def _faces_on_locked(s: Any) -> bool:
    """The switch, read under a share lock on its row: an admin's "faces
    off" (which writes that row, then deletes) waits for this transaction,
    or this one waits for it and sees faces off."""
    v = (await s.execute(text(
        "SELECT value FROM household_settings WHERE key = :k FOR SHARE"), {"k": switches.KEY})).scalar()
    return bool(switches.normalize(v)["faces"])


# ─── groups and centroids ────────────────────────────────────────────────


@dataclass
class Group:
    id: int
    person_id: int | None
    hidden: bool
    centroid: np.ndarray


async def _groups(s: Any) -> list[Group]:
    """This house's own groups and the named ones: a group of a friend's
    received faces is never one a face of this house's photos joins."""
    rows = (await s.execute(text(
        "SELECT id, person_id, hidden, centroid FROM face_groups WHERE model = :m AND centroid IS NOT NULL "
        "AND (from_house IS NULL OR person_id IS NOT NULL)"),
        {"m": MODEL})).all()
    out = []
    for r in rows:
        c = from_bytes(r[3])
        if c is not None:
            out.append(Group(int(r[0]), r[1], bool(r[2]), c))
    return out


async def _denylist(s: Any) -> np.ndarray:
    rows = (await s.execute(text("SELECT embedding FROM face_denylist WHERE model = :m"), {"m": MODEL})).all()
    vs = [v for v in (from_bytes(r[0]) for r in rows) if v is not None]
    return np.stack(vs) if vs else np.zeros((0, EMBED_DIM), dtype=np.float32)


def denied(deny: np.ndarray, emb: np.ndarray) -> bool:
    return bool(len(deny)) and float((deny @ emb).max()) >= DENY_MATCH


async def refresh(s: Any, group_ids: Iterable[int | None]) -> None:
    """Recompute these groups' centroids (a named group: its confirmed
    faces, else all of them; an unnamed one: all of them) and delete any
    group left with no face."""
    ids = sorted({int(g) for g in group_ids if g is not None})
    if not ids:
        return
    rows = (await s.execute(text(
        "SELECT g.id, g.person_id, f.embedding, f.confirmed FROM face_groups g "
        "LEFT JOIN media_faces f ON f.group_id = g.id WHERE g.id = ANY(:ids)"), {"ids": ids})).all()
    by: dict[int, tuple[Any, list[np.ndarray], list[np.ndarray]]] = {}
    for gid, pid, emb, conf in rows:
        _p, all_, confirmed = by.setdefault(int(gid), (pid, [], []))
        v = from_bytes(emb)
        if v is not None:
            all_.append(v)
            if conf:
                confirmed.append(v)
    empty = []
    for gid, (pid, all_, confirmed) in by.items():
        if not all_:
            empty.append(gid)
            continue
        c = mean_unit(confirmed if (pid is not None and confirmed) else all_)
        await s.execute(text("UPDATE face_groups SET centroid = :c, model = :m, updated_at = now() WHERE id = :g"),
                        {"c": to_bytes(c), "m": MODEL, "g": gid})
    if empty:
        await s.execute(text("DELETE FROM face_groups WHERE id = ANY(:ids)"), {"ids": empty})


async def _new_group(s: Any, centroid: np.ndarray, *, person_id: int | None = None,
                     hidden: bool = False) -> int:
    return int((await s.execute(text(
        "INSERT INTO face_groups (person_id, hidden, centroid, model) VALUES (:p, :h, :c, :m) RETURNING id"),
        {"p": person_id, "h": hidden, "c": to_bytes(centroid), "m": MODEL})).scalar())


async def _person_group(s: Any, person_id: int, centroid: np.ndarray | None = None) -> int:
    """The person's group (the oldest, when an older install made more),
    made when they have none."""
    gid = (await s.execute(text(
        "SELECT id FROM face_groups WHERE person_id = :p AND model = :m ORDER BY id LIMIT 1"),
        {"p": person_id, "m": MODEL})).scalar()
    if gid is not None:
        return int(gid)
    return await _new_group(s, centroid if centroid is not None else np.zeros(EMBED_DIM, np.float32),
                            person_id=person_id)


def choose(groups: list[Group], emb: np.ndarray, rejected: Iterable[int] = ()) -> tuple[Group | None, bool]:
    """Where a free face goes: ``(group, suggested_for_its_person)``, or
    ``(None, False)`` for a new group. Pure."""
    rej = set(rejected)
    named = [g for g in groups if g.person_id is not None and g.person_id not in rej]
    if named:
        sims = np.stack([g.centroid for g in named]) @ emb
        i = int(np.argmax(sims))
        if sims[i] >= NAMED_MATCH:
            return named[i], True
    unnamed = [g for g in groups if g.person_id is None]
    if unnamed:
        sims = np.stack([g.centroid for g in unnamed]) @ emb
        i = int(np.argmax(sims))
        if sims[i] >= GROUP_MATCH:
            return unnamed[i], False
    return None, False


async def assign(s: Any, face_id: int, emb: np.ndarray, rejected: Iterable[int] = (),
                 groups: list[Group] | None = None) -> int:
    """Group one free face (steps 2-4 above); its group id."""
    groups = groups if groups is not None else await _groups(s)
    g, suggested = choose(groups, emb, rejected)
    if g is None:
        gid = await _new_group(s, emb)
        groups.append(Group(gid, None, False, emb))
        pid = None
    else:
        gid, pid = g.id, (g.person_id if suggested else None)
        if not suggested:
            n = int((await s.execute(text("SELECT count(*) FROM media_faces WHERE group_id = :g"),
                                     {"g": gid})).scalar() or 0)
            g.centroid = unit(g.centroid * max(n, 1) + emb)
            await s.execute(text("UPDATE face_groups SET centroid = :c, updated_at = now() WHERE id = :g"),
                            {"c": to_bytes(g.centroid), "g": gid})
    await s.execute(text(
        "UPDATE media_faces SET group_id = :g, person_id = :p, confirmed = false WHERE id = :f"),
        {"g": gid, "p": pid, "f": face_id})
    return gid


async def store(s: Any, item_id: int, found: list[Found], *, at_s: float | None = None) -> list[int]:
    """Save a picture's (or a video frame's) faces and group each one.
    Denylisted faces are dropped. :class:`FacesOff` when the switch is off."""
    if not await _faces_on_locked(s):
        raise FacesOff()
    if not found:
        return []
    deny = await _denylist(s)
    groups = await _groups(s)
    # A photo received from a friend house (owner question 17): its faces
    # group only with that friend's received faces, never with this house's
    # people and never suggested as one of them (guardrails a, c, f).
    from_house = await received_from(s, item_id)
    if from_house is not None:
        groups = await _received_groups(s, from_house)
    ids = []
    for f in found:
        emb = unit(f.embedding)
        if denied(deny, emb):
            continue
        fid = int((await s.execute(text(
            "INSERT INTO media_faces (item_id, at_s, end_s, box, quality, embedding, model) "
            "VALUES (:i, :t, :t, :b, :q, :e, :m) RETURNING id"),
            {"i": item_id, "t": at_s, "b": [float(x) for x in f.box], "q": float(f.quality),
             "e": to_bytes(emb), "m": MODEL})).scalar())
        if from_house is not None:
            await _assign_received(s, fid, emb, groups, from_house)
        else:
            await assign(s, fid, emb, groups=groups)
        ids.append(fid)
    return ids


# ─── One photo, several files (V116, catalog.pair_photos) ────────────────

#: What a person did to a face: confirmed it (named, or "not this group"),
#: or said who it is not.
PERSON_MADE = "(confirmed OR cardinality(rejected_person_ids) > 0)"


async def carry_to_shown(s: Any, library_id: str) -> list[int]:
    """A photo's members Photos doesn't show (``paired_jpeg_id`` set) hand
    the faces a person confirmed or corrected to the member shown, the same
    photo, so nothing people did is lost when an edit arrives or is
    reverted. Each keeps ``carried_from`` (where it was detected) until it
    is matched with a face found on the shown file (:func:`match_carried`).
    Machine-made faces are left for the walker to drop. Returns the shown
    items that received faces."""
    rows = (await s.execute(text(
        "UPDATE media_faces f SET item_id = m.paired_jpeg_id, carried_from = COALESCE(f.carried_from, f.item_id) "
        "FROM media_items m WHERE m.id = f.item_id AND m.library_id = :l AND m.kind = 'image' "
        "AND m.paired_jpeg_id IS NOT NULL AND (f.confirmed OR cardinality(f.rejected_person_ids) > 0) "
        # One that matched nothing there and went back is kept where it is.
        "AND f.carried_from IS DISTINCT FROM f.item_id RETURNING f.item_id"),
        {"l": library_id})).all()
    return sorted({int(r[0]) for r in rows})


async def match_carried(s: Any, item_id: int, *, settle: bool) -> dict[str, int]:
    """Put each carried face (a confirmation from another file of the same
    photo) on the face found on this file that matches it best (at least
    :data:`NAMED_MATCH`): that face takes its person, confirmation and
    rejections, and the carried row goes. With ``settle`` (this file's faces
    are found), one that matches nothing goes back to the file it was
    detected on, still marked, and is never deleted."""
    carried = (await s.execute(text(
        "SELECT id, embedding, person_id, confirmed, rejected_person_ids, group_id, carried_from "
        "FROM media_faces WHERE item_id = :i AND carried_from IS NOT NULL ORDER BY id"), {"i": item_id})).all()
    if not carried:
        return {"matched": 0, "kept": 0}
    fresh = (await s.execute(text(
        "SELECT id, embedding, group_id FROM media_faces WHERE item_id = :i AND carried_from IS NULL "
        f"AND NOT {PERSON_MADE} ORDER BY id"), {"i": item_id})).all()
    pairs = []
    for c in carried:
        ce = from_bytes(c[1])
        for f in fresh:
            fe = from_bytes(f[1])
            if ce is not None and fe is not None:
                sim = float(unit(ce) @ unit(fe))
                if sim >= NAMED_MATCH:
                    pairs.append((sim, c, f))
    pairs.sort(key=lambda p: -p[0])
    done_c: set[int] = set()
    done_f: set[int] = set()
    touched: set[int | None] = set()
    for _sim, c, f in pairs:
        if int(c[0]) in done_c or int(f[0]) in done_f:
            continue
        done_c.add(int(c[0]))
        done_f.add(int(f[0]))
        touched.update({c[5], f[2]})
        await s.execute(text("DELETE FROM media_faces WHERE id = :c"), {"c": int(c[0])})
        await s.execute(text(
            "UPDATE media_faces SET person_id = :p, confirmed = :k, rejected_person_ids = :r, "
            "group_id = COALESCE(CAST(:g AS BIGINT), group_id) WHERE id = :f"),
            {"p": c[2], "k": bool(c[3]), "r": list(c[4] or []), "g": c[5], "f": int(f[0])})
    kept = 0
    if settle:
        for c in carried:
            if int(c[0]) in done_c or c[6] is None or int(c[6]) == item_id:
                continue
            kept += 1
            # Back to the file it came from while that file is there; a
            # file gone (an edit reverted) would take it with it, so then
            # it stays here, marked as kept here.
            there = (await s.execute(text(
                "SELECT 1 FROM media_items WHERE id = :h AND missing_since IS NULL"), {"h": int(c[6])})).first()
            await s.execute(text("UPDATE media_faces SET item_id = :h, carried_from = :h WHERE id = :c"),
                            {"h": int(c[6]) if there else item_id, "c": int(c[0])})
    if touched:
        await refresh(s, touched)
    return {"matched": len(done_c), "kept": kept}


async def faces_found_on(s: Any, item_id: int) -> bool:
    """Whether the face stage has run to the end on this file."""
    return (await s.execute(text(
        "SELECT 1 FROM media_item_stages WHERE item_id = :i AND analyser = :a AND state = 'done'"),
        {"i": item_id, "a": ANALYSER})).first() is not None


async def _received_groups(s: Any, house: bytes) -> list[Group]:
    """The unnamed groups of one friend's received faces, loaded directly
    (:func:`_groups` leaves them out, so this house's faces never join them)."""
    rows = (await s.execute(text(
        "SELECT id, person_id, hidden, centroid FROM face_groups WHERE model = :m AND centroid IS NOT NULL "
        "AND from_house = :h AND person_id IS NULL"), {"m": MODEL, "h": house})).all()
    out = []
    for r in rows:
        c = from_bytes(r[3])
        if c is not None:
            out.append(Group(int(r[0]), r[1], bool(r[2]), c))
    return out


async def _face_house(s: Any, face_id: int) -> bytes | None:
    """The friend house a face's photo was received from, or None."""
    row = (await s.execute(text(
        "SELECT fp.house_key FROM media_faces f JOIN friend_shared_photos fp ON fp.item_id = f.item_id "
        "AND fp.direction = 'in' WHERE f.id = :f LIMIT 1"), {"f": face_id})).first()
    return bytes(row[0]) if row else None


async def _regroup_one(s: Any, face_id: int, emb: np.ndarray, rejected: Iterable[int] = (),
                       groups: list[Group] | None = None, cache: dict[bytes, list[Group]] | None = None) -> int:
    """Group one face again after a hand edit: a received photo's face only
    among that friend's received faces (never suggested as one of this
    house's people), any other the ordinary way."""
    house = await _face_house(s, face_id)
    if house is None:
        return await assign(s, face_id, emb, rejected, groups=groups)
    cache = cache if cache is not None else {}
    if house not in cache:
        cache[house] = await _received_groups(s, house)
    return await _assign_received(s, face_id, emb, cache[house], house)


async def received_from(s: Any, item_id: int) -> bytes | None:
    """The friend house a photo was received from (V111), or None for this
    house's own photos."""
    row = (await s.execute(text(
        "SELECT house_key FROM friend_shared_photos WHERE item_id = :i AND direction = 'in' LIMIT 1"),
        {"i": item_id})).first()
    return bytes(row[0]) if row else None


async def _assign_received(s: Any, face_id: int, emb: np.ndarray, groups: list[Group], house: bytes) -> int:
    """A received photo's face: into the nearest group of that friend's
    received faces, or a new one marked with the friend. Never a person."""
    g = None
    if groups:
        sims = np.stack([x.centroid for x in groups]) @ emb
        i = int(np.argmax(sims))
        if sims[i] >= GROUP_MATCH:
            g = groups[i]
    if g is None:
        gid = int((await s.execute(text(
            "INSERT INTO face_groups (person_id, hidden, centroid, model, from_house) "
            "VALUES (NULL, false, :c, :m, :h) RETURNING id"),
            {"c": to_bytes(emb), "m": MODEL, "h": house})).scalar())
        groups.append(Group(gid, None, False, emb))
    else:
        gid = g.id
        n = int((await s.execute(text("SELECT count(*) FROM media_faces WHERE group_id = :g"),
                                 {"g": gid})).scalar() or 0)
        g.centroid = unit(g.centroid * max(n, 1) + emb)
        await s.execute(text("UPDATE face_groups SET centroid = :c, updated_at = now() WHERE id = :g"),
                        {"c": to_bytes(g.centroid), "g": gid})
    await s.execute(text(
        "UPDATE media_faces SET group_id = :g, person_id = NULL, confirmed = false WHERE id = :f"),
        {"g": gid, "f": face_id})
    return gid


async def items_showing_children(s: Any, item_ids: list[int]) -> list[int]:
    """Of these photos, the ones showing someone marked as a child (a face
    named or suggested as them): a friend share waits for an adult's OK on
    them (owner question 2)."""
    if not item_ids:
        return []
    return [int(r[0]) for r in await s.execute(text(
        "SELECT DISTINCT mf.item_id FROM media_faces mf LEFT JOIN face_groups g ON g.id = mf.group_id "
        "JOIN people p ON p.id = coalesce(mf.person_id, g.person_id) "
        "WHERE mf.item_id = ANY(CAST(:ids AS bigint[])) AND p.is_child"), {"ids": item_ids})]


async def hold_states(s: Any, item_ids: list[int]) -> dict[int, str]:
    """What a friend share may do with each photo while faces are on
    (R8-SHARE-3): ``child`` (shows someone marked as a child), ``waiting``
    (the face stage hasn't finished on it: no face rows yet doesn't mean no
    faces), ``cannot`` (the stage skipped or failed it, or can't run without
    its models: it will never be checked), else ``clear``. "Scanned" is the
    face stage's own row in ``media_item_stages`` ending in ``done``."""
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        return {}
    kids = set(await items_showing_children(s, ids))
    stage = {int(r[0]): str(r[1]) for r in await s.execute(text(
        "SELECT item_id, state FROM media_item_stages WHERE analyser = :a "
        "AND item_id = ANY(CAST(:ids AS bigint[]))"), {"a": ANALYSER, "ids": ids})}
    ready = face_models.ready()
    out: dict[int, str] = {}
    for i in ids:
        st = stage.get(i)
        if i in kids:
            out[i] = "child"
        elif st == "done":
            out[i] = "clear"
        elif st in ("skipped", "failed") or not ready:
            out[i] = "cannot"
        else:
            out[i] = "waiting"
    return out


async def forget_received(s: Any, house: bytes) -> int:
    """A friendship ended (owner question 17, guardrail d): the face data
    of the photos received from that house goes; the photos stay."""
    n = int((await s.execute(text(
        "DELETE FROM media_faces WHERE item_id IN (SELECT item_id FROM friend_shared_photos "
        "WHERE direction = 'in' AND house_key = :h AND item_id IS NOT NULL)"), {"h": house})).rowcount or 0)
    await s.execute(text("DELETE FROM face_groups WHERE from_house = :h"), {"h": house})
    # Nothing of theirs is put back by an Undo: their groups go from the
    # records. What one says about the household's own people stays.
    await _lock(s, MERGES_KEY)
    records = await _setting_list(s, MERGES_KEY, "merges")
    out: list[dict[str, Any]] = []
    for m in records:
        groups = [g for g in m["groups"] if g.get("house") != house.hex()]
        if len(groups) == len(m["groups"]):
            out.append(m)
        elif any(f[2] is not None for f in m["faces"]):
            out.append({**m, "groups": groups, "left": None, "spent": True})
    if out != records:
        await _save_setting_list(s, MERGES_KEY, "merges", out)
    drop_crops()
    return n


# ─── the nightly re-group ────────────────────────────────────────────────


#: Faces one night's re-group takes at most (the newest unconfirmed ones);
#: the rest keep the groups :func:`assign` gave them until a later night.
REGROUP_MAX_FACES = 20000
#: Rows written per statement while the re-group applies its plan.
REGROUP_WRITE_BATCH = 500
#: How long the worker sleeps between checks while a voice turn runs.
REGROUP_VOICE_POLL_SEC = 0.25


def _voice_busy() -> bool:
    try:
        from domovoi import voice_activity

        return voice_activity.busy()
    except Exception:  # noqa: BLE001 - no voice front end: never busy
        return False


def _yield_to_voice(pause: Any) -> None:
    """In the worker thread, between blocks: sleep while a voice turn runs."""
    import time

    if pause is None:
        return
    while pause():
        time.sleep(REGROUP_VOICE_POLL_SEC)


def components(E: np.ndarray, threshold: float = GROUP_MATCH, chunk: int = REGROUP_CHUNK,
               *, pause: Any = None) -> np.ndarray:
    """Connected components of "cosine at least ``threshold``" over the
    rows of ``E`` (unit vectors): a label per row (the smallest index in
    its component).

    A blocked neighbour search: every pair of ``chunk``-row blocks is
    compared once (memory ``chunk x chunk``, never ``chunk x n``), and its
    pairs are merged into a union-find by hooking roots onto the smaller
    root, vectorised. Pure CPU: :func:`regroup` runs it in a child
    process whose maths library is held to one thread
    (:mod:`~domovoi.media_understanding.regroup_worker`).
    ``pause``, when given, is asked between blocks and the work sleeps
    while it says yes (a voice turn)."""
    n = len(E)
    parent = np.arange(n)
    if n == 0:
        return parent
    E = np.ascontiguousarray(E, dtype=np.float32)
    chunk = max(1, int(chunk))

    def roots(ix: np.ndarray) -> np.ndarray:
        r = parent[ix]
        while True:
            nr = parent[r]
            if np.array_equal(nr, r):
                return r
            r = nr

    def compress() -> np.ndarray:
        p = parent
        while True:
            nxt = p[p]
            if np.array_equal(nxt, p):
                return p
            p = nxt

    for a in range(0, n, chunk):
        for b in range(a, n, chunk):
            _yield_to_voice(pause)
            sims = E[a:a + chunk] @ E[b:b + chunk].T
            ii, jj = np.nonzero(sims >= threshold)
            if not len(ii):
                continue
            u = ii + a
            v = jj + b
            keep = u != v
            u, v = u[keep], v[keep]
            while len(u):
                ru, rv = roots(u), roots(v)
                diff = ru != rv
                if not diff.any():
                    break
                u, v, ru, rv = u[diff], v[diff], ru[diff], rv[diff]
                np.minimum.at(parent, np.maximum(ru, rv), np.minimum(ru, rv))
            # Compress so later blocks walk short paths.
            parent = compress()
    return compress()


@dataclass
class _Plan:
    gone: list[int]
    suggest: list[tuple[int, int, int]]          # (face, group, person)
    free: list[tuple[int, np.ndarray, Any]]
    labels: np.ndarray


def plan_regroup(rows: list[Any], deny: np.ndarray, named: list[Group], *, pause: Any = None) -> _Plan:
    """The re-group's maths, pure (:func:`regroup` runs it in a one-thread
    child process, :func:`plan_in_child`): which faces go (denied), which
    are suggested for a named person, and the components of the rest."""
    gone: list[int] = []
    faces: list[tuple[int, np.ndarray, Any, list[int]]] = []
    for k, (fid, emb, gid, rej) in enumerate(rows):
        if k % REGROUP_WRITE_BATCH == 0:
            _yield_to_voice(pause)
        v = from_bytes(emb)
        if v is None or denied(deny, v):
            gone.append(int(fid))
        else:
            faces.append((int(fid), unit(v), gid, list(rej or [])))
    suggest: list[tuple[int, int, int]] = []
    free: list[tuple[int, np.ndarray, Any]] = []
    for k, (fid, v, gid, rej) in enumerate(faces):
        if k % REGROUP_WRITE_BATCH == 0:
            _yield_to_voice(pause)
        g, _ = choose(named, v, rej)
        if g is not None:
            suggest.append((fid, g.id, int(g.person_id)))
        else:
            free.append((fid, v, gid))
    labels = (components(np.stack([v for _f, v, _g in free]), pause=pause)
              if free else np.zeros(0, dtype=np.int64))
    return _Plan(gone, suggest, free, labels)


def plan_in_child(rows: list[Any], deny: np.ndarray, named: list[Group], *, pause: Any = None) -> _Plan:
    """:func:`plan_regroup` in a short-lived child process whose maths
    library runs on one thread (H4; :mod:`~domovoi.media_understanding.regroup_worker`).
    Blocking: call it in a worker thread. The child answers with ids and
    labels only; the free faces' vectors are rebuilt here from ``rows``."""
    from domovoi.media_understanding import regroup_worker

    answer = regroup_worker.run(rows, deny, named, pause=pause)
    by_id = {int(r[0]): r for r in rows}
    free: list[tuple[int, np.ndarray, Any]] = []
    for fid in answer["free"]:
        r = by_id[int(fid)]
        free.append((int(fid), unit(from_bytes(r[1])), r[2]))
    labels = np.asarray(answer["labels"], dtype=np.int64)
    if len(labels) != len(free):
        raise regroup_worker.RegroupWorkerFailed("the face re-group's labels don't match its faces")
    return _Plan([int(f) for f in answer["gone"]],
                 [(int(f), int(g), int(p)) for f, g, p in answer["suggest"]], free, labels)


async def regroup(s: Any, *, max_faces: int = REGROUP_MAX_FACES, pause: Any = _voice_busy) -> dict[str, int]:
    """Re-group the faces nobody confirmed (confirmed faces never move): at
    most ``max_faces`` of them, the newest. The maths runs in a one-thread
    child process (:func:`plan_in_child`), so the event loop and the
    other cores keep answering, and
    the writes go in batches; a face confirmed meanwhile is left alone."""
    rows, deny, named = await _load_regroup(s, max_faces)
    plan = await asyncio.to_thread(plan_in_child, rows, deny, named, pause=pause)
    return await _apply_regroup(s, rows, named, plan)


async def regroup_night(*, max_faces: int = REGROUP_MAX_FACES, pause: Any = _voice_busy) -> dict[str, int] | None:
    """The nightly pass as :func:`housekeeping` runs it: read in one short
    transaction, the maths in a child process with no transaction open
    (so nothing waits on a lock it holds: "faces off" and the runner's
    Pause go through), then apply under the faces switch's share lock.
    None when faces were turned off meanwhile."""
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        rows, deny, named = await _load_regroup(s, max_faces)
    plan = await asyncio.to_thread(plan_in_child, rows, deny, named, pause=pause)
    async with session_scope() as s:
        if not await _faces_on_locked(s):
            return None
        out = await _apply_regroup(s, rows, named, plan)
        await write_state(s, regroup_attempts=0)
    return out


async def _load_regroup(s: Any, max_faces: int) -> tuple[list[Any], np.ndarray, list[Group]]:
    rows = (await s.execute(text(
        "SELECT id, embedding, group_id, rejected_person_ids FROM media_faces "
        "WHERE model = :m AND NOT confirmed AND NOT EXISTS (SELECT 1 FROM friend_shared_photos fp "
        "WHERE fp.item_id = media_faces.item_id AND fp.direction = 'in') ORDER BY id DESC LIMIT :n"),
        {"m": MODEL, "n": int(max_faces)})).all()
    deny = await _denylist(s)
    named = [g for g in await _groups(s) if g.person_id is not None]
    return [tuple(r) for r in rows], deny, named


async def _apply_regroup(s: Any, rows: list[Any], named: list[Group], plan: _Plan) -> dict[str, int]:
    touched: set[int] = {int(r[2]) for r in rows if r[2] is not None}
    for i in range(0, len(plan.gone), REGROUP_WRITE_BATCH):
        await s.execute(text("DELETE FROM media_faces WHERE id = ANY(:ids) AND NOT confirmed"),
                        {"ids": plan.gone[i:i + REGROUP_WRITE_BATCH]})
        await asyncio.sleep(0)
    # Named people's centroids come from confirmed faces only, so they are
    # fixed for this pass; each free face is suggested on its own first.
    params = [{"g": g, "p": p, "f": f} for f, g, p in plan.suggest]
    for i in range(0, len(params), REGROUP_WRITE_BATCH):
        await s.execute(text(
            "UPDATE media_faces SET group_id = :g, person_id = :p WHERE id = :f AND NOT confirmed"),
            params[i:i + REGROUP_WRITE_BATCH])
        await asyncio.sleep(0)
    touched.update(g for _f, g, _p in plan.suggest)
    made = 0
    free = plan.free
    if free:
        comps: dict[int, list[int]] = {}
        for i, lab in enumerate(plan.labels):
            comps.setdefault(int(lab), []).append(i)
        named_ids = {g.id for g in named}
        used: set[int] = set()
        for k, members in enumerate(sorted(comps.values(), key=len, reverse=True)):
            if k % 50 == 0:
                await asyncio.sleep(0)
            before = Counter(free[i][2] for i in members
                             if free[i][2] is not None and free[i][2] not in named_ids)
            gid = next((g for g, _n in before.most_common() if g not in used), None)
            if gid is None or not await _exists(s, gid):
                gid = await _new_group(s, mean_unit(free[i][1] for i in members))
                made += 1
            used.add(gid)
            touched.add(gid)
            ids = [free[i][0] for i in members]
            for j in range(0, len(ids), REGROUP_WRITE_BATCH):
                await s.execute(text(
                    "UPDATE media_faces SET group_id = :g, person_id = NULL "
                    "WHERE id = ANY(:ids) AND NOT confirmed"),
                    {"g": gid, "ids": ids[j:j + REGROUP_WRITE_BATCH]})
    await refresh(s, touched)
    # Groups a change of file or a training action left with no face.
    await s.execute(text(
        "DELETE FROM face_groups g WHERE NOT EXISTS (SELECT 1 FROM media_faces f WHERE f.group_id = g.id)"))
    return {"faces": len(rows) - len(plan.gone), "suggested": len(plan.suggest), "groups_made": made,
            "dropped": len(plan.gone)}


async def _exists(s: Any, gid: int) -> bool:
    return (await s.execute(text("SELECT 1 FROM face_groups WHERE id = :g AND person_id IS NULL"),
                            {"g": gid})).first() is not None


# ─── training ────────────────────────────────────────────────────────────


async def _group(s: Any, gid: int) -> Any:
    g = (await s.execute(text("SELECT id, person_id, hidden FROM face_groups WHERE id = :g FOR UPDATE"),
                         {"g": gid})).mappings().first()
    if g is None:
        raise Refused("no such group", 404)
    return g


async def _face(s: Any, fid: int) -> Any:
    f = (await s.execute(text(
        "SELECT id, group_id, person_id, confirmed, rejected_person_ids, embedding FROM media_faces "
        "WHERE id = :f FOR UPDATE"), {"f": fid})).mappings().first()
    if f is None:
        raise Refused("no such face", 404)
    return f


async def _person_exists(s: Any, pid: int) -> bool:
    return (await s.execute(text("SELECT 1 FROM people WHERE id = :p"), {"p": pid})).first() is not None


async def person_for_name(s: Any, name: str) -> int:
    """The person called ``name`` (case and space aside), made as a
    face-only ``people`` row when nobody is; under the names lock voice
    enrolment and rename take. :class:`Refused` when two people share it."""
    from domovoi.db.repositories import PeopleRepository

    name = " ".join(str(name).split())
    if not name or not name.isprintable() or len(name) > 100:
        raise Refused("give the person a name", 422)
    repo = PeopleRepository(s)
    await repo.lock_names()
    found = await repo.find_by_name(name)
    if len(found) > 1:
        raise Refused(f"two people are called {name}; pick one of them instead")
    if found:
        return found[0][0]
    return await repo.create(name=name)


async def group_person(s: Any, gid: int) -> int | None:
    g = (await s.execute(text("SELECT person_id FROM face_groups WHERE id = :g"), {"g": gid})).first()
    if g is None:
        raise Refused("no such group", 404)
    return g[0]


async def name_group(s: Any, gid: int, person_id: int) -> dict[str, Any]:
    """Link a group to a person: its faces (except any already said not
    to be them) become theirs, confirmed; a person who already has a group
    gets these faces in it. Unhides the group."""
    g = await _group(s, gid)
    if not await _person_exists(s, person_id):
        raise Refused("no such person", 404)
    target = await _person_group(s, person_id)
    rows = (await s.execute(text(
        "SELECT id, rejected_person_ids FROM media_faces WHERE group_id = :g"), {"g": gid})).all()
    take = [int(r[0]) for r in rows if person_id not in (r[1] or [])]
    leave = [int(r[0]) for r in rows if person_id in (r[1] or [])]
    await s.execute(text(
        "UPDATE media_faces SET group_id = :t, person_id = :p, confirmed = true WHERE id = ANY(:ids)"),
        {"t": target, "p": person_id, "ids": take})
    if leave:
        await s.execute(text(
            "UPDATE media_faces SET group_id = NULL, person_id = NULL, confirmed = false WHERE id = ANY(:ids)"),
            {"ids": leave})
    await s.execute(text("UPDATE face_groups SET hidden = false WHERE id = :t"), {"t": target})
    if target != g["id"]:
        await s.execute(text("DELETE FROM face_groups WHERE id = :g"), {"g": g["id"]})
    await refresh(s, [target])
    await _assign_loose(s, leave)
    return {"group_id": target, "person_id": person_id, "faces": len(take)}


async def confirm_face(s: Any, fid: int, person_id: int | None = None) -> dict[str, Any]:
    """"Yes, this is them": the face's suggested person (or ``person_id``)
    confirmed; it moves into their group and their centroid updates."""
    f = await _face(s, fid)
    pid = person_id if person_id is not None else f["person_id"]
    if pid is None:
        raise Refused("this face isn't suggested for anyone yet; name its group or pick a person")
    if not await _person_exists(s, pid):
        raise Refused("no such person", 404)
    target = await _person_group(s, pid)
    rej = [p for p in (f["rejected_person_ids"] or []) if p != pid]
    await s.execute(text(
        "UPDATE media_faces SET group_id = :g, person_id = :p, confirmed = true, rejected_person_ids = :r "
        "WHERE id = :f"), {"g": target, "p": pid, "r": rej, "f": fid})
    await refresh(s, [target, f["group_id"]])
    return {"face_id": fid, "person_id": pid, "group_id": target}


async def reject_face(s: Any, fid: int) -> dict[str, Any]:
    """"Not this person": the face leaves them, is never suggested for
    them again, and is grouped again without them."""
    f = await _face(s, fid)
    pid = f["person_id"]
    if pid is None:
        raise Refused("this face isn't anyone's yet")
    rej = sorted(set(f["rejected_person_ids"] or []) | {pid})
    await s.execute(text(
        "UPDATE media_faces SET group_id = NULL, person_id = NULL, confirmed = false, "
        "rejected_person_ids = :r WHERE id = :f"), {"r": rej, "f": fid})
    await refresh(s, [f["group_id"]])
    gid = await _regroup_one(s, fid, unit(from_bytes(f["embedding"])), rej)
    return {"face_id": fid, "rejected_person_id": pid, "group_id": gid}


async def hide_group(s: Any, gid: int, hidden: bool) -> dict[str, Any]:
    g = await _group(s, gid)
    if g["person_id"] is not None and hidden:
        raise Refused("a named person's faces can't be hidden; forget their face instead")
    await s.execute(text("UPDATE face_groups SET hidden = :h, updated_at = now() WHERE id = :g"),
                    {"h": hidden, "g": gid})
    return {"group_id": gid, "hidden": hidden}


async def merge_groups(s: Any, target: int, sources: list[int]) -> dict[str, Any]:
    """Several groups become ``target``. A named source makes an unnamed
    target theirs; two named people become the target's person (their
    voice and memories are not touched: faces only)."""
    sources = [x for x in dict.fromkeys(sources) if x != target]
    if not sources:
        raise Refused("pick at least one other group", 422)
    # First, as undo and forget take it first: never a group's row then this.
    await _lock(s, MERGES_KEY)
    t = await _group(s, target)
    srcs = [await _group(s, x) for x in sources]
    persons = {g["person_id"] for g in [t, *srcs] if g["person_id"] is not None}
    pid = t["person_id"] if t["person_id"] is not None else (next(iter(persons)) if len(persons) == 1 else None)
    if t["person_id"] is None and len(persons) > 1:
        raise Refused("merge into one of the named people, not into an unnamed group")
    hidden = bool(t["hidden"]) and all(g["hidden"] for g in srcs)
    everyone = [target, *sources]
    groups_before = [dict(g) for g in (await s.execute(text(
        "SELECT id, person_id, hidden, encode(from_house, 'hex') AS house FROM face_groups "
        "WHERE id = ANY(:g)"), {"g": everyone})).mappings().all()]
    faces_before = await _face_states(s, "group_id = ANY(:v)", everyone)
    rows = (await s.execute(text(
        "SELECT id, rejected_person_ids FROM media_faces WHERE group_id = ANY(:g)"), {"g": sources})).all()
    leave = [int(r[0]) for r in rows if pid is not None and pid in (r[1] or [])]
    # Someone said these are one person: that is a confirmation, so the
    # nightly re-group (which moves every face nobody confirmed, and would
    # undo a merge below its own thresholds) leaves them together. It covers
    # an unnamed group's faces, which are what was asked about, and a named
    # group's confirmed ones: that person's unchecked guesses were not part
    # of the question, whichever side of the merge they were on. A named
    # group with nothing confirmed has only its guesses to hold it together.
    pinned: list[int] = []
    for g in [t, *srcs]:
        mine = [fid for fid, f in faces_before.items() if f[0] == g["id"]]
        if g["person_id"] is not None:
            mine = [fid for fid in mine if faces_before[fid][2]] or mine
        pinned += [fid for fid in mine if fid not in set(leave)]
    await s.execute(text(
        "UPDATE media_faces SET group_id = :t, person_id = :p WHERE group_id = ANY(:g) AND NOT (id = ANY(:l))"),
        {"t": target, "p": pid, "g": sources, "l": leave})
    if pid is not None:
        await s.execute(text("UPDATE media_faces SET person_id = :p WHERE group_id = :t"),
                        {"p": pid, "t": target})
    if leave:
        await s.execute(text(
            "UPDATE media_faces SET group_id = NULL, person_id = NULL, confirmed = false WHERE id = ANY(:ids)"),
            {"ids": leave})
    await s.execute(text("UPDATE media_faces SET confirmed = true WHERE id = ANY(:ids)"), {"ids": pinned})
    await s.execute(text("UPDATE face_groups SET person_id = :p, hidden = :h WHERE id = :t"),
                    {"p": pid, "h": hidden, "t": target})
    await s.execute(text("DELETE FROM face_groups WHERE id = ANY(:g)"), {"g": sources})
    await refresh(s, [target])
    await _assign_loose(s, leave)
    after = await _face_states(s, "id = ANY(:v)", list(faces_before))
    undo = await _remember_merge(s, {
        "admin": any(g["person_id"] is not None or g["hidden"] for g in groups_before),
        "target": target, "groups": groups_before, "left": [pid, hidden],
        # Only what changed: what Undo puts back.
        "faces": [[fid, *was, *after[fid]] for fid, was in faces_before.items()
                  if fid in after and after[fid] != was]})
    return {"group_id": target, "person_id": pid, "merged": len(sources), "undo": undo}


#: The merges that can still be undone: how many, and for how long.
MERGES_KEY = "media_faces_merges"
#: Of each kind: merges that touch a named or hidden group, and the rest, so
#: a household's answers can't push an admin's out.
MERGES_MAX = 200
MERGE_UNDO_SEC = 24 * 3600
MERGE_CHANGED = ("these faces have changed since they were put together, so that can't be undone "
                 "any more; open the group and split the faces off instead")


async def _face_states(s: Any, where: str, value: Any) -> dict[int, tuple[int | None, int | None, bool]]:
    """``{face id: (group, person, confirmed)}`` (``where`` is this
    module's own SQL, never a caller's)."""
    rows = (await s.execute(text(
        f"SELECT id, group_id, person_id, confirmed FROM media_faces WHERE {where}"), {"v": value})).all()
    return {int(r[0]): (r[1], r[2], bool(r[3])) for r in rows}


async def _lock(s: Any, key: str) -> None:
    """One writer at a time for a settings list, until the transaction ends."""
    await s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})


async def _setting_list(s: Any, key: str, field: str) -> list[Any]:
    v = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"), {"k": key})).scalar()
    if isinstance(v, str):
        v = json.loads(v)
    out = v.get(field) if isinstance(v, dict) else None
    return out if isinstance(out, list) else []


async def _save_setting_list(s: Any, key: str, field: str, value: list[Any]) -> None:
    await s.execute(text(
        "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"), {"k": key, "v": json.dumps({field: value})})


async def _merges(s: Any) -> list[dict[str, Any]]:
    cut = time.time() - MERGE_UNDO_SEC
    return [m for m in await _setting_list(s, MERGES_KEY, "merges") if m.get("at", 0) >= cut]


async def _remember_merge(s: Any, record: dict[str, Any]) -> str:
    """Keep what a merge changed (ids only, no face data) so it can be undone."""
    await _lock(s, MERGES_KEY)
    record = {**record, "id": secrets.token_hex(8), "at": time.time()}
    records = [*await _merges(s), record]
    keep = {m["id"] for admin in (True, False)
            for m in [r for r in records if bool(r["admin"]) is admin][-MERGES_MAX:]}
    await _save_setting_list(s, MERGES_KEY, "merges", [m for m in records if m["id"] in keep])
    return record["id"]


async def prune_merges(s: Any) -> int:
    """Delete the undo records past their day (the sweep's job): how many."""
    await _lock(s, MERGES_KEY)
    kept, all_ = await _merges(s), await _setting_list(s, MERGES_KEY, "merges")
    if len(kept) != len(all_):
        await _save_setting_list(s, MERGES_KEY, "merges", kept)
    return len(all_) - len(kept)


def _merge_names(record: dict[str, Any], person_id: int) -> bool:
    return any(g["person_id"] == person_id for g in record["groups"])


async def _forget_merges(s: Any, person_id: int, *, still_elsewhere: Iterable[int] = ()) -> None:
    """After someone is forgotten or deleted, Undo must never bring them
    back: a record naming them can't be undone any more and loses their id.
    Kept only: that a face in ``still_elsewhere`` (forgetting didn't reach
    it) was theirs, so asking again is still answered truthfully, and what
    it says about other people."""
    await _lock(s, MERGES_KEY)
    records = await _setting_list(s, MERGES_KEY, "merges")
    keep = {int(f) for f in still_elsewhere}
    out: list[dict[str, Any]] = []
    changed = False
    for m in records:
        if not (_merge_names(m, person_id) or any(person_id in (f[2], f[5]) for f in m["faces"])):
            out.append(m)
            continue
        changed = True
        groups = [g for g in m["groups"] if g["person_id"] != person_id]
        faces = [[f[0], f[1], None if f[2] == person_id and f[0] not in keep else f[2], f[3], f[4],
                  None if f[5] == person_id else f[5], f[6]] for f in m["faces"]]
        if any(g["person_id"] is not None for g in groups) or any(f[2] is not None for f in faces):
            out.append({**m, "groups": groups, "faces": faces, "left": None, "spent": True})
    if changed:
        await _save_setting_list(s, MERGES_KEY, "merges", out)


# ─── faces of two named people put together: what to say ─────────────────
#
# Forget and delete act on the faces filed under a person NOW. They never
# follow a merge (that is its own story); they say what a merge of the last
# day means for them, worked out from where the faces really are.


async def _mixed(s: Any) -> list[tuple[int, int, int | None]]:
    """``(face, whose it was, whose it is now)`` for every face a kept merge
    took from one named person that still exists and is still where a merge
    left it, or unnamed. One a person has since said is somebody else's is
    nobody's business but theirs."""
    records = await _merges(s)
    was = [(int(f[0]), int(f[2])) for m in records for f in m["faces"] if f[2] is not None]
    if not was:
        return []
    left: dict[int, set[Any]] = {}
    for m in records:
        for f in m["faces"]:
            left.setdefault(int(f[0]), {None}).add(f[5])
    now = await _face_states(s, "id = ANY(:v)", sorted({f for f, _p in was}))
    return sorted({(f, p, now[f][1]) for f, p in was
                   if f in now and now[f][1] != p and now[f][1] in left[f]},
                  key=lambda x: (x[0], x[1]))


async def _names(s: Any, ids: Iterable[int]) -> str:
    rows = (await s.execute(text("SELECT name FROM people WHERE id = ANY(:i) ORDER BY name"),
                            {"i": sorted({int(i) for i in ids})})).all()
    return " and ".join(str(r[0]) for r in rows) or "someone else"


async def holder_warnings(s: Any) -> dict[int, str]:
    """For each person whose faces include another named person's, merged
    in within the day: what forgetting them would also remove."""
    others: dict[int, set[int]] = {}
    for _face, was, now in await _mixed(s):
        if now is not None:
            others.setdefault(now, set()).add(was)
    out: dict[int, str] = {}
    for pid, theirs in others.items():
        me, them = await _names(s, [pid]), await _names(s, theirs)
        out[pid] = (f"{me}\u2019s faces include {them}\u2019s, put together in the last day. Forgetting {me} removes "
                    f"those too, and the forget list may then remember {them}\u2019s face instead of {me}\u2019s. "
                    f"If they are different people, open {me} and split {them}\u2019s off first (or Undo, if its "
                    "message is still on screen). Do this in the dashboard: Photos, People.")
    return out


async def _left_behind(s: Any, person_id: int, *, forgetting: bool) -> list[str]:
    """What stays filed elsewhere of the faces that were ``person_id``'s."""
    mine = await _names(s, [person_id])
    where = {now for _f, was, now in await _mixed(s) if was == person_id}
    out = []
    for now in sorted(where - {None}):
        them = await _names(s, [now])
        out.append(f"{mine}\u2019s faces were put together with {them}\u2019s in the last day, so they are filed under "
                   f"{them}" + (f" and were not removed. To remove them, open {them} and split them off as {mine}, "
                                f"then forget {mine} again." if forgetting else "."))
    if None in where and forgetting:
        out.append(f"Some of {mine}\u2019s faces are in unnamed groups now and were not removed. To remove them, "
                   f"name that group {mine}, then forget {mine} again.")
    return out


async def delete_notice(s: Any, person_id: int) -> str | None:
    """What to tell an admin deleting a person (before :func:`unname_faces`):
    None unless a merge of the last day mixed their faces with another
    named person's."""
    out = await _left_behind(s, person_id, forgetting=False)
    theirs = {was for _f, was, now in await _mixed(s) if now == person_id}
    if theirs:
        out.append(f"{await _names(s, [person_id])}\u2019s faces included {await _names(s, theirs)}\u2019s, put together "
                   "in the last day; they are all unnamed now.")
    return " ".join(out) or None


async def former_faces(s: Any, person_id: int) -> list[int]:
    """The faces confirmed as ``person_id``'s before a merge of the last day
    moved them: for the "own phone" age check only, never to delete by."""
    return sorted({int(f[0]) for m in await _merges(s) for f in m["faces"] if f[2] == person_id and f[3]})


async def merge_needs_admin(s: Any, undo: str) -> bool:
    record = next((m for m in await _merges(s) if m["id"] == undo), None)
    if record is None:
        raise Refused(MERGE_CHANGED)
    return bool(record["admin"])


async def undo_merge(s: Any, undo: str) -> dict[str, Any]:
    """Put the groups of one merge back as they were, confirmed flags and
    all. Refused once a face the merge confirmed has been changed since. A
    face that is gone (its photo deleted) is skipped, and an unchecked guess
    the merge only carried along, moved since by the nightly re-group or by
    someone, stays where it is."""
    await _lock(s, MERGES_KEY)
    records = await _merges(s)
    record = next((m for m in records if m["id"] == undo), None)
    if record is None or record.get("spent") or not record.get("left"):
        raise Refused(MERGE_CHANGED)          # "left": an older build's record
    faces = {int(f[0]): ((f[1], f[2], bool(f[3])), (f[4], f[5], bool(f[6]))) for f in record["faces"]}
    now = await _face_states(s, "id = ANY(:v)", list(faces))
    if any(now[fid] != after for fid, (_was, after) in faces.items() if after[2] and fid in now):
        raise Refused(MERGE_CHANGED)
    back = {fid: was for fid, (was, after) in faces.items() if now.get(fid) == after}
    # A guess since confirmed in the merged group, as someone that group
    # won't be once undone, would be left confirmed in the wrong place.
    owner = next((g["person_id"] for g in record["groups"] if g["id"] == record["target"]), None)
    if any(fid not in back and at[2] and at[0] == record["target"] and at[1] != owner for fid, at in now.items()):
        raise Refused(MERGE_CHANGED)
    # Hidden or renamed since: putting the old state back would undo that
    # too, and showing a hidden group again is an admin's.
    left = (await s.execute(text("SELECT person_id, hidden FROM face_groups WHERE id = :g FOR UPDATE"),
                            {"g": record["target"]})).first()
    if left is not None and [left[0], bool(left[1])] != [record["left"][0], bool(record["left"][1])]:
        raise Refused(MERGE_CHANGED)
    # Nobody on the forget list comes back.
    deny = await _denylist(s)
    embs = (await s.execute(text("SELECT embedding FROM media_faces WHERE id = ANY(:f)"),
                            {"f": list(back)})).all()
    if any((v := from_bytes(r[0])) is not None and denied(deny, unit(v)) for r in embs):
        raise Refused(MERGE_CHANGED)
    for g in record["groups"]:
        if g["person_id"] is not None and not await _person_exists(s, g["person_id"]):
            raise Refused(MERGE_CHANGED)
        there = (await s.execute(text("SELECT 1 FROM face_groups WHERE id = :g FOR UPDATE"),
                                 {"g": g["id"]})).first() is not None
        if there and g["id"] != record["target"]:
            raise Refused(MERGE_CHANGED)
        values = {"g": g["id"], "p": g["person_id"], "h": g["hidden"], "m": MODEL,
                  "f": bytes.fromhex(g["house"]) if g["house"] else None}
        if there:
            await s.execute(text("UPDATE face_groups SET person_id = :p, hidden = :h WHERE id = :g"),
                            {k: values[k] for k in ("p", "h", "g")})
        else:
            await s.execute(text(
                "INSERT INTO face_groups (id, person_id, hidden, from_house, model) "
                "VALUES (:g, :p, :h, :f, :m)"), values)
    if back:
        await s.execute(text("UPDATE media_faces SET group_id = :g, person_id = :p, confirmed = :c WHERE id = :f"),
                        [{"f": fid, "g": was[0], "p": was[1], "c": was[2]} for fid, was in back.items()])
    # A guess that stayed in a group whose person just changed back.
    for g in record["groups"]:
        await s.execute(text("UPDATE media_faces SET person_id = :p WHERE group_id = :g AND NOT confirmed"),
                        {"p": g["person_id"], "g": g["id"]})
    await refresh(s, [g["id"] for g in record["groups"]] + [after[0] for _was, after in faces.values()])
    await _save_setting_list(s, MERGES_KEY, "merges", [m for m in records if m["id"] != undo])
    return {"group_id": record["target"], "groups": [g["id"] for g in record["groups"]]}


async def split_faces(s: Any, face_ids: list[int]) -> dict[str, Any]:
    """Pick faces out of one group into a new unnamed group. They are
    pinned there (confirmed: the re-group won't move them back), and
    when they left a named person they are never suggested for them again."""
    ids = sorted(set(int(x) for x in face_ids))
    if not ids:
        raise Refused("pick the faces to split off", 422)
    rows = (await s.execute(text(
        "SELECT id, group_id, embedding, rejected_person_ids FROM media_faces WHERE id = ANY(:ids) FOR UPDATE"),
        {"ids": ids})).all()
    if len(rows) != len(ids):
        raise Refused("no such face", 404)
    groups = {r[1] for r in rows}
    if len(groups) != 1 or None in groups:
        raise Refused("the faces to split off must all be in one group", 422)
    src = await _group(s, int(groups.pop()))
    pid = src["person_id"]
    new = await _new_group(s, mean_unit(unit(from_bytes(r[2])) for r in rows), hidden=bool(src["hidden"]))
    # Split off a friend's received faces: the new group stays theirs
    # ("From <friend>"), never one of this house's own.
    src_house = (await s.execute(text("SELECT from_house FROM face_groups WHERE id = :g"),
                                 {"g": src["id"]})).scalar()
    if src_house is None:
        houses = {await _face_house(s, int(r[0])) for r in rows}
        src_house = houses.pop() if len(houses) == 1 else None
    if src_house is not None:
        await s.execute(text("UPDATE face_groups SET from_house = :h WHERE id = :g"),
                        {"h": bytes(src_house), "g": new})
    for r in rows:
        rej = sorted(set(r[3] or []) | ({pid} if pid is not None else set()))
        await s.execute(text(
            "UPDATE media_faces SET group_id = :g, person_id = NULL, confirmed = true, "
            "rejected_person_ids = :r WHERE id = :f"), {"g": new, "r": rej, "f": int(r[0])})
    await refresh(s, [new, src["id"]])
    if pid is None:
        # Just told apart by a person: don't ask whether they are one.
        other = (await s.execute(text("SELECT id FROM media_faces WHERE group_id = :g LIMIT 1"),
                                 {"g": src["id"]})).scalar()
        if other is not None:
            try:
                await not_same(s, int(rows[0][0]), int(other))
            except Refused as e:
                log.warning("faces: the split halves may be asked about: %s", e)
    return {"group_id": new, "from_group_id": src["id"], "faces": len(ids)}


async def _assign_loose(s: Any, face_ids: list[int]) -> None:
    if not face_ids:
        return
    rows = (await s.execute(text(
        "SELECT id, embedding, rejected_person_ids FROM media_faces WHERE id = ANY(:ids)"),
        {"ids": face_ids})).all()
    groups = await _groups(s)
    cache: dict[bytes, list[Group]] = {}
    for fid, emb, rej in rows:
        v = from_bytes(emb)
        if v is not None:
            await _regroup_one(s, int(fid), unit(v), list(rej or []), groups=groups, cache=cache)


# ─── forget, and faces off ───────────────────────────────────────────────


async def forget_person(s: Any, person_id: int) -> dict[str, Any]:
    """Forget one person's face: their face rows and groups go, one
    averaged embedding (tied to nobody) goes on the denylist, and any
    other face that matches it goes too. These are the faces filed under
    them now; ``notice`` says what a merge of the last day means for that
    (:func:`holder_warnings` warns before). Their photos and their
    ``people`` row stay."""
    theirs = {f: was for f, was, now in await _mixed(s) if now == person_id}
    rows = (await s.execute(text(
        "SELECT embedding, confirmed FROM media_faces WHERE person_id = :p AND model = :m"),
        {"p": person_id, "m": MODEL})).all()
    name = (await s.execute(text("SELECT name FROM people WHERE id = :p"), {"p": person_id})).scalar()
    if name:
        await strip_chat_results(s, str(name))
    confirmed = [from_bytes(r[0]) for r in rows if r[1]]
    sig = mean_unit(confirmed) if any(v is not None for v in confirmed) else \
        mean_unit(from_bytes(r[0]) for r in rows)
    deleted = int((await s.execute(text("DELETE FROM media_faces WHERE person_id = :p"),
                                   {"p": person_id})).rowcount or 0)
    groups = int((await s.execute(text("DELETE FROM face_groups WHERE person_id = :p"),
                                  {"p": person_id})).rowcount or 0)
    look_alikes = 0
    if sig is not None:
        await s.execute(text("INSERT INTO face_denylist (embedding, model) VALUES (:e, :m)"),
                        {"e": to_bytes(sig), "m": MODEL})
        rest = (await s.execute(text(
            "SELECT id, embedding, group_id FROM media_faces WHERE model = :m"), {"m": MODEL})).all()
        hit = [(int(r[0]), r[2]) for r in rest
               if (v := from_bytes(r[1])) is not None and float(unit(v) @ sig) >= DENY_MATCH]
        if hit:
            await s.execute(text("DELETE FROM media_faces WHERE id = ANY(:ids)"), {"ids": [h[0] for h in hit]})
            await refresh(s, [h[1] for h in hit])
            look_alikes = len(hit)
    strays = [f for f, was, _now in await _mixed(s) if was == person_id]
    notes = await _left_behind(s, person_id, forgetting=True)
    if theirs:
        still = await _face_states(s, "id = ANY(:v)", sorted(theirs))
        if gone := {was for f, was in theirs.items() if f not in still}:
            notes.append(f"{await _names(s, gone)}\u2019s faces, which had been put together with "
                         f"{name or 'theirs'}\u2019s, were removed too.")
    notice = " ".join(notes)
    await _forget_merges(s, person_id, still_elsewhere=strays)
    drop_crops()
    out: dict[str, Any] = {"faces": deleted + look_alikes, "groups": groups, "denylisted": int(sig is not None)}
    return {**out, "notice": notice} if notice else out


async def unname_faces(s: Any, person_id: int) -> int:
    """Before a person is deleted (voice "forget me", the admin's delete):
    their faces become unnamed faces, grouped again by the nightly pass,
    and their face groups go. Without this the confirmations would stay
    on rows tied to nobody (V078's ``ON DELETE SET NULL``; security
    review 2026-11-23, L47). The faces filed under them now, whatever was
    merged (a caller tells the admin with :func:`delete_notice`)."""
    r = await s.execute(text(
        "UPDATE media_faces SET person_id = NULL, group_id = NULL, confirmed = false, "
        "rejected_person_ids = array_remove(rejected_person_ids, :p) WHERE person_id = :p"), {"p": person_id})
    await s.execute(text("DELETE FROM face_groups WHERE person_id = :p"), {"p": person_id})
    await _forget_merges(s, person_id)
    return int(r.rowcount or 0)


async def delete_all(s: Any) -> dict[str, int]:
    """Faces off: every face, group and faces stage goes (the denylist
    stays; see the module note). Call it after writing the switch, in the
    same transaction."""
    n = int((await s.execute(text("DELETE FROM media_faces"))).rowcount or 0)
    g = int((await s.execute(text("DELETE FROM face_groups"))).rowcount or 0)
    await s.execute(text(f"DELETE FROM media_item_stages WHERE analyser = '{ANALYSER}'"))
    await s.execute(text("DELETE FROM household_settings WHERE key = ANY(:k)"),
                    {"k": [STATE_KEY, NOT_SAME_KEY, MERGES_KEY]})
    await strip_chat_results(s)
    drop_crops()
    return {"faces": n, "groups": g}


#: What a chat reply that showed a person's photos says once those results
#: are stripped (forget my face, faces off).
CHAT_RESULTS_GONE = "These photo results were removed when faces were forgotten."


async def strip_chat_results(s: Any, name: str | None = None) -> int:
    """Chat replies that showed photos filtered by a person (``stats.media
    .person``): their result cards and words are replaced by
    :data:`CHAT_RESULTS_GONE`. ``name``: only that person's (forget my
    face); None: everyone's (faces off). Security review 2026-11-23, L48."""
    where = "stats -> 'media' ->> 'person' IS NOT NULL"
    params: dict[str, Any] = {"gone": CHAT_RESULTS_GONE}
    if name is not None:
        where += " AND lower(btrim(stats -> 'media' ->> 'person')) = lower(btrim(:n))"
        params["n"] = name
    r = await s.execute(text(
        f"UPDATE chat_messages SET stats = stats - 'media', content = :gone WHERE {where}"), params)
    return int(r.rowcount or 0)


# ─── reads (the People pages, and the search hook for slices 5-6) ────────


async def people_with_faces(s: Any) -> list[dict[str, Any]]:
    rows = (await s.execute(text(
        "SELECT p.id, p.name, count(f.id) AS faces, count(f.id) FILTER (WHERE f.confirmed) AS confirmed, "
        "min(g.id) AS group_id FROM face_groups g JOIN people p ON p.id = g.person_id "
        "LEFT JOIN media_faces f ON f.group_id = g.id WHERE g.model = :m "
        "GROUP BY p.id, p.name ORDER BY p.name"), {"m": MODEL})).mappings().all()
    out = [dict(r) for r in rows]
    # Someone whose faces a merge of the last day filed under another is
    # still listed, so "Forget my face" can be asked and answered.
    merged = {was for _f, was, _now in await _mixed(s)} - {r["id"] for r in out}
    if merged:
        out += [{"id": int(i), "name": n, "faces": 0, "confirmed": 0, "group_id": None} for i, n in (
            await s.execute(text("SELECT id, name FROM people WHERE id = ANY(:i)"), {"i": sorted(merged)})).all()]
        out.sort(key=lambda r: str(r["name"]))
    return await _with_covers(s, out)


async def unnamed_groups(s: Any, *, more: bool = False, hidden: bool = False) -> list[dict[str, Any]]:
    """Unnamed groups, biggest first. ``from_friend``: the friend house a
    group of received faces came from (People shows them under a "From
    <friend>" heading, owner question 17), else None."""
    rows = (await s.execute(text(
        "SELECT g.id AS group_id, g.hidden, count(f.id) AS faces, "
        "(SELECT coalesce(fr.local_name, 'a friend house') FROM friend_shared_photos fp "
        " LEFT JOIN friend_houses_friends fr ON fr.house_key = fp.house_key "
        " WHERE g.from_house IS NOT NULL AND fp.house_key = g.from_house LIMIT 1) AS from_friend "
        "FROM face_groups g "
        "JOIN media_faces f ON f.group_id = g.id WHERE g.person_id IS NULL AND g.model = :m AND g.hidden = :h "
        "GROUP BY g.id, g.hidden HAVING count(f.id) >= :min "
        "ORDER BY (g.from_house IS NOT NULL), count(f.id) DESC, g.id"),
        {"m": MODEL, "h": hidden, "min": 1 if (more or hidden) else SHOWN_MIN_FACES})).mappings().all()
    return await _with_covers(s, [dict(r) for r in rows])


# ─── "same person?" ──────────────────────────────────────────────────────

#: Two groups whose centres are at least this alike may be one person:
#: below :data:`GROUP_MATCH`, so it is asked, never done.
SUGGEST_MATCH = 0.30
#: Questions at once, unnamed groups compared, and "no" answers kept.
SUGGEST_MOST = 6
SUGGEST_GROUPS_MAX = 500
NOT_SAME_KEY = "media_faces_not_same"
NOT_SAME_MAX = 2000


async def _not_same(s: Any) -> list[list[int]]:
    return await _setting_list(s, NOT_SAME_KEY, "pairs")


async def _groups_of(s: Any, face_ids: Iterable[int]) -> dict[int, int]:
    rows = (await s.execute(text(
        "SELECT id, group_id FROM media_faces WHERE id = ANY(:f) AND group_id IS NOT NULL"),
        {"f": sorted({int(x) for x in face_ids})})).all()
    return {int(f): int(g) for f, g in rows}


async def not_same(s: Any, face_a: int, face_b: int) -> dict[str, Any]:
    """Remember "no, two different people" by a face of each: faces keep
    their ids when the nightly pass regroups them, groups may not. One
    answer a pair of groups. Nothing kept is ever pushed out: when the list
    is full of answers that still mean something, the new one is refused."""
    await _lock(s, NOT_SAME_KEY)
    said = await _not_same(s)
    where = await _groups_of(s, [face_a, face_b, *(x for p in said for x in p)])
    mine = {where.get(face_a), where.get(face_b)}
    if any({where.get(a), where.get(b)} == mine for a, b in said):
        return {"faces": [face_a, face_b]}
    if len(said) >= NOT_SAME_MAX:
        said = [[a, b] for a, b in said if a in where and b in where and where[a] != where[b]]
    if len(said) >= NOT_SAME_MAX:
        raise Refused("Domovoi can't remember any more of these answers", 409)
    await _save_setting_list(s, NOT_SAME_KEY, "pairs", [*said, [face_a, face_b]])
    return {"faces": [face_a, face_b]}


async def _askable(s: Any, named: bool) -> tuple[list[Any], list[tuple[float, int, int]]]:
    """The groups a "same person?" may be about and every pair of them it
    may be asked about, as ``(likeness, i, j)``."""
    rows = (await s.execute(text(
        "SELECT g.id, g.person_id, g.centroid, count(f.id) AS faces, p.name FROM face_groups g "
        "JOIN media_faces f ON f.group_id = g.id JOIN media_items i ON i.id = f.item_id "
        "LEFT JOIN people p ON p.id = g.person_id "
        "WHERE g.model = :m AND g.centroid IS NOT NULL AND NOT g.hidden AND g.from_house IS NULL "
        "GROUP BY g.id, p.name HAVING (g.person_id IS NOT NULL OR count(f.id) >= :min) "
        # A face in a video has no picture of its own to show.
        "AND count(*) FILTER (WHERE i.kind = 'image' AND i.missing_since IS NULL) > 0 "
        "ORDER BY (g.person_id IS NULL), count(f.id) DESC, g.id LIMIT :l"),
        {"m": MODEL, "min": SHOWN_MIN_FACES, "l": SUGGEST_GROUPS_MAX})).all()
    groups = [(int(r[0]), r[1], v, int(r[3]), r[4]) for r in rows
              if (v := from_bytes(r[2])) is not None and (named or r[1] is None)]
    if len(groups) < 2:
        return groups, []
    E = np.stack([unit(g[2]) for g in groups])
    sims = E @ E.T
    pairs = [(float(sims[i, j]), int(i), int(j))
             for i, j in zip(*np.nonzero(np.triu(sims >= SUGGEST_MATCH, 1)))
             if groups[i][1] is None or groups[j][1] is None]
    if not pairs:
        return groups, []
    ids = [g[0] for g in groups]
    together = {(int(a), int(b)) for a, b in (await s.execute(text(
        "SELECT DISTINCT a.group_id, b.group_id FROM media_faces a JOIN media_faces b "
        "ON b.item_id = a.item_id AND b.group_id <> a.group_id AND b.at_s IS NOT DISTINCT FROM a.at_s "
        "WHERE a.group_id = ANY(:g) AND b.group_id = ANY(:g)"), {"g": ids})).all()}
    rejected = {(int(g), int(p)) for g, p in (await s.execute(text(
        "SELECT DISTINCT group_id, unnest(rejected_person_ids) FROM media_faces WHERE group_id = ANY(:g)"),
        {"g": ids})).all()}
    said = await _not_same(s)
    if said:
        where = await _groups_of(s, [x for p in said for x in p])
        for a, b in said:
            if a in where and b in where:
                together.add((where[a], where[b]))

    def may(i: int, j: int) -> bool:
        a, b = groups[i], groups[j]
        if (a[0], b[0]) in together or (b[0], a[0]) in together:
            return False
        return not any(x[1] is not None and (y[0], int(x[1])) in rejected for x, y in ((a, b), (b, a)))

    return groups, [p for p in pairs if may(p[1], p[2])]


async def is_askable(s: Any, face_a: int, face_b: int, *, named: bool) -> bool:
    """Whether "same person?" may be asked about these two faces' groups:
    never a hidden group, a friend's faces, or a group People doesn't show."""
    where = await _groups_of(s, [face_a, face_b])
    want = {where.get(face_a), where.get(face_b)}
    groups, pairs = await _askable(s, named)
    return any({groups[i][0], groups[j][0]} == want for _sim, i, j in pairs)


async def suggestions(s: Any, *, named: bool) -> list[dict[str, Any]]:
    """Pairs of groups to ask "same person?" about, likest first: two
    unnamed groups People shows, or one and a named person (``named``:
    only an admin may merge those). Never two named people, a hidden
    group, received faces, two groups that are together in one picture
    (two people), a person a face was said not to be, or a pair answered
    "no" before. Each unnamed group is in one question at most."""
    groups, pairs = await _askable(s, named)
    used: set[int] = set()
    chosen: list[tuple[int, int]] = []
    for _sim, i, j in sorted(pairs, key=lambda p: -p[0]):
        a, b = groups[i], groups[j]
        # The named one, else the bigger, is what the other joins.
        if b[1] is not None or (a[1] is None and b[3] > a[3]):
            i, j, a, b = j, i, b, a
        if b[0] in used or (a[1] is None and a[0] in used):
            continue
        used.add(b[0])
        if a[1] is None:
            used.add(a[0])
        chosen.append((i, j))
        if len(chosen) >= SUGGEST_MOST:
            break
    covers = await best_faces(s, [groups[k][0] for pair in chosen for k in pair])

    def side(k: int) -> dict[str, Any]:
        gid, pid, _c, n, name = groups[k]
        return {"group_id": gid, "person_id": pid, "name": name, "faces": n, "cover": covers.get(gid)}

    return [{"into": side(i), "other": side(j)} for i, j in chosen]


async def _with_covers(s: Any, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    best = await best_faces(s, [r["group_id"] for r in rows])
    for r in rows:
        r["cover"] = best.get(r["group_id"])
    return rows


FACE_COLUMNS = ("f.id AS face_id, f.item_id, i.library_id, i.rel_path, i.kind, f.at_s, f.end_s, f.box, f.quality, "
                "f.group_id, f.person_id, f.confirmed")


def _face_row(r: Any) -> dict[str, Any]:
    d = dict(r)
    d["box"] = [float(x) for x in (d.get("box") or [])]
    d["suggested"] = d.get("person_id") is not None and not d.get("confirmed")
    return d


def crop_key(library_id: str, rel: str, size_bytes: Any, mtime: Any, box: Iterable[float]) -> str:
    """The cache name of one face's picture: the photo's file and where the
    face is in it."""
    at = ",".join(f"{float(x):.5f}" for x in box)
    raw = f"{library_id}|{rel}|{int(size_bytes)}|{float(mtime)!r}|{at}"
    return hashlib.sha1(raw.encode()).hexdigest()


async def best_faces(s: Any, group_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Each group's best face (one in a photo first, which has a picture of
    its own; then confirmed, then quality): the People page's tiles, in one
    query instead of one request a tile."""
    group_ids = [g for g in group_ids if g is not None]    # merged away: none
    if not group_ids:
        return {}
    rows = (await s.execute(text(
        f"SELECT DISTINCT ON (f.group_id) {FACE_COLUMNS} FROM media_faces f JOIN media_items i ON i.id = f.item_id "
        "WHERE f.group_id = ANY(:g) ORDER BY f.group_id, (i.kind <> 'image' OR i.missing_since IS NOT NULL), "
        "f.confirmed DESC, f.quality DESC NULLS LAST, f.id"),
        {"g": [int(g) for g in group_ids]})).mappings().all()
    return {int(r["group_id"]): _face_row(r) for r in rows}


def crops_dir() -> Path:
    """Where the face tiles' small pictures are cached."""
    from domovoi.config import settings

    return Path(settings.image_thumbs_dir).expanduser() / "faces"


def drop_crops() -> None:
    """Delete every cached face picture: faces were forgotten or turned
    off. They are a cache, made again as People is looked at."""
    folder = crops_dir()
    shutil.rmtree(folder, ignore_errors=True)
    if folder.exists():
        log.warning("faces: some cached face pictures could not be deleted yet")


#: A file this new may still be being written.
_CROP_SWEEP_MIN_AGE_SEC = 60.0


async def sweep_crops(s: Any) -> int:
    """Delete the cached face pictures no face has any more: a photo
    deleted, excluded, changed or looked at again, a face forgotten while
    its picture was being made, or faces off. How many files went."""
    folder = crops_dir()
    if not folder.is_dir():
        return 0
    live: set[str] = set()
    if (await switches.read(s))["faces"]:
        rows = (await s.execute(text(
            "SELECT i.library_id, i.rel_path, i.size_bytes, i.mtime, f.box FROM media_faces f "
            "JOIN media_items i ON i.id = f.item_id WHERE i.kind = 'image' AND i.missing_since IS NULL"))).all()
        live = {crop_key(*r) for r in rows}

    def sweep() -> int:
        gone = 0
        old = time.time() - _CROP_SWEEP_MIN_AGE_SEC
        for p in folder.iterdir():
            try:
                if p.name.split(".", 1)[0] not in live and p.stat().st_mtime <= old:
                    p.unlink()
                    gone += 1
            except OSError:
                continue
        return gone

    return await asyncio.to_thread(sweep)


async def group_faces(s: Any, gid: int, *, limit: int = 200, offset: int = 0) -> dict[str, Any]:
    g = (await s.execute(text("SELECT id, person_id, hidden FROM face_groups WHERE id = :g"),
                         {"g": gid})).mappings().first()
    if g is None:
        raise Refused("no such group", 404)
    rows = (await s.execute(text(
        f"SELECT {FACE_COLUMNS} FROM media_faces f JOIN media_items i ON i.id = f.item_id "
        "WHERE f.group_id = :g ORDER BY f.confirmed DESC, f.quality DESC NULLS LAST, f.id "
        "LIMIT :l OFFSET :o"), {"g": gid, "l": limit, "o": offset})).mappings().all()
    return {"group_id": gid, "person_id": g["person_id"], "hidden": g["hidden"],
            "faces": [_face_row(r) for r in rows]}


async def items_for_person(s: Any, person_id: int, *, confirmed_only: bool = False,
                           kind: str | None = None, limit: int = 200, offset: int = 0) -> list[dict[str, Any]]:
    """The search hook (slices 5-6): every photo and video ``person_id`` is
    in, newest first, each with whether every sighting is confirmed and,
    for a video, their appearances in time order: ``appearances``
    (``[{"at_s", "end_s"}]``, first to last sighting) and ``moments`` (each
    appearance's start, where a hit opens the player)."""
    rows = (await s.execute(text(
        "SELECT i.id AS item_id, i.library_id, i.rel_path, i.kind, i.taken_at, "
        "array_agg(f.at_s ORDER BY f.at_s) FILTER (WHERE f.at_s IS NOT NULL) AS moments, "
        "array_agg(COALESCE(f.end_s, f.at_s) ORDER BY f.at_s) FILTER (WHERE f.at_s IS NOT NULL) AS ends, "
        "bool_and(f.confirmed) AS confirmed, count(f.id) AS faces, i.size_bytes, i.mtime "
        "FROM media_faces f JOIN media_items i ON i.id = f.item_id "
        "WHERE f.person_id = :p AND (NOT :c OR f.confirmed) AND (CAST(:k AS TEXT) IS NULL OR i.kind = :k) "
        # One photo, one hit: only the member Photos shows (V116).
        "AND i.paired_jpeg_id IS NULL "
        "GROUP BY i.id ORDER BY i.taken_at DESC NULLS LAST, i.mtime DESC, i.id DESC LIMIT :l OFFSET :o"),
        {"p": person_id, "c": confirmed_only, "k": kind, "l": limit, "o": offset})).mappings().all()
    out = []
    for r in rows:
        d = dict(r)
        d["moments"] = [float(x) for x in (d["moments"] or [])]
        ends = [float(x) for x in (d.pop("ends") or [])]
        d["appearances"] = [{"at_s": a, "end_s": max(a, e)} for a, e in zip(d["moments"], ends)]
        d["taken_at"] = d["taken_at"].isoformat() if d["taken_at"] else None
        d["v"] = search.thumb_version(d.pop("size_bytes"), d.pop("mtime"))
        out.append(d)
    return out


async def person_ids_with_faces(s: Any, name: str) -> list[int]:
    """People called ``name`` who have confirmed faces (the search's
    person filter: "photos of Sarah")."""
    rows = (await s.execute(text(
        "SELECT DISTINCT p.id FROM people p JOIN media_faces f ON f.person_id = p.id AND f.confirmed "
        "WHERE lower(btrim(p.name)) = lower(btrim(:n))"), {"n": name})).all()
    return [int(r[0]) for r in rows]



async def named_people_with_faces(s: Any) -> list[tuple[int, str]]:
    """Every named person with confirmed faces, as (id, name): what the
    chat and voice search (:mod:`.ask`) match a name in a question against."""
    rows = (await s.execute(text(
        "SELECT DISTINCT p.id, p.name FROM people p JOIN media_faces f ON f.person_id = p.id AND f.confirmed "
        "WHERE p.name IS NOT NULL AND btrim(p.name) <> ''"))).all()
    return [(int(r[0]), str(r[1])) for r in rows]

# ─── the analyser (photos) and the hook for video frames (slice 3) ───────


_engine: FaceEngine | None = None


def engine() -> FaceEngine:
    global _engine
    if _engine is None:
        _engine = FaceEngine()
    return _engine


def set_engine(e: FaceEngine | None) -> None:
    """Tests: a fake engine (or None for the real one)."""
    global _engine
    _engine = e


async def _detect(ctx: Any, image: Any) -> list[Found]:
    """The engine on one picture, voice first (waits for quiet, cancelled
    and asked again when a turn starts) and counted against the item's
    time budget; ONNX Runtime runs in a thread, one intra-op thread."""
    eng = engine()

    def work() -> list[Found]:
        return eng.faces(image)

    if ctx is None:
        return await asyncio.to_thread(work)
    return await ctx.model_step(lambda: asyncio.to_thread(work), needs_ai=False)


class FaceAnalyser:
    """Faces in photos. Registered with the runner; runs only while the
    switch is on and the pinned models are on disk."""

    name = ANALYSER
    kinds = frozenset({"image"})
    order = 1           # cheap: right after the fingerprint (design §4)
    deepens = False

    def wanted(self, item: Any, sw: dict[str, Any]) -> bool:
        return bool(sw.get("faces")) and face_models.ready()

    async def run(self, item: Any, ctx: Any) -> None:
        from domovoi import executors, image_safety
        from domovoi.media_understanding.runner import Skip

        # Formats the face stage can decode (HEIC, HEIF and TIFF are not:
        # skipped, not failed three times).
        if Path(str(item.rel_path)).suffix.lower() not in FACE_EXTENSIONS:
            raise Skip(CODE_FORMAT)
        # The photo stage's cap, on the file as it is now (security review
        # 2026-11-23, M11): never a whole multi-gigabyte "x.jpg" in memory.
        try:
            size = (await asyncio.to_thread(os.stat, item.path)).st_size if item.path is not None                 else int(item.size_bytes)
        except OSError:
            size = int(item.size_bytes)
        if max(size, int(item.size_bytes)) > MAX_FACE_PHOTO_BYTES:
            raise Skip(CODE_TOO_LARGE)
        async with ctx.charge():
            data = await ctx.read(0, min(size, MAX_FACE_PHOTO_BYTES))
        try:
            image = await executors.run("pictures", load_picture, data)
        except image_safety.PictureRefused:
            raise Skip(CODE_UNREADABLE) from None
        finally:
            data = b""
        found = await _detect(ctx, image)
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            # A retried photo starts clean (confirmed faces are the
            # household's and stay).
            # Faces carried from another file of the same photo stay too.
            await s.execute(text("DELETE FROM media_faces WHERE item_id = :i AND NOT confirmed "
                                 "AND carried_from IS NULL"), {"i": item.id})
            try:
                ids = await store(s, item.id, found)
            except FacesOff:
                from domovoi.media_understanding.runner import Skip

                raise Skip("faces-off") from None
            # What a person confirmed on another file of this photo goes on
            # the matching face found here (V116).
            await match_carried(s, item.id, settle=True)
        await ctx.save({"faces": len(ids)})


@dataclass
class _Sighting:
    face_id: int
    emb: np.ndarray
    quality: float
    last_s: float


class VideoFaces:
    """The hook slice 3 calls for a video's keyframes.

    ::

        vf = await faces.VideoFaces.start(item.id)     # None: faces off / no models
        for at_s, image in keyframes:                  # in time order
            if vf is not None:
                await vf.frame(at_s, image, ctx=ctx)   # a Pillow RGB image (or bytes)

    At most one frame per :data:`VIDEO_MIN_GAP_S` is looked at (call it on
    every candidate frame, before the caption cap: faces are cheap). One
    person's sightings within :data:`APPEARANCE_GAP_S` of each other are
    one row, an *appearance*, from its first moment (``at_s``) to its last
    (``end_s``), keeping the best-looking face, so a 10-minute clip makes a
    few rows, not hundreds. A restart carries on after the last saved
    moment.
    """

    def __init__(self, item_id: int, resume_after: float | None) -> None:
        self.item_id = item_id
        self.resume_after = resume_after
        self.last_frame: float | None = None
        self.open: list[_Sighting] = []

    @classmethod
    async def start(cls, item_id: int) -> "VideoFaces | None":
        from domovoi.db.session import session_scope

        if not face_models.ready():
            return None
        async with session_scope() as s:
            if not (await switches.read(s))["faces"]:
                return None
            last = (await s.execute(text("SELECT max(COALESCE(end_s, at_s)) FROM media_faces WHERE item_id = :i"),
                                    {"i": item_id})).scalar()
        return cls(item_id, float(last) if last is not None else None)

    async def frame(self, at_s: float, image: Any, *, ctx: Any = None) -> int:
        """Faces in one keyframe; how many new appearances were saved."""
        at_s = float(at_s)
        if self.resume_after is not None and at_s <= self.resume_after:
            return 0
        if self.last_frame is not None and at_s - self.last_frame < VIDEO_MIN_GAP_S:
            return 0
        self.last_frame = at_s
        if isinstance(image, (bytes, bytearray)):
            from domovoi import executors

            image = await executors.run("pictures", load_picture, bytes(image))
        found = await _detect(ctx, image)
        self.open = [o for o in self.open if at_s - o.last_s <= APPEARANCE_GAP_S]
        new: list[Found] = []
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            for f in found:
                emb = unit(f.embedding)
                same = max(self.open, key=lambda o: float(o.emb @ emb), default=None)
                if same is not None and float(same.emb @ emb) >= APPEARANCE_MATCH:
                    same.last_s = at_s
                    # The appearance now runs to this sighting (confirmed or not).
                    await s.execute(text(
                        "UPDATE media_faces SET end_s = GREATEST(COALESCE(end_s, at_s), :t) WHERE id = :f"),
                        {"t": at_s, "f": same.face_id})
                    if f.quality > same.quality:
                        # A better look at the same appearance: keep it (the
                        # start stays the first moment). Group it again only
                        # when nobody has confirmed it.
                        same.quality, same.emb = f.quality, emb
                        await s.execute(text(
                            "UPDATE media_faces SET box = :b, quality = :q, embedding = :e "
                            "WHERE id = :f AND NOT confirmed"),
                            {"b": [float(x) for x in f.box], "q": float(f.quality), "e": to_bytes(emb),
                             "f": same.face_id})
                    continue
                new.append(f)
            try:
                ids = await store(s, self.item_id, new, at_s=at_s)
            except FacesOff:
                return 0
            rows = (await s.execute(text(
                "SELECT id, embedding, quality FROM media_faces WHERE id = ANY(:ids)"), {"ids": ids})).all()
        for fid, emb, q in rows:
            self.open.append(_Sighting(int(fid), unit(from_bytes(emb)), float(q or 0), at_s))
        return len(ids)


# ─── the runner's housekeeping: model fetch, re-queue, nightly re-group ──


_fetch_task: asyncio.Task | None = None


async def _fetch_models() -> None:
    from domovoi import egress
    from domovoi.db.session import session_scope

    try:
        await asyncio.to_thread(face_models.download)
        err = None
    except egress.InternetTurnedOff:
        err = "internet access is turned off"
    except face_models.ModelsUnavailable as e:
        err = e.why
    except Exception as e:  # noqa: BLE001
        err = type(e).__name__
    async with session_scope() as s:
        await write_state(s, fetch_error=err)


async def requeue_photos(s: Any) -> int:
    """Photos analysed before faces were on (or before the models came):
    queued again; only the faces stage runs (the others are done)."""
    r = await s.execute(text(
        "UPDATE media_items i SET state = 'pending', attempts = 0, updated_at = now() "
        "WHERE i.kind = 'image' AND i.state IN ('done', 'skipped') AND NOT EXISTS ("
        f"SELECT 1 FROM media_item_stages st WHERE st.item_id = i.id AND st.analyser = '{ANALYSER}')"))
    return int(r.rowcount or 0)


async def requeue_faceless(s: Any) -> int:
    """After a forgotten face is undone: photos the faces stage finished
    with no face stored are queued again for faces (only that stage
    runs)."""
    await s.execute(text(
        f"DELETE FROM media_item_stages st WHERE st.analyser = '{ANALYSER}' AND NOT EXISTS ("
        "SELECT 1 FROM media_faces f WHERE f.item_id = st.item_id)"))
    return await requeue_photos(s)


async def housekeeping(runner: Any) -> None:
    """Each library step, with the switches read: fetch the models when
    faces are on and they aren't there (only then: never on a house that
    didn't opt in); once they are, queue the photos again; in the night
    window, re-group once a night."""
    global _fetch_task
    from domovoi.db.session import session_scope

    if not runner.sw.get("faces"):
        return
    if not face_models.ready():
        if (_fetch_task is None or _fetch_task.done()) and face_models.may_retry():
            _fetch_task = asyncio.ensure_future(_fetch_models())
        return
    async with session_scope() as s:
        st = await read_state(s)
        if not st.get("requeued"):
            n = await requeue_photos(s)
            await write_state(s, requeued=True, fetch_error=None)
            log.info("faces: %d photo%s queued for faces", n, "" if n == 1 else "s")
    tonight = date.today().isoformat()
    if runner.in_night() and st.get("last_regroup") != tonight:
        # The night's mark goes first, in its own transaction: a re-group
        # that dies (a restart, the watchdog) is not tried again tonight.
        async with session_scope() as s:
            if not await _faces_on_locked(s):
                return
            await write_state(s, last_regroup=tonight,
                              regroup_attempts=int(st.get("regroup_attempts") or 0) + 1)
        out = await regroup_night()
        if out is None:
            return
        log.info("faces: nightly re-group: %d free faces, %d suggested, %d new groups",
                 out["faces"], out["suggested"], out["groups_made"])


def install() -> None:
    """Register the analyser and the housekeeping with the runner."""
    from domovoi.media_understanding import runner

    runner.register(FaceAnalyser())
    runner.register_housekeeping("faces", housekeeping)


async def item_faces(s: Any, item_id: int, *, admin: bool, most: int = 200) -> list[dict[str, Any]]:
    """The faces found in one photo or video, for its details sheet
    (web/backend/api/media_details.py): who (a named person's name, or
    the group), whether it was confirmed, and when in a video. A face in
    a hidden group only for an admin. Never an embedding or a box: the
    face tables are read here, by the faces code, and nowhere else
    (tests/test_media_faces.py)."""
    rows = (await s.execute(text(
        "SELECT f.id, f.person_id, p.name, f.confirmed, f.group_id, f.at_s, f.end_s, "
        "coalesce(g.hidden, false) AS hidden "
        "FROM media_faces f LEFT JOIN face_groups g ON g.id = f.group_id "
        "LEFT JOIN people p ON p.id = f.person_id "
        "WHERE f.item_id = :i AND (:admin OR NOT coalesce(g.hidden, false)) "
        "ORDER BY f.at_s NULLS FIRST, f.confirmed DESC, f.quality DESC NULLS LAST, f.id LIMIT :l"),
        {"i": item_id, "admin": admin, "l": most})).mappings().all()
    out = []
    for r in rows:
        out.append({
            "person_id": r["person_id"],
            "name": r["name"] if r["person_id"] is not None else None,
            "confirmed": bool(r["confirmed"]),
            "group_id": r["group_id"],
            "hidden": bool(r["hidden"]),
            "at_s": float(r["at_s"]) if r["at_s"] is not None else None,
            "end_s": float(r["end_s"]) if r["end_s"] is not None else None,
        })
    return out


def shared_people_sql(cols: str) -> str:
    """Photos organizing's More like this (1.6.0, organize.py): a SELECT of
    ``cols`` over the faces in photo ``:src`` (``f1``) and the faces of the
    same person, or of the same unnamed group, in other photos (``f2``);
    hidden (strangers') groups never count. Read only; the caller adds
    conditions on ``f2.item_id`` and binds ``:src``."""
    return ("SELECT " + cols + " FROM media_faces f1 "
            "JOIN media_faces f2 ON f2.item_id <> f1.item_id AND ((f1.person_id IS NOT NULL "
            "AND f2.person_id = f1.person_id) "
            "OR (f1.person_id IS NULL AND f1.group_id IS NOT NULL AND f2.group_id = f1.group_id)) "
            "LEFT JOIN face_groups g ON g.id = f1.group_id "
            "WHERE f1.item_id = :src AND NOT coalesce(g.hidden, false)")
