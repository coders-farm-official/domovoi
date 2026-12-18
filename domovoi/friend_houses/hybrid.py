"""The core's side of hybrid Friend Houses connections: pins and rules.

Friend Houses ("serverless messaging and friend system between households").
The wire is in :mod:`domovoi.friend_houses.session` (DFH2) and
:mod:`domovoi.friend_houses.pq`; this module holds what the core remembers
per friend (V103) and the rules of design note PQ-HYBRID 3 and 5:

**Whether this house speaks DFH2 at all** (finding M2): only when the core
*and* the listener passed the ML-KEM start-up check (:func:`house_ready`).
Until then it says CAPS 3, sends v1 statements, hands out v2 friend files
and calls with DFH1 only, as a 1.5.0 house would.

**Pinning** (5.2): a friend is pinned (``pq_since``) once a DFH2 handshake
with it completes, once it shows a v2 statement saying it speaks DFH2, or
once its CAPS says 4 inside a DFH1 call to this house. A pinned friend is
called with DFH2 only and its DFH1 calls are refused.

**Calling** (:func:`dial_plan`): a friend not pinned is tried with DFH2;
only a stream closed *before message 2* lets the call fall back to DFH1,
and that DFH1 call first goes through the CAPS 4 + PING check
(:func:`domovoi.friend_houses.session.caps_gate`). A fallback is
remembered for a day (``dfh1_at``), then DFH2 is tried again, and at once
after any new statement from that friend.

**Statements** (3, H2): a friend's statement version only goes up, and its
ML-DSA commitment (``pq_commit``) is sticky from first sight: a v2
statement with another value is refused and the friend is marked
``key_changed`` (friend it again). Nothing here ever clears either.

**The admin's allowance** (5.4, owner question 1 as revised): for one
friend that went back, at most 7 days, logged (``friend_houses_pq_log``),
shown on the card, ended early by its next DFH2 handshake. It lets DFH1
through for that friend and nothing else.

**This house's own ML-DSA key** (3): made with the house keys; a house
whose key file has none gets one at start, unless friends already pinned
this house's commitment (or the database remembers one): then it says so
(:data:`pq_labels.HOUSE_KEY_MISSING`) and makes none until an admin asks.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import pq_labels as L

log = logging.getLogger(__name__)

ALLOW_DAYS = 7
#: After a fallback, DFH2 is tried again after this long.
DFH1_RETRY_SEC = 24 * 3600

# The house's own state: the start-up checks (core, listener) and the key.
_HOUSE: dict[str, Any] = {"core": None, "listener": None, "key_problem": None}


def _db():
    from domovoi.db.session import session_scope

    return session_scope()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ─── this house ───────────────────────────────────────────────────────────


def core_check() -> bool:
    """The core's ML-KEM start-up check, run once per process."""
    if _HOUSE["core"] is None:
        from domovoi.friend_houses import pq

        _HOUSE["core"] = pq.self_check()
    return bool(_HOUSE["core"])


def listener_checked(ok: bool | None) -> bool:
    """What the listener reported (``pqcheck``), or None when it (re)starts.
    True when the house's readiness changed."""
    before = house_ready()
    _HOUSE["listener"] = ok
    return before != house_ready()


def house_ready() -> bool:
    """Both processes passed, and this house has its ML-DSA key: it speaks
    DFH2, DFP3 and DAC2 and says CAPS 4 (M2)."""
    return bool(_HOUSE["core"]) and _HOUSE["listener"] is True and _HOUSE["key_problem"] is None


def house_unable() -> bool:
    """This house has settled as unable to speak DFH2: a check failed, or its
    ML-DSA key is missing. Anything not known yet is NOT unable: a listener
    that hasn't reported (None), or a key state that couldn't be read this
    start ("unknown", decided again at the next one). CI on 251426847 read
    "unknown" as "can't"."""
    return _HOUSE["core"] is False or _HOUSE["listener"] is False or _HOUSE["key_problem"] == "missing"


def house_state() -> dict[str, Any]:
    """For the Friend Houses page: ``ready``, and the one line to show
    when it isn't (None while the listener hasn't reported yet)."""
    if _HOUSE["key_problem"] == "missing":
        # Only a key known to be missing offers "Make a new key", and the
        # route takes it only then (R8-PQ-5): it replaces the key friends saw.
        return {"ready": False, "problem": "key_missing", "text": L.HOUSE_KEY_MISSING,
                "action": L.NEW_KEY_BUTTON}
    if _HOUSE["key_problem"] is not None:
        # "unknown": the key state couldn't be read; no action.
        return {"ready": False, "problem": "key_unknown", "text": L.HOUSE_KEY_UNKNOWN, "action": None}
    if _HOUSE["core"] is False or _HOUSE["listener"] is False:
        return {"ready": False, "problem": "cant", "text": L.HOUSE_CANT, "action": None}
    return {"ready": house_ready(), "problem": None, "text": None, "action": None}


async def ensure_own_key(keys: fid.HouseKeys) -> fid.HouseKeys:
    """At start, on a house with Friend Houses keys (3, H2): give it an
    ML-DSA key if it has none and nobody can have pinned one; otherwise
    report the missing (or different) key and make none."""
    pinned_by_friends = False
    remembered: bytes | None = None
    try:
        async with _db() as s:
            row = (await s.execute(text("SELECT own_pq_commit FROM friend_houses_state WHERE id = 1"))).first()
            remembered = bytes(row[0]) if row and row[0] is not None else None
            # Friends that showed v2 statements: this house was upgraded
            # once, and its friends may hold its commitment.
            pinned_by_friends = bool((await s.execute(text(
                "SELECT 1 FROM friend_houses_friends WHERE pq_since IS NOT NULL LIMIT 1"))).first())
    except Exception as e:  # noqa: BLE001 — decided again at the next start
        log.warning("Friend Houses: the hybrid key state couldn't be read (%s)", type(e).__name__)
        _HOUSE["key_problem"] = "unknown"
        return keys
    if keys.mldsa_seed is None:
        if remembered is not None or pinned_by_friends:
            _HOUSE["key_problem"] = "missing"
            log.warning("Friend Houses: %s", L.HOUSE_KEY_MISSING)
            return keys
        keys = fid.add_mldsa(keys)
    commit = keys.pq_commit
    if remembered is not None and commit != remembered:
        _HOUSE["key_problem"] = "missing"  # another key than the one friends saw
        log.warning("Friend Houses: this house's ML-DSA key isn't the one it sent before")
        return keys
    _HOUSE["key_problem"] = None
    if remembered is None and commit is not None:
        async with _db() as s:
            await s.execute(text("UPDATE friend_houses_state SET own_pq_commit = :c WHERE id = 1"),
                            {"c": commit})
    return keys


#: Where "Make a new key" puts the ML-DSA key it replaces, beside the key file
#: and outside the house backup (house_backup.contents.HOME_SKIP): a backup
#: travels, and this is a secret key that is no longer in use.
OLD_KEYS_DIR = "old-keys"


def set_aside(path: Any, doc: dict[str, Any]) -> Any:
    """Write the ML-DSA part of the key file ``doc`` to its own file in
    :data:`OLD_KEYS_DIR` (folder 0700, file 0600, never overwritten), and
    return its path. Raises if it can't be written: then nothing is removed."""
    import json
    import os
    import time as _time

    folder = path.parent / OLD_KEYS_DIR
    folder.mkdir(mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    stamp = _time.strftime("%Y%m%d-%H%M%S", _time.gmtime())
    body = {"mldsa65_seed": doc.get("mldsa65_seed"), "pq_commit": doc.get("pq_commit"),
            "set_aside_at": stamp,
            "note": "This house's earlier future-proof key, replaced by \"Make a new key\". To put it back, "
                    "copy these two fields into house-keys.json while Domovoi is stopped."}
    n = 0
    while True:
        target = folder / (f"mldsa-{stamp}.json" if n == 0 else f"mldsa-{stamp}-{n}.json")
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            n += 1
    try:
        os.write(fd, (json.dumps(body, indent=2) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    # The folder's entry for it on disk too, before the seed leaves the key
    # file (a directory can't be opened this way on Windows: none there).
    try:
        dfd = os.open(folder, os.O_RDONLY)
    except OSError:
        dfd = None
    if dfd is not None:
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    return target


async def make_new_key() -> bool:
    """The admin's "Make a new key" after a lost key: a fresh ML-DSA key,
    remembered as this house's. Friends that pinned the old one refuse the
    new statement until they friend this house again (that is the honest
    failure the page warned about)."""
    import json
    import os

    if _HOUSE["key_problem"] != "missing":
        # Its own precondition, not only the route's (Security): it replaces
        # the key friends saw, so only a key known to be missing.
        return False
    keys = fid.load()
    if keys is None:
        return False
    if keys.mldsa_seed is not None:
        # A different key than the remembered one: move it aside, never
        # delete it (an admin may still restore the right file). R8-PQ-5:
        # it was dropped with no copy; the copy is written first, and the
        # seed leaves the key file only once the copy is on disk.
        path = keys.path or fid.keys_path()
        doc = json.loads(path.read_text(encoding="utf-8"))
        set_aside(path, doc)
        doc.pop("mldsa65_seed", None)
        doc.pop("pq_commit", None)
        tmp = path.with_name(path.name + ".tmp-newkey")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (json.dumps(doc, indent=2) + "\n").encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
        keys = fid.load()
        assert keys is not None
    keys = fid.add_mldsa(keys)
    async with _db() as s:
        await s.execute(text("UPDATE friend_houses_state SET own_pq_commit = :c WHERE id = 1"),
                        {"c": keys.pq_commit})
    _HOUSE["key_problem"] = None
    log.warning("Friend Houses: an admin made a new ML-DSA key for this house")
    return True


# ─── per friend ───────────────────────────────────────────────────────────

_COLS = ("id, house_key, session_key, pq_since, pq_commit, statement_version, pq_problem, dfh1_at, "
         "classical_from, classical_until, classical_by, peer_proto, statement_at")


@dataclass(frozen=True)
class FriendPQ:
    id: str
    house_key: bytes
    session_key: bytes
    pq_since: datetime | None
    pq_commit: bytes | None
    statement_version: int
    pq_problem: str | None
    dfh1_at: datetime | None
    classical_from: datetime | None
    classical_until: datetime | None
    classical_by: str | None
    peer_proto: int | None
    statement_at: int

    @property
    def pinned(self) -> bool:
        return self.pq_since is not None

    def classical_ok(self, now: datetime | None = None) -> bool:
        now = now or _now()
        return self.classical_until is not None and self.classical_until > now

    def friend(self) -> Any:
        from domovoi.friend_houses import session as fs

        return fs.Friend(self.house_key, self.session_key, pq_pinned=self.pinned,
                         classical_ok=self.classical_ok(), pq_commit=self.pq_commit,
                         v2_seen=self.statement_version >= fid.STATEMENT_V2)


def _row(r: Any) -> FriendPQ:
    return FriendPQ(str(r[0]), bytes(r[1]), bytes(r[2]), r[3], bytes(r[4]) if r[4] is not None else None,
                    int(r[5]), r[6], r[7], r[8], r[9], r[10], r[11], int(r[12]))


async def friend_pq(s, house_key: bytes, *, lock: bool = False) -> FriendPQ | None:
    row = (await s.execute(text(
        f"SELECT {_COLS} FROM friend_houses_friends WHERE house_key = :h AND state = 'active'"
        + (" FOR NO KEY UPDATE" if lock else "")), {"h": house_key})).first()
    return _row(row) if row else None


async def all_friends_pq(s) -> dict[bytes, FriendPQ]:
    rows = await s.execute(text(f"SELECT {_COLS} FROM friend_houses_friends WHERE state = 'active'"))
    return {bytes(r[2]): _row(r) for r in rows}


@dataclass(frozen=True)
class DialPlan:
    """How to call one friend now (:mod:`domovoi.friend_houses.connect`)."""

    hybrid_first: bool   # try DFH2
    fallback: bool       # a close before message 2 may fall back to DFH1
    gate: bool           # a DFH1 call goes through the CAPS 4 + PING check
    friend: Any          # the session.Friend with its pins


def plan_for(f: FriendPQ | None, *, ready: bool, now: datetime | None = None) -> DialPlan | None:
    """The calling rules of 5.2 as a pure function (tested on its own).
    None for a house that isn't a current friend (the caller then calls as
    before, with the plain view it was given)."""
    if f is None:
        return None
    now = now or _now()
    friend = f.friend()
    if not ready:
        return DialPlan(False, False, False, friend)  # a classical house: as 1.5.0
    legacy = f.peer_proto is not None and f.peer_proto < 2  # recorded before this house upgraded
    if f.pinned:
        # Pinned: DFH2 only. With an admin's allowance: DFH1 after a close
        # before message 2, still behind the CAPS check.
        allowed = f.classical_ok(now)
        return DialPlan(True, allowed, allowed and not legacy, friend)
    recent = f.dfh1_at is not None and (now - f.dfh1_at).total_seconds() < DFH1_RETRY_SEC
    return DialPlan(not recent, True, not legacy, friend)


async def dial_plan(house_key: bytes) -> DialPlan | None:
    from domovoi.friend_houses import service

    async with _db() as s:
        f = await friend_pq(s, house_key)
        if f is not None and f.classical_until is not None and not f.classical_ok():
            await _end_allowance(s, f, "ended_expired")
            f = await friend_pq(s, house_key)
    return plan_for(f, ready=service.pq_ready())


async def pin(house_key: bytes, how: str) -> None:
    """The friend speaks DFH2 (``how``: ``dfh2`` a handshake completed,
    ``caps`` its CAPS said 4 in a DFH1 call, ``statement`` a v2 statement).
    A completed DFH2 handshake also ends an admin's allowance and clears
    a ``went_back`` mark (it updated)."""
    changed = False
    async with _db() as s:
        f = await friend_pq(s, house_key, lock=True)
        if f is None:
            return
        if f.pq_since is None:
            await s.execute(text("UPDATE friend_houses_friends SET pq_since = now(), dfh1_at = NULL "
                                 "WHERE id = :i"), {"i": f.id})
            changed = True
            log.info("Friend Houses: a friend house speaks the hybrid protocol (%s); pinned", how)
        if how == "dfh2":
            if f.pq_problem == "went_back":
                await s.execute(text("UPDATE friend_houses_friends SET pq_problem = NULL WHERE id = :i"),
                                {"i": f.id})
                changed = True
            if f.classical_until is not None:
                await _end_allowance(s, f, "ended_updated")
                changed = True
    if changed:
        _listener_files_changed()


async def spoke_dfh1(house_key: bytes) -> None:
    """A DFH2 call closed before message 2 and fell back: DFH1 for a day."""
    async with _db() as s:
        await s.execute(text("UPDATE friend_houses_friends SET dfh1_at = now() WHERE house_key = :h "
                             "AND state = 'active'"), {"h": house_key})


async def went_back(house_key: bytes) -> None:
    """A pinned friend called with DFH1 and was refused (the listener's
    ``pq_refused``): its house went back. Shown on its card."""
    async with _db() as s:
        f = await friend_pq(s, house_key, lock=True)
        if f is None or not f.pinned or f.classical_ok() or f.pq_problem is not None:
            return
        await s.execute(text("UPDATE friend_houses_friends SET pq_problem = 'went_back' WHERE id = :i"),
                        {"i": f.id})
    log.warning("Friend Houses: a friend house that had the hybrid protocol called without it; refused")


def statement_rule(f: FriendPQ, statement: fid.AddressStatement) -> str:
    """Whether a newer statement from ``f`` may be taken as its address
    (H2): ``take``, ``refuse`` (an older version) or ``key_changed`` (a v2
    with another commitment). The issue-time check is the caller's."""
    if statement.version < f.statement_version:
        return "refuse"
    if statement.version >= fid.STATEMENT_V2 and f.pq_commit is not None \
            and statement.pq_commit != f.pq_commit:
        return "key_changed"
    return "take"


async def took_statement(s, f: FriendPQ, statement: fid.AddressStatement) -> None:
    """After a statement was taken (presence.saw): raise the version, pin
    the commitment on first sight, pin the friend when it says DFH2, and
    try DFH2 again at once (5.2)."""
    if statement.version >= fid.STATEMENT_V2:
        await s.execute(text(
            "UPDATE friend_houses_friends SET statement_version = 2, dfh1_at = NULL, "
            "pq_commit = coalesce(pq_commit, :c), "
            "pq_since = CASE WHEN :hy THEN coalesce(pq_since, now()) ELSE pq_since END WHERE id = :i"),
            {"c": statement.pq_commit, "hy": statement.hybrid, "i": f.id})
    else:
        await s.execute(text("UPDATE friend_houses_friends SET dfh1_at = NULL WHERE id = :i"), {"i": f.id})


async def key_changed(s, f: FriendPQ) -> None:
    if f.pq_problem != "key_changed":
        await s.execute(text("UPDATE friend_houses_friends SET pq_problem = 'key_changed' WHERE id = :i"),
                        {"i": f.id})
        log.warning("Friend Houses: a friend house showed a different security key; refused (friend it again)")


def new_friend_columns(statement: fid.AddressStatement | None) -> dict[str, Any]:
    """The V103 columns of a friend made from ``statement`` (a friending):
    a v2 statement pins its commitment, and its DFH2 flag the friend."""
    if statement is None or statement.version < fid.STATEMENT_V2:
        return {"statement_version": 1, "pq_commit": None, "pinned": False}
    return {"statement_version": 2, "pq_commit": statement.pq_commit, "pinned": statement.hybrid}


# ─── the admin's allowance ────────────────────────────────────────────────


class AllowanceError(Exception):
    """Said to the admin as is."""


async def allow_classical(friend_id: str, *, by: str) -> dict[str, Any]:
    """"Allow without future-proof protection" for one friend that went
    back: 7 days at most, logged. Refused for a friend whose key changed
    (no override there) or that isn't pinned (nothing to allow)."""
    async with _db() as s:
        row = (await s.execute(text(
            f"SELECT {_COLS} FROM friend_houses_friends WHERE id = :i AND state = 'active' "
            "FOR NO KEY UPDATE"), {"i": friend_id})).first()
        if row is None:
            raise AllowanceError("No such friend house.")
        f = _row(row)
        if f.pq_problem == "key_changed":
            raise AllowanceError("This friend's house has a different security key. Friend them again.")
        if not f.pinned:
            raise AllowanceError("This friend doesn't need it.")
        until = _now() + timedelta(days=ALLOW_DAYS)
        await s.execute(text(
            "UPDATE friend_houses_friends SET classical_from = now(), classical_until = :u, "
            "classical_by = :b WHERE id = :i"), {"u": until, "b": by[:64], "i": f.id})
        await s.execute(text(
            "INSERT INTO friend_houses_pq_log (house_key, event, by_whom, until_at) "
            "VALUES (:h, 'allowed', :b, :u)"), {"h": f.house_key, "b": by[:64], "u": until})
    log.warning("Friend Houses: an admin (%s) allowed a friend without the hybrid protocol until %s",
                by, until.isoformat())
    _listener_files_changed()
    return {"until": until.isoformat()}


async def end_classical(friend_id: str, *, by: str = "admin") -> bool:
    async with _db() as s:
        row = (await s.execute(text(
            f"SELECT {_COLS} FROM friend_houses_friends WHERE id = :i FOR NO KEY UPDATE"),
            {"i": friend_id})).first()
        if row is None or row[9] is None:
            return False
        await _end_allowance(s, _row(row), "ended_admin", by=by)
    _listener_files_changed()
    return True


async def _end_allowance(s, f: FriendPQ, event: str, *, by: str | None = None) -> None:
    await s.execute(text(
        "UPDATE friend_houses_friends SET classical_from = NULL, classical_until = NULL, "
        "classical_by = NULL WHERE id = :i"), {"i": f.id})
    await s.execute(text(
        "INSERT INTO friend_houses_pq_log (house_key, event, by_whom) VALUES (:h, :e, :b)"),
        {"h": f.house_key, "e": event, "b": by})
    log.info("Friend Houses: an allowance without the hybrid protocol ended (%s)", event)


async def expire_allowances() -> int:
    """End every allowance past its 7 days (logged). Run with each write
    of the listener's files and before each dial."""
    async with _db() as s:
        rows = (await s.execute(text(
            f"SELECT {_COLS} FROM friend_houses_friends WHERE classical_until IS NOT NULL "
            "AND classical_until <= now() FOR NO KEY UPDATE"))).all()
        for r in rows:
            await _end_allowance(s, _row(r), "ended_expired")
    return len(rows)


async def log_for(house_key: bytes, limit: int = 20) -> list[dict[str, Any]]:
    async with _db() as s:
        rows = await s.execute(text(
            "SELECT event, by_whom, until_at, at FROM friend_houses_pq_log WHERE house_key = :h "
            "ORDER BY at DESC, id DESC LIMIT :n"), {"h": house_key, "n": limit})
        return [{"event": r[0], "by": r[1], "until": r[2].isoformat() if r[2] else None,
                 "at": r[3].isoformat()} for r in rows]


# ─── what the card shows ──────────────────────────────────────────────────


def _day(when: datetime) -> str:
    return f"{when.day} {when:%B %Y}"


def card(f: FriendPQ | None, *, ready: bool, now: datetime | None = None) -> dict[str, Any] | None:
    """The friend's protection state for its card, or None for nothing to
    show (a friend whose house isn't upgraded: no label at all, by the
    owner's decision; or a house that can't do it itself, which says so
    once at the top of the page instead).

    ``state``: ``protected`` (the badge), ``override`` (an admin's
    allowance), ``went_back`` or ``key_changed``."""
    if f is None:
        return None
    now = now or _now()
    if f.pq_problem == "key_changed":
        return {"state": "key_changed", "label": L.CANT_CONNECT_LABEL, "text": L.KEY_CHANGED_LINE,
                "action": None}
    if f.classical_ok(now):
        assert f.classical_from is not None and f.classical_until is not None
        return {"state": "override", "label": L.OVERRIDE_LABEL,
                "text": L.OVERRIDE_LINE.format(start=_day(f.classical_from), end=_day(f.classical_until)),
                "from": f.classical_from.isoformat(), "until": f.classical_until.isoformat(),
                "by": f.classical_by, "action": L.END_OVERRIDE_BUTTON}
    if f.pq_problem == "went_back":
        return {"state": "went_back", "label": L.CANT_CONNECT_LABEL, "text": L.WENT_BACK_LINE,
                "action": L.ALLOW_BUTTON, "confirm": L.ALLOW_CONFIRM}
    if f.pinned and ready:
        return {"state": "protected", "label": L.PROTECTED_LABEL, "text": L.PROTECTED_LINE,
                "explainer": L.EXPLAINER_LINK, "action": None}
    return None


def _listener_files_changed() -> None:
    """The listener's friend list carries each friend's pins: rewrite it."""
    try:
        from domovoi.friend_houses import service

        service.listener_files_soon()
    except Exception:  # noqa: BLE001 — the next reconcile writes it anyway
        log.debug("Friend Houses: listener files not rewritten now", exc_info=True)
