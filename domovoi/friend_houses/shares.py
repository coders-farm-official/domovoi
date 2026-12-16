"""Photos (P2) and files (P3) between friend houses: the share records and
their rules (1.6.0, P2; design note 1.6.0/FRIEND-SHARES.md).

The offer is a small signed ``KIND_SHARE`` envelope over Tor
(:mod:`domovoi.friend_houses.share_wire`), queued like a message; the
photos move only over fast transfer
(:mod:`domovoi.friend_houses.share_transfer`). This module is the only
writer of the V110 tables and of the photo marks in V111.

**Who** (owner questions 1, 2, 3 and 16), checked here, whatever a page
shows (:class:`Actor`):

* shares and sends: a person on their own linked phone or browser who is
  not marked as a child, or an admin. Children, shared screens and
  unlinked browsers never. An admin can narrow it to admins only;
* a photo going to a friend that shows someone marked as a child waits for
  an admin's OK while face recognition is on ("checking");
* accepts, declines: any linked adult, or an admin; the first share from a
  new person at a friend's house needs an admin ("Allow <person> at
  <friend> to send photos and files here?");
* cancels: the person who sent it or an admin (out); anyone who may accept
  (in).

**Passing on** (owner question 8, security F1). A photo received from a
friend (a ``friend_shared_photos`` row, direction ``in``) is never sent on:
every send path leaves it out, counts it, and refuses a request that names
only received photos (``received_item``). "Make my own copy" makes a new
file that is this house's own.

**What is logged** (section 3.8): the share and its items as here; never an
internet address, a key, a token or a file's contents.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import direct_wire as dw
from domovoi.friend_houses import envelope as fe
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import photo_prep as pp
from domovoi.friend_houses import share_wire as sw

log = logging.getLogger("domovoi.friend_houses.shares")

SETTINGS_KEY = "friend_shares"
SETTINGS_DEFAULTS: dict[str, Any] = {"who_may_share": "people", "resize_default": True,
                                     "strip_location_in_files": True}
EXPIRE_DAYS = 14
#: How many times a friend may ask again for a share already sent in full
#: before the share ends (R8M-FRIEND-4); counted in memory.
MAX_RESENDS = 10
_RESENDS: dict[bytes, int] = {}
MAX_OFFERS_WAITING_PER_FRIEND = 20
LIVE = ("offered", "waiting", "checking", "accepted", "moving", "paused")
ENDED = ("done", "declined", "cancelled", "expired", "failed")
PAGE = 50
_LOCK = asyncio.Lock()

RECEIVED_ITEM = "received_item"
SHEET_REPASS = "{friend} can make their own copy of anything you send, and share that."
NOTICE = ("You are responsible for what you send to friends. This house keeps a record of what was sent, "
          "to whom and by whom.")
RESPONSIBLE = "You're responsible for what you send."


class ShareError(Exception):
    """Something a person can fix; ``code`` is the HTTP answer the route
    gives (403 who, 404 not found, 409 not now, 422 a bad request)."""

    def __init__(self, message: str, code: int = 409, reason: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.reason = reason


def _db():
    from domovoi.db.session import session_scope

    return session_scope()


def _service():
    from domovoi.friend_houses import service

    return service


# ─── who is asking ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Actor:
    person_id: int | None = None
    name: str | None = None
    child: bool = False
    admin: bool = False
    shared: bool = False

    @property
    def linked(self) -> bool:
        return self.person_id is not None and not self.shared

    @property
    def adult(self) -> bool:
        return self.linked and not self.child

    @property
    def label(self) -> str:
        # Mid-sentence ("Cancelled by an admin."), Testing r17.
        return self.name if self.linked and self.name else "an admin"

    def may_share(self, who_may_share: str = "people") -> bool:
        """Owner questions 1 and 3: a linked adult or an admin."""
        if self.admin:
            return True
        return who_may_share == "people" and self.adult

    def may_accept(self) -> bool:
        """Owner question 16: a linked adult, or an admin. Never a child."""
        return self.admin or self.adult

    def viewer(self, faces_on: bool = False):
        from domovoi.media_understanding import organize as org

        return org.Viewer(person_id=self.person_id if self.linked else None, shared=self.shared,
                          admin=self.admin, faces_on=faces_on, child=self.child)


async def actor_from_request(request: Any) -> Actor:
    """The caller, resolved by the core itself: the device whose key the
    request presents (header or cookie, forwarded by the web hop), its
    person, and whether an admin Bearer came with it. A device named by id
    alone is never trusted here."""
    from domovoi import admin_auth, chat_access

    admin = await admin_auth.check_admin_request(request) in ("ok", "pre-setup")
    person, name, child, shared = None, None, False, False
    async with _db() as s:
        found = await chat_access.request_device(s, request)
        if found is not None:
            device_id, shared = found
            row = (await s.execute(text(
                "SELECT p.id, p.name, coalesce(p.is_child, false) FROM devices d "
                "JOIN people p ON p.id = d.owner_person_id WHERE d.device_id = :d"),
                {"d": device_id})).first()
            if row is not None and not shared:
                person, name, child = int(row[0]), str(row[1])[:60], bool(row[2])
    return Actor(person, name, child, admin, bool(shared))


# ─── settings ─────────────────────────────────────────────────────────────


async def read_settings(s: Any) -> dict[str, Any]:
    raw = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"),
                           {"k": SETTINGS_KEY})).scalar()
    out = dict(SETTINGS_DEFAULTS)
    if isinstance(raw, dict):
        if raw.get("who_may_share") in ("people", "admins"):
            out["who_may_share"] = raw["who_may_share"]
        for k in ("resize_default", "strip_location_in_files"):
            if isinstance(raw.get(k), bool):
                out[k] = raw[k]
    return out


async def write_settings(patch: dict[str, Any]) -> dict[str, Any]:
    import json

    if not patch or not set(patch) <= set(SETTINGS_DEFAULTS):
        raise ShareError("Send who_may_share, resize_default or strip_location_in_files.", 422)
    if "who_may_share" in patch and patch["who_may_share"] not in ("people", "admins"):
        raise ShareError("who_may_share is people or admins.", 422)
    for k in ("resize_default", "strip_location_in_files"):
        if k in patch and not isinstance(patch[k], bool):
            raise ShareError(f"{k} is true or false.", 422)
    async with _db() as s:
        cur = await read_settings(s)
        cur.update(patch)
        await s.execute(text(
            "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"), {"k": SETTINGS_KEY, "v": json.dumps(cur)})
    return cur


async def set_rules(friend_id: str, *, auto_accept_gb: int | None, ask_each_batch: bool) -> dict[str, Any]:
    if auto_accept_gb is not None and (not isinstance(auto_accept_gb, int) or isinstance(auto_accept_gb, bool)
                                       or not 1 <= auto_accept_gb <= 10_000):
        raise ShareError("auto_accept_gb is a number of GB from 1 to 10000, or null for off.", 422)
    if not isinstance(ask_each_batch, bool):
        raise ShareError("ask_each_batch is true or false.", 422)
    async with _db() as s:
        if (await s.execute(text("SELECT 1 FROM friend_houses_friends WHERE id = :f AND state = 'active'"),
                            {"f": friend_id})).first() is None:
            raise ShareError("There's no such friend.", 404)
        await s.execute(text(
            "INSERT INTO friend_share_rules (friend_id, auto_accept_gb, ask_each_batch) VALUES (:f, :g, :a) "
            "ON CONFLICT (friend_id) DO UPDATE SET auto_accept_gb = :g, ask_each_batch = :a, updated_at = now()"),
            {"f": friend_id, "g": auto_accept_gb, "a": ask_each_batch})
    return {"friend_id": friend_id, "auto_accept_gb": auto_accept_gb, "ask_each_batch": ask_each_batch}


async def get_rules(friend_id: str) -> dict[str, Any]:
    """One friend's sharing rules, for the admin's page."""
    async with _db() as s:
        if (await s.execute(text("SELECT 1 FROM friend_houses_friends WHERE id = :f"),
                            {"f": friend_id})).first() is None:
            raise ShareError("There's no such friend.", 404)
        r = await _rules(s, friend_id)
    return {"friend_id": friend_id, "auto_accept_gb": r["auto_accept_gb"], "ask_each_batch": r["ask_each_batch"]}


async def _rules(s: Any, friend_id: str) -> dict[str, Any]:
    r = (await s.execute(text("SELECT auto_accept_gb, ask_each_batch, oneoff_album_id FROM friend_share_rules "
                              "WHERE friend_id = :f"), {"f": friend_id})).first()
    return {"auto_accept_gb": r[0], "ask_each_batch": bool(r[1]), "oneoff_album_id": r[2]} if r else \
        {"auto_accept_gb": None, "ask_each_batch": False, "oneoff_album_id": None}


# ─── the responsibility notice (3.6) ──────────────────────────────────────


async def notice_needed(s: Any, actor: Actor) -> bool:
    if not actor.linked:
        return False
    return (await s.execute(text("SELECT 1 FROM friend_share_notice WHERE person_id = :p"),
                            {"p": actor.person_id})).first() is None


async def accept_notice(s: Any, actor: Actor) -> None:
    if actor.linked:
        await s.execute(text("INSERT INTO friend_share_notice (person_id) VALUES (:p) ON CONFLICT DO NOTHING"),
                        {"p": actor.person_id})


# ─── which friends are ready ──────────────────────────────────────────────


async def friend_ready(friend_id: str) -> tuple[Any, str | None]:
    """``(FriendInfo, None)`` when a share to this friend may be OFFERED
    (section 3.1: the first four gates; the transfer itself may still
    wait), else ``(FriendInfo or None, the plain reason)``."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    f = await ds.friend(friend_id=friend_id)
    if f is None:
        return None, "That house isn't a friend any more."
    if not ds._fh_enabled():
        return f, "Friend Houses is off."
    house = await ds.load_settings()
    reason = dr.local_gate(policy=ds._policy(), mac=ds.is_mac(), house=house, friend_enabled=f.enabled,
                           consent=f.consent, helper_up=True)
    if reason is None and f.peer_proto is not None and f.peer_proto < 3:
        return f, f"{f.name}'s Domovoi needs an update for fast transfer."
    if reason is not None:
        return f, dw.sentence(reason, friend=f.name, house="this house")
    return f, None


async def ready_friends() -> list[dict[str, Any]]:
    from domovoi.friend_houses import direct_service as ds

    out = []
    for f in await ds.friends():
        _f, why = await friend_ready(f.id)
        if why is not None and why.endswith("needs an update for fast transfer."):
            continue  # not pickable
        connect = None
        if why is None:
            from domovoi.friend_houses import direct as dr

            peer = dr.peer_gate(f.peer_proto, f.peer_status)
            connect = dw.sentence(peer, friend=f.name, house="this house") if peer is not None else None
        out.append({"id": f.id, "name": f.name, "ready": why is None, "why": why,
                    "connect_note": connect})
    return out


async def can_share(actor: Actor) -> bool:
    """Whether "Share with a friend house" / "Send to a friend" show at all:
    Friend Houses and fast transfer on, at least one ready friend, and this
    person may share. Otherwise hidden, not greyed."""
    async with _db() as s:
        rule = (await read_settings(s))["who_may_share"]
    if not actor.may_share(rule):
        return False
    return any(f["ready"] for f in await ready_friends())


# ─── picking the photos ───────────────────────────────────────────────────


@dataclass
class Picked:
    ids: list[int]           # media_items to send (the shown member: edit, else JPEG copy)
    received: int            # left out: came from a friend
    heic: int                # left out: a HEIC without its JPEG copy
    children: list[int]      # of ids: held for an admin (faces on): shows a child, or can't be checked
    too_big: int = 0         # left out: full size, over what a friend's house takes
    unchecked: list[int] = field(default_factory=list)  # of children: not scanned for faces (R8-SHARE-3)
    waiting: list[int] = field(default_factory=list)    # left out for now: not scanned yet (album sync)


async def pick(s: Any, item_ids: list[int], *, resize: bool = True, defer_unscanned: bool = False) -> Picked:
    """The photos that may go, and what is left out and why. At full size
    (``resize`` off) a photo over what a friend's house can take (its
    decoder's 64 MiB) is left out here, with the sentence, rather than
    prepared and refused there (Testing 2026-12-07); preparing checks the
    rebuilt file again. With faces on, a photo the face stage hasn't scanned
    is not sent as if it were checked: it is held for an admin's OK like a
    photo of a child, or with ``defer_unscanned`` (an album's sync) left out
    for now and picked up after the scan (R8-SHARE-3)."""
    from domovoi.friend_houses import photo_decoder

    rows = (await s.execute(text(
        "SELECT m.id, m.rel_path, m.paired_jpeg_id, "
        "  EXISTS (SELECT 1 FROM friend_shared_photos fp WHERE fp.item_id = m.id AND fp.direction = 'in') "
        # Anything still inside a "From <friend>" folder photos landed in
        # counts as received too, whatever its row says (a copy or a move
        # inside it makes a new row; P3 carries the mark across Files).
        "  OR EXISTS (SELECT 1 FROM friend_share_items fi JOIN friend_shares fs ON fs.id = fi.share_id "
        "    WHERE fs.direction = 'in' AND fi.library_id = m.library_id AND fi.rel_path IS NOT NULL "
        "    AND split_part(fi.rel_path, '/', 1) = split_part(m.rel_path, '/', 1) "
        "    AND position('/' IN m.rel_path) > 0) "
        # The received mark Files carries across moves, copies, zips and
        # extracts (V113, security F1): wherever the photo is now.
        "  OR EXISTS (SELECT 1 FROM friend_received_files rf WHERE rf.library_id = m.library_id "
        "    AND rf.rel_path = m.rel_path) "
        "FROM media_items m WHERE m.id = ANY(CAST(:ids AS bigint[])) AND m.kind = 'image' "
        "AND m.missing_since IS NULL ORDER BY m.id"), {"ids": item_ids})).all()
    sizes = {int(r[0]): int(r[1]) for r in await s.execute(text(
        "SELECT id, size_bytes FROM media_items WHERE id = ANY(CAST(:ids AS bigint[])) "
        "OR id IN (SELECT paired_jpeg_id FROM media_items WHERE id = ANY(CAST(:ids AS bigint[])))"),
        {"ids": item_ids})}
    out, received, heic, too_big = [], 0, 0, 0
    for item_id, rel, paired, is_received in rows:
        if is_received:
            received += 1
            continue
        ext = os.path.splitext(str(rel))[1].lower()
        if paired is not None or ext in (".heic", ".heif"):
            # A photo goes as the member Photos shows (catalog.pair_photos):
            # the edit when there is one, else the JPEG copy of a HEIC.
            if paired is None:
                heic += 1
                continue
            item_id = int(paired)
            mark = (await s.execute(text(
                "SELECT 1 FROM friend_shared_photos WHERE item_id = :i AND direction = 'in' "
                "UNION ALL SELECT 1 FROM friend_received_files rf JOIN media_items m "
                "ON m.library_id = rf.library_id AND m.rel_path = rf.rel_path WHERE m.id = :i"),
                {"i": item_id})).first()
            if mark or await _in_received_folder(s, item_id):
                received += 1
                continue
        if not resize and sizes.get(int(item_id), 0) > photo_decoder.MAX_INPUT:
            too_big += 1
            continue
        if int(item_id) not in out:
            out.append(int(item_id))
    children: list[int] = []
    from domovoi.media_understanding import faces, switches

    unchecked: list[int] = []
    waiting: list[int] = []
    if out and (await switches.read(s))["faces"]:
        state = await faces.hold_states(s, out)
        waiting = [i for i in out if state.get(i) == "waiting"]
        cannot = [i for i in out if state.get(i) == "cannot"]
        if defer_unscanned:
            out = [i for i in out if i not in set(waiting)]
        else:
            cannot, waiting = cannot + waiting, []
        unchecked = cannot
        children = [i for i in out if state.get(i) in ("child", "cannot", "waiting")]
    return Picked(out, received, heic, children, too_big, unchecked, waiting)


async def _in_received_folder(s: Any, item_id: int) -> bool:
    return bool((await s.execute(text(
        "SELECT 1 FROM media_items m WHERE m.id = :i AND position('/' IN m.rel_path) > 0 AND EXISTS ("
        "SELECT 1 FROM friend_share_items fi JOIN friend_shares fs ON fs.id = fi.share_id "
        "WHERE fs.direction = 'in' AND fi.library_id = m.library_id AND fi.rel_path IS NOT NULL "
        "AND split_part(fi.rel_path, '/', 1) = split_part(m.rel_path, '/', 1))"), {"i": item_id})).first())


def left_out_lines(p: Picked) -> list[str]:
    lines = []
    if p.received:
        lines.append(pp.received_left_out(p.received))
    if p.heic:
        lines.append(pp.heic_left_out(p.heic))
    if p.too_big:
        lines.append(pp.too_big_left_out(p.too_big))
    return lines


async def _album_item_ids(s: Any, album_id: int) -> list[int]:
    return [int(r[0]) for r in await s.execute(text(
        "SELECT item_id FROM photo_album_items WHERE album_id = :a ORDER BY added_at, item_id"), {"a": album_id})]


async def _faces_on(s: Any) -> bool:
    from domovoi.media_understanding import switches

    return bool((await switches.read(s))["faces"])


async def _album_for(s: Any, actor: Actor, album_id: int) -> dict[str, Any]:
    """The album, if this person may share it: visible (else 404), not one
    that follows a friend's, a private one only by its owner, a household
    one by its maker or an admin."""
    from domovoi.media_understanding import organize as org

    a = await org.album(s, actor.viewer(), album_id)
    if a is None:
        raise ShareError("no such album", 404)
    if a.get("follows"):
        raise ShareError("This album follows a friend's album. It can't be shared on.", 409, RECEIVED_ITEM)
    if a["_private_to"] is not None:
        if not (actor.linked and a["_private_to"] == actor.person_id):
            raise ShareError("no such album", 404)
    elif not (actor.admin or (actor.linked and a["_created_by"] == actor.person_id)):
        raise ShareError("Only the person who made this album, or an admin, can share it.", 403)
    return a


def _unchecked_line(p: Picked) -> str | None:
    lines = []
    if p.unchecked:
        n = len(p.unchecked)
        lines.append(f"{pp.count(n, 'photo hasn', 'photos haven')}'t been checked for faces. "
                     f"An admin here checks {'it' if n == 1 else 'them'} before {'it goes' if n == 1 else 'they go'}.")
    if p.waiting:
        n = len(p.waiting)
        lines.append(f"{pp.count(n, 'photo hasn', 'photos haven')}'t been checked for faces yet. "
                     f"{'It goes' if n == 1 else 'They go'} once checked.")
    return " ".join(lines) or None


async def preview(actor: Actor, *, album_id: int | None = None, item_ids: list[int] | None = None,
                  friend_id: str | None = None, resize: bool = True) -> dict[str, Any]:
    """What the share sheet shows before anything is sent: counts, what is
    left out and why, the photos of children, an estimate, the lines."""
    async with _db() as s:
        rule = (await read_settings(s))["who_may_share"]
        if not actor.may_share(rule):
            raise ShareError("This phone or browser can't share photos with friend houses.", 403)
        if album_id is not None:
            await _album_for(s, actor, album_id)
            ids = await _album_item_ids(s, album_id)
        else:
            ids = list(item_ids or [])
        p = await pick(s, ids, resize=resize, defer_unscanned=album_id is not None)
        faces = await _faces_on(s)
        sizes = (await s.execute(text(
            "SELECT coalesce(sum(size_bytes), 0) FROM media_items WHERE id = ANY(CAST(:ids AS bigint[]))"),
            {"ids": p.ids})).scalar()
        notice = await notice_needed(s, actor)
    name = "your friend"
    if friend_id:
        f, _why = await friend_ready(friend_id)
        name = f.name if f is not None else name
    est_small = len(p.ids) * 1_500_000
    shows_child = [i for i in p.children if i not in set(p.unchecked)]
    return {
        "count": len(p.ids), "left_out": left_out_lines(p), "received": p.received, "heic": p.heic,
        "too_big": p.too_big,
        "children": len(shows_child),
        "children_line": (f"{pp.count(len(shows_child), 'photo shows', 'photos show')} someone marked as a "
                          f"child. An admin here checks {'it' if len(shows_child) == 1 else 'them'} before "
                          f"{'it goes' if len(shows_child) == 1 else 'they go'}." if faces and shows_child else
                          None if faces else "Check for photos of children before you send: Domovoi can't tell."),
        # Photos the face check hasn't looked at (R8-SHARE-3): held for an
        # adult, or in an album, sent once they are checked.
        "unchecked": len(p.unchecked) + len(p.waiting),
        "unchecked_line": _unchecked_line(p) if faces else None,
        "estimate_bytes": {"smaller": min(int(sizes or 0), est_small), "full": int(sizes or 0)},
        "what_leaves": "Only the pictures and the date each was taken go. Locations, camera details, names "
                       "and file names stay here.",
        "responsible": RESPONSIBLE, "repass": SHEET_REPASS.format(friend=name),
        "notice": NOTICE if notice else None,
        "friends": await ready_friends(),
    }


# ─── making a share (out) ─────────────────────────────────────────────────


#: ``cancelled_by`` when a share ended because the friendship did: a
#: reason, said "Cancelled: the friendship ended."
FRIENDSHIP_ENDED = "the friendship ended"


def _outbox() -> Path:
    return _service()._root() / "direct" / "out"


def _inbox() -> Path:
    return _service()._root() / "direct" / "in"


def ensure_staging() -> tuple[Path, Path]:
    """The staging folders, made and opened to the helper, which runs as a
    fixed user that isn't the core's (``CORE_LAUNCHED_USER``): the outbox
    readable (0755, the files in it 0644, :func:`open_to_helper`), the
    inbox writable (0777: the helper writes the parts, the core reads them
    and removes them). Their parent stays 0700, so no one else on the
    machine reaches either; the helper gets them as its two mounts."""
    parent = _service()._root() / "direct"
    parent.mkdir(parents=True, exist_ok=True)
    out, inbox = _outbox(), _inbox()
    for p, mode in ((parent, 0o700), (out, 0o755), (inbox, 0o777)):
        p.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(p, mode)
        except OSError:
            pass
    # Parts left by a helper that ran as the core's own user (before 1.6.0
    # r19) are opened to it, so a share in flight resumes.
    mine = os.getuid() if hasattr(os, "getuid") else None
    try:
        for f in inbox.iterdir():
            if mine is not None and f.is_file() and not f.is_symlink() and f.stat().st_uid == mine:
                os.chmod(f, 0o666)
    except OSError:
        pass
    return out, inbox


def open_to_helper(path: Path) -> None:
    """A staged file readable by the helper (the core's umask, 0027 in the
    unit, would leave it 0640). Never called on a hard link to a library
    file: :func:`domovoi.friend_houses.share_files._stage_file` links only
    files that are already readable to everyone."""
    try:
        os.chmod(path, 0o644)
    except OSError:
        pass


async def _gate_send(s: Any, actor: Actor, friend_id: str, *, accept_notice_now: bool,
                     what: str = "photos") -> Any:
    rule = (await read_settings(s))["who_may_share"]
    if not actor.may_share(rule):
        verb = "send files to" if what == "files" else "share photos with"
        raise ShareError(f"This phone or browser can't {verb} friend houses.", 403)
    f, why = await friend_ready(friend_id)
    if f is None:
        raise ShareError("That house isn't a friend any more.", 404)
    if why is not None:
        raise ShareError(why, 409)
    if await notice_needed(s, actor):
        if not accept_notice_now:
            raise ShareError(NOTICE, 409, "notice")
        await accept_notice(s, actor)
    return f


async def _new_out_share(s: Any, actor: Actor, f: Any, ids: list[int], *, children: list[int],
                         resize: bool, space_id: bytes | None, left_out: int,
                         album_name: str | None = None) -> bytes:
    share_id = secrets.token_bytes(16)
    held = bool(children)
    await s.execute(text(
        "INSERT INTO friend_shares (id, direction, purpose, friend_id, house_key, friend_name, space_id, "
        "person_id, person_name, state, item_count, resize, left_out, album_name) VALUES "
        "(:i, 'out', 'photos', :f, :h, :n, :sp, :p, :pn, :st, :c, :r, :lo, :an)"),
        {"i": share_id, "f": f.id, "h": f.house_key, "n": f.name[:60], "sp": space_id, "p": actor.person_id,
         "pn": actor.name if actor.linked else "admin", "st": "checking" if held else "offered",
         "c": len(ids), "r": resize, "lo": left_out, "an": album_name})
    for idx, item_id in enumerate(ids):
        await s.execute(text(
            "INSERT INTO friend_share_items (share_id, idx, name, type, size_bytes, state, media_item_id) "
            "VALUES (:s, :x, 'photo', 'image/jpeg', 0, :st, :m)"),
            {"s": share_id, "x": idx, "st": "held" if item_id in children else "pending", "m": item_id})
    log.info("Friend Houses: %s offered %d photos to %s", actor.label, len(ids), f.name)
    return share_id


def _chunks(ids: list[int], n: int = sw.MAX_ITEMS) -> list[list[int]]:
    return [ids[i:i + n] for i in range(0, len(ids), n)] or []


async def send_photos(actor: Actor, friend_id: str, item_ids: list[int], *, resize: bool | None = None,
                      accept_notice_now: bool = False) -> dict[str, Any]:
    """One-off photos (owner question 14): they land in the friend's
    standing "From <this house>" album. Received photos are left out and
    counted; a request of only received photos is refused (F1)."""
    if not item_ids or len(item_ids) > sw.MAX_ITEMS:
        raise ShareError("Send 1 to 500 photos at once.", 422)
    async with _LOCK, _db() as s:
        f = await _gate_send(s, actor, friend_id, accept_notice_now=accept_notice_now)
        if resize is None:
            resize = (await read_settings(s))["resize_default"]
        p = await pick(s, item_ids, resize=bool(resize))
        if not p.ids:
            if p.received:
                raise ShareError(pp.received_left_out(p.received), 409, RECEIVED_ITEM)
            if p.too_big:
                raise ShareError(pp.too_big_left_out(p.too_big), 409, "too_big")
            raise ShareError(pp.heic_left_out(p.heic) if p.heic else "No photos to send.", 409)
        share_id = await _new_out_share(s, actor, f, p.ids, children=p.children, resize=bool(resize),
                                        space_id=None, left_out=p.received + p.heic + p.too_big)
    kick()
    return {"id": share_id.hex(), "count": len(p.ids), "left_out": left_out_lines(p),
            "checking": len(p.children)}


async def share_album(actor: Actor, album_id: int, friend_id: str, *, resize: bool | None = None,
                      accept_notice_now: bool = False) -> dict[str, Any]:
    """Share an album with a friend house, kept in step one way (1.1). Only
    this house's own photos go."""
    from domovoi.friend_houses import shared_albums

    async with _LOCK, _db() as s:
        a = await _album_for(s, actor, album_id)
        f = await _gate_send(s, actor, friend_id, accept_notice_now=accept_notice_now)
        taken = (await s.execute(text(
            "SELECT 1 FROM friend_houses_spaces WHERE local_album_id = :a AND kind = 'album' AND origin = 'us' "
            "AND state = 'active' AND friend_id = :f"), {"a": album_id, "f": f.id})).first()
        if taken:
            raise ShareError(f"This album is already shared with {f.name}.", 409)
        if resize is None:
            resize = (await read_settings(s))["resize_default"]
        p = await pick(s, await _album_item_ids(s, album_id), resize=bool(resize), defer_unscanned=True)
        if not p.ids and p.received:
            raise ShareError(pp.received_left_out(p.received), 409, RECEIVED_ITEM)
        if not p.ids and p.too_big:
            raise ShareError(pp.too_big_left_out(p.too_big), 409, "too_big")
        space_id = await shared_albums.start(s, f, album_id, a["name"])
        shares = []
        for chunk in _chunks(p.ids):
            shares.append(await _new_out_share(
                s, actor, f, chunk, children=[i for i in p.children if i in chunk], resize=bool(resize),
                space_id=space_id, left_out=p.received + p.heic + p.too_big if not shares else 0,
                album_name=a["name"]))
        await shared_albums.note_sent(s, f, space_id, p.ids)
    kick()
    return {"space_id": space_id.hex(), "shares": [x.hex() for x in shares], "count": len(p.ids),
            "left_out": left_out_lines(p), "checking": len(p.children)}


async def add_to_album(actor: Actor, album_id: int, ids: list[int], *, accept_notice_now: bool = False) -> int:
    """Photos added to an album that is shared with a friend house go to
    that house, so the person adding needs the same right as sharing
    (FRIEND-SHARES section 6; R8-SHARE-2): "Only admins may share" applies,
    the responsibility notice is asked for, and the photos are offered here,
    as this person, so the record names who added them. Returns how many
    were added."""
    from domovoi.friend_houses import shared_albums
    from domovoi.media_understanding import organize as org

    async with _LOCK, _db() as s:
        spaces = (await s.execute(text(
            "SELECT id, house_key, friend_id, their_title FROM friend_houses_spaces "
            "WHERE local_album_id = :a AND kind = 'album' AND origin = 'us' AND state = 'active'"),
            {"a": album_id})).all()
        for fid_ in sorted({r[2] for r in spaces if r[2]}):
            await _gate_send(s, actor, fid_, accept_notice_now=accept_notice_now)
        added = await org.add_items(s, album_id, ids)
        # Also when nothing was added: an edit already in the album, held
        # back from the friend, goes when someone with the right adds it.
        for sid, house, fid_, title in spaces:
            await shared_albums.sync_space(s, bytes(sid), bytes(house), fid_, album_id, title,
                                           by=actor, only=set(ids))
    if spaces:
        kick()
    return added


async def stop_album_share(actor: Actor, album_id: int, friend_id: str) -> dict[str, Any]:
    from domovoi.friend_houses import shared_albums

    async with _LOCK, _db() as s:
        await _album_for(s, actor, album_id)
        space = (await s.execute(text(
            "SELECT id FROM friend_houses_spaces WHERE local_album_id = :a AND kind = 'album' AND origin = 'us' "
            "AND state = 'active' AND friend_id = :f"), {"a": album_id, "f": friend_id})).first()
        if space is None:
            raise ShareError("This album isn't shared with that friend.", 404)
        await shared_albums.leave(s, bytes(space[0]))
        await _cancel_live_for_space(s, bytes(space[0]), by=actor.label)
    kick()
    return {"stopped": True}


async def stop_following(actor: Actor, album_id: int) -> dict[str, Any]:
    """The followed copy becomes an ordinary album; the sender is told."""
    from domovoi.friend_houses import shared_albums

    async with _LOCK, _db() as s:
        space = (await s.execute(text(
            "SELECT sp.id, sh.accepted_by FROM friend_houses_spaces sp LEFT JOIN friend_shares sh "
            "ON sh.space_id = sp.id AND sh.direction = 'in' AND sh.accepted_at IS NOT NULL "
            "WHERE sp.local_album_id = :a AND sp.kind = 'album' AND sp.origin = 'them' AND sp.state = 'active' "
            "ORDER BY sh.accepted_at LIMIT 1"), {"a": album_id})).first()
        if space is None:
            raise ShareError("This album doesn't follow a friend's album.", 404)
        from domovoi.media_understanding import organize as org

        if await org.album(s, actor.viewer(), album_id) is None:
            raise ShareError("no such album", 404)
        if not (actor.admin or (actor.linked and space[1] == actor.name)):
            raise ShareError("Only the person who accepted it, or an admin, can stop following.", 403)
        await shared_albums.leave(s, bytes(space[0]))
        await _cancel_live_for_space(s, bytes(space[0]), by=actor.label)
    kick()
    return {"stopped": True}


async def approve(actor: Actor, share_hex: str) -> dict[str, Any]:
    """An admin checked the photos of children: they may go (owner Q2)."""
    if not actor.admin:
        raise ShareError("An admin checks photos of children.", 403)
    sid = _sid(share_hex)
    async with _db() as s:
        r = await s.execute(text("UPDATE friend_shares SET state = 'offered', updated_at = now() "
                                 "WHERE id = :i AND direction = 'out' AND state = 'checking'"), {"i": sid})
        if not r.rowcount:
            raise ShareError("That share isn't waiting for a check.", 404)
        await s.execute(text("UPDATE friend_share_items SET state = 'pending' WHERE share_id = :i AND state = 'held'"),
                        {"i": sid})
    kick()
    return {"id": share_hex, "state": "offered"}


# ─── preparing and offering (out) ─────────────────────────────────────────


async def _source_path(s: Any, item_id: int) -> Path | None:
    from domovoi.media_understanding import catalog

    row = (await s.execute(text("SELECT library_id, rel_path FROM media_items WHERE id = :i AND missing_since IS NULL"),
                           {"i": item_id})).first()
    if row is None:
        return None
    for lib in await catalog.libraries(s):
        if lib.id == row[0]:
            p = (lib.root / str(row[1])).resolve(strict=False)
            if catalog._within(p, lib.root):
                return p
    return None


async def prepare_pending() -> int:
    """Rebuild the photos of offered shares that aren't ready yet, then
    queue each offer. One share at a time, in a worker thread."""
    async with _db() as s:
        rows = [bytes(r[0]) for r in await s.execute(text(
            "SELECT id FROM friend_shares WHERE direction = 'out' AND state = 'offered' AND hashlist_sha256 IS NULL "
            "ORDER BY created_at LIMIT 4"))]
    for sid in rows:
        try:
            async with _db() as s:
                purpose = (await s.execute(text("SELECT purpose FROM friend_shares WHERE id = :i"),
                                           {"i": sid})).scalar()
            if purpose == "files":
                from domovoi.friend_houses import share_files

                await share_files.prepare(sid)
            else:
                await _prepare_one(sid)
        except Exception as e:  # noqa: BLE001 — that share fails, the rest go on
            log.warning("Friend Houses: preparing a share failed (%s)", type(e).__name__)
            await _set_state(sid, "failed", reason="damaged")
    return len(rows)


async def _prepare_one(sid: bytes) -> None:
    keys = fid.load()
    if keys is None:
        return
    async with _db() as s:
        share = (await s.execute(text("SELECT house_key, resize, friend_name FROM friend_shares WHERE id = :i"),
                                 {"i": sid})).first()
        items = (await s.execute(text(
            "SELECT idx, media_item_id FROM friend_share_items WHERE share_id = :i ORDER BY idx"), {"i": sid})).all()
        paths = {int(idx): await _source_path(s, int(mid)) if mid is not None else None for idx, mid in items}
    house_key, resize = bytes(share[0]), bool(share[1])
    out, _in = ensure_staging()
    names: set[str] = set()
    entries, wire_items = [], []
    for idx, mid in items:
        path = paths.get(int(idx))
        try:
            if path is None:
                raise pp.PhotoRefused("gone")
            original = await asyncio.to_thread(pp.file_sha256, path)
            prepared = await asyncio.to_thread(pp.prepare, path, resize=resize)
            from domovoi.friend_houses import photo_decoder

            if len(prepared.data) > photo_decoder.MAX_INPUT:
                # Rebuilt at full size, still over what a friend's house
                # takes: left out, never offered.
                async with _db() as s:
                    await s.execute(text("UPDATE friend_shares SET left_out = left_out + 1 WHERE id = :i"),
                                    {"i": sid})
                raise pp.PhotoRefused("too big")
        except (pp.PhotoRefused, OSError):
            from domovoi.friend_houses import shared_albums

            async with _db() as s:
                await s.execute(text("UPDATE friend_share_items SET state = 'refused' WHERE share_id = :i AND idx = :x"),
                                {"i": sid, "x": idx})
                space = (await s.execute(text("SELECT space_id FROM friend_shares WHERE id = :i"),
                                         {"i": sid})).scalar()
                if space is not None and mid is not None:
                    # Too large, broken, gone: an album's sync doesn't offer it again.
                    await shared_albums.note_skip(s, bytes(space), int(mid), "refused")
            continue
        staged = f"{sid.hex()}-{int(idx)}.{prepared.ext}"
        (out / staged).write_bytes(prepared.data)
        open_to_helper(out / staged)
        photo_id = keys.photo_id(house_key, original, resize)
        name = pp.date_name(prepared.taken, prepared.offset_min, prepared.ext, names)
        digest = pp.hashlist_digest(prepared.data)
        async with _db() as s:
            await s.execute(text(
                "UPDATE friend_share_items SET name = :n, type = :t, size_bytes = :z, photo_id = :p, "
                "taken_at = CASE WHEN :tk > 0 THEN to_timestamp(:tk) ELSE NULL END, staged = :st, "
                "sha256 = :h WHERE share_id = :i AND idx = :x"),
                {"n": name, "t": prepared.mime, "z": len(prepared.data), "p": photo_id, "tk": prepared.taken,
                 "st": staged, "h": __import__("hashlib").sha256(prepared.data).digest(), "i": sid, "x": idx})
        entries.append((len(prepared.data), digest))
        wire_items.append((int(idx), sw.Item(name, prepared.mime, len(prepared.data), "none", photo_id,
                                             prepared.taken, prepared.offset_min)))
    if not wire_items:
        await _set_state(sid, "failed", reason="too_big" if not resize else "damaged")
        return
    await _renumber(sid, [i for i, _ in wire_items])
    hashlist = __import__("hashlib").sha256(sw.index_bytes(entries)).digest()
    async with _db() as s:
        row = (await s.execute(text(
            "SELECT person_id, person_name, space_id, note, resize FROM friend_shares WHERE id = :i"),
            {"i": sid})).first()
        handle = keys.sender_handle(int(row[0])) if row[0] is not None else keys.sender_handle(0)
        offer = sw.Offer(sid, "photos", handle, (row[1] or "admin")[:60], tuple(it for _, it in wire_items),
                         sum(e[0] for e in entries), hashlist, row[3] or "", bytes(row[2]) if row[2] else sw.NO_ID,
                         bool(row[4]))
        await s.execute(text(
            "UPDATE friend_shares SET hashlist_sha256 = :h, total_bytes = :t, item_count = :c, updated_at = now(), "
            "expires_at = now() + make_interval(days => :d) WHERE id = :i"),
            {"h": hashlist, "t": offer.total, "c": len(wire_items), "d": EXPIRE_DAYS, "i": sid})
        await _queue(s, sid, house_key, sw.encode_offer(offer), keys)
    from domovoi.friend_houses import shared_albums

    async with _db() as s:
        await shared_albums.note_photo_ids(s, sid)
    _flush_soon(house_key)


async def _renumber(sid: bytes, kept: list[int]) -> None:
    """Refused photos leave the share; the rest are 0..n-1 in order, so the
    offer's indexes and the rows agree."""
    async with _db() as s:
        await s.execute(text(
            "DELETE FROM friend_share_items WHERE share_id = :i AND NOT (idx = ANY(CAST(:k AS int[])))"),
            {"i": sid, "k": kept})
        for new, old in enumerate(sorted(kept)):
            if new != old:
                await s.execute(text("UPDATE friend_share_items SET idx = :n WHERE share_id = :i AND idx = :o"),
                                {"n": new, "o": old, "i": sid})
            staged = (await s.execute(text("SELECT staged FROM friend_share_items WHERE share_id = :i AND idx = :n"),
                                      {"i": sid, "n": new})).scalar()
            if staged and new != old:
                ext = staged.rsplit(".", 1)[1]
                fresh = f"{sid.hex()}-{new}.{ext}"
                try:
                    os.replace(_outbox() / staged, _outbox() / fresh)
                except OSError:
                    pass
                await s.execute(text("UPDATE friend_share_items SET staged = :f WHERE share_id = :i AND idx = :n"),
                                {"f": fresh, "i": sid, "n": new})


async def _queue(s: Any, sid: bytes, house_key: bytes, body: bytes, keys: Any) -> None:
    from domovoi.friend_houses import messages

    epoch, seq = await messages._next_seq(s)
    env = fe.signed(keys, kind=fe.KIND_SHARE, to=house_key, body=body, epoch=epoch, seq=seq,
                    sent_at=int(time.time()))
    await s.execute(text(
        "INSERT INTO friend_share_envelopes (share_id, house_key, msg_id, envelope) VALUES (:s, :h, :m, :e)"),
        {"s": sid, "h": house_key, "m": env.msg_id, "e": env.to_bytes()})
    # Every queued envelope wakes a delivery (Testing r17: some waited for
    # the five-minute retry pass).
    _flush_soon(house_key)


async def _queue_state(s: Any, sid: bytes, house_key: bytes, state: str, reason: int = 0,
                       have: tuple[int, ...] = ()) -> None:
    keys = fid.load()
    if keys is None:
        return
    await _queue(s, sid, house_key, sw.encode_state(sw.State(sid, state, reason, have)), keys)


async def queued_envelopes(house_key: bytes) -> list[tuple[bytes, bytes]]:
    """The share offers and answers waiting for one friend, oldest first.
    Only for a friend whose house said fast transfer's protocol (3 or later)
    in its own authenticated CAPS (``friend_houses_friends.peer_proto``): an
    older or unknown house gets none (they wait), so nothing is sent that it
    can't take, whatever this house's own CAPS says."""
    from domovoi.friend_houses import session as fs

    async with _db() as s:
        rows = await s.execute(text(
            "SELECT e.msg_id, e.envelope FROM friend_share_envelopes e "
            "JOIN friend_houses_friends f ON f.house_key = e.house_key "
            "WHERE e.house_key = :h AND e.state = 'queued' AND f.state = 'active' "
            "AND coalesce(f.peer_proto, 0) >= :p ORDER BY e.id"), {"h": house_key, "p": fs.PROTO_DIRECT})
        return [(bytes(r[0]), bytes(r[1])) for r in rows]


async def wake_if_waiting(house_key: bytes) -> bool:
    """A friend's CAPS was just stored: share offers and answers held
    until it said fast transfer's protocol go now (Testing r25 M1). True
    when a flush was started."""
    if not await queued_envelopes(house_key):
        return False
    _flush_soon(house_key)
    return True


async def mark_sent(msg_id: bytes) -> None:
    async with _db() as s:
        await s.execute(text("UPDATE friend_share_envelopes SET state = 'sent', sent_at = now(), "
                             "attempts = attempts + 1 WHERE msg_id = :m"), {"m": msg_id})


#: A queued envelope's own delivery try waits this long, so the
#: transaction that queued it has committed when the flush reads the queue.
FLUSH_AFTER_SEC = 1.0


def _flush_soon(house_key: bytes) -> None:
    """Deliver what was just queued for this friend, shortly (after the
    queuing transaction commits). Never lost: a flush already running goes
    round again (messages.flush)."""
    from domovoi.friend_houses import messages

    async def later() -> None:
        await asyncio.sleep(FLUSH_AFTER_SEC)
        await messages._flush_now(house_key)

    try:
        _service().spawn(later(), "friend-shares-flush")
    except RuntimeError:
        pass


# ─── arriving (in) ────────────────────────────────────────────────────────


async def on_event(event: dict[str, Any]) -> bool:
    """The listener's ``share`` event. True when kept (or a repeat):
    the listener then acknowledges it."""
    from domovoi.friend_houses import store

    keys = fid.load()
    try:
        house = bytes.fromhex(event["house"])
        env = fe.parse(bytes.fromhex(event["envelope"]), sender=house,
                       recipient=keys.house_key if keys else b"")
    except (KeyError, ValueError, TypeError, fe.BadEnvelope):
        log.warning("Friend Houses: a share event failed its checks and was dropped")
        return False
    if env.kind != fe.KIND_SHARE:
        return False
    async with _db() as s:
        friend = await store.friend_by_house(s, house)
    if friend is None or friend.state != "active":
        return False
    try:
        body = sw.parse_body(env.body)
    except sw.BadShare:
        log.warning("Friend Houses: %s sent an unreadable share; dropped", friend.local_name)
        return True
    if isinstance(body, sw.Offer):
        return await _on_offer(friend, env, body)
    return await _on_state(friend, body)


async def _on_offer(friend: Any, env: fe.Envelope, o: sw.Offer) -> bool:
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    house = await ds.load_settings()
    async with _LOCK, _db() as s:
        seen = (await s.execute(text("SELECT house_key FROM friend_shares WHERE id = :i"), {"i": o.share_id})).first()
        if seen is not None:
            return True  # a repeat (or a replayed id): the first one stands
        # At most OFFERS_PER_HOUR offers an hour from one friend, refused
        # ones included (TRANSPORT 3.4): past it, dropped (and acked).
        recent = (await s.execute(text(
            "SELECT count(*) FROM friend_shares WHERE house_key = :h AND direction = 'in' "
            "AND created_at > now() - interval '1 hour'"), {"h": friend.house_key})).scalar_one()
        if recent >= dr.OFFERS_PER_HOUR:
            log.info("Friend Houses: %s sent more share offers this hour than allowed; dropped", friend.local_name)
            return True
        if o.purpose == "files":
            from domovoi.friend_houses import share_files

            auto = await share_files.on_offer(s, friend, env, o)
        else:
            auto = None
    if auto is not None:
        if auto:
            log.info("Friend Houses: %s sent %d files (accepted without asking, as an admin set)",
                     friend.local_name, len(o.items))
            try:
                await _accept_in(o.share_id, Actor(admin=True, name="auto"), album_name=None, private=False,
                                 allow_sender=False, auto=True)
            except ShareError:
                pass  # no room after all: it was declined with the reason
        else:
            _notify_offer(friend.local_name, o.person, len(o.items))
        return True
    return await _on_photos_offer(friend, env, o, house)


async def _on_photos_offer(friend: Any, env: fe.Envelope, o: sw.Offer, house: Any) -> bool:
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import photo_decoder

    async with _LOCK, _db() as s:
        seen = (await s.execute(text("SELECT 1 FROM friend_shares WHERE id = :i"), {"i": o.share_id})).first()
        if seen is not None:
            return True  # it came in while the lock was let go: the first one stands
        # A photo is decoded in a container that takes at most MAX_INPUT
        # bytes: anything bigger, or past this house's share limits, is
        # refused before anything is stored or moved.
        largest = max(it.size for it in o.items)
        if largest > photo_decoder.MAX_INPUT or dr.share_reason(
                size=o.total, items=len(o.items), largest=largest, house=house) is not None:
            await _record_refusal(s, friend, o, "too_big", dw.Reason.TOO_BIG)
            return True
        # A space id must be this friend's own shared album (or new): never
        # a list, an album of this house, or another friend's.
        if o.space_id != sw.NO_ID:
            sp_row = (await s.execute(text(
                "SELECT kind, house_key, origin FROM friend_houses_spaces WHERE id = :i"),
                {"i": o.space_id})).first()
            if sp_row is not None and (sp_row[0] != "album" or bytes(sp_row[1]) != friend.house_key
                                       or sp_row[2] != "them"):
                log.warning("Friend Houses: %s offered photos for a space that isn't its album; refused",
                            friend.local_name)
                await _record_refusal(s, friend, o, "damaged", dw.Reason.DAMAGED)
                return True
        waiting = (await s.execute(text(
            "SELECT count(*) FROM friend_shares WHERE house_key = :h AND direction = 'in' AND state = 'offered'"),
            {"h": friend.house_key})).scalar_one()
        if waiting >= MAX_OFFERS_WAITING_PER_FRIEND:
            log.info("Friend Houses: %s has too many shares waiting; one was dropped", friend.local_name)
            return True
        space_id = o.space_id if o.space_id != sw.NO_ID else None
        await s.execute(text(
            "INSERT INTO friend_shares (id, direction, purpose, friend_id, house_key, friend_name, space_id, "
            "sender_handle, sender_name, state, item_count, total_bytes, hashlist_sha256, offer, note, resize) "
            "VALUES (:i, 'in', 'photos', :f, :h, :n, :sp, :sh, :sn, 'offered', :c, :t, :hl, :o, :note, :r)"),
            {"i": o.share_id, "f": friend.id, "h": friend.house_key, "n": friend.local_name[:60], "sp": space_id,
             "sh": o.handle, "sn": o.person[:60], "c": len(o.items), "t": o.total, "hl": o.hashlist,
             "o": env.to_bytes(), "note": o.note[:200] or None, "r": o.resized})
        for idx, it in enumerate(o.items):
            await s.execute(text(
                "INSERT INTO friend_share_items (share_id, idx, name, type, size_bytes, photo_id, taken_at, flag) "
                "VALUES (:s, :x, :n, :t, :z, :p, CASE WHEN :tk > 0 AND :tk < 253402300799 "
                "THEN to_timestamp(:tk) ELSE NULL END, :fl)"),
                {"s": o.share_id, "x": idx, "n": sw.shorten_name(it.name), "t": it.type, "z": it.size,
                 "p": it.photo_id, "tk": it.taken, "fl": it.flag})
        auto = await _auto_accept(s, friend, o, space_id)
    log.info("Friend Houses: %s offered %d photos%s", friend.local_name, len(o.items),
             " (accepted: their album is followed here)" if auto else "")
    if auto:
        await _accept_in(o.share_id, Actor(admin=True, name="auto"), album_name=None, private=False,
                         allow_sender=False, auto=True)
    else:
        _notify_offer(friend.local_name, o.person, len(o.items))
    return True


async def _record_refusal(s: Any, friend: Any, o: sw.Offer, reason: str, code: dw.Reason) -> None:
    await s.execute(text(
        "INSERT INTO friend_shares (id, direction, purpose, friend_id, house_key, friend_name, sender_handle, "
        "sender_name, state, reason, item_count, total_bytes) VALUES (:i, 'in', :p, :f, :h, :n, :sh, :sn, "
        "'declined', :r, :c, :t)"),
        {"i": o.share_id, "p": o.purpose, "f": friend.id, "h": friend.house_key, "n": friend.local_name[:60],
         "sh": o.handle, "sn": o.person[:60], "r": reason, "c": len(o.items), "t": o.total})
    await _queue_state(s, o.share_id, friend.house_key, "declined", int(code))
    _flush_soon(friend.house_key)


async def _sender_allowed(s: Any, friend_id: str, handle: bytes) -> bool:
    return (await s.execute(text("SELECT 1 FROM friend_share_senders WHERE friend_id = :f AND handle = :h"),
                            {"f": friend_id, "h": handle})).first() is not None


async def _auto_accept(s: Any, friend: Any, o: sw.Offer, space_id: bytes | None) -> bool:
    """A new batch for an album this house already follows arrives without
    asking (owner question 4), unless an admin turned on "Ask before each
    new batch", or the sender isn't allowed yet."""
    if space_id is None:
        return False
    followed = (await s.execute(text(
        "SELECT 1 FROM friend_houses_spaces WHERE id = :i AND house_key = :h AND origin = 'them' "
        "AND state = 'active' AND local_album_id IS NOT NULL"), {"i": space_id, "h": friend.house_key})).first()
    if followed is None:
        return False
    if (await _rules(s, friend.id))["ask_each_batch"]:
        return False
    return await _sender_allowed(s, friend.id, o.handle)


def _notify_offer(friend: str, person: str, n: int) -> None:
    log.info("Friend Houses: a share offer from %s is waiting", friend)


async def _on_state(friend: Any, st: sw.State) -> bool:
    async with _LOCK, _db() as s:
        row = (await s.execute(text(
            "SELECT direction, state, house_key FROM friend_shares WHERE id = :i"), {"i": st.share_id})).first()
        if row is None or bytes(row[2]) != friend.house_key:
            return True  # not ours, or another friend's: ignored (and acked, so it isn't resent)
        direction, state = row[0], row[1]
        if state in ENDED:
            return True
        if direction == "out":
            again = 0
            if st.state == "accepted" and state in ("accepted", "moving", "paused", "waiting"):
                # An accept for a share already accepted: the friend asks
                # again (for what didn't land, or a repeat). Only so many
                # times (R8M-FRIEND-4).
                if len(_RESENDS) > 4096:
                    _RESENDS.clear()
                again = _RESENDS[st.share_id] = _RESENDS.get(st.share_id, 0) + 1
            if again > MAX_RESENDS:
                _RESENDS.pop(st.share_id, None)
                await _end(s, st.share_id, "failed", reason=None, by=friend.local_name)
                _stop_transfer(st.share_id)
            elif st.state == "accepted" and state in ("offered", "waiting", "accepted", "moving", "paused"):
                # The first accept, or (after a send) the friend asking again
                # for what didn't land there: it moves again, only the rest.
                await s.execute(text("UPDATE friend_shares SET state = 'waiting', "
                                     "accepted_by = coalesce(accepted_by, :b), accepted_at = coalesce(accepted_at, now()), "
                                     "updated_at = now(), expires_at = now() + make_interval(days => :d) WHERE id = :i"),
                                {"b": friend.local_name[:60], "d": EXPIRE_DAYS, "i": st.share_id})
                if st.have:
                    await s.execute(text("UPDATE friend_share_items SET state = 'have' WHERE share_id = :i "
                                         "AND idx = ANY(CAST(:h AS int[]))"), {"i": st.share_id, "h": list(st.have)})
            elif st.state == "declined":
                why = dw.REASON_CODES.get(_reason(st.reason)) if st.reason else None
                await _end(s, st.share_id, "declined", reason=why or "declined", by=friend.local_name)
                _stop_transfer(st.share_id)
            elif st.state == "done":
                # The friend's house says every item landed (or was refused
                # with a reason): only now is it "up to date".
                await s.execute(text(
                    "UPDATE friend_share_items SET state = 'done' WHERE share_id = :i AND state = 'pending'"),
                    {"i": st.share_id})
                await s.execute(text(
                    "UPDATE friend_shared_photos SET state = 'here', updated_at = now() WHERE share_id = :i "
                    "AND direction = 'out' AND state = 'offered'"), {"i": st.share_id})
                await _end(s, st.share_id, "done", reason=None, by=friend.local_name)
            elif st.state in ("cancelled", "expired", "failed"):
                await _end(s, st.share_id, st.state, reason=dw.REASON_CODES.get(_reason(st.reason)),
                           by=friend.local_name)
                _stop_transfer(st.share_id)
        else:
            if st.state in ("cancelled", "expired", "failed"):
                await _end(s, st.share_id, st.state, reason=dw.REASON_CODES.get(_reason(st.reason)),
                           by=friend.local_name)
                _stop_transfer(st.share_id)
    kick()
    return True


def _reason(code: int) -> dw.Reason | None:
    try:
        return dw.Reason(code)
    except ValueError:
        return None


# ─── answering an offer (in) ──────────────────────────────────────────────


def _sid(share_hex: str) -> bytes:
    try:
        sid = bytes.fromhex(share_hex)
    except (ValueError, TypeError):
        raise ShareError("No such share.", 404) from None
    if len(sid) != 16:
        raise ShareError("No such share.", 404)
    return sid


async def accept(actor: Actor, share_hex: str, *, album_name: str | None = None, private: bool = False,
                 allow_sender: bool = False) -> dict[str, Any]:
    if not actor.may_accept():
        raise ShareError("Only an adult on their own phone or browser, or an admin, can accept a share.", 403)
    if private and not actor.linked:
        raise ShareError("Only a phone or browser that is someone's can keep an album for one person.", 403)
    if allow_sender and not actor.admin:
        raise ShareError("An admin allows a new sender.", 403)
    return await _accept_in(_sid(share_hex), actor, album_name=album_name, private=private,
                            allow_sender=allow_sender)


async def _accept_in(sid: bytes, actor: Actor, *, album_name: str | None, private: bool, allow_sender: bool,
                     auto: bool = False) -> dict[str, Any]:
    from domovoi.friend_houses import shared_albums

    async with _LOCK, _db() as s:
        row = (await s.execute(text(
            "SELECT friend_id, house_key, friend_name, sender_handle, sender_name, space_id, state, total_bytes "
            "FROM friend_shares WHERE id = :i AND direction = 'in'"), {"i": sid})).first()
        if row is None:
            raise ShareError("No such share.", 404)
        friend_id, house_key, fname, handle, sname, space_id, state, total = row
        files = (await s.execute(text("SELECT purpose FROM friend_shares WHERE id = :i"),
                                 {"i": sid})).scalar() == "files"
        if state != "offered" or friend_id is None:
            raise ShareError("That share isn't waiting any more.", 409)
        if not await _sender_allowed(s, friend_id, bytes(handle)):
            if not allow_sender:
                raise ShareError(f"An admin needs to allow {sname} at {fname} to send photos and files here first.",
                                 409, "sender")
            await s.execute(text(
                "INSERT INTO friend_share_senders (friend_id, handle, last_name, allowed_by) VALUES (:f, :h, :n, :b) "
                "ON CONFLICT (friend_id, handle) DO UPDATE SET last_name = :n"),
                {"f": friend_id, "h": bytes(handle), "n": sname, "b": actor.label})
        else:
            await s.execute(text("UPDATE friend_share_senders SET last_name = :n WHERE friend_id = :f AND handle = :h"),
                            {"n": sname, "f": friend_id, "h": bytes(handle)})
        free = shutil.disk_usage(_inbox_parent()).free
        floor = max(int(0.05 * shutil.disk_usage(_inbox_parent()).total), 10 * 1024 ** 3)
        # What shares accepted earlier still have to receive counts too, or
        # several that each fit could together take the disk under its floor
        # (R8M-DIRECT-3).
        from domovoi.friend_houses import share_transfer

        committed = await share_transfer.committed_bytes(s)
        if free - committed - int(total) < floor:
            await _end(s, sid, "declined", reason="disk_full", by="this house")
            await _queue_state(s, sid, bytes(house_key), "declined", int(dw.Reason.DISK_FULL))
            # Kept before the refusal is raised: raising inside the block
            # rolled the decline back, so the share stayed "offered" and the
            # friend was never told (found folding R8M-DIRECT-3).
            await s.commit()
            _flush_soon(bytes(house_key))
            raise ShareError(f"This house doesn't have room for these {'files' if files else 'photos'}.",
                             409, "disk_full")
        # Where they land: the followed album, or a new one, or the friend's
        # standing album for one-off photos. Files: Documents/From <friend>/.
        if files:
            album_id = None
        elif space_id is not None:
            try:
                album_id = await shared_albums.accept_space(
                    s, bytes(space_id), friend_id, bytes(house_key), fname, actor,
                    album_name=album_name, private=private)
            except ValueError:
                raise ShareError("That share can't be accepted: it names something that isn't "
                                 f"{fname}'s album.", 409) from None
        else:
            album_id = await _oneoff_album(s, friend_id, fname)
        await s.execute(text(
            "UPDATE friend_shares SET state = 'waiting', accepted_by = :b, accepted_at = now(), local_album_id = :a, "
            "album_name = (SELECT name FROM photo_albums WHERE id = CAST(:a AS bigint)), updated_at = now(), "
            "expires_at = now() + make_interval(days => :d) WHERE id = :i"),
            {"b": actor.label, "a": album_id, "d": EXPIRE_DAYS, "i": sid})
        have = [] if files else await _dedupe(s, sid, bytes(house_key), album_id)
        await _queue_state(s, sid, bytes(house_key), "accepted", 0, tuple(have))
    _flush_soon(bytes(house_key))
    kick()
    log.info("Friend Houses: a share from %s was accepted%s", fname, " (following their album)" if auto else "")
    return {"id": sid.hex(), "state": "waiting", "album_id": album_id, "already_here": len(have)}


def _free_line(total: int) -> str:
    """"Free here after it arrives" on a files offer card (2.3)."""
    from domovoi.friend_houses import share_files

    left, _floor = share_files._free_after(total)
    return f"Free here after it arrives: {_size(max(0, left))}."


def _inbox_parent() -> Path:
    p = _inbox()
    while not p.exists() and p.parent != p:
        p = p.parent
    return p


async def _oneoff_album(s: Any, friend_id: str, friend_name: str) -> int:
    rules = await _rules(s, friend_id)
    aid = rules["oneoff_album_id"]
    if aid is not None and (await s.execute(text("SELECT 1 FROM photo_albums WHERE id = :a"), {"a": aid})).first():
        return int(aid)
    name = pp.clean_folder_name(f"From {friend_name}", "From a friend")[:80]
    aid = int((await s.execute(text("INSERT INTO photo_albums (name) VALUES (:n) RETURNING id"), {"n": name})).scalar())
    await s.execute(text(
        "INSERT INTO friend_share_rules (friend_id, oneoff_album_id) VALUES (:f, :a) "
        "ON CONFLICT (friend_id) DO UPDATE SET oneoff_album_id = :a, updated_at = now()"), {"f": friend_id, "a": aid})
    return aid


async def _dedupe(s: Any, sid: bytes, house_key: bytes, album_id: int | None) -> list[int]:
    """Items this house already holds from the same friend (by photo id),
    and ones deleted here (hidden: never sent again). The held copies join
    the album at once; the sender skips both."""
    rows = (await s.execute(text(
        "SELECT i.idx, fp.item_id, fp.state FROM friend_share_items i JOIN friend_shared_photos fp "
        "ON fp.photo_id = i.photo_id AND fp.house_key = :h AND fp.direction = 'in' "
        "WHERE i.share_id = :s AND (fp.state = 'hidden' OR (fp.state = 'here' AND fp.item_id IS NOT NULL))"),
        {"s": sid, "h": house_key})).all()
    have: list[int] = []
    for idx, item_id, state in rows:
        if int(idx) in have:
            continue
        have.append(int(idx))
        if state == "here" and album_id is not None:
            await s.execute(text("INSERT INTO photo_album_items (album_id, item_id) VALUES (:a, :i) "
                                 "ON CONFLICT DO NOTHING"), {"a": album_id, "i": item_id})
        await s.execute(text(
            "UPDATE friend_share_items SET state = :st, media_item_id = :m WHERE share_id = :s AND idx = :x"),
            {"st": "have" if state == "here" else "refused", "m": item_id, "s": sid, "x": idx})
    return sorted(have)


async def decline(actor: Actor, share_hex: str) -> dict[str, Any]:
    if not actor.may_accept():
        raise ShareError("Only an adult on their own phone or browser, or an admin, can answer a share.", 403)
    sid = _sid(share_hex)
    async with _LOCK, _db() as s:
        row = (await s.execute(text("SELECT house_key, state FROM friend_shares WHERE id = :i AND direction = 'in'"),
                               {"i": sid})).first()
        if row is None:
            raise ShareError("No such share.", 404)
        if row[1] != "offered":
            raise ShareError("That share isn't waiting any more.", 409)
        await _end(s, sid, "declined", reason="declined", by=actor.label)
        await s.execute(text("UPDATE friend_shares SET offer = NULL WHERE id = :i"), {"i": sid})
        await _queue_state(s, sid, bytes(row[0]), "declined", int(dw.Reason.DECLINED))
    _flush_soon(bytes(row[0]))
    return {"id": share_hex, "state": "declined"}


async def later(actor: Actor, share_hex: str) -> dict[str, Any]:
    if not actor.may_accept():
        raise ShareError("Only an adult on their own phone or browser, or an admin, can answer a share.", 403)
    sid = _sid(share_hex)
    async with _db() as s:
        row = (await s.execute(text("SELECT state FROM friend_shares WHERE id = :i AND direction = 'in'"),
                               {"i": sid})).first()
    if row is None:
        raise ShareError("No such share.", 404)
    if row[0] != "offered":
        raise ShareError("That share isn't waiting any more.", 409)
    return {"id": share_hex, "state": "offered"}


async def cancel(actor: Actor, share_hex: str) -> dict[str, Any]:
    sid = _sid(share_hex)
    async with _LOCK, _db() as s:
        row = (await s.execute(text(
            "SELECT direction, state, house_key, person_id FROM friend_shares WHERE id = :i"), {"i": sid})).first()
        if row is None:
            raise ShareError("No such share.", 404)
        direction, state, house_key, person_id = row
        if direction == "out" and not (actor.admin or (actor.linked and person_id == actor.person_id)):
            raise ShareError("Only the person who sent it, or an admin, can cancel it.", 403)
        if direction == "in" and not actor.may_accept():
            raise ShareError("Only an adult on their own phone or browser, or an admin, can cancel it.", 403)
        if state in ENDED:
            raise ShareError("That share has already ended.", 409)
        await _end(s, sid, "cancelled", reason="cancelled", by=actor.label)
        await _queue_state(s, sid, bytes(house_key), "cancelled", int(dw.Reason.CANCELLED))
    _flush_soon(bytes(house_key))
    _stop_transfer(sid)
    return {"id": share_hex, "state": "cancelled"}


async def retry(actor: Actor, share_hex: str) -> dict[str, Any]:
    sid = _sid(share_hex)
    async with _db() as s:
        row = (await s.execute(text(
            "SELECT direction, state, person_id FROM friend_shares WHERE id = :i"), {"i": sid})).first()
        if row is None:
            raise ShareError("No such share.", 404)
        if row[0] == "out" and not (actor.admin or (actor.linked and row[2] == actor.person_id)):
            raise ShareError("Only the person who sent it, or an admin, can try again.", 403)
        if row[0] == "in" and not actor.may_accept():
            raise ShareError("Only an adult on their own phone or browser, or an admin, can try again.", 403)
        if row[1] not in ("waiting", "paused"):
            raise ShareError("That share isn't waiting.", 409)
        await s.execute(text("UPDATE friend_shares SET reason = NULL, updated_at = now() WHERE id = :i"), {"i": sid})
    kick()
    return {"id": share_hex, "state": row[1]}


async def _end(s: Any, sid: bytes, state: str, *, reason: str | None, by: str | None) -> bool:
    cols = {"declined": "declined", "cancelled": "cancelled"}.get(state)
    extra = f", {cols}_by = :by, {cols}_at = now()" if cols else ""
    r = await s.execute(text(
        f"UPDATE friend_shares SET state = :st, reason = :r, finished_at = now(), updated_at = now(){extra} "
        "WHERE id = :i AND state <> ALL(:ended)"),
        {"st": state, "r": reason, "by": (by or "")[:60], "i": sid, "ended": list(ENDED)})
    await _clean_staging(s, sid)
    return bool(r.rowcount)


async def _clean_staging(s: Any, sid: bytes) -> None:
    """Partial data and the sender's prepared copies go when a share ends
    (photos that already arrived stay)."""
    for d in (_outbox(), _inbox()):
        try:
            for p in d.glob(f"{sid.hex()}-*"):
                p.unlink(missing_ok=True)
        except OSError:
            pass
    await s.execute(text("DELETE FROM friend_share_have WHERE share_id = :i"), {"i": sid})


async def _set_state(sid: bytes, state: str, *, reason: str | None = None) -> None:
    async with _db() as s:
        if state in ENDED:
            changed = await _end(s, sid, state, reason=reason, by=None)
            row = (await s.execute(text("SELECT house_key FROM friend_shares WHERE id = :i"), {"i": sid})).first()
            if changed and row is not None and state in ("failed", "expired"):
                await _queue_state(s, sid, bytes(row[0]), state,
                                   int(dw.reason_from_code(reason or "") or 0) if reason else 0)
        else:
            await s.execute(text("UPDATE friend_shares SET state = :st, reason = :r, updated_at = now() "
                                 "WHERE id = :i AND state <> ALL(:ended)"),
                            {"st": state, "r": reason, "i": sid, "ended": list(ENDED)})


async def _cancel_live_for_space(s: Any, space_id: bytes, *, by: str) -> None:
    rows = (await s.execute(text(
        "SELECT id, house_key FROM friend_shares WHERE space_id = :sp AND state = ANY(:live)"),
        {"sp": space_id, "live": list(LIVE)})).all()
    for sid, house in rows:
        await _end(s, bytes(sid), "cancelled", reason="cancelled", by=by)
        await _queue_state(s, bytes(sid), bytes(house), "cancelled", int(dw.Reason.CANCELLED))
        _stop_transfer(bytes(sid))


def _stop_transfer(sid: bytes) -> None:
    from domovoi.friend_houses import share_transfer

    share_transfer.stop(sid)


# ─── the received mark ────────────────────────────────────────────────────


async def is_received(s: Any, item_id: int) -> bool:
    return (await s.execute(text("SELECT 1 FROM friend_shared_photos WHERE item_id = :i AND direction = 'in'"),
                            {"i": item_id})).first() is not None


async def make_own_copy(actor: Actor, item_id: int) -> dict[str, Any]:
    """"Make my own copy": a deliberate action on a received photo. The
    copy is a new file in this person's Pictures with no received mark,
    so it can be shared like their own photos; the original stays marked.
    Copied from this house's own re-encoded file (the received photo was
    rebuilt from pixels on arrival), never from a friend's bytes."""
    from domovoi.media_understanding import catalog

    if not actor.linked:
        raise ShareError("Only a phone or browser that is someone's can make their own copy.", 403)
    async with _db() as s:
        if not await is_received(s, item_id):
            raise ShareError("This photo is already this house's own.", 409)
        src = await _source_path(s, item_id)
        if src is None or not src.is_file():
            raise ShareError("no such photo", 404)
        pics = next((lib for lib in catalog.core_libraries() if lib.id == "core:pictures"), None)
        if pics is None:
            raise ShareError("This house has no Pictures folder.", 409)
        folder = pics.root / pp.clean_folder_name(f"{actor.name or 'My'} copies", "My copies")
        folder.mkdir(parents=True, exist_ok=True)
        dest = _free_name(folder, src.name)
        shutil.copyfile(src, dest)
        os.chmod(dest, 0o644)
        st = dest.stat()
        rel = dest.relative_to(pics.root).as_posix()
        taken = (await s.execute(text("SELECT taken_at FROM media_items WHERE id = :i"), {"i": item_id})).scalar()
        new_id = int((await s.execute(text(
            "INSERT INTO media_items (library_id, rel_path, kind, size_bytes, mtime, taken_at, new_arrival) "
            "VALUES ('core:pictures', :r, 'image', :z, :m, :t, true) ON CONFLICT (library_id, rel_path) "
            "DO UPDATE SET size_bytes = EXCLUDED.size_bytes RETURNING id"),
            {"r": rel, "z": st.st_size, "m": st.st_mtime, "t": taken})).scalar())
    log.info("Friend Houses: %s made their own copy of a received photo", actor.label)
    return {"id": new_id, "path": rel, "library_id": "core:pictures"}


def _free_name(folder: Path, name: str) -> Path:
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    cand = folder / name
    n = 2
    while cand.exists():
        cand = folder / (f"{stem} ({n}).{ext}" if ext else f"{stem} ({n})")
        n += 1
    return cand


# ─── reading ──────────────────────────────────────────────────────────────


def _size(n: int) -> str:
    for unit, k in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= k:
            return f"{n / k:.1f} {unit}".replace(".0 ", " ")
    return f"{n} bytes"


#: Why this house declined a share by itself, in its own words.
_DECLINED_HERE = {
    "too_big": "it's bigger than this house's limit for one share.",
    "disk_full": "this house doesn't have room for it.",
    "version": "this house can't take that kind of share yet.",
    "damaged": "it named something that isn't {friend}'s album.",
}


def sentence(r: dict[str, Any]) -> str:
    """The plain sentence for a share's state, as both pages and the phones
    show it (the server sends the sentence; the apps don't map codes)."""
    friend, n, done = r["friend_name"], r["item_count"], r.get("items_done", 0)
    state, reason = r["state"], r.get("reason")
    things = "files" if r.get("purpose") == "files" else "photos"
    out = r["direction"] == "out"
    why = None
    if reason:
        code = dw.reason_from_code(reason)
        if code is not None:
            why = dw.sentence(code, friend=friend, house="this house")
    if state == "offered":
        if out:
            return f"Getting the {things} ready." if not r.get("ready") else f"Waiting for {friend} to accept."
        if things == "files":
            return (f"{r.get('sender_name') or 'Someone'} at {friend} wants to send you {n} "
                    f"{'file' if n == 1 else 'files'} ({_size(r['total_bytes'])}).")
        what = "share an album" if r.get("space_id") else "send you photos"
        return (f"{r.get('sender_name') or 'Someone'} at {friend} wants to {what}: "
                f"{pp.count(n, 'photo', 'photos')}, about {_size(r['total_bytes'])}.")
    if state == "checking":
        return f"Waiting for an adult to check {pp.count(r.get('held', 0), 'photo', 'photos')}."
    if state == "accepted" and out:
        return f"Sent. Waiting for {friend} to say everything arrived."
    if state in ("waiting", "accepted"):
        return "Waiting for a direct connection." + (f" {why}" if why else "")
    if state == "moving":
        return f"{'Sending' if out else 'Arriving'}: {done} of {pp.count(n, things[:-1], things)}."
    if state == "paused":
        if reason == "disk_full" and not out:
            return "Paused: this house is running low on room. It continues when there is space again."
        if out:
            return (f"Paused: today's limit for {friend} is used up. It will continue tomorrow. "
                    f"An admin at {friend} can change it.")
        return f"Paused: today's limit for {friend}. An admin here can change it."
    if state == "done":
        if out:
            return f"Shared. {friend} is up to date." if r.get("space_id") else f"Sent to {friend}."
        if things == "files":
            return f"Arrived in Documents → From {friend}."
        return "Arrived."
    if state == "declined":
        # Why, on both sides (Testing r17): the friend's house said why (too
        # big, no room, an update), or this house declined it by itself.
        if out:
            if why and reason not in ("declined", None):
                return why
            return f"{friend} said no."
        here = _DECLINED_HERE.get(reason or "")
        if here:
            return f"Declined: {here.format(friend=friend)}"
        by = r.get("declined_by")
        return f"Declined by {by}." if by else "Declined."
    if state == "cancelled":
        by = r.get("cancelled_by") or "someone"
        # A reason rather than a person reads "Cancelled: the friendship
        # ended." (Testing r18), never "Cancelled by the friendship ended."
        return f"Cancelled: {by}." if by == FRIENDSHIP_ENDED else f"Cancelled by {by}."
    if state == "expired":
        return "Expired: couldn't connect for 14 days." if out else "Expired."
    return why or "It didn't work."


_LIST_SQL = (
    "SELECT sh.id, sh.direction, sh.purpose, sh.friend_id, sh.friend_name, sh.space_id, sh.person_name, "
    "sh.sender_name, sh.state, sh.reason, sh.item_count, sh.total_bytes, sh.bytes_done, sh.note, sh.resize, "
    "sh.album_name, sh.local_album_id, sh.left_out, sh.accepted_by, sh.declined_by, sh.cancelled_by, "
    "sh.created_at, sh.updated_at, sh.finished_at, sh.expires_at, sh.hashlist_sha256 IS NOT NULL AS ready, "
    "(SELECT count(*) FROM friend_share_items i WHERE i.share_id = sh.id AND i.state IN ('done', 'have')) AS items_done, "
    "(SELECT count(*) FROM friend_share_items i WHERE i.share_id = sh.id AND i.state = 'held') AS held, "
    "sh.sender_handle, sh.person_id, sh.seen_at, "
    # The sender's photos sent so far: those whose sizes, in order, fit in
    # the bytes sent (the receiver's own "done" says what landed).
    "(SELECT count(*) FROM (SELECT sum(i.size_bytes) OVER (ORDER BY i.idx) AS cum FROM friend_share_items i "
    "  WHERE i.share_id = sh.id AND i.state NOT IN ('have', 'refused')) c WHERE c.cum <= sh.bytes_done) "
    "AS items_sent "
    "FROM friend_shares sh ")


async def month_left() -> int | None:
    """Bytes left of the household's monthly data cap (section 3.4): the
    cap an admin entered minus what fast transfer really moved this month
    (the daily counts, friend_houses_direct_usage). None when no cap was
    entered: then no line is shown, never a guess."""
    from domovoi.friend_houses import direct as dr
    from domovoi.friend_houses import direct_service as ds

    house = await ds.load_settings()
    if not house.monthly_cap_gb:
        return None
    async with _db() as s:
        used = int((await s.execute(text(
            "SELECT coalesce(sum(bytes), 0) FROM friend_houses_direct_usage "
            "WHERE day >= date_trunc('month', current_date)::date"))).scalar() or 0)
    return house.monthly_cap_gb * dr.GB - used


def cap_line(total: int, left: int | None) -> str | None:
    """"This uses about 6% of what's left this month." for a share whose
    size is known exactly (a received offer's signed total, or a sent share
    once its photos are prepared); None without a cap."""
    if left is None or total <= 0:
        return None
    if left <= 0:
        return "This month's data cap is used up already."
    pct = max(1, round(100 * total / left))
    if pct > 100:
        return "This is more than what's left of this month's data cap."
    return f"This uses about {pct}% of what's left this month."


def _row(r: Any, *, sender_known: bool | None = None, left: int | None = None) -> dict[str, Any]:
    d = dict(r._mapping)
    out = {
        "id": bytes(d["id"]).hex(), "direction": d["direction"], "purpose": d["purpose"],
        "friend_id": d["friend_id"], "friend_name": d["friend_name"],
        "album": bool(d["space_id"]), "space_id": bytes(d["space_id"]).hex() if d["space_id"] else None,
        "person": d["person_name"] if d["direction"] == "out" else None,
        "sender_name": d["sender_name"], "state": d["state"], "reason": d["reason"],
        "item_count": int(d["item_count"]),
        "items_done": int(d["items_done"]) + (int(d["items_sent"] or 0)
                                              if d["direction"] == "out" and d["state"] == "moving" else 0),
        "total_bytes": int(d["total_bytes"]), "bytes_done": int(d["bytes_done"]),
        "note": d["note"], "resize": bool(d["resize"]), "album_name": d["album_name"],
        "album_id": d["local_album_id"], "left_out": int(d["left_out"]),
        "accepted_by": d["accepted_by"], "declined_by": d["declined_by"], "cancelled_by": d["cancelled_by"],
        "created_at": d["created_at"].isoformat(), "updated_at": d["updated_at"].isoformat(),
        "finished_at": d["finished_at"].isoformat() if d["finished_at"] else None,
        "expires_at": d["expires_at"].isoformat(), "live": d["state"] in LIVE, "held": int(d["held"]),
        "ready": bool(d["ready"]),
        # Arrived and nobody here has looked at it yet (the unread badge).
        "new": d["direction"] == "in" and d["state"] == "done" and d["seen_at"] is None,
    }
    out["text"] = sentence({**out, "space_id": d["space_id"], "total_bytes": out["total_bytes"]})
    if d["state"] == "offered" and (d["direction"] == "in" or d["ready"]):
        out["data_cap_line"] = cap_line(out["total_bytes"], left)
    if d["direction"] == "in" and d["state"] == "offered":
        out["size_text"] = _size(out["total_bytes"])
        out["needs_sender_ok"] = not bool(sender_known)
        if out["needs_sender_ok"]:
            out["sender_question"] = (f"Allow {d['sender_name']} at {d['friend_name']} to send photos and files "
                                      "here?")
        out["default_album_name"] = None
        if d["purpose"] == "files":
            from domovoi.friend_houses import share_files

            out["saved_to"] = share_files.SAVED_TO.format(friend=d["friend_name"])
            out["checks"] = share_files.CHECKS.format(person=d["sender_name"] or "The sender")
    out["_person_id"] = d["person_id"]
    return out


async def listing(actor: Actor, *, direction: str | None = None, friend_id: str | None = None,
                  cursor: str | None = None) -> dict[str, Any]:
    where, p = ["TRUE"], {}
    if direction in ("in", "out"):
        where.append("sh.direction = :dir")
        p["dir"] = direction
    if friend_id:
        where.append("sh.friend_id = :f")
        p["f"] = friend_id
    if cursor:
        try:
            p["c_at"], p["c_id"] = cursor.split("_", 1)[0], bytes.fromhex(cursor.split("_", 1)[1])
        except (ValueError, IndexError):
            raise ShareError("That cursor isn't one of ours.", 422) from None
        where.append("(sh.created_at, sh.id) < (CAST(:c_at AS timestamptz), :c_id)")
    async with _db() as s:
        rows = (await s.execute(text(
            _LIST_SQL + "WHERE " + " AND ".join(where) + " ORDER BY sh.created_at DESC, sh.id DESC LIMIT :n"),
            {**p, "n": PAGE + 1})).all()
        left = await month_left() if any(r._mapping["state"] == "offered" for r in rows[:PAGE]) else None
        out = []
        for r in rows[:PAGE]:
            known = None
            if r._mapping["direction"] == "in" and r._mapping["friend_id"] and r._mapping["sender_handle"]:
                known = await _sender_allowed(s, r._mapping["friend_id"], bytes(r._mapping["sender_handle"]))
            out.append(_public(_row(r, sender_known=known, left=left), actor))
        album_names = {}
        for x in out:
            if x["direction"] == "in" and x["state"] == "offered":
                if x["album"]:
                    title = (await s.execute(text(
                        "SELECT coalesce(their_title, title) FROM friend_houses_spaces WHERE id = :i"),
                        {"i": bytes.fromhex(x["space_id"])})).scalar()
                    album_names[x["id"]] = f"From {x['friend_name']}: {title or 'their album'}"[:80]
                else:
                    album_names[x["id"]] = f"From {x['friend_name']}"[:80]
                x["default_album_name"] = album_names[x["id"]]
    nxt = None
    if len(rows) > PAGE:
        last = rows[PAGE - 1]._mapping
        nxt = f"{last['created_at'].isoformat()}_{bytes(last['id']).hex()}"
    return {"shares": out, "next_cursor": nxt, "can_accept": actor.may_accept(), "admin": actor.admin}


def _public(row: dict[str, Any], actor: Actor) -> dict[str, Any]:
    pid = row.pop("_person_id", None)
    if row["direction"] == "out":
        row["can_cancel"] = row["live"] and (actor.admin or (actor.linked and pid == actor.person_id))
        row["can_approve"] = row["state"] == "checking" and actor.admin
    else:
        row["can_cancel"] = row["live"] and actor.may_accept()
        row["can_answer"] = row["state"] == "offered" and actor.may_accept()
        row["can_allow_sender"] = actor.admin
    return row


async def one(actor: Actor, share_hex: str) -> dict[str, Any]:
    sid = _sid(share_hex)
    async with _db() as s:
        r = (await s.execute(text(_LIST_SQL + "WHERE sh.id = :i"), {"i": sid})).first()
        if r is None:
            raise ShareError("No such share.", 404)
        known = None
        if r._mapping["direction"] == "in" and r._mapping["friend_id"] and r._mapping["sender_handle"]:
            known = await _sender_allowed(s, r._mapping["friend_id"], bytes(r._mapping["sender_handle"]))
        from domovoi.friend_houses import file_flags

        items = [{"index": int(i[0]), "name": i[1], "type": i[2], "size": int(i[3]), "state": i[4],
                  "taken_at": i[5].isoformat() if i[5] else None,
                  "flag": i[6] if i[6] != "none" else None, "flag_text": file_flags.FLAG_TEXT.get(i[6])}
                 for i in await s.execute(text(
                     "SELECT idx, name, type, size_bytes, state, taken_at, flag FROM friend_share_items "
                     "WHERE share_id = :i ORDER BY idx"), {"i": sid})]
    left = await month_left() if r._mapping["state"] == "offered" else None
    out = _public(_row(r, sender_known=known, left=left), actor)
    out["items"] = items
    if out["purpose"] == "files":
        from domovoi.friend_houses import file_flags

        out["flags"] = file_flags.lines([i["flag"] for i in items if i["flag"]])
        if out["direction"] == "in" and out["state"] == "offered":
            out["free_after"] = await asyncio.to_thread(_free_line, int(out["total_bytes"]))
    return out


async def senders() -> list[dict[str, Any]]:
    async with _db() as s:
        rows = await s.execute(text(
            "SELECT s.friend_id, f.local_name, s.handle, s.last_name, s.allowed_by, s.allowed_at "
            "FROM friend_share_senders s JOIN friend_houses_friends f ON f.id = s.friend_id "
            "ORDER BY lower(f.local_name), lower(s.last_name)"))
        return [{"friend_id": r[0], "friend_name": r[1], "handle": bytes(r[2]).hex(), "name": r[3],
                 "allowed_by": r[4], "allowed_at": r[5].isoformat()} for r in rows]


async def remove_sender(friend_id: str, handle_hex: str) -> bool:
    try:
        handle = bytes.fromhex(handle_hex)
    except ValueError:
        return False
    async with _db() as s:
        r = await s.execute(text("DELETE FROM friend_share_senders WHERE friend_id = :f AND handle = :h"),
                            {"f": friend_id, "h": handle})
    return bool(r.rowcount)


async def unread() -> dict[str, int]:
    """What the Friend Houses unread count adds for shares: offers waiting
    for an answer here, and shares that arrived and nobody has looked at."""
    async with _db() as s:
        row = (await s.execute(text(
            "SELECT count(*) FILTER (WHERE state = 'offered'), "
            "count(*) FILTER (WHERE state = 'done' AND seen_at IS NULL) "
            "FROM friend_shares WHERE direction = 'in'"))).first()
    offers, arrived = int(row[0] or 0), int(row[1] or 0)
    return {"offers": offers, "arrived": arrived, "total": offers + arrived}


EVENTS_MAX = 50


async def events() -> list[dict[str, Any]]:
    """The share events the phones' Friend Houses alerts and the pages
    show (FRIEND-SHARES 1.5): ``share_offer`` for each offer waiting here,
    ``share_arrived`` for each share that arrived and nobody has looked at
    yet. Names as this house calls the friend, and the sender's name as
    their house gave it; never a note, a file name or a photo."""
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT id, state, friend_id, friend_name, sender_name, item_count, space_id IS NOT NULL, "
            "coalesce(finished_at, created_at), purpose FROM friend_shares WHERE direction = 'in' "
            "AND (state = 'offered' OR (state = 'done' AND seen_at IS NULL)) "
            "ORDER BY coalesce(finished_at, created_at) DESC LIMIT :n"), {"n": EVENTS_MAX})).all()
    out = []
    for sid, state, friend_id, fname, sname, n, album, at, purpose in rows:
        offer = state == "offered"
        things = "files" if purpose == "files" else "photos"
        out.append({
            "kind": "share_offer" if offer else "share_arrived", "id": bytes(sid).hex(), "friend_id": friend_id,
            "friend_name": fname, "sender_name": sname, "count": int(n), "album": bool(album),
            "at": at.isoformat(),
            "purpose": purpose,
            "text": (f"{sname or 'Someone'} at {fname} wants to {'send you' if purpose == 'files' else 'share'} "
                     f"{pp.count(n, things[:-1], things)}" if offer
                     else f"{pp.count(n, things[:-1], things)} from {fname} arrived"),
        })
    return out


async def mark_seen(actor: Actor, ids: list[str] | None) -> int:
    """Someone here saw these arrivals (all of them when ``ids`` is None):
    they leave the unread count and the events."""
    if actor.shared and not actor.admin:
        return 0  # a shared screen doesn't clear what the household hasn't seen
    sids = [_sid(x) for x in ids] if ids is not None else None
    async with _db() as s:
        r = await s.execute(text(
            "UPDATE friend_shares SET seen_at = now() WHERE direction = 'in' AND state = 'done' "
            "AND seen_at IS NULL AND (CAST(:all AS boolean) OR id = ANY(:ids))"),
            {"all": sids is None, "ids": sids or []})
    return int(r.rowcount or 0)


# ─── the periodic pass ────────────────────────────────────────────────────


def kick() -> None:
    """Something changed: prepare, offer and move what can go now."""
    try:
        _service().spawn(tick(), "friend-shares-tick")
    except RuntimeError:
        pass


_TICKING = asyncio.Lock()
#: A kick that came while a tick ran: that tick runs once more at its end
#: (Testing r18: a friend's accept that landed mid-tick waited for the next
#: 30-second pass, or longer behind a big album's preparing).
_AGAIN = {"tick": False}


async def tick() -> None:
    """Moving first (an accepted share starts at once, never behind other
    shares' preparing), then expiry, ended friendships, album changes,
    preparing, and moving again for what was just prepared."""
    if _TICKING.locked():
        _AGAIN["tick"] = True
        return
    from domovoi.friend_houses import share_transfer

    async with _TICKING:
        while True:
            _AGAIN["tick"] = False
            await share_transfer.start_ready()
            await expire()
            await stop_for_gone_friends()
            from domovoi.friend_houses import shared_albums

            await shared_albums.sync_local()
            await prepare_pending()
            await share_transfer.start_ready()
            if not _AGAIN["tick"]:
                break


async def expire() -> int:
    """An offer nobody answers expires after 14 days; an accepted share
    that can't make progress for 14 days expires. Both sides are told
    (each side runs this on its own clock and tells the other)."""
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT id, house_key FROM friend_shares WHERE state = ANY(:live) AND expires_at <= now()"),
            {"live": list(LIVE)})).all()
        for sid, house in rows:
            await _end(s, bytes(sid), "expired", reason=None, by=None)
            await _queue_state(s, bytes(sid), bytes(house), "expired")
            _stop_transfer(bytes(sid))
    for _sid_, house in rows:
        _flush_soon(bytes(house))
    return len(rows)


UNFRIEND_TELL_SEC = 20.0


async def before_unfriend(friend_id: str, *, tell: bool = True) -> int:
    """A friendship is ending (FRIEND-SHARES 3.5, owner question 9; Testing
    r17 step 8: the transfer went on to "Sent" / "Arrived"). Every live
    share with that friend stops at once (its transfer cancelled, partial
    data deleted), ending as cancelled; albums shared either way become
    ordinary albums here. With ``tell`` (a removal, not a block) the friend
    hears it while it is still a friend: each share's "cancelled" and each
    album's "leave", so its side stops too and its copies stay ordinary
    albums. What already arrived stays at both houses."""
    from domovoi.friend_houses import shared_albums

    async with _LOCK, _db() as s:
        row = (await s.execute(text("SELECT house_key FROM friend_houses_friends WHERE id = :f"),
                               {"f": friend_id})).first()
        if row is None:
            return 0
        house = bytes(row[0])
        live = [bytes(r[0]) for r in await s.execute(text(
            "SELECT id FROM friend_shares WHERE friend_id = :f AND state = ANY(:live)"),
            {"f": friend_id, "live": list(LIVE)})]
        for sid in live:
            await _end(s, sid, "cancelled", reason="cancelled", by=FRIENDSHIP_ENDED)
            if tell:
                await _queue_state(s, sid, house, "cancelled", int(dw.Reason.CANCELLED))
            _stop_transfer(sid)
        spaces = [bytes(r[0]) for r in await s.execute(text(
            "SELECT id FROM friend_houses_spaces WHERE friend_id = :f AND kind = 'album' AND state <> 'left'"),
            {"f": friend_id})]
        for space_id in spaces:
            if tell:
                await shared_albums.leave(s, space_id)
            else:
                await s.execute(text("UPDATE friend_houses_spaces SET state = 'left', local_album_id = NULL "
                                     "WHERE id = :i"), {"i": space_id})
    if tell and (live or spaces):
        from domovoi.friend_houses import messages

        try:
            await asyncio.wait_for(messages.flush(house), UNFRIEND_TELL_SEC)
        except Exception as e:  # noqa: BLE001 — offline: their side stops at its own next check
            log.info("Friend Houses: a leaving friend couldn't be told about shares (%s)", type(e).__name__)
    return len(live)


async def stop_for_gone_friends() -> int:
    """Unfriended or blocked: every live share with that house stops and is
    cancelled, partial data deleted (owner question 9). Followed albums
    become ordinary albums. Photos already received stay."""
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT sh.id FROM friend_shares sh LEFT JOIN friend_houses_friends f ON f.id = sh.friend_id "
            "WHERE sh.state = ANY(:live) AND (sh.friend_id IS NULL OR f.state <> 'active')"),
            {"live": list(LIVE)})).all()
        for (sid,) in rows:
            await _end(s, bytes(sid), "cancelled", reason="cancelled", by=FRIENDSHIP_ENDED)
            _stop_transfer(bytes(sid))
        # The cancel notices just queued, like any offer still queued, go to
        # no house that is not a friend now (R8-FHCORE-3: a re-friend starts clean).
        await s.execute(text(
            "DELETE FROM friend_share_envelopes e WHERE e.state = 'queued' AND NOT EXISTS ("
            "SELECT 1 FROM friend_houses_friends f WHERE f.house_key = e.house_key AND f.state = 'active')"))
        # The face data of what they sent goes with the friendship (owner
        # question 17, guardrail d); the photos themselves stay (question 9).
        from domovoi.media_understanding import faces

        gone = [bytes(r[0]) for r in await s.execute(text(
            "SELECT DISTINCT fp.house_key FROM friend_shared_photos fp WHERE fp.direction = 'in' "
            "AND NOT EXISTS (SELECT 1 FROM friend_houses_friends f WHERE f.house_key = fp.house_key "
            "AND f.state = 'active')"))]
        for house in gone:
            await faces.forget_received(s, house)
        await s.execute(text(
            "UPDATE friend_houses_spaces SET state = 'left', local_album_id = NULL WHERE kind = 'album' "
            "AND state <> 'left' AND (friend_id IS NULL OR friend_id IN "
            "(SELECT id FROM friend_houses_friends WHERE state <> 'active'))"))
    return len(rows)


async def startup_clean() -> None:
    """At boot: a share that was moving when the core stopped waits to move
    again (Testing r17: after both cores restarted mid-transfer the share
    stayed "moving" for ever, and only waiting or paused shares are
    started); staging left by a crash for no live share goes."""
    async with _db() as s:
        await s.execute(text(
            "UPDATE friend_shares SET state = 'waiting', updated_at = now() WHERE state = 'moving'"))
        live = {bytes(r[0]).hex() for r in await s.execute(text(
            "SELECT id FROM friend_shares WHERE state = ANY(:live)"), {"live": list(LIVE)})}
    for d in (_outbox(), _inbox()):
        try:
            for p in d.iterdir():
                if p.name[:32] not in live:
                    p.unlink(missing_ok=True)
        except OSError:
            pass
