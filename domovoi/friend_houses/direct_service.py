"""Faster direct connections between friend houses: the running part (1.6.0, P1).

The rules are :mod:`domovoi.friend_houses.direct`; this module makes them
so in the running core:

* the helper (``fh-direct``, :mod:`domovoi.friend_houses.direct_runtime`):
  running only while Friend Houses and fast transfer are on, the internet
  answer isn't "never" (the go-dark gate stops it, not just its calls) and
  this isn't a Mac house. Core talks to it over its stdin and stdout;
* the signalling: this house's ``DIRECT`` frames go to a friend on an
  outbound Tor session of their own, after a CAPS saying protocol 3; the
  friend's arrive as listener events (:func:`on_event`), parsed again here;
* the router mapping, opened only while an attempt or a Test needs it and
  removed when the last one ends (owner, 2026-12-02);
* Test, alone and with a friend, and the responder's side of an attempt;
* the log of attempts and the daily byte counts (V098). **No internet
  address, key or token is ever stored or logged**: addresses live in
  memory for one attempt and on the Test screen.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import secrets
import statistics
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from domovoi.friend_houses import direct as dr
from domovoi.friend_houses import direct_wire as dw

log = dr.log

ANSWER_WAIT_SEC = 60.0
GO_WAIT_SEC = 90.0
STEP_SEC = 30.0          # one helper step: up to a 10 s window plus the stream
TEST_TRANSFER_SEC = 150.0
HELPER_CALL_SEC = 30.0
STATUS_EVERY_SEC = 60.0
STATUS_REFRESH_SEC = 3 * 3600
ATTEMPT_KEEP_DAYS = 90
INBOX_FRAMES = 16
#: The helper's events that are not answers to an order (P2 shares).
SHARE_EVENTS = frozenset({"share-index", "share-chunk", "share-item", "share-sent"})
#: The helper's events for a call from away (1.6.0, C3).
CALL_EVENTS = frozenset({"call-pcm", "call-report", "call-closed"})

_STATE: dict[str, Any] = {
    "helper": None,      # HelperProc
    "task": None,
    "problem": None,     # a plain sentence while the helper can't run
    "last_probe": None,  # the last NAT report, WITHOUT addresses (for STATUS and the page)
    "map_users": 0,
    "vendor_next": 0.0,  # monotonic time before which no new download of the helper's files starts
    "vendor_note": None,  # why the last download failed (logs only)
    "vendor_refused": False,  # the files here were refused at build time: download the pinned ones
    "swept": False,      # an old router mapping was looked for since this core started
}
#: After a failed download of the helper's files, the next try waits this long.
VENDOR_RETRY_SEC = 15 * 60
_VENDOR_LOCK: asyncio.Lock | None = None
RATES = dr.Rates()
_LIVE: dict[bytes, "_Live"] = {}
_STATUS_SENT: dict[str, tuple[bytes, float]] = {}
_PENDING: set[asyncio.Task] = set()


def _db():
    from domovoi.friend_houses import store

    return store.gated_session()  # level 0 of the lock order (store.py)


def _service():
    from domovoi.friend_houses import service

    return service


def _spawn(coro, name: str) -> asyncio.Task:
    from domovoi.friend_houses import store

    task = asyncio.get_running_loop().create_task(store.quiet_if_gone(coro), name=name)
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)
    return task


def is_mac() -> bool:
    try:
        from domovoi.host_kind import is_mac_vm

        return is_mac_vm()
    except Exception:  # noqa: BLE001
        return False


def _native_windows() -> bool:
    """A core started natively on Windows (a developer's box): the helper
    runs on the server's Linux side only."""
    return os.name == "nt"


def _policy() -> str:
    from domovoi import egress

    return egress.policy()


def _fh_enabled() -> bool:
    from domovoi.config import settings

    return bool(getattr(settings, "friend_houses_enabled", False))


# ─── settings and rows ────────────────────────────────────────────────────


async def load_settings() -> dr.Settings:
    async with _db() as s:
        row = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"),
                               {"k": dr.SETTINGS_KEY})).first()
    house = dr.from_stored(row[0] if row else None)
    _STATE["house_on"] = house.enabled
    return house


async def save_settings(patch: dict[str, Any], *, by: str) -> dr.Settings:
    async with _db() as s:
        row = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k FOR UPDATE"),
                               {"k": dr.SETTINGS_KEY})).first()
        new = dr.apply_patch(dr.from_stored(row[0] if row else None), patch, by=by)
        await s.execute(text(
            "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"),
            {"k": dr.SETTINGS_KEY, "v": json.dumps(dr.to_stored(new))})
    was_on = _STATE.get("house_on")
    _STATE["house_on"] = new.enabled
    log.info("fast transfer settings changed (on: %s)", new.enabled)
    schedule_reconcile()
    if new.enabled and not was_on:
        # Just turned on: every friend hears at once (seconds, not the next
        # periodic CAPS minutes later, Testing 2026-12-07).
        _spawn(announce_on(None), "fh-direct-on")
    else:
        _spawn(broadcast_status(), "fh-direct-status")
    return new


@dataclass
class FriendInfo:
    id: str
    name: str
    house_key: bytes
    session_key: bytes
    onion_key: bytes
    peer_proto: int | None
    apps_on: bool
    enabled: bool = False
    consent: bool = False
    peer_status: dw.Status | None = None
    peer_status_at: Any = None
    last: dict[str, Any] = field(default_factory=dict)
    shard: int = 0  # which of this house's addresses the friend uses


_FRIEND_SQL = (
    "SELECT f.id, f.local_name, f.house_key, f.session_key, f.onion_key, f.peer_proto, f.apps_on, "
    "coalesce(d.enabled, FALSE), d.consent_at IS NOT NULL, d.peer_status, d.peer_status_at, "
    "d.last_outcome, d.last_step, d.last_reason, d.last_kind, d.last_at, CASE WHEN f.moving_from IS NOT NULL AND f.move_ready_at IS NULL THEN f.moving_from ELSE f.shard END, "
    "f.moving_from, f.move_ready_at "
    "FROM friend_houses_friends f LEFT JOIN friend_houses_direct_friends d ON d.friend_id = f.id "
    "WHERE f.state = 'active'")


def _status_from_json(raw: Any) -> dw.Status | None:
    if not isinstance(raw, dict):
        return None
    try:
        return dw.Status(int(raw["flags"]) & dw.F_KNOWN, dw.Router[str(raw["router"])],
                         dw.Nat[str(raw["nat"])], int(raw["helper"]))
    except (KeyError, ValueError, TypeError):
        return None


def _friend_info(r: Any) -> FriendInfo:
    from domovoi.friend_houses import store

    return FriendInfo(
        id=str(r[0]), name=str(r[1]), house_key=bytes(r[2]), session_key=bytes(r[3]),
        onion_key=bytes(r[4]), peer_proto=r[5], apps_on=bool(r[6]), enabled=bool(r[7]),
        consent=bool(r[8]), peer_status=_status_from_json(r[9]), peer_status_at=r[10],
        last={"outcome": r[11], "step": r[12], "reason": r[13], "kind": r[14],
              "at": r[15].isoformat() if r[15] else None},
        # The address this house's own calls carry: as store.FriendRow.tell_shard
        # (held on the old one during the test-only tell delay; Security note on 9d).
        shard=int(r[17]) if r[17] is not None and store.tell_held(r[18]) else int(r[16]),
    )


async def friends() -> list[FriendInfo]:
    async with _db() as s:
        rows = await s.execute(text(_FRIEND_SQL + " ORDER BY f.local_name, f.id"))
        return [_friend_info(r) for r in rows]


async def friend(*, friend_id: str | None = None, house: bytes | None = None) -> FriendInfo | None:
    where = " AND f.id = :k" if friend_id is not None else " AND f.house_key = :k"
    async with _db() as s:
        r = (await s.execute(text(_FRIEND_SQL + where),
                             {"k": friend_id if friend_id is not None else house})).first()
    return _friend_info(r) if r else None


async def set_friend(friend_id: str, *, enabled: bool | None = None, consent: bool | None = None,
                     by: str) -> FriendInfo:
    f = await friend(friend_id=friend_id)
    if f is None:
        raise dr.DirectError("There's no such friend.")
    async with _db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_direct_friends (friend_id) VALUES (:i) ON CONFLICT DO NOTHING"),
            {"i": friend_id})
        if enabled is not None:
            await s.execute(text(
                "UPDATE friend_houses_direct_friends SET enabled = :e, enabled_by = :b, updated_at = now() "
                "WHERE friend_id = :i"), {"e": enabled, "b": by[:64], "i": friend_id})
        if consent is not None:
            await s.execute(text(
                "UPDATE friend_houses_direct_friends SET consent_at = CASE WHEN :c THEN now() END, "
                "consent_by = CASE WHEN :c THEN CAST(:b AS TEXT) END, updated_at = now() WHERE friend_id = :i"),
                {"c": consent, "b": by[:64], "i": friend_id})
    if consent is False or enabled is False:
        # Revoking stops new attempts at once, and ends every live one with
        # this friend, the helper's work included (R8-FHDIRECT-PY-1).
        await end_live_with(friend_id, dw.Reason.NO_CONSENT if consent is False else dw.Reason.OFF_FOR_FRIEND)
    if enabled or consent:
        _spawn(announce_on([friend_id]), "fh-direct-on")
    else:
        _spawn(send_status(friend_id, force=True), "fh-direct-status")
    out = await friend(friend_id=friend_id)
    assert out is not None
    return out


async def end_live_with(friend_id: str, reason: dw.Reason) -> int:
    """End every live attempt with one friend (a send, a receive, a test,
    either side): the attempt is cancelled, and the helper is told to drop
    its link, so bytes stop moving now rather than when its long call
    returns. Other friends' links are left alone. Returns how many."""
    lives = [live for live in list(_LIVE.values()) if live.attempt.friend_id == friend_id]
    for live in lives:
        live.cancel(reason)
    await _drop_in_helper(lives)
    return len(lives)


async def _drop_in_helper(lives: list[_Live]) -> None:
    """Tell the helper to drop each link now (the same call
    share_transfer._cancel_attempt makes); a helper that is down has
    nothing of them moving."""
    h = helper()
    if h is None or not lives:
        return

    async def drop(live: _Live) -> None:
        try:
            await h.call("cancel", timeout=10.0, attempt=live.attempt.attempt_id.hex())
        except (HelperDown, asyncio.TimeoutError, OSError):
            pass

    await asyncio.gather(*(drop(live) for live in lives))


async def _record_peer_status(f: FriendInfo, st: dw.Status) -> None:
    doc = {"flags": st.flags, "router": st.router.name, "nat": st.nat.name, "helper": st.helper}
    async with _db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_direct_friends (friend_id, peer_status, peer_status_at) "
            "VALUES (:i, CAST(:p AS jsonb), now()) ON CONFLICT (friend_id) DO UPDATE SET "
            "peer_status = EXCLUDED.peer_status, peer_status_at = now(), updated_at = now()"),
            {"i": f.id, "p": json.dumps(doc)})


async def _record_start(a: dr.Attempt, f: FriendInfo) -> None:
    async with _db() as s:
        await s.execute(text(
            "INSERT INTO friend_houses_direct_attempts (attempt_id, friend_id, friend_name, initiator, purpose) "
            "VALUES (:a, :f, :n, :i, :p)"),
            {"a": a.attempt_id, "f": f.id, "n": f.name[:60] or "friend", "i": a.initiator,
             "p": a.purpose.name.lower()})
        await s.execute(text(
            "DELETE FROM friend_houses_direct_attempts WHERE started_at < now() - make_interval(days => :d)"),
            {"d": ATTEMPT_KEEP_DAYS})


async def _record_end(a: dr.Attempt, *, outcome: str, step: str | None, reason: str | None,
                      remote_kind: str | None, bytes_in: int, bytes_out: int, labels: list[str],
                      count_usage: bool = True) -> None:
    async with _db() as s:
        await s.execute(text(
            "UPDATE friend_houses_direct_attempts SET ended_at = now(), outcome = :o, step = :s, reason = :r, "
            "remote_kind = :k, bytes_in = :bi, bytes_out = :bo, nat_labels = :l WHERE attempt_id = :a"),
            {"o": outcome, "s": step, "r": reason, "k": remote_kind, "bi": bytes_in, "bo": bytes_out,
             "l": labels, "a": a.attempt_id})
        await s.execute(text(
            "INSERT INTO friend_houses_direct_friends (friend_id) SELECT :f WHERE EXISTS "
            "(SELECT 1 FROM friend_houses_friends WHERE id = :f) ON CONFLICT DO NOTHING"), {"f": a.friend_id})
        await s.execute(text(
            "UPDATE friend_houses_direct_friends SET last_outcome = :o, last_step = :s, last_reason = :r, "
            "last_kind = :k, last_at = now(), updated_at = now() WHERE friend_id = :f"),
            {"o": outcome, "s": step, "r": reason, "k": remote_kind, "f": a.friend_id})
        for direction, n in ((("in", bytes_in), ("out", bytes_out)) if count_usage else ()):
            if n > 0:
                await s.execute(text(
                    "INSERT INTO friend_houses_direct_usage (day, friend_id, direction, bytes) "
                    "VALUES (current_date, :f, :dir, :n) ON CONFLICT (day, friend_id, direction) "
                    "DO UPDATE SET bytes = friend_houses_direct_usage.bytes + EXCLUDED.bytes"),
                    {"f": a.friend_id, "dir": direction, "n": n})
    log.info("fast transfer attempt with a friend ended: %s (%s)", outcome, reason or step or "-")


async def usage_today(friend_id: str | None = None) -> dict[str, int]:
    async with _db() as s:
        rows = (await s.execute(text(
            "SELECT direction, coalesce(sum(bytes), 0), coalesce(sum(bytes) FILTER (WHERE friend_id = :f), 0) "
            "FROM friend_houses_direct_usage WHERE day = current_date GROUP BY direction"),
            {"f": friend_id or ""})).all()
    out = {"house_in": 0, "house_out": 0, "friend_in": 0, "friend_out": 0}
    for direction, total, mine in rows:
        out[f"house_{direction}"] = int(total)
        out[f"friend_{direction}"] = int(mine)
    return out


# ─── the helper ───────────────────────────────────────────────────────────


class HelperDown(Exception):
    pass


class HelperProc:
    """The helper's container, one JSON line per order and answer."""

    def __init__(self, port: int, *, build: bool = True) -> None:
        self.port = port
        self.build = build  # False: only an image already built (a cleanup)
        self.proc: asyncio.subprocess.Process | None = None
        self._next = 1
        self._waiting: dict[int, asyncio.Future] = {}
        self.ready = asyncio.get_running_loop().create_future()
        self.version: int | None = None
        self.bound = False
        # Calls from away (1.6.0, C3): the helper can carry a call's audio
        # (its Opus codec loaded). Said in its "ready".
        self.calls = False
        self.stopping = False
        self.gone = False
        self.started_at = time.monotonic()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None and not self.gone

    async def start(self) -> None:
        from domovoi.friend_houses import direct_runtime as drt

        from domovoi.friend_houses import shares

        image_id = await (drt.prepare() if self.build else drt.prepare_existing())
        outbox, inbox = shares.ensure_staging()
        args = drt.run_args(image_id=image_id, outbox=outbox, inbox=inbox, port=self.port)
        self.proc = await asyncio.create_subprocess_exec(
            "docker", *args, env=_service()._listener_env(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=1024 * 1024)
        _spawn(self._read(), "fh-direct-events")
        _spawn(self._read_log(), "fh-direct-log")

    async def _read(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        try:
            async for raw in self.proc.stdout:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("ev") == "ready":
                    self.version = msg.get("version") if isinstance(msg.get("version"), int) else None
                    self.bound = msg.get("bound") is True
                    self.calls = msg.get("calls") is True
                    if not self.ready.done():
                        self.ready.set_result(True)
                    continue
                if msg.get("ev") in SHARE_EVENTS and "id" not in msg:
                    # A share's progress (1.6.0, P2): the have-list, a
                    # finished item. share_transfer checks and lands it.
                    from domovoi.friend_houses import share_transfer

                    share_transfer.on_helper_event(msg)
                    continue
                if msg.get("ev") in CALL_EVENTS and "id" not in msg:
                    # A call's audio and its end (calls from away, C3).
                    from domovoi import calls_away_media

                    calls_away_media.on_helper_event(msg)
                    continue
                fut = self._waiting.pop(msg.get("id"), None) if isinstance(msg.get("id"), int) else None
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        finally:
            self.gone = True     # its output ended, whether or not it has exited yet
            for fut in self._waiting.values():
                if not fut.done():
                    fut.set_exception(HelperDown())
            self._waiting.clear()
            if not self.ready.done():
                self.ready.set_result(False)
            # The helper went away by itself (killed, crashed): start it
            # again, with backoff (Testing r17: it never came back).
            if _STATE.get("helper") is self and not self.stopping:
                helper_died()

    async def _read_log(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        try:
            async for raw in self.proc.stderr:
                log.info("fast-transfer helper: %s", raw.decode(errors="replace").rstrip()[:200])
        except (ValueError, ConnectionError):
            pass

    async def call(self, op: str, timeout: float = HELPER_CALL_SEC, **fields: Any) -> dict[str, Any]:
        if not self.running or self.proc is None or self.proc.stdin is None:
            raise HelperDown()
        n = self._next
        self._next += 1
        fut = asyncio.get_running_loop().create_future()
        self._waiting[n] = fut
        try:
            self.proc.stdin.write((json.dumps({"id": n, "op": op, **fields}) + "\n").encode("ascii"))
            await asyncio.wait_for(self.proc.stdin.drain(), 5.0)
            return await asyncio.wait_for(fut, timeout)
        except (ConnectionError, RuntimeError, asyncio.TimeoutError) as exc:
            raise HelperDown() from exc
        finally:
            self._waiting.pop(n, None)

    async def post(self, op: str, **fields: Any) -> None:
        """An order with no answer (a call's audio frame): written, not
        waited for."""
        if not self.running or self.proc is None or self.proc.stdin is None:
            raise HelperDown()
        try:
            self.proc.stdin.write((json.dumps({"id": 0, "op": op, **fields}) + "\n").encode("ascii"))
            await asyncio.wait_for(self.proc.stdin.drain(), 2.0)
        except (ConnectionError, RuntimeError, asyncio.TimeoutError) as exc:
            raise HelperDown() from exc

    async def stop(self) -> None:
        self.stopping = True
        if self.proc is None:
            return
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()  # the helper unmaps and exits
            await asyncio.wait_for(self.proc.wait(), 10.0)
        except (asyncio.TimeoutError, ProcessLookupError, ConnectionError):
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass


def helper() -> Any:
    """The running helper, or None. Tests put a stand-in here."""
    h = _STATE["helper"]
    return h if h is not None and getattr(h, "running", False) else None


def wanted(house: dr.Settings) -> bool:
    """Whether the helper should run: every gate that isn't per friend."""
    return (house.enabled and _fh_enabled() and _policy() != "never" and not is_mac()
            and not _native_windows())


_RECONCILE: dict[str, Any] = {"task": None, "again": False}


#: Waits before starting a helper that died by itself again, one after
#: another; back to the first once it has run RESTART_RESET_SEC.
RESTART_BACKOFF_SEC: tuple[float, ...] = (2.0, 10.0, 30.0, 60.0, 300.0)
RESTART_RESET_SEC = 600.0
_RESTARTS: dict[str, Any] = {"n": 0, "task": None}


def _calls_helper_gone() -> None:
    """A helper stopped on purpose (a switch, the port) ends the calls from
    away it carried, as one that died does (R8M-DIRECT-7)."""
    try:
        from domovoi import calls_away_media

        calls_away_media.helper_gone()
    except Exception:  # noqa: BLE001 — never stops the stop
        log.exception("fast transfer: ending calls from away failed")


def helper_died() -> None:
    """The running helper exited by itself: forget it, end what used it,
    and reconcile again after a backoff, so a dead helper is started again
    (a quick crash loop waits longer each time)."""
    h = _STATE.get("helper")
    if h is not None and time.monotonic() - getattr(h, "started_at", 0.0) >= RESTART_RESET_SEC:
        _RESTARTS["n"] = 0
    for live in list(_LIVE.values()):
        live.cancel(dw.Reason.HELPER_DOWN)
    try:
        from domovoi import calls_away_media

        calls_away_media.helper_gone()
    except Exception:  # noqa: BLE001
        pass
    _STATE["helper"] = None
    _STATE["map_users"] = 0
    _STATE["problem"] = "helper_down"
    _retry_later("the helper stopped by itself")


def _retry_later(why: str) -> None:
    """Reconcile again after the next backoff wait: a helper that died, or
    one that couldn't be built or started (Testing F-7: two houses building
    the image at once, one start failed and was never tried again). A quick
    failure loop waits longer each time, up to the last wait, for good."""
    wait = RESTART_BACKOFF_SEC[min(_RESTARTS["n"], len(RESTART_BACKOFF_SEC) - 1)]
    _RESTARTS["n"] += 1
    log.warning("fast transfer: %s; trying again in %d s", why, int(wait))
    task = _RESTARTS.get("task")
    if task is not None and not task.done():
        return

    async def later() -> None:
        await asyncio.sleep(wait)
        schedule_reconcile()

    try:
        _RESTARTS["task"] = asyncio.get_running_loop().create_task(later(), name="fh-direct-restart")
    except RuntimeError:
        pass


def schedule_reconcile() -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    task = _RECONCILE["task"]
    if task is not None and not task.done():
        _RECONCILE["again"] = True
        return
    _RECONCILE["task"] = asyncio.get_running_loop().create_task(_reconcile_loop(), name="fh-direct-reconcile")


async def _reconcile_loop() -> None:
    while True:
        _RECONCILE["again"] = False
        try:
            await reconcile()
        except Exception as e:  # noqa: BLE001 — tried again on the next change
            log.warning("fast transfer: reconcile failed (%s)", type(e).__name__)
        if not _RECONCILE["again"]:
            return


# ─── the Windows side's firewall rule ─────────────────────────────────────
#
# On a Windows house the core runs in a WSL distro in mirrored networking,
# behind the Hyper-V firewall, which blocks inbound UDP unless a rule allows
# it (TRANSPORT.md 1.3). DomovoiHost.exe reads this file as the service
# user, as it reads the short address's switch, and Setup and every update
# add the rule "Domovoi: fast transfer (UDP <port>)" only while it says
# enabled (windows/common/Firewall.cs, FastTransferSwitch). Written on every
# reconcile, only when its content changes.

FIREWALL_STATE_NAME = "fast_transfer.json"


def _firewall_state_path():
    from domovoi.admin_auth import CONFIG_DIR

    return CONFIG_DIR / FIREWALL_STATE_NAME


def firewall_state(enabled: bool, port: int) -> dict[str, Any]:
    """What DomovoiHost reads: the port only while the helper should run."""
    return {"enabled": bool(enabled), "port": int(port) if enabled else None}


def _note_firewall(enabled: bool, port: int) -> None:
    path = _firewall_state_path()
    text = json.dumps(firewall_state(enabled, port)) + "\n"
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        log.warning("fast transfer: the firewall note for the Windows side wasn't written (%s)", type(e).__name__)


async def _ensure_vendor() -> bool:
    """The helper's pinned files are here, downloading them from the
    release when they aren't (at most once per VENDOR_RETRY_SEC after a
    failure). False when they can't be had now. Files the image build
    refused (``vendor_refused``) count as not here, so the pinned ones are
    downloaded next to them."""
    global _VENDOR_LOCK
    from domovoi.friend_houses import direct_runtime as drt
    from domovoi.friend_houses import direct_vendor

    def here() -> bool:
        return drt.installed() and not _STATE.get("vendor_refused")

    if here():
        return True
    if not drt.obtainable():
        return False
    if _VENDOR_LOCK is None:
        _VENDOR_LOCK = asyncio.Lock()
    async with _VENDOR_LOCK:
        if here():
            return True
        if time.monotonic() < _STATE["vendor_next"]:
            return False
        ok, message = await asyncio.to_thread(direct_vendor.fetch)
        if ok:
            log.info("fast transfer: %s", message)
            _STATE["vendor_note"] = None
            _STATE["vendor_refused"] = False
            return drt.installed()
        _STATE["vendor_next"] = time.monotonic() + VENDOR_RETRY_SEC
        _STATE["vendor_note"] = message
        log.warning("fast transfer: %s", message)
        return False


async def reconcile() -> None:
    """Start or stop the helper to match the settings and the gates."""
    h = _STATE["helper"]
    if h is None and (not _fh_enabled() or _policy() == "never" or is_mac() or _native_windows()):
        if not _native_windows():
            _note_firewall(False, dr.DEFAULT_PORT)
        await _sweep_mapping()
        return  # nothing runs and nothing should
    house = await load_settings()
    want = wanted(house)
    if want and not await _ensure_vendor():
        _STATE["problem"] = "not_installed"
        want = False
    # Written after the vendor check: the Windows rule is asked for only
    # while the helper can actually run.
    _note_firewall(want, house.port)
    if h is not None and (not want or not h.running or h.port != house.port):
        for live in list(_LIVE.values()):
            live.cancel(dw.Reason.HELPER_DOWN if want else dw.Reason.OFF_HERE)
        _calls_helper_gone()
        await _unmap_before_stop(h)
        await h.stop()
        _STATE["helper"] = None
        _STATE["map_users"] = 0
        h = None
    if not want:
        if _STATE.get("problem") != "not_installed":
            _STATE["problem"] = None
        await _sweep_mapping()
        return
    if h is None:
        h = await _start_helper(house.port)
        if h is None:
            return
        # Before anyone can use it: an old mapping's removal never runs
        # beside a probe, so it can't take a new mapping or its record.
        try:
            await _remove_stale_mapping(h)
        except BaseException:
            await h.stop()
            raise
        if not h.running:
            _STATE["problem"] = "helper_down"
            _retry_later("the helper stopped by itself")
            return
        _STATE["helper"] = h
        _STATE["problem"] = None if h.bound else "port_busy"
        log.info("fast transfer: the helper is running")
        # Every friend hears this house's fresh STATUS (its helper is up):
        # at boot and after a restart, so nobody keeps an old "down".
        _spawn(announce_on(None), "fh-direct-on")


async def _start_helper(port: int) -> "HelperProc | None":
    """Start the helper, or None with ``problem`` set. Files the image build
    refuses (not the pinned bytes, an old ``node_modules.tar`` in the
    checkout, say) count as not installed: the pinned ones are downloaded
    (with the same wait after a failure) and the start is tried once more."""
    from domovoi.friend_houses import direct_runtime as drt
    from domovoi.friend_houses.tor_runtime import DockerFailed

    for tries_left in (1, 0):
        h = HelperProc(port)
        try:
            await h.start()
            if not await asyncio.wait_for(h.ready, 120.0):
                raise HelperDown()
            return h
        except (drt.VendorRefused, drt.NotInstalled) as e:
            await h.stop()
            log.warning("fast transfer: the helper's files can't be used (%s)", type(e).__name__)
            _STATE["vendor_refused"] = True
            if tries_left and await _ensure_vendor():
                continue
            _STATE["problem"] = "not_installed"
            _note_firewall(False, port)
            return None
        except (DockerFailed, OSError, HelperDown, asyncio.TimeoutError) as e:
            log.warning("fast transfer: the helper couldn't start (%s)", type(e).__name__)
            _STATE["problem"] = "helper_down"
            await h.stop()
            _retry_later("the helper couldn't start")
            return None
    return None


async def shutdown() -> None:
    for live in list(_LIVE.values()):
        live.cancel(dw.Reason.CANCELLED)
    h = _STATE["helper"]
    _STATE["helper"] = None
    if h is not None:
        _calls_helper_gone()
        await _unmap_before_stop(h)
        await h.stop()
    # What the helper reported sending since the last 2 MiB write, written
    # now, while the database is still there (Testing r18/r20: a core
    # restart left the sender's usage short by exactly that, 1,054,028
    # bytes: the share's own task recorded it only after the core had
    # stopped).
    from domovoi.friend_houses import share_transfer

    try:
        await share_transfer.flush_usage()
    except Exception:  # noqa: BLE001 — usage is best effort
        log.exception("fast transfer: recording usage at shutdown failed")


# ─── NAT probe, candidates, the router mapping ────────────────────────────


def _pick_stun(house: dr.Settings) -> list[dict[str, Any]]:
    if house.no_outside_lookups:
        return []
    servers = list(house.stun_list)
    random.SystemRandom().shuffle(servers)
    return [{"name": h, "port": p} for h, p in servers[:2]]


async def probe(house: dr.Settings, *, map_router: bool, quick: bool = False) -> dict[str, Any]:
    """The helper's NAT report (WITH addresses: in memory only). With
    ``map_router``, the router mapping is added and counted as in use until
    :func:`release_mapping`. ``quick`` (a call from away): a short STUN wait
    and the router as the helper last found it; its NAT label isn't kept
    for the page or STATUS (a short wait can't tell "no answer" well)."""
    h = helper()
    if h is None:
        raise HelperDown()
    # A helper that doesn't hold its port maps nothing: nothing to record,
    # and an older record is kept.
    mapping = map_router and house.upnp and bool(h.bound)
    if mapping:
        _STATE["map_users"] += 1
    try:
        if mapping:
            # Recorded BEFORE the router is asked: a crash in between still
            # leaves the next start something to remove.
            await _mapping_record(h.port)
        report = await h.call("probe-nat", timeout=60.0, stun=_pick_stun(house), router=house.upnp, map=mapping,
                              quick=quick)
    except BaseException:
        if mapping:
            await release_mapping()
        raise
    if report.get("ev") != "nat-report":
        if mapping:
            await release_mapping()
        raise HelperDown()
    report["_mapped"] = mapping
    if quick:
        return report
    _STATE["last_probe"] = {
        "router": str(report.get("router") or "none"),
        "mapping_ok": report.get("mapping_ok"),
        "nat": str(report.get("nat") or "unknown"),
        "carrier_nat": bool(report.get("carrier_nat")),
        "two_routers": bool(report.get("two_routers")),
        "ipv6": bool(report.get("ipv6")),
        "stun": [{"name": str(x.get("name")), "ok": bool(x.get("ok"))} for x in report.get("stun") or []
                 if isinstance(x, dict)],
        "at": time.time(),
    }
    report["_mapped"] = mapping
    return report


MAPPING_KEY = "friend_houses_direct_mapping"


async def _mapping_record(port: int | None) -> None:
    """The port of a router mapping this house asked for and hasn't had
    confirmed removed (None: none). Written before the router is asked and
    cleared only on a confirmed removal. If a helper dies, or core stops,
    with a mapping up, the next start removes it by this record instead of
    waiting out the router's lease (R8M-DIRECT-7). Best effort."""
    try:
        async with _db() as s:
            if port is None:
                await s.execute(text("DELETE FROM household_settings WHERE key = :k"), {"k": MAPPING_KEY})
            else:
                await s.execute(text(
                    "INSERT INTO household_settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"),
                    {"k": MAPPING_KEY, "v": json.dumps({"port": int(port)})})
    except Exception as e:  # noqa: BLE001
        log.info("fast transfer: the mapping record couldn't be kept (%s)", type(e).__name__)


async def _mapping_row() -> Any:
    async with _db() as s:
        return (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"),
                                {"k": MAPPING_KEY})).first()


def _record_port(row: Any) -> int | None:
    """The port in a mapping record, or None when it isn't a usable one."""
    port = row[0].get("port") if row is not None and isinstance(row[0], dict) else None
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        return None
    return port


def _holds(h: Any, port: int) -> bool:
    """The helper has this UDP port open. A mapping for a port it doesn't
    hold may be another program's or a second house's: nothing is removed
    and the record stays."""
    return bool(h.bound) and h.port == port


async def _remove_stale_mapping(h: Any) -> None:
    """A fresh helper, not yet in use: remove the router mapping an earlier
    one left."""
    try:
        row = await _mapping_row()
        if row is None:
            return
        port = _record_port(row)
        if port is None:
            await _mapping_record(None)
            return
        if not _holds(h, port):
            return
        # Longer than the helper's router tools can take together, so no
        # removal is still running when the helper is put to use.
        out = await h.call("upnp-unmap", timeout=60.0, stale_port=port)
        if out.get("ev") == "unmapped" and out.get("ok") is not False:
            await _mapping_record(None)
    except HelperDown:
        pass
    except Exception as e:  # noqa: BLE001 - the router's lease is the backstop
        log.info("fast transfer: an old router mapping couldn't be removed (%s)", type(e).__name__)


async def _unmap(h: Any, timeout: float) -> bool:
    """Ask the helper to remove its mapping: True when it confirms."""
    try:
        out = await h.call("upnp-unmap", timeout=timeout)
    except HelperDown:
        return False
    return out.get("ev") == "unmapped" and out.get("ok") is not False


async def release_mapping() -> None:
    """One user of the router mapping is done; the last one removes it."""
    _STATE["map_users"] = max(0, _STATE["map_users"] - 1)
    if _STATE["map_users"] == 0:
        h = helper()
        # (Not forgotten if another attempt asked for one meanwhile.)
        if h is not None and await _unmap(h, 20.0) and _STATE["map_users"] == 0:
            port = getattr(h, "port", None)
            await _mapping_record(None)
            if _STATE["map_users"] and port:
                await _mapping_record(port)  # asked for again while it was written


async def _unmap_before_stop(h: Any) -> None:
    """A helper about to be stopped: have it remove a recorded mapping
    and say so. It tries again itself as it stops; only a confirmed removal
    forgets the record."""
    try:
        port = _record_port(await _mapping_row())
        if port is not None and _holds(h, port) and await _unmap(h, 15.0):
            await _mapping_record(None)
    except Exception as e:  # noqa: BLE001 - never stops the stop
        log.info("fast transfer: the router mapping couldn't be removed (%s)", type(e).__name__)


async def _sweep_mapping() -> None:
    """No helper is wanted (fast transfer is off), yet a router mapping is
    recorded (the core or the helper died with it up): once per core start,
    run a helper just long enough to remove it. Not under the internet
    answer "No" (nothing of the helper runs then; the router's one-hour
    lease closes it), nor where the helper can't run."""
    if _STATE.get("swept") or is_mac() or _native_windows() or _policy() == "never":
        return
    from domovoi.friend_houses import direct_runtime as drt

    try:
        row = await _mapping_row()
    except Exception as e:  # noqa: BLE001 - looked for again at the next change
        log.debug("fast transfer: the mapping record couldn't be read (%s)", type(e).__name__)
        return
    _STATE["swept"] = True
    port = _record_port(row)
    if port is None:
        return
    if not drt.installed():
        log.info("fast transfer: an old router mapping is left to the router's lease (no helper here)")
        return
    h = HelperProc(port, build=False)
    try:
        await h.start()
        if not await asyncio.wait_for(h.ready, 120.0):
            raise HelperDown()
        await _remove_stale_mapping(h)
    except drt.NotInstalled:
        log.info("fast transfer: an old router mapping is left to the router's lease (no helper image)")
    except Exception as e:  # noqa: BLE001 - Docker may not be up yet: again later
        log.warning("fast transfer: an old router mapping couldn't be removed yet (%s)", type(e).__name__)
        _STATE["swept"] = False
        _retry_later("an old router mapping is still to be removed")
    finally:
        await h.stop()


def candidates(report: dict[str, Any], house: dr.Settings) -> list[dw.Candidate]:
    """This house's candidates from a NAT report, best first, checked."""
    port = house.port
    raw: list[tuple[int, int, int, Any]] = []
    for a in report.get("lan") or []:
        raw.append((4, dw.Kind.LAN, port, a))
    for a in report.get("ipv6") or []:
        raw.append((6, dw.Kind.IPV6, port, a))
    external = report.get("external")
    if report.get("mapping_ok") and external and report.get("external_port"):
        raw.append((4, dw.Kind.UPNP, report["external_port"], external))
    mapped = report.get("mapped") if isinstance(report.get("mapped"), dict) else None
    public = external or (mapped or {}).get("address")
    if house.forward and public:
        raw.append((4, dw.Kind.FORWARD, port, public))
    if mapped and not house.no_outside_lookups:
        raw.append((4, dw.Kind.STUN, mapped.get("port"), mapped.get("address")))
    if public:
        raw.append((4, dw.Kind.GUESS, port, public))
    out: list[dw.Candidate] = []
    seen: set[tuple] = set()
    for family, kind, p, a in raw:
        try:
            c = dw.candidate(family, kind, int(p), str(a))
        except (ValueError, TypeError):
            continue
        if (c.family, c.address, c.port) in seen:
            continue
        seen.add((c.family, c.address, c.port))
        out.append(c)
    return out[:dw.MAX_CANDIDATES]


def _labels(report: dict[str, Any]) -> list[str]:
    out = [str(report.get("nat") or "unknown")]
    if report.get("carrier_nat"):
        out.append("carrier_nat")
    if report.get("two_routers"):
        out.append("two_routers")
    return out


# ─── STATUS ───────────────────────────────────────────────────────────────


def my_status(house: dr.Settings, f: FriendInfo) -> dw.Status:
    p = _STATE.get("last_probe") or {}
    flags = 0
    if house.enabled and f.enabled:
        flags |= dw.F_ON_FOR_FRIEND
    if f.consent:
        flags |= dw.F_CONSENT
    if house.forward:
        flags |= dw.F_FORWARD
    if p.get("ipv6"):
        flags |= dw.F_IPV6
    if not house.no_outside_lookups:
        flags |= dw.F_LOOKUPS
    if p.get("mapping_ok"):
        flags |= dw.F_MAPPING_WORKS
    if p.get("carrier_nat"):
        flags |= dw.F_CARRIER_NAT
    if p.get("two_routers"):
        flags |= dw.F_TWO_ROUTERS
    if helper() is not None:
        flags |= dw.F_HELPER_UP
    if is_mac():
        flags = (flags & ~dw.F_ON_FOR_FRIEND) | dw.F_NOT_AVAILABLE
    router = {"upnp": dw.Router.UPNP, "igd2": dw.Router.IGD2, "natpmp": dw.Router.NATPMP,
              "none": dw.Router.NONE}.get(str(p.get("router")), dw.Router.UNKNOWN)
    return dw.Status(flags, router, nat_code(p.get("nat")), dr.HELPER_VERSION)


def nat_code(label: Any) -> dw.Nat:
    """A NAT report's label (the helper's ``nat``) as STATUS carries it."""
    return {"open": dw.Nat.OPEN, "keeps_port": dw.Nat.KEEPS_PORT, "one_mapping": dw.Nat.ONE_MAPPING,
            "changes_port": dw.Nat.CHANGES_PORT,
            "udp_blocked": dw.Nat.UDP_BLOCKED}.get(str(label), dw.Nat.UNKNOWN)


def give_up_reason(peer_status: dw.Status | None, report: dict[str, Any]) -> dw.Reason:
    """Why a Test failed when no step connected: both_strict when the
    friend's STATUS and this house's own NAT report both say "changes
    port", else no_packets. The NAT lab calls this too."""
    strict = (peer_status is not None and peer_status.nat is dw.Nat.CHANGES_PORT
              and str(report.get("nat")) == "changes_port")
    return dw.Reason.BOTH_STRICT if strict else dw.Reason.NO_PACKETS


class _Signal:
    """An outbound Tor session to one friend that carries this house's
    DIRECT frames, after a CAPS saying protocol 3 (the friend's listener
    takes DIRECT only after that, on the same connection)."""

    def __init__(self, f: FriendInfo) -> None:
        self.f = f
        self.sess = None

    async def open(self) -> None:
        from domovoi.friend_houses import connect as fc
        from domovoi.friend_houses import identity as fid
        from domovoi.friend_houses import plugin_mail, plugin_wire
        from domovoi.friend_houses import session as fs

        keys = fid.load()
        hello = await _service().hello_for(self.f)
        if keys is None or hello is None:
            raise fc.Unreachable("Friend Houses isn't running")
        self.sess = await fc.open_session(_service().socks_path(), onion=fid.onion_address(self.f.onion_key),
                                          keys=keys, me=hello, friend=fs.Friend(self.f.house_key, self.f.session_key),
                                          timeout=90.0)
        slugs: list[str] = []
        if self.f.apps_on:
            async with _db() as s:
                row = await plugin_mail.friend_row(s, friend_id=self.f.id)
                if row is not None:
                    slugs = await plugin_mail.caps_slugs(s, row)
        await self.sess.send(fs.Kind.CAPS, plugin_wire.encode_caps(slugs))

    async def send(self, body: bytes) -> None:
        from domovoi.friend_houses import session as fs

        assert self.sess is not None
        await self.sess.send(fs.Kind.DIRECT, body)

    async def rtt(self) -> float:
        times = []
        for _ in range(3):
            times.append(await self.sess.ping(timeout=30.0))
        return statistics.median(times)

    async def close(self) -> None:
        if self.sess is not None:
            await self.sess.close()
            self.sess = None


#: A STATUS that couldn't go is tried again after these waits (Testing r18:
#: sent right after a restart, before Tor was up, it failed "Unreachable"
#: and the friend kept an old "off" for 15+ minutes).
STATUS_RETRY_SEC: tuple[float, ...] = (15.0, 30.0, 60.0, 120.0, 300.0)
_STATUS_RETRY: dict[str, asyncio.Task] = {}


def _status_retry(friend_id: str, n: int) -> None:
    """The ``n``th retry of a failed STATUS, unless one is already waiting
    (the newest send owns the friend's slot)."""
    if n >= len(STATUS_RETRY_SEC):
        return
    old = _STATUS_RETRY.get(friend_id)
    if old is not None and not old.done() and old is not asyncio.current_task():
        return

    async def later() -> None:
        await asyncio.sleep(STATUS_RETRY_SEC[n])
        if _STATUS_RETRY.get(friend_id) is asyncio.current_task():
            _STATUS_RETRY.pop(friend_id, None)
        await send_status(friend_id, force=True, _retry=n + 1)

    try:
        _STATUS_RETRY[friend_id] = _spawn(later(), "fh-direct-status-retry")
    except RuntimeError:
        pass


async def send_status(friend_id: str, *, force: bool = False, _retry: int = 0,
                      peer_proto: int = 0) -> bool:
    """Tell one friend this house's STATUS (no addresses), when their
    Domovoi speaks fast transfer, at most once a minute unless it changed.
    One that can't go is tried again with backoff (:data:`STATUS_RETRY_SEC`).
    ``peer_proto``: what the friend's CAPS just said, when this answers one
    (its row may not say it yet: the CAPS is stored by another task).
    True when the friend has this STATUS (sent now, or already)."""
    try:
        f = await friend(friend_id=friend_id)
        if f is None or max(f.peer_proto or 0, peer_proto) < 3:
            return False
        house = await load_settings()
        body = dw.status(my_status(house, f))
        last = _STATUS_SENT.get(friend_id)
        now = time.monotonic()
        wait = STATUS_EVERY_SEC if force else STATUS_REFRESH_SEC
        if last is not None and last[0] == body and now - last[1] < wait:
            return True
        sig = _Signal(f)
        try:
            await sig.open()
            await sig.send(body)
            await sig.sess.ping(timeout=45.0)  # delivered: the listener answered after it
        finally:
            await sig.close()
        _STATUS_SENT[friend_id] = (body, now)
        if _retry:
            # Measurable retries (Testing r20); no addresses, only the name.
            log.info("fast transfer: status to %s sent after %d tries", f.name, _retry + 1)
        return True
    except Exception as e:  # noqa: BLE001 — STATUS is soft state: tried again with backoff
        log.info("fast transfer: a friend's status couldn't be sent (%s); trying again later", type(e).__name__)
        _status_retry(friend_id, _retry)
        return False


#: A friend's "helper down" older than this isn't trusted (Testing r17: a
#: stale one kept a share waiting 12 minutes): the attempt is tried, and
#: their house says if it really can't.
HELPER_DOWN_TRUSTED_SEC = 120.0


def trusted_status(f: FriendInfo) -> dw.Status | None:
    """The friend's last STATUS, with an old "helper down" not held against
    it: its house restarts its helper by itself, and says so."""
    st = f.peer_status
    if st is None or st.has(dw.F_HELPER_UP) or f.peer_status_at is None:
        return st
    from datetime import datetime, timezone

    at = f.peer_status_at
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    if (datetime.now(timezone.utc) - at).total_seconds() < HELPER_DOWN_TRUSTED_SEC:
        return st
    return dw.Status(st.flags | dw.F_HELPER_UP, st.router, st.nat, st.helper)


async def refresh_waiting(friend_ids: list[str]) -> None:
    """Shares wait on these friends: ask each for its fresh status (a CAPS,
    which a house with fast transfer on answers with its STATUS), at most
    every few minutes per friend."""
    now = time.monotonic()
    for f in await friends():
        if f.id not in friend_ids or now - _REFRESHED.get(f.id, -1e9) < REFRESH_EVERY_SEC:
            continue
        _REFRESHED[f.id] = now
        _CAPS_ANSWERED.pop(f.id, None)
        await say_caps(f)


REFRESH_EVERY_SEC = 180.0
_REFRESHED: dict[str, float] = {}


async def announce_on(friend_ids: list[str] | None) -> int:
    """Fast transfer was just turned on (for the house, or for these
    friends): tell each friend at once. A friend whose Domovoi is known to
    speak it gets this house's STATUS; one not heard from yet gets a CAPS
    saying protocol 3, which its house answers with its own CAPS and STATUS
    when fast transfer is on there. Returns how many were told."""
    house = await load_settings()
    if not house.enabled:
        return 0
    told = 0
    for f in await friends():
        if friend_ids is not None and f.id not in friend_ids:
            continue
        _CAPS_ANSWERED.pop(f.id, None)  # their answer is answered at once too
        if (f.peer_proto or 0) >= 3:
            await send_status(f.id, force=True)
        else:
            await say_caps(f)
        told += 1
    return told


async def broadcast_status() -> None:
    for f in await friends():
        if (f.peer_proto or 0) >= 3:
            await send_status(f.id, force=True)


#: A CAPS that couldn't go is tried again after these waits (Testing r24:
#: right after a re-friend the friend's onion wasn't reachable yet, the one
#: CAPS failed "Unreachable", and nothing asked again for minutes).
CAPS_RETRY_SEC: tuple[float, ...] = (30.0, 90.0)
_CAPS_RETRY: dict[str, asyncio.Task] = {}


async def say_caps(f: FriendInfo, *, _retry: int = 0) -> None:
    """A CAPS alone (protocol 3), so a friend learns this house speaks fast
    transfer; it answers with its own when its fast transfer is on. One
    that can't go is tried again (:data:`CAPS_RETRY_SEC`)."""
    sig = _Signal(f)
    try:
        await sig.open()
        await sig.sess.ping(timeout=45.0)
    except Exception as e:  # noqa: BLE001
        log.info("fast transfer: a friend couldn't be told (%s)%s", type(e).__name__,
                 "; trying again shortly" if _retry < len(CAPS_RETRY_SEC) else "")
        _caps_retry(f, _retry)
    finally:
        await sig.close()


def _caps_retry(f: FriendInfo, n: int) -> None:
    if n >= len(CAPS_RETRY_SEC):
        return
    old = _CAPS_RETRY.get(f.id)
    if old is not None and not old.done() and old is not asyncio.current_task():
        return

    async def later() -> None:
        await asyncio.sleep(CAPS_RETRY_SEC[n])
        if _CAPS_RETRY.get(f.id) is asyncio.current_task():
            _CAPS_RETRY.pop(f.id, None)
        fresh = await friend(friend_id=f.id)
        if fresh is not None and (await load_settings()).enabled:
            await say_caps(fresh, _retry=n + 1)

    try:
        _CAPS_RETRY[f.id] = _spawn(later(), "fh-direct-caps-retry")
    except RuntimeError:
        pass


#: friend id -> when this house's STATUS last went to it in answer to its
#: CAPS. Keyed on the friendship (a friend id is new for every friendship),
#: and set only once the STATUS went (Testing r24: keyed on the house and
#: set before the answer was tried, a re-friend within ten minutes, or a
#: first CAPS whose row didn't say protocol 3 yet, left the friend with no
#: STATUS for 13+ minutes and a share "Waiting for a direct connection").
_CAPS_ANSWERED: dict[str, float] = {}
CAPS_ANSWER_EVERY_SEC = 600.0
_CAPS_ANSWERING: set[str] = set()


def on_peer_caps(house: bytes, proto: int) -> None:
    """A friend's CAPS said protocol 3 or later: if fast transfer is on
    here, answer with this house's CAPS and STATUS (at most every ten
    minutes per friendship), so each learns what the other speaks."""
    if proto < 3 or not _STATE.get("house_on"):
        return  # fast transfer off here (as last read): nothing to say

    async def _answer() -> None:
        house_settings = await load_settings()
        if not house_settings.enabled:
            return
        f = await friend(house=house)
        if (f is None or f.id in _CAPS_ANSWERING
                or time.monotonic() - _CAPS_ANSWERED.get(f.id, -1e9) < CAPS_ANSWER_EVERY_SEC):
            return
        _CAPS_ANSWERING.add(f.id)  # a burst of CAPS sends one answer
        try:
            if await send_status(f.id, force=True, peer_proto=proto):
                _CAPS_ANSWERED[f.id] = time.monotonic()
        finally:
            _CAPS_ANSWERING.discard(f.id)

    try:
        _spawn(_answer(), "fh-direct-caps")
    except RuntimeError:
        pass


def forget_friend(friend_id: str) -> None:
    """A friendship ended: what this house remembered about telling that
    friend goes with it (a new friendship with the same house starts clean,
    Testing r24), and a STATUS retry still waiting for it is dropped."""
    _CAPS_ANSWERED.pop(friend_id, None)
    _STATUS_SENT.pop(friend_id, None)
    _REFRESHED.pop(friend_id, None)
    for retries in (_STATUS_RETRY, _CAPS_RETRY):
        task = retries.pop(friend_id, None)
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
    # A removed or blocked friend's live links end too, the helper's work
    # included: the same as taking consent back (R8-FHDIRECT-PY-1). Marked
    # cancelled now; the helper is told in the background, so a removal
    # never waits on it.
    lives = [live for live in list(_LIVE.values()) if live.attempt.friend_id == friend_id]
    for live in lives:
        live.cancel(dw.Reason.CANCELLED)
    if lives:
        _spawn(_drop_in_helper(lives), "fh-direct-end-friend")


# ─── a live attempt ───────────────────────────────────────────────────────


@dataclass
class _Live:
    attempt: dr.Attempt
    friend: FriendInfo
    inbox: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=INBOX_FRAMES))
    signal: _Signal | None = None
    cancelled: dw.Reason | None = None
    # PQ-HYBRID.md 4: this attempt's two pq_halfs (the initiator's is the one
    # in OFFER) and whether BOTH travelled over DFH2 sessions. In memory only,
    # never stored or logged; dropped with the attempt. Filled by the DFH2
    # side of OFFER/ANSWER (_on_frame, _respond, friend_test; pq_settle).
    pq_half_initiator: bytes | None = field(default=None, repr=False)
    pq_half_responder: bytes | None = field(default=None, repr=False)
    pq_halves_over_dfh2: bool = False
    # Set once a step connected: the helper mixed the psk in AND both halves
    # came over DFH2. What a transfer's label follows (not the friend's badge).
    pq_protected: bool = False
    # Which of the two frames went over DFH2 (filled as they go).
    pq_offer_dfh2: bool = field(default=False, repr=False)
    pq_answer_dfh2: bool = field(default=False, repr=False)

    def pq_settle(self) -> None:
        """Both halves known: protected-capable only if both frames went
        over DFH2 (PQ-HYBRID 4, step 5)."""
        self.pq_halves_over_dfh2 = (self.pq_half_initiator is not None and self.pq_half_responder is not None
                                    and self.pq_offer_dfh2 and self.pq_answer_dfh2)

    def cancel(self, reason: dw.Reason) -> None:
        if self.cancelled is None:
            self.cancelled = reason
            try:
                self.inbox.put_nowait(dw.Frame(dw.Type.CANCEL, self.attempt.attempt_id, dw.Cancel(reason, 0)))
            except asyncio.QueueFull:
                pass

    async def next(self, timeout: float, *types: dw.Type) -> dw.Frame:
        """The next frame of one of ``types`` (or a CANCEL), else
        BadTransition; TimeoutError when none comes in time."""
        frame = await asyncio.wait_for(self.inbox.get(), timeout)
        if frame.type is dw.Type.CANCEL or frame.type in types:
            return frame
        raise dr.BadTransition(f"{frame.type.name} wasn't expected")


def attempt_pq_fields(live: _Live) -> dict[str, str]:
    """The ``psk`` field of the helper's ``attempt`` order (PQ-HYBRID.md 4):
    ``{"psk": hex}`` when both pq_halfs are known, else ``{}`` (the helper
    then runs the classical stream and reports ``pq: false``). Both sides
    derive the same psk: the initiator's half always goes first."""
    i, r = live.pq_half_initiator, live.pq_half_responder
    if i is None or r is None:
        return {}
    return {"psk": dw.direct_pq_psk(live.attempt.attempt_id, i, r).hex()}


def _mark_pq(live: _Live, out: dict[str, Any]) -> None:
    """After a step connected: protected only if the helper mixed the psk in
    and both halves came over DFH2 (PQ-HYBRID.md 4, step 5)."""
    live.pq_protected = out.get("pq") is True and live.pq_halves_over_dfh2


async def _local_gate(f: FriendInfo, house: dr.Settings) -> dw.Reason | None:
    return dr.local_gate(policy=_policy(), mac=is_mac(), house=house, friend_enabled=f.enabled,
                         consent=f.consent, helper_up=helper() is not None)


def _cand_dicts(cands: tuple[dw.Candidate, ...] | list[dw.Candidate]) -> list[dict[str, Any]]:
    return [{"family": c.family, "kind": dw.Kind(c.kind).name.lower(), "port": c.port, "address": c.address}
            for c in cands]


def on_event(event: dict) -> None:
    """A ``direct`` or ``direct_unknown`` event from the listener."""
    try:
        house = bytes.fromhex(str(event.get("house", "")))
    except ValueError:
        return
    if len(house) != 32:
        return
    if event.get("event") == "direct_unknown":
        try:
            attempt_id = bytes.fromhex(str(event.get("attempt", "")))
        except ValueError:
            return
        if len(attempt_id) == 16 and attempt_id != dw.STATUS_ATTEMPT:
            _spawn(_answer_version(house, attempt_id), "fh-direct-version")
        return
    try:
        frame = dw.parse(bytes.fromhex(str(event.get("body", ""))))
    except (ValueError, dw.DirectBad):
        log.warning("fast transfer: a frame failed its second check and was dropped")
        return
    _spawn(_on_frame(house, frame, over_dfh2=event.get("hybrid") == "1"), "fh-direct-frame")


async def _answer_version(house: bytes, attempt_id: bytes) -> None:
    f = await friend(house=house)
    if f is None:
        return
    sig = _Signal(f)
    try:
        await sig.open()
        await sig.send(dw.cancel(attempt_id, dw.Cancel(dw.Reason.VERSION, 0)))
    except Exception:  # noqa: BLE001
        pass
    finally:
        await sig.close()


async def _on_frame(house: bytes, frame: dw.Frame, *, over_dfh2: bool = False) -> None:
    f = await friend(house=house)
    if f is None:
        return  # not a current friend (any more): nothing
    if frame.type is dw.Type.STATUS:
        assert isinstance(frame.msg, dw.Status)
        await _record_peer_status(f, frame.msg)
        return
    if frame.type is dw.Type.OFFER:
        if frame.attempt_id in _LIVE:
            return  # the same attempt twice: the first one stands
        await _respond(f, frame, over_dfh2=over_dfh2)
        return
    live = _LIVE.get(frame.attempt_id)
    if live is None or live.friend.id != f.id:
        return  # not ours, or another friend's attempt id: ignored
    if frame.type is dw.Type.ANSWER and live.attempt.initiator and live.pq_half_responder is None:
        ans = frame.msg
        if isinstance(ans, dw.Answer) and ans.accept and ans.pq_half is not None:
            live.pq_half_responder = ans.pq_half
            live.pq_answer_dfh2 = over_dfh2
            live.pq_settle()
    try:
        live.inbox.put_nowait(frame)
    except asyncio.QueueFull:
        live.cancel(dw.Reason.CANCELLED)


# ─── the responder ────────────────────────────────────────────────────────


async def _refuse(f: FriendInfo, attempt_id: bytes, reason: dw.Reason, retry: int = 0) -> None:
    sig = _Signal(f)
    try:
        await sig.open()
        await sig.send(dw.answer(attempt_id, dw.Answer(False, reason, retry)))
        await sig.sess.ping(timeout=45.0)
    except Exception as e:  # noqa: BLE001
        log.info("fast transfer: a refusal couldn't be sent (%s)", type(e).__name__)
    finally:
        await sig.close()


async def _respond(f: FriendInfo, frame: dw.Frame, *, over_dfh2: bool = False) -> None:
    offer = frame.msg
    assert isinstance(offer, dw.Offer)
    house = await load_settings()
    reason = await _local_gate(f, house)
    retry = 0
    photos = offer.purpose in (dw.Purpose.PHOTOS, dw.Purpose.FILES)
    if reason is None and photos:
        # Photos (P2) and files (P3): only while a share of that kind from
        # this friend is accepted here and within today's limits
        # (share_transfer.expects).
        from domovoi.friend_houses import share_transfer

        reason = await share_transfer.expects(
            f.id, "files" if offer.purpose is dw.Purpose.FILES else "photos")
    elif reason is None and offer.purpose is not dw.Purpose.TEST:
        reason = dw.Reason.VERSION  # calls come with P4
    if reason is None and not photos:
        used = await usage_today(f.id)
        reason = dr.daily_reason(size=dr.TEST_BYTES, friend_in_today=used["friend_in"],
                                 house_in_today=used["house_in"], house=house) or \
            dr.daily_out_reason(size=dr.TEST_BYTES, house_out_today=used["house_out"], house=house)
    if reason is None:
        reason, retry = RATES.check(f.id)
    if reason is not None:
        log.info("fast transfer: refused a friend's attempt (%s)", dw.REASON_CODES[reason])
        await _refuse(f, frame.attempt_id, reason, retry)
        return
    a = dr.Attempt(frame.attempt_id, f.id, initiator=False, purpose=offer.purpose)
    if RATES.start(f.id, a.attempt_id) is not None:
        await _refuse(f, frame.attempt_id, dw.Reason.BUSY, 30)
        return
    live = _Live(a, f)
    _LIVE[a.attempt_id] = live
    # PQ-HYBRID 4: the initiator's half from its OFFER, ours for the ANSWER.
    live.pq_half_initiator = offer.pq_half
    live.pq_offer_dfh2 = over_dfh2
    live.pq_half_responder = secrets.token_bytes(dw.PQ_HALF_SIZE)
    await _record_start(a, f)
    report: dict[str, Any] = {}
    result = {"outcome": "failed", "step": None, "reason": None, "kind": None, "in": 0, "out": 0}
    try:
        h = helper()
        if h is None:
            raise HelperDown()
        prep = await h.call("prepare", attempt=a.attempt_id.hex())
        report = await probe(house, map_router=True)
        mine = candidates(report, house)
        live.signal = _Signal(f)
        await live.signal.open()
        steps = (dw.STEPS_PUNCH if house.punch else 0) | dw.STEPS_DIAL
        await _still_allowed(live)
        await live.signal.send(dw.answer(a.attempt_id, dw.Answer(
            True, None, 0, bytes.fromhex(prep["public_key"]), bytes.fromhex(prep["token"]), steps, tuple(mine),
            live.pq_half_responder)))
        live.pq_answer_dfh2 = bool(getattr(live.signal.sess, "hybrid", False))
        live.pq_settle()
        a.move("send_answer_ok")
        while not a.done:
            got = await live.next(GO_WAIT_SEC, dw.Type.GO, dw.Type.RESULT)
            if got.type is dw.Type.CANCEL:
                assert isinstance(got.msg, dw.Cancel)
                a.fail(dw.Reason.CANCELLED if got.msg.reason is dw.Reason.CANCELLED else got.msg.reason)
                break
            if got.type is dw.Type.RESULT:
                continue  # the initiator's view of a step this side already knows
            go = got.msg
            assert isinstance(go, dw.Go)
            a.move("recv_go")
            step = _STEP_NAMES[go.step]
            if step == "punch" and not house.punch:
                a.move("step_failed")
                a.steps.append((step, "off"))
                continue
            out = await h.call("attempt", timeout=STEP_SEC, attempt=a.attempt_id.hex(), initiator=False,
                               remote_key=offer.key.hex(), remote_token=offer.token.hex(),
                               remote=_cand_dicts(offer.candidates), step=step, delay_ms=go.delay_ms,
                               **attempt_pq_fields(live))
            if out.get("ok"):
                _mark_pq(live, out)
                a.move("step_ok")
                a.steps.append((step, "ok"))
                result.update(step=step, kind=str(out.get("remote_kind") or "")[:16] or None)
                if live.cancelled is not None:
                    # Switched off or removed after the link connected: no
                    # long helper call for an attempt already told to stop.
                    a.fail(live.cancelled)
                    continue
                if photos:
                    from domovoi.friend_houses import share_transfer

                    result["usage_counted"] = True
                    got = await share_transfer.receive(h, live)
                    result.update(outcome="connected", **{"in": int(got.get("bytes") or 0), "out": 0})
                    a.move("finish")
                    continue
                tested = await h.call("test-transfer", timeout=TEST_TRANSFER_SEC, attempt=a.attempt_id.hex(),
                                      bytes=dr.TEST_BYTES)
                if tested.get("ev") == "tested":
                    result.update(outcome="connected", **{"in": int(tested.get("received") or 0),
                                                          "out": int(tested.get("sent") or 0)})
                    a.move("finish")
                else:
                    a.fail(dw.reason_from_code(str(tested.get("reason"))) or dw.Reason.NO_PACKETS)
            else:
                a.move("step_failed")
                a.steps.append((step, str(out.get("reason") or "no_packets")))
    except _Stop:
        pass  # consent or the friend switch changed while this was set up (R8M-DIRECT-4)
    except (HelperDown, KeyError, ValueError):
        a.fail(dw.Reason.HELPER_DOWN)
    except asyncio.TimeoutError:
        a.fail(dw.Reason.NO_PACKETS)
    except dr.BadTransition as e:
        log.info("fast transfer: an attempt ended out of order (%s)", e)
        a.fail(dw.Reason.CANCELLED)
    except Exception as e:  # noqa: BLE001 — never a crashed responder
        log.info("fast transfer: an attempt failed (%s)", type(e).__name__)
        a.fail(dw.Reason.NO_PACKETS)
    finally:
        await _end(live, report, result)


_STEP_NAMES = {dw.Step.DIAL: "dial", dw.Step.PUNCH: "punch", dw.Step.DIAL_BACK: "dial_back"}
_STEP_CODES = {v: k for k, v in _STEP_NAMES.items()}


async def _end(live: _Live, report: dict[str, Any], result: dict[str, Any]) -> None:
    a = live.attempt
    if live.cancelled is not None and not a.done:
        a.fail(live.cancelled)
    h = helper()
    if h is not None:
        try:
            await h.call("cancel", timeout=10.0, attempt=a.attempt_id.hex())
        except HelperDown:
            pass
    if report.get("_mapped"):
        await release_mapping()
    if live.signal is not None:
        await live.signal.close()
    _LIVE.pop(a.attempt_id, None)
    RATES.end(a.friend_id, a.attempt_id)
    outcome = result["outcome"]
    reason = None
    if outcome != "connected":
        reason = dw.REASON_CODES.get(a.reason or dw.Reason.NO_PACKETS)
        outcome = "cancelled" if a.phase is dr.Phase.CANCELLED else "failed"
    try:
        # A share counts its bytes itself as they move (share_transfer), so
        # what moved before a cancel or a crash counts too (Testing r17).
        await _record_end(a, outcome=outcome, step=result["step"], reason=reason, remote_kind=result["kind"],
                          bytes_in=result["in"], bytes_out=result["out"], labels=_labels(report),
                          count_usage=not result.get("usage_counted"))
    except Exception as e:  # noqa: BLE001
        log.warning("fast transfer: an attempt couldn't be recorded (%s)", type(e).__name__)


# ─── Test ─────────────────────────────────────────────────────────────────


def _check(cid: str, ok: bool | None, text_: str) -> dict[str, Any]:
    return {"id": cid, "ok": ok, "text": text_}


async def self_test() -> dict[str, Any]:
    """Test without a friend (TRANSPORT.md 9, 1-6). Addresses appear in the
    answer (shown live on the screen) and nowhere else."""
    house = await load_settings()
    checks: list[dict[str, Any]] = []
    gate = dr.local_gate(policy=_policy(), mac=is_mac(), house=house, friend_enabled=True,
                         consent=True, helper_up=True)
    if gate is not None:
        return {"ok": False, "checks": [_check("ready", False, dw.sentence(gate, house="this house"))],
                "addresses": None}
    h = helper()
    if h is None:
        return {"ok": False, "checks": [_check("helper", False, dw.sentence(dw.Reason.HELPER_DOWN))],
                "addresses": None}
    try:
        hello = await h.call("hello")
    except HelperDown:
        return {"ok": False, "checks": [_check("helper", False, dw.sentence(dw.Reason.HELPER_DOWN))],
                "addresses": None}
    same = hello.get("version") == dr.HELPER_VERSION
    checks.append(_check("helper", same, "The fast-transfer part of Domovoi is running." if same else
                         "The fast-transfer part of Domovoi is a different version: restart Domovoi."))
    bound = hello.get("bound") is True
    checks.append(_check("port", bound, f"UDP port {house.port} is open on this computer." if bound else
                         f"UDP port {house.port} is in use by another program. Pick another port below."))
    try:
        report = await probe(house, map_router=True)
    except HelperDown:
        return {"ok": False, "checks": checks + [_check("helper", False, dw.sentence(dw.Reason.HELPER_DOWN))],
                "addresses": None}
    try:
        router = str(report.get("router"))
        if not house.upnp:
            checks.append(_check("router", None, "Asking the router (UPnP) is off."))
        elif router == "none":
            checks.append(_check("router", False, "The router didn't answer UPnP or NAT-PMP. That's fine if "
                                                   "your friend's router does, or the direct punch works."))
        else:
            name = {"natpmp": "NAT-PMP", "igd2": "UPnP (IGDv2)"}.get(router, "UPnP")
            ok = bool(report.get("mapping_ok"))
            if not ok:
                how = ", but it didn't open the port: it refused, or it already sends that port somewhere else."
            elif report.get("mapping_kept"):
                how = ", and it already forwards the port to this computer."
            else:
                how = ", and it opened the port while this test ran."
            checks.append(_check("router", ok, f"The router speaks {name}{how}"))
        stun = report.get("stun") or []
        if house.no_outside_lookups:
            checks.append(_check("lookups", None, "Asking outside servers is off."))
        else:
            answered = [s["name"] for s in stun if s.get("ok")]
            checks.append(_check("lookups", bool(answered), (
                f"{len(answered)} of {len(stun)} outside servers answered." if stun else
                "There are no outside servers on the list.")))
        nat = str(report.get("nat") or "unknown")
        label = {"open": "This house has a public address: no router in the way.",
                 "keeps_port": "The router keeps the port: direct connections usually work.",
                 "one_mapping": "The router keeps one mapping per port: direct connections usually work.",
                 "changes_port": "The router changes the port for each destination: direct connections "
                                 "are hard without UPnP or a port forward on either house."}.get(nat)
        if label:
            checks.append(_check("nat", nat != "changes_port", label))
        extra = dr.nat_sentence(nat=nat, carrier_nat=bool(report.get("carrier_nat")),
                                two_routers=bool(report.get("two_routers")),
                                lookups_off=house.no_outside_lookups)
        if extra:
            checks.append(_check("network", False, extra))
        v6 = report.get("ipv6") or []
        checks.append(_check("ipv6", bool(v6), "This house has an IPv6 address." if v6 else
                             "This house has no IPv6 address. That's fine."))
        checks.append(_check("outside", None, "To check that your port forward works from outside, test with a "
                                              "friend's house."))
        if os.environ.get("WSL_DISTRO_NAME") or _host_kind() == "wsl":
            checks.append(_check("firewall", None, "On Windows, Domovoi can't check the firewall from here. "
                                                   "Testing with a friend's house shows whether anything gets in."))
        addresses = {"lan": list(report.get("lan") or []), "ipv6": list(v6),
                     "router_external": report.get("external"),
                     "outside_saw": (report.get("mapped") or {}).get("address") if isinstance(report.get("mapped"), dict) else None,
                     "port": house.port}
        ok = all(c["ok"] is not False for c in checks if c["id"] in ("helper", "port"))
        return {"ok": ok, "checks": checks, "addresses": addresses}
    finally:
        if report.get("_mapped"):
            await release_mapping()


def _host_kind() -> str:
    try:
        from domovoi.host_kind import host_kind

        return host_kind()
    except Exception:  # noqa: BLE001
        return "linux"


async def _connect_out(f: FriendInfo, house: dr.Settings, a: dr.Attempt, live: _Live, purpose: dw.Purpose,
                       size: int, report: dict[str, Any], result: dict[str, Any],
                       steps_report: list[dict[str, Any]] | None) -> Any:
    """The initiator's side of an attempt, shared by Test with a friend
    and a share's transfer (P2): prepare, probe (``report`` is filled in
    place, so the router mapping is released whatever happens), OFFER,
    the ANSWER, then every step in order until one connects. Returns the
    helper; raises :class:`_Stop` (with ``a`` failed) when nothing
    connected or the friend said no. ``steps_report`` (Test) gets each
    step's sentence."""
    name = f.name
    h = helper()
    if h is None:
        raise HelperDown()
    prep = await h.call("prepare", attempt=a.attempt_id.hex())
    report.update(await probe(house, map_router=True))
    mine = candidates(report, house)
    live.signal = _Signal(f)
    await live.signal.open()
    steps = (dw.STEPS_PUNCH if house.punch else 0) | dw.STEPS_DIAL
    live.pq_half_initiator = secrets.token_bytes(dw.PQ_HALF_SIZE)  # PQ-HYBRID 4
    live.pq_offer_dfh2 = bool(getattr(live.signal.sess, "hybrid", False))
    await _still_allowed(live)
    await live.signal.send(dw.offer(a.attempt_id, dw.Offer(
        purpose, max(0, int(size)), bytes.fromhex(prep["public_key"]), bytes.fromhex(prep["token"]),
        steps, tuple(mine), live.pq_half_initiator)))
    a.move("send_offer")
    got = await live.next(ANSWER_WAIT_SEC, dw.Type.ANSWER)
    if got.type is dw.Type.CANCEL:
        assert isinstance(got.msg, dw.Cancel)
        a.fail(got.msg.reason)
        raise _Stop()
    ans = got.msg
    assert isinstance(ans, dw.Answer)
    if not ans.accept:
        a.move("recv_answer_no")
        a.fail(ans.reason or dw.Reason.DECLINED)
        raise _Stop()
    a.move("recv_answer_ok")
    rtt = await live.signal.rtt()
    result["tor_rtt"] = rtt  # Test shows it beside the speed
    order = dr.step_order(mine={dw.Kind(c.kind).name.lower() for c in mine},
                          theirs={dw.Kind(c.kind).name.lower() for c in ans.candidates},
                          punch_here=house.punch, punch_there=bool(ans.steps & dw.STEPS_PUNCH))
    for step in order:
        a.move("send_go")
        await live.signal.send(dw.go(a.attempt_id, dw.Go(_STEP_CODES[step], 0)))
        delay = int(min(rtt / 2, 5.0) * 1000) if step == "punch" else 0
        out = await h.call("attempt", timeout=STEP_SEC, attempt=a.attempt_id.hex(), initiator=True,
                           remote_key=ans.key.hex(), remote_token=ans.token.hex(),
                           remote=_cand_dicts(ans.candidates), step=step, delay_ms=delay,
                           **attempt_pq_fields(live))
        if out.get("ok"):
            _mark_pq(live, out)
            kind = str(out.get("remote_kind") or "")[:16]
            a.move("step_ok")
            a.steps.append((step, "ok"))
            if steps_report is not None:
                steps_report.append({"step": step, "ok": True,
                                     "text": dr.connected_sentence(step, kind, friend=name)})
            await live.signal.send(dw.result(a.attempt_id, dw.Result(True, _STEP_CODES[step], None, 0,
                                                                     int(_kind_code(kind)))))
            result.update(step=step, kind=kind or None)
            break
        why = dw.reason_from_code(str(out.get("reason"))) or dw.Reason.NO_PACKETS
        a.move("step_failed")
        a.steps.append((step, dw.REASON_CODES[why]))
        if steps_report is not None:
            steps_report.append({"step": step, "ok": False, "text": _step_failed(step, why, name)})
        await live.signal.send(dw.result(a.attempt_id, dw.Result(False, None, why, 0, 0)))
    if a.phase is not dr.Phase.CONNECTED:
        a.move("give_up")
        a.fail(give_up_reason(f.peer_status, report))
        raise _Stop()
    return h


async def friend_test(friend_id: str) -> dict[str, Any]:
    """Test with a friend (TRANSPORT.md 9, 7-9): a full attempt with
    purpose ``test``, every step in order until one works, then 4 MB each
    way with the speed and the round trip."""
    f = await friend(friend_id=friend_id)
    if f is None:
        raise dr.DirectError("There's no such friend.")
    house = await load_settings()
    name = f.name

    def stop(reason: dw.Reason, steps: list | None = None) -> dict[str, Any]:
        return {"ok": False, "reason": dw.REASON_CODES[reason],
                "text": dw.sentence(reason, friend=name, house="this house"), "steps": steps or []}

    reason = await _local_gate(f, house)
    if reason is not None:
        return stop(reason)
    reason = dr.peer_gate(f.peer_proto, f.peer_status)
    if reason is not None:
        if reason is dw.Reason.VERSION and f.peer_proto is None:
            _spawn(say_caps(f), "fh-direct-caps")  # ask; their answer fills "Their house"
            return {"ok": False, "reason": "version", "steps": [],
                    "text": f"{name}'s house hasn't said yet whether it can do fast transfer. Try again in a minute."}
        return stop(reason)
    used = await usage_today(f.id)
    reason = dr.daily_out_reason(size=dr.TEST_BYTES, house_out_today=used["house_out"], house=house) or \
        dr.daily_reason(size=dr.TEST_BYTES, friend_in_today=used["friend_in"], house_in_today=used["house_in"],
                        house=house)
    if reason is not None:
        return stop(reason)
    a = dr.Attempt(secrets.token_bytes(16), f.id, initiator=True, purpose=dw.Purpose.TEST)
    reason = RATES.start(f.id, a.attempt_id)
    if reason is not None:
        return stop(reason)
    live = _Live(a, f)
    _LIVE[a.attempt_id] = live
    await _record_start(a, f)
    report: dict[str, Any] = {}
    result = {"outcome": "failed", "step": None, "reason": None, "kind": None, "in": 0, "out": 0}
    steps_report: list[dict[str, Any]] = []
    speed: dict[str, Any] | None = None
    try:
        h = await _connect_out(f, house, a, live, dw.Purpose.TEST, dr.TEST_BYTES, report, result,
                               steps_report)
        _stop_if_cancelled(live)
        tested = await h.call("test-transfer", timeout=TEST_TRANSFER_SEC, attempt=a.attempt_id.hex(),
                              bytes=dr.TEST_BYTES)
        if tested.get("ev") != "tested":
            a.fail(dw.reason_from_code(str(tested.get("reason"))) or dw.Reason.NO_PACKETS)
            raise _Stop()
        ms = max(1, int(tested.get("ms") or 1))
        speed = {"bytes_each_way": dr.TEST_BYTES, "ms": ms,
                 "mbit": round(2 * dr.TEST_BYTES * 8 / ms / 1000, 1),
                 "rtt_ms": tested.get("rtt_ms"), "tor_rtt_ms": int(float(result.get("tor_rtt") or 0) * 1000)}
        result.update(outcome="connected", **{"in": dr.TEST_BYTES, "out": dr.TEST_BYTES})
        a.move("finish")
    except _Stop:
        pass
    except (HelperDown, KeyError, ValueError):
        a.fail(dw.Reason.HELPER_DOWN)
    except asyncio.TimeoutError:
        a.fail(dw.Reason.NO_PACKETS)
    except dr.BadTransition:
        a.fail(dw.Reason.CANCELLED)
    except Exception as e:  # noqa: BLE001 — the person sees a plain failure, the log a type
        log.info("fast transfer: a test with a friend failed (%s)", type(e).__name__)
        a.fail(dw.Reason.NO_PACKETS)
    finally:
        if live.signal is not None and result["outcome"] != "connected":
            try:
                await live.signal.send(dw.cancel(a.attempt_id, dw.Cancel(a.reason or dw.Reason.CANCELLED, 0)))
            except Exception:  # noqa: BLE001
                pass
        await _end(live, report, result)
    if result["outcome"] == "connected":
        return {"ok": True, "text": steps_report[-1]["text"] if steps_report else "Connected.",
                "steps": steps_report, "speed": speed, "pq_protected": live.pq_protected}
    r = a.reason or dw.Reason.NO_PACKETS
    out = stop(r, steps_report)
    hint = dr.nat_sentence(nat=str(report.get("nat") or "unknown"), carrier_nat=bool(report.get("carrier_nat")),
                           two_routers=bool(report.get("two_routers")), lookups_off=house.no_outside_lookups)
    if hint:
        out["hint"] = hint
    return out


class _Stop(Exception):
    pass


def _stop_if_cancelled(live: _Live) -> None:
    """Checked right before a long helper call: a switch-off or a removal
    that landed after the link connected has already told the helper to
    cancel, so the call is never made (R8-FHDIRECT-PY-1)."""
    if live.cancelled is not None:
        if not live.attempt.done:
            live.attempt.fail(live.cancelled)
        raise _Stop()


async def _still_allowed(live: _Live) -> None:
    """Checked right before a frame that carries this house's addresses (an
    OFFER or an accepting ANSWER) leaves: consent or the friend's switch
    taken back while the attempt was being set up (the probe, the router, a
    Tor session can take a minute and a half) stops it here, and so does
    the friend being gone or the house's own gate having changed
    (R8M-DIRECT-4). Raises :class:`_Stop` with the attempt failed."""
    _stop_if_cancelled(live)
    f = await friend(friend_id=live.friend.id)
    reason = dw.Reason.OFF_FOR_FRIEND if f is None else await _local_gate(f, await load_settings())
    if reason is not None:
        live.cancel(reason)
    _stop_if_cancelled(live)


async def run_initiator(f: FriendInfo, purpose: dw.Purpose, size: int, work) -> dict[str, Any]:
    """An attempt this house starts for a share (P2): every step in order
    until one connects (as Test with a friend), then ``work(h, live)``,
    which returns ``{"in": bytes, "out": bytes}``. Returns ``{"ok": True}``
    or ``{"ok": False, "reason": code}``; never raises for the network."""
    house = await load_settings()
    reason = await _local_gate(f, house) or dr.peer_gate(f.peer_proto, trusted_status(f))
    if reason is not None:
        return {"ok": False, "reason": dw.REASON_CODES[reason]}
    a = dr.Attempt(secrets.token_bytes(16), f.id, initiator=True, purpose=purpose)
    reason = RATES.start(f.id, a.attempt_id)
    if reason is not None:
        return {"ok": False, "reason": dw.REASON_CODES[reason]}
    live = _Live(a, f)
    _LIVE[a.attempt_id] = live
    await _record_start(a, f)
    report: dict[str, Any] = {}
    result = {"outcome": "failed", "step": None, "reason": None, "kind": None, "in": 0, "out": 0}
    try:
        h = await _connect_out(f, house, a, live, purpose, size, report, result, None)
        result["usage_counted"] = purpose is not dw.Purpose.TEST
        _stop_if_cancelled(live)
        moved = await work(h, live)
        result.update(outcome="connected", **{"in": int(moved.get("in") or 0), "out": int(moved.get("out") or 0)})
        a.move("finish")
    except _Stop:
        pass
    except (HelperDown, KeyError, ValueError):
        a.fail(dw.Reason.HELPER_DOWN)
    except asyncio.TimeoutError:
        a.fail(dw.Reason.NO_PACKETS)
    except dr.BadTransition:
        a.fail(dw.Reason.CANCELLED)
    except ShareStopped as e:
        a.fail(e.reason)
    except Exception as e:  # noqa: BLE001 — the share waits and tries again
        log.info("fast transfer: a share's attempt failed (%s)", type(e).__name__)
        a.fail(dw.Reason.NO_PACKETS)
    finally:
        if live.signal is not None and result["outcome"] != "connected":
            try:
                await live.signal.send(dw.cancel(a.attempt_id, dw.Cancel(a.reason or dw.Reason.CANCELLED, 0)))
            except Exception:  # noqa: BLE001
                pass
        await _end(live, report, result)
    if result["outcome"] == "connected":
        return {"ok": True}
    return {"ok": False, "reason": dw.REASON_CODES[a.reason or dw.Reason.NO_PACKETS]}


class ShareStopped(Exception):
    """A share's transfer stopped for a reason a person is told."""

    def __init__(self, reason: dw.Reason) -> None:
        super().__init__(reason.name)
        self.reason = reason


def live_for_friend(friend_id: str) -> Any:
    """The live attempt with a friend, if any (a share's cancel ends it)."""
    for live in _LIVE.values():
        if live.friend.id == friend_id:
            return live
    return None


def _kind_code(kind: str) -> int:
    try:
        return int(dw.Kind[kind.upper()])
    except KeyError:
        return 0


def _step_failed(step: str, why: dw.Reason, friend_name: str) -> str:
    what = {"dial": f"Reaching {friend_name}'s house through its router or port forward",
            "dial_back": f"{friend_name}'s house reaching this house through its router or port forward",
            "punch": "The direct punch"}[step]
    if why is dw.Reason.NO_PACKETS:
        return f"{what} didn't work: nothing got through."
    return f"{what} didn't work: {dw.sentence(why, friend=friend_name)}"


# ─── the page ─────────────────────────────────────────────────────────────


def availability(house: dr.Settings) -> tuple[bool, str | None]:
    """(whether the controls are shown, the sentence when they aren't).
    A house whose Domovoi pins the helper's files, and is a release that
    has them, shows them before it has downloaded them: turning fast
    transfer on downloads them. A build that can't download them (not a
    release's version, or its release answered "not found") says so
    instead of offering a download that can't happen."""
    from domovoi.friend_houses import direct_runtime as drt

    if is_mac():
        return False, dw.sentence(dw.Reason.NOT_AVAILABLE)
    if _native_windows():
        return False, "Fast transfer runs on the server's Linux side."
    if not drt.installed():
        why = drt.why_not_obtainable()
        if why is not None:
            return False, why
    if not _fh_enabled():
        return False, "Turn on Friend Houses first."
    return True, None


async def view() -> dict[str, Any]:
    house = await load_settings()
    available, why = availability(house)
    used = await usage_today()
    out: dict[str, Any] = {
        "available": available,
        "unavailable": why,
        "internet_off": _policy() == "never",
        "settings": house.view(),
        "builtin_stun": [{"host": h, "port": p} for h, p in dr.BUILTIN_STUN],
        "limit_defaults": dict(dr.LIMIT_DEFAULTS),
        "helper": {"running": helper() is not None, "problem": _STATE.get("problem")},
        "this_house": _public_probe(),
        "usage_today": {"in": used["house_in"], "out": used["house_out"]},
        "friends": [],
    }
    for f in await friends():
        st = f.peer_status
        peer = None
        if st is not None:
            peer = {"on": st.has(dw.F_ON_FOR_FRIEND), "consent": st.has(dw.F_CONSENT),
                    "router": st.router.name.lower(), "mapping_works": st.has(dw.F_MAPPING_WORKS),
                    "forward": st.has(dw.F_FORWARD), "ipv6": st.has(dw.F_IPV6),
                    "helper_up": st.has(dw.F_HELPER_UP), "not_available": st.has(dw.F_NOT_AVAILABLE),
                    "carrier_nat": st.has(dw.F_CARRIER_NAT), "two_routers": st.has(dw.F_TWO_ROUTERS),
                    "at": f.peer_status_at.isoformat() if f.peer_status_at else None}
        last = None
        if f.last.get("outcome"):
            if f.last["outcome"] == "connected":
                last_text = dr.connected_sentence(f.last.get("step") or "punch", f.last.get("kind") or "",
                                                  friend=f.name)
            else:
                r = dw.reason_from_code(f.last.get("reason") or "") or dw.Reason.NO_PACKETS
                last_text = dw.sentence(r, friend=f.name, house="this house")
            last = {"outcome": f.last["outcome"], "text": last_text, "at": f.last.get("at")}
        out["friends"].append({
            "id": f.id, "name": f.name, "enabled": f.enabled, "consent": f.consent, "peer": peer,
            "needs_update": f.peer_proto is not None and f.peer_proto < 3,
            "last": last, "live": f.id in RATES.live,
        })
    return out


def _public_probe() -> dict[str, Any] | None:
    p = _STATE.get("last_probe")
    if not p:
        return None
    return {k: p[k] for k in ("router", "mapping_ok", "nat", "carrier_nat", "two_routers", "ipv6", "stun", "at")}
