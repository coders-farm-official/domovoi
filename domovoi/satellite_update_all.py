"""Upgrade every room satellite that is behind the house, one at a time.

The owner, 2026-12-25: after updating the house from Settings → About &
updates, each room satellite had to be upgraded on its own. Now one choice
does both, and the order is fixed: **the house first, then the rooms**.

Each satellite is upgraded by the very function the single-room Upgrade
button uses (``main._request_satellite_upgrade``: the container-guard
freeze, the ``code_sync`` ability, one upgrade per satellite, the signed
manifest on the satellite's side, its own rollback watchdog). This module
only decides *which* and *when*:

* **One at a time**, so the house is never silent in every room at once.
* **Busy ones wait** (a call or drop-in, a kid's room being listened in on,
  someone talking to it, a reply being spoken, chat mode, a wake-word
  recording, speaker tuning, a support session). They are tried once more
  after the others; still busy, they are skipped with the reason.
* **So do ones that aren't connected** at their turn, or weren't when the run
  was made: a blip, or a satellite slow to redial, is no reason to leave it
  out. After the others, one that is still not connected is waited for up to
  :data:`OFFLINE_WAIT_SEC`, then skipped.
* **Two in a row that don't come back** stop the run, so a bad version
  can't go round every room. One that couldn't be asked doesn't count, and
  one that failed last time is tried last and doesn't count, so the same
  broken satellites can't keep the others waiting.
* **Stop** (:meth:`UpdateAll.request_stop`) ends the run before the next
  satellite; the one being upgraded is left to finish.
* **Nothing starts while the house is being changed**: a pull, a channel
  switch, an offline kit, the tray's update, the Windows or Mac part.
* Music the room was playing is started again once it is back.
* **A satellite is never sent a version the house isn't running.** The
  dashboard's pull is refused while one is mid-upgrade
  (:meth:`UpdateAll.house_moving`), the run re-checks the house right before
  each, and the upgrade itself refuses any other version than the run's.
* Back is not the end: it must still be connected on the new version
  :data:`STABLE_SEC` later before it counts.

**After a house update** (``remember``): the dashboard records the choice
between the pull and the restart, bound to the commit just pulled. The NEW
core carries it out at boot (:meth:`UpdateAll.boot`), and only once the
house is running exactly that commit, nothing is restarting, and, where
the update unit does the restart, the unit has said ``ok`` for it (its
health check passed). On a Windows or Mac install it also waits for that
part of the update. A failed or rolled-back update upgrades nothing. The
choice is used once and forgotten after :data:`PENDING_MAX_SEC`.

State lives in ``household_settings`` (key :data:`STATE_KEY`): the run's
progress survives a web restart (this is the core) and a core restart (the
run resumes if it was cut short less than :data:`RESUME_MAX_IDLE_SEC` ago
and the house still runs the same version, else it stops).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from domovoi import satellite_upgrades

log = logging.getLogger(__name__)

STATE_KEY = "satellite_update_all"

#: How far the clock may have stepped back before a saved time is stale:
#: WSL's lags a little after sleep, a bad clock is much further off.
CLOCK_SLACK_SEC = 600
#: A remembered choice older than this is dropped unused.
PENDING_MAX_SEC = 24 * 3600
#: A run cut short is only resumed this soon after its last saved progress,
#: and never once it is this old. Later it is closed as interrupted.
RESUME_MAX_IDLE_SEC = 3600
RUN_MAX_SEC = 6 * 3600
#: git not answering (a busy disk) is asked again this many times.
HICCUP_TRIES = 4
HICCUP_SEC = 5.0
#: Saved progress older than this is no sign of an upgrade under way.
MID_UPGRADE_MAX_SEC = 15 * 60
#: A finished run is shown on the page this long.
SHOW_FINISHED_SEC = 24 * 3600
#: How long a new core waits for the update unit to finish its health check.
HOUSE_WAIT_SEC = 40 * 60
#: How long the satellites that were connected get to reconnect after it.
RECONNECT_WAIT_SEC = 180.0
#: How long busy rooms are waited for before the one retry gives up.
RETRY_WAIT_SEC = 300.0
#: How long the one retry waits for one that isn't connected. A satellite's
#: redial backoff reaches 60 s, and its handshake can take 30 s more.
OFFLINE_WAIT_SEC = 90.0
#: Busy only because a turn just ended or it just connected: seconds.
SETTLE_WAIT_SEC = 30.0
POLL_SEC = 2.0
#: A satellite back on the new code must still be there this much later.
STABLE_SEC = 30.0
#: This many satellites in a row not coming back good stops the run.
MAX_FAILURES_IN_A_ROW = 2
#: This many watchdog rollbacks in one run stop it, in a row or not: the new
#: code itself is the likely cause.
MAX_ROLLBACKS = 2

_SHA_RE = re.compile(r"^[0-9a-f]{4,64}\Z")

_SOFT = frozenset({"connecting", "followup", "settling"})

# Item states.
WAITING, UPGRADING, DONE, FAILED, SKIPPED = "waiting", "upgrading", "done", "failed", "skipped"


class Refused(Exception):
    """Why a run or a remembered choice can't be taken, in words."""


_HELD = {
    "moving": "the house is being updated right now; try again in a few minutes",
    "tray": "the computer is updating Domovoi right now; try again in a few minutes",
    "host_step": ("finish the Windows or Mac part of the update first (or withdraw it on this "
                  "card), then upgrade the satellites"),
    "host_update": ("the satellites are waiting for the Windows or Mac part of the update; finish "
                    "it first"),
}


_FINISH_FIRST = "finish updating the house first (restart it), then upgrade the satellites"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _age(iso: Any) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(str(iso))).total_seconds()
    except (TypeError, ValueError):
        return float("inf")


def _fresh(iso: Any, max_sec: float) -> bool:
    """Whether ``iso`` is at most ``max_sec`` old, and not from a future the
    clock has since stepped back from."""
    return -CLOCK_SLACK_SEC <= _age(iso) <= max_sec


def _clean(sha: str | None) -> str:
    return str(sha or "").removesuffix("-dirty")


# ─── what the house runs ──────────────────────────────────────────────────


async def house_sha(cached: bool = False) -> str | None:
    """The version the house is running, when it is settled: the checkout is
    the code this process booted and no restart or update is under way.
    None otherwise (then no satellite may be upgraded). ``cached``: for the
    page's poll only, never to decide an upgrade."""
    from domovoi import git_version, self_restart

    boot = git_version.boot_sha()
    checkout = await (git_version.cached_current_sha() if cached else git_version.current_sha())
    if "unknown" in (boot, checkout) or _clean(boot) != _clean(checkout):
        return None
    mode = self_restart.restart_mode()
    last = await asyncio.to_thread(git_version.read_last_update) if mode == "update" else None
    if await asyncio.to_thread(self_restart.underway, last, mode):
        return None
    return checkout


async def git_answers() -> bool:
    """Whether git can say which version the house runs, to tell a version
    that changed from a git that didn't answer."""
    from domovoi import git_version

    return "unknown" not in (git_version.boot_sha(), await git_version.current_sha())


async def house_changing() -> bool:
    """Whether a restart or update is under way, or one is pulled and waiting
    for its restart. A git that can't say is not "changing": a house without
    git still upgrades a room."""
    from domovoi import git_version, self_restart

    mode = self_restart.restart_mode()
    last = await asyncio.to_thread(git_version.read_last_update) if mode == "update" else None
    if await asyncio.to_thread(self_restart.underway, last, mode):
        return True
    boot, checkout = git_version.boot_sha(), await git_version.current_sha()
    return "unknown" not in (boot, checkout) and _clean(boot) != _clean(checkout)


async def holdoff() -> str | None:
    """What is changing the house from outside this process: ``"tray"`` (the
    computer's own update), ``"host_step"`` (the Windows or Mac part, asked
    for or running), else None."""
    from domovoi import windows_side

    if await asyncio.to_thread(windows_side.linux_update_running):
        return "tray"
    if (await asyncio.to_thread(windows_side.step_running)
            or await asyncio.to_thread(windows_side.setup_at_work)):
        return "host_step"
    request = await asyncio.to_thread(windows_side.read_request)
    # A claimed one is step_running's: a tray that died holds nothing for ever.
    if request is None or request.get("claimed"):
        return None
    # card_state drops a request with nothing left to do.
    return "host_step" if (await windows_side.card_state()).get("request") else None


async def host_half(since: str) -> str | None:
    """The Windows or Mac part of the update chosen at ``since``: ``"wait"``
    while it is still to come, ``"failed"`` when it didn't finish, None when
    there is none or it is done."""
    from domovoi import windows_side

    if await asyncio.to_thread(windows_side.read_host_side) is None:
        return None
    card = await windows_side.card_state()
    if not card.get("present"):
        return None
    # Setup reports its new version before it has finished bringing the
    # house up, however it was started (the tray's menu leaves no request).
    # And with git not answering, "no release" says nothing: ask again.
    if (card.get("request") or card.get("why_not") == "no_release"
            or await asyncio.to_thread(windows_side.step_running)
            or await asyncio.to_thread(windows_side.setup_at_work)):
        return "wait"
    # Only what happened after the choice: older outcomes are another update's.
    setup = card.get("setup") or {}
    result = card.get("result") or {}
    if setup.get("result") == "failed" and _after(setup.get("at"), since):
        return "failed"
    if (result and result.get("kind") != "linux" and result.get("outcome") not in ("ok", "nothing_new")
            and _after(result.get("at"), since)):
        return "failed"
    return "wait" if card.get("step_needed") else None


def _after(at: Any, since: str) -> bool:
    """Whether ``at`` (to the second) is not before ``since``."""
    try:
        return (datetime.fromisoformat(str(at).replace("Z", "+00:00")).timestamp()
                >= int(datetime.fromisoformat(since).timestamp()))
    except (TypeError, ValueError):
        return False


async def after_update_verdict(target: str) -> str:
    """For a core that just booted: ``"go"`` when the house is healthy on
    ``target`` (a full commit), ``"wait"`` while the update is still being
    applied or checked, ``"failed"`` when it is not going to be, ``"unknown"``
    when git or the update's record can't be read just now."""
    from domovoi import git_version, self_restart

    mode = self_restart.restart_mode()
    last = await asyncio.to_thread(git_version.read_last_update) if mode == "update" else None
    if await asyncio.to_thread(self_restart.underway, last, mode):
        return "wait"
    head = await asyncio.to_thread(git_version._full_sha, "HEAD")
    if head is None:
        return "unknown"
    if head != target:
        return "failed"
    boot, checkout = git_version.boot_sha(), await git_version.current_sha()
    if "unknown" in (boot, checkout):
        return "unknown"
    if _clean(boot) != _clean(checkout):
        return "failed"
    if mode == "update":
        if last is None:
            return "unknown"
        status = (last or {}).get("status")
        if status == "running":
            return "wait"
        if status != "ok" or last.get("to_sha") != target:
            return "failed"
    return "go"


async def pulled_target() -> str:
    """The full commit a restart would start, when it is newer code than
    what runs now; :class:`Refused` otherwise."""
    from domovoi import git_version

    boot = git_version.boot_sha()
    checkout = await git_version.current_sha()
    head = await asyncio.to_thread(git_version._full_sha, "HEAD")
    if head is None or "unknown" in (boot, checkout) or _clean(boot) == _clean(checkout):
        raise Refused("there is no downloaded update waiting for a restart")
    return head


def _is_newer(satellite_sha: str, server_sha: str) -> bool:
    """The satellite runs code that contains the house's and more (the house
    went back to an older version): upgrading it would downgrade it."""
    if _clean(satellite_sha) == _clean(server_sha):     # one side "-dirty"
        return False
    from domovoi import git_version

    # The satellite's word for its version goes to git only as a commit id.
    if not _SHA_RE.match(_clean(satellite_sha)):
        return False
    return git_version._ancestor(_clean(server_sha), _clean(satellite_sha))


def _update_failed_since(at: str) -> bool:
    """Whether the update unit has finished a run since ``at`` that did not
    apply (refused, aborted, failed, rolled back). Blocking."""
    from domovoi import git_version, self_restart

    if self_restart.restart_mode() != "update":
        return False
    last = git_version.read_last_update()
    started = self_restart._result_started(last)
    try:
        asked = datetime.fromisoformat(at).timestamp()
    except (TypeError, ValueError):
        return False
    return (started is not None and started >= int(asked)
            and (last or {}).get("status") not in ("ok", "running"))


# ─── storage ──────────────────────────────────────────────────────────────


async def _db_load() -> Any:
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        row = (await s.execute(text("SELECT value FROM household_settings WHERE key = :k"),
                               {"k": STATE_KEY})).first()
    value = row[0] if row is not None else None
    return json.loads(value) if isinstance(value, str) else value


async def _db_save(value: dict[str, Any]) -> None:
    from sqlalchemy import text

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        await s.execute(text(
            "INSERT INTO household_settings (key, value, updated_at) VALUES (:k, CAST(:v AS jsonb), now()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"
        ), {"k": STATE_KEY, "v": json.dumps(value)})


async def _db_satellites() -> list[dict[str, Any]]:
    """Every satellite the house can upgrade in principle (not a phone),
    with whether it was ever heard from."""
    from sqlalchemy import text

    from domovoi.db.session import session_scope
    from domovoi.room_health import PHONE_BOARDS

    async with session_scope() as s:
        rows = (await s.execute(text(
            "SELECT s.satellite_id, s.room_id, s.name, s.board, r.name AS room_name, "
            "(p.last_seen_at IS NOT NULL OR m.last_connected_at IS NOT NULL) AS seen "
            "FROM satellites s "
            "LEFT JOIN rooms r ON r.room_id = s.room_id "
            "LEFT JOIN satellite_pairings p ON p.satellite_id = s.satellite_id "
            "LEFT JOIN mpd_rooms m ON m.room_id = s.satellite_id "
            "ORDER BY r.name, s.satellite_id"
        ))).mappings().all()
    return [dict(r) for r in rows if r["board"] not in PHONE_BOARDS]


async def mid_upgrade_elsewhere() -> bool:
    """For a process that isn't the core (the tray's update): whether the
    saved run says a satellite is being upgraded now. False when it can't
    tell: an update is never held by a database that doesn't answer."""
    try:
        run = _sound(await asyncio.wait_for(_db_load(), 10)).get("run") or {}
    except Exception as e:  # noqa: BLE001
        log.warning("update all: can't tell whether a satellite is being upgraded: %s", e)
        return False
    # A time ahead of the clock (it stepped back) still holds, up to a day.
    return (run.get("state") == "running"
            and -PENDING_MAX_SEC <= _age(run.get("updated_at")) <= MID_UPGRADE_MAX_SEC
            and any(i.get("state") == UPGRADING for i in run["items"]))


# ─── the manager ──────────────────────────────────────────────────────────


class UpdateAll:
    def __init__(
        self,
        app: Any,
        *,
        upgrade: Callable[..., Awaitable[dict[str, Any]]],
        live: Callable[[str], Any | None],
    ) -> None:
        self.app = app
        self._upgrade = upgrade
        self._live = live
        # Injectable for tests.
        self.house_sha = house_sha
        self.verdict = after_update_verdict
        self.git_answers = git_answers
        self.holdoff = holdoff
        self.house_changing = house_changing
        self.host_half = host_half
        self.hiccup_sec = HICCUP_SEC
        self._host_waiting = False
        self.pulled_target = pulled_target
        self.update_failed_since = _update_failed_since
        self.stable_sec = STABLE_SEC
        self._moving = 0
        self._watcher: asyncio.Task[None] | None = None
        self._boot_over = False
        self.is_newer = _is_newer
        self.load_rows = _db_satellites
        self.load = _db_load
        self.save = _db_save
        self.poll_sec = POLL_SEC
        self.retry_wait_sec = RETRY_WAIT_SEC
        self.offline_wait_sec = OFFLINE_WAIT_SEC
        self.reconnect_wait_sec = RECONNECT_WAIT_SEC
        self.house_wait_sec = HOUSE_WAIT_SEC
        self.settle_wait_sec = SETTLE_WAIT_SEC
        self._state: dict[str, Any] | None = None
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    # ── state ──────────────────────────────────────────────────────────

    async def _read(self) -> dict[str, Any]:
        if self._state is None:
            value = await self.load()
            if self._state is None:
                self._state = _sound(value)
        return self._state

    async def _write(self) -> None:
        run = (self._state or {}).get("run")
        if run and run.get("state") == "running":
            run["updated_at"] = _now_iso()      # what a resume is judged by
        try:
            await self.save(self._state or {})
        except Exception as e:  # noqa: BLE001 — the run goes on in memory
            log.warning("update all: progress not saved: %s", e)

    def _busy_running(self) -> bool:
        return self._task is not None and not self._task.done()

    @contextlib.asynccontextmanager
    async def house_moving(self):
        """Held while the house's files are being changed (the pull, the
        put-back, a channel switch, an offline kit): refused while a
        satellite is mid-upgrade, and the run
        starts no other meanwhile."""
        run = (self._state or {}).get("run") or {}
        # One room's own Upgrade too, not only a run's.
        table = getattr(self.app.state, "satellite_upgrades", None) or {}
        if ((self._busy_running() and any(i.get("state") == UPGRADING for i in run.get("items", [])))
                or any(satellite_upgrades.running(table, room, time.time()) for room in list(table))):
            raise Refused("a room satellite is being upgraded right now; try again in a few minutes")
        self._moving += 1
        try:
            yield
        finally:
            self._moving -= 1

    async def single_refusal(self) -> str | None:
        """Why one room's own Upgrade can't be sent now, else None: the
        same holds and words as a run's."""
        if self._moving:
            return _HELD["moving"]
        held = await self.holdoff()
        if held:
            return _HELD[held]
        try:
            pending = (await self._read()).get("pending")
        except Exception as e:  # noqa: BLE001 — no choice can be read
            log.warning("upgrade: couldn't read the waiting choice: %s", type(e).__name__)
            pending = None
        # The house first: its Windows or Mac part too, as for a run.
        if (pending and _fresh(pending.get("at"), PENDING_MAX_SEC)
                and await self.host_half(str(pending.get("at"))) is not None):
            return _HELD["host_update"]
        return _FINISH_FIRST if await self.house_changing() else None

    def moving_now(self, since: float) -> bool:
        """Without an await: the house's files are being changed, or a
        restart was accepted after ``since`` (a ``time.monotonic`` taken
        before :meth:`single_refusal`, which covers the earlier ones)."""
        from domovoi import self_restart

        asked = self_restart._REQUEST
        return bool(self._moving) or (asked is not None and asked[0] >= since)

    # ── what the log says ──────────────────────────────────────────────

    def _seen(self, sid: str) -> str:
        """What the lookup sees of this satellite now, for the log."""
        state = self.app.state
        synced = getattr(state, "satellite_synced_sha", None) or {}
        closed = (getattr(state, "satellite_last_close", None) or {}).get(sid)
        last = (f"{closed.get('at')} code={closed.get('code')} ({closed.get('label')})"
                if isinstance(closed, dict) else "none since the house started")
        return (f"{'connected' if self._live(sid) is not None else 'not connected'}, "
                f"version={synced.get(sid)}, last close: {last}")

    def note_link(self, sid: str, what: str) -> None:
        """A satellite connected or disconnected (domovoi/streaming.py).
        Logged while a run that lists it is going. Never raises."""
        try:
            run = (self._state or {}).get("run") or {}
            if run.get("state") != "running":
                return
            item = next((i for i in run.get("items", []) if i.get("satellite_id") == sid), None)
            if item is not None:
                log.info("update all: run %s: %s %s (its turn: %s %s)", run.get("id"), sid,
                         what, item.get("state"), item.get("reason") or "")
        except Exception as e:  # noqa: BLE001 — a log line never ends a session
            log.debug("update all: link change not logged: %s", type(e).__name__)

    def _log_start(self, run: dict[str, Any], how: str) -> None:
        items = run["items"]

        def ids(*reasons: str | None) -> str:
            return ",".join(i["satellite_id"] for i in items
                            if i["state"] in (WAITING, SKIPPED) and i.get("reason") in reasons) or "-"

        log.info("update all: run %s %s (%s, house %s): behind=%s not connected=%s newer=%s",
                 run.get("id"), how, run.get("source"), run.get("sha"), ids(None),
                 ids("offline"), ids("newer"))
        for item in items:
            if item.get("reason") == "offline":
                log.info("update all: run %s: %s: %s", run.get("id"), item["satellite_id"],
                         self._seen(item["satellite_id"]))

    # ── what needs doing ───────────────────────────────────────────────

    async def plan(self, server_sha: str | None) -> dict[str, list[dict[str, Any]]]:
        """``behind`` / ``newer`` / ``offline`` / ``updatable`` satellites.
        With no ``server_sha`` (the house isn't settled) nothing is behind."""
        synced = getattr(self.app.state, "satellite_synced_sha", None) or {}
        out: dict[str, list[dict[str, Any]]] = {
            "behind": [], "newer": [], "offline": [], "updatable": []}
        for row in await self.load_rows():
            sid = row["satellite_id"]
            item = {"satellite_id": sid, "name": row.get("name"),
                    "room_name": row.get("room_name")}
            sess = self._live(sid)
            if sess is None:
                if row.get("seen"):
                    out["offline"].append(item)
                    out["updatable"].append(item)
                continue
            if not sess.abilities.allows("code_sync"):
                continue
            out["updatable"].append(item)
            have = synced.get(sid)
            # The dashboard's own "needs upgrade" (room_health.py).
            if not (have and server_sha and server_sha != "unknown" and have != server_sha):
                continue
            newer = await asyncio.to_thread(self.is_newer, have, server_sha)
            out["newer" if newer else "behind"].append(item)
        return out

    async def status(self) -> dict[str, Any]:
        sha = await self.house_sha(cached=True)
        state = await self._read()
        run = state.get("run")
        # Start-up is over and nothing carries it: it is closed for good, so
        # neither the page nor a later restart takes it for running.
        if run and run.get("state") == "running" and self._boot_over and not self._busy_running():
            async with self._lock:
                run = state.get("run")
                if run and run.get("state") == "running" and not self._busy_running():
                    await self._abandon(run, "stopped_by_admin" if run.get("stopping") else "interrupted")
        if run and run.get("state") != "running" and run.get("finished_at") and _age(run.get("finished_at")) > SHOW_FINISHED_SEC:
            run = None
        pending = state.get("pending")
        # The update the choice was made with didn't apply: it goes with it.
        if pending and await asyncio.to_thread(self.update_failed_since, str(pending.get("at"))):
            await self._drop_pending("house_update_failed")
            pending, run = None, (await self._read()).get("run")
        waiting = bool(pending) and self._host_waiting
        hold = "moving" if self._moving else await self.holdoff()
        return {
            "hold": hold or ("host_update" if waiting else None),
            "house_ready": sha is not None,
            **await self.plan(sha),
            "pending": bool(pending) and _fresh(pending.get("at"), PENDING_MAX_SEC),
            "run": run,
        }

    # ── the remembered choice ──────────────────────────────────────────

    async def remember(self, enabled: bool) -> bool:
        """Record (or withdraw) "upgrade the rooms after this update". The
        target is the server's own checkout, never anything a caller sends."""
        async with self._lock:
            state = await self._read()
            if not enabled:
                old = state.pop("pending", None)
                try:
                    await self.save(state)   # not saved is not withdrawn: raise
                except Exception:
                    if old is not None:
                        state["pending"] = old      # and the page still says so
                    raise
                return False
            target = await self.pulled_target()
            synced = getattr(self.app.state, "satellite_synced_sha", None) or {}
            connected = [r["satellite_id"] for r in await self.load_rows()
                         if r["satellite_id"] in synced or self._live(r["satellite_id"]) is not None]
            state["pending"] = {"target": target, "at": _now_iso(), "connected": connected}
            try:
                await self.save(state)   # not saved is not remembered: raise
            except Exception:
                state.pop("pending", None)
                raise
            if self._watcher is None or self._watcher.done():
                self._watcher = asyncio.create_task(self._watch(), name="satellite-update-all-watch")
            return True

    async def _watch(self) -> None:
        """While this core still runs with a choice waiting: an update that
        ends without applying takes the choice with it, page open or not."""
        while True:
            await asyncio.sleep(self.poll_sec * 5)
            pending = (await self._read()).get("pending")
            if not pending:
                return
            if await asyncio.to_thread(self.update_failed_since, str(pending.get("at"))):
                await self._drop_pending("house_update_failed")
                return

    async def boot(self) -> None:
        """At start-up: carry out a remembered choice, or go on with a run a
        restart interrupted."""
        try:
            await self._pick_up()
        finally:
            self._boot_over = True

    async def _pick_up(self) -> None:
        for attempt in range(20):       # the database may still be starting
            try:
                state = await self._read()
                break
            except Exception:  # noqa: BLE001
                if attempt == 19:
                    raise
                await asyncio.sleep(self.poll_sec * 5)
        pending = state.get("pending")
        if pending:
            old = state.get("run")
            if old and old.get("state") == "running":     # cut short by the update
                await self._abandon(old, "house_changed")
            try:
                await self._after_update(pending)
            except Exception:  # noqa: BLE001
                # Nothing would carry the choice on, and the page would
                # go on saying the rooms are next: say it failed.
                log.exception("update all: couldn't carry out the waiting choice")
                if state.get("pending") is pending:
                    await self._drop_pending("error")
            return
        async with self._lock:
            run = state.get("run")
            if not run or run.get("state") != "running" or self._busy_running():
                return
            if run.get("stopping"):
                await self._abandon(run, "stopped_by_admin")
                return
            # Days later is no time to carry on unasked.
            if not (_fresh(run.get("updated_at") or run.get("started_at"), RESUME_MAX_IDLE_SEC)
                    and _fresh(run.get("started_at"), RUN_MAX_SEC)):
                await self._abandon(run, "interrupted")
                return
            self._task = asyncio.current_task()     # a press now is refused
        for item in run["items"]:
            if item["state"] == UPGRADING:
                item.update(state=FAILED, reason="interrupted")
        self._log_start(run, "resumes after a restart")
        # The update unit may still be checking the restart: wait for it.
        give_up = time.monotonic() + self.house_wait_sec
        sha = await self.house_sha()
        while sha is None and time.monotonic() < give_up and not run.get("stopping"):
            await asyncio.sleep(self.poll_sec)
            sha = await self.house_sha()
        if not run.get("stopping"):
            why = await self._check_house(run)
            if why is not None:
                await self._finish(run, why)
                return
            # Not those already away: they have their own wait, at the end.
            await self._wait_connected([i["satellite_id"] for i in run["items"]
                                        if i["state"] == WAITING and i.get("reason") != "offline"], run)
        await self._run(run)

    async def _after_update(self, pending: dict[str, Any]) -> None:
        give_up = time.monotonic() + self.house_wait_sec
        tries = 0
        try:
            while True:
                state = await self._read()
                if state.get("pending") is not pending:
                    return          # withdrawn or replaced
                if not _fresh(pending.get("at"), PENDING_MAX_SEC):
                    if _age(pending.get("at")) < 0:
                        why = "clock_changed"
                    else:
                        why = "host_part_pending" if self._host_waiting else "expired"
                    await self._drop_pending(why)
                    return
                try:
                    verdict = await self.verdict(str(pending.get("target")))
                except Exception as e:  # noqa: BLE001 — a git that timed out
                    log.warning("update all: can't check the house yet: %s", e)
                    verdict = "unknown"
                if verdict == "failed":
                    # Healthy once, while waiting for a Windows or Mac part:
                    # something has changed the house since.
                    await self._drop_pending("house_changed" if self._host_waiting else "house_update_failed")
                    return
                if verdict != "go":
                    if time.monotonic() > give_up:
                        await self._drop_pending(
                            "house_unknown" if verdict == "unknown" else "house_update_failed")
                        return
                    await asyncio.sleep(self.poll_sec)
                    continue
                # Healthy: a later restart or hiccup gets its own wait.
                give_up = time.monotonic() + self.house_wait_sec
                # The house first, all of it: a Windows or Mac part too.
                try:
                    half = await self.host_half(str(pending.get("at")))
                except Exception as e:  # noqa: BLE001
                    log.warning("update all: can't check the Windows or Mac part yet: %s", e)
                    half = "wait"
                if half == "failed":
                    await self._drop_pending("host_part_failed")
                    return
                self._host_waiting = half is not None
                if half is not None or self._moving or await self.holdoff():
                    await asyncio.sleep(self.poll_sec * 5)
                    continue
                await self._wait_connected(list(pending.get("connected") or []))
                async with self._lock:
                    state = await self._read()
                    if state.get("pending") is not pending or self._busy_running():
                        return
                    sha = await self.house_sha()
                    if sha is None:
                        if await self.git_answers():
                            await self._drop_pending("house_changed")
                            return
                        tries += 1
                        if tries >= HICCUP_TRIES:
                            await self._drop_pending("house_unknown")
                            return
                        run = None
                    else:
                        # The choice is used up only once its run exists: a
                        # git that times out here must not lose it.
                        try:
                            run = await self._new_run(sha, "after_update")
                        except Exception as e:  # noqa: BLE001
                            log.warning("update all: couldn't list the satellites yet: %s", e)
                            tries += 1
                            if tries >= HICCUP_TRIES:
                                await self._drop_pending("error")
                                return
                            run = None
                        else:
                            state.pop("pending")          # used once
                            await self._write()
                            if run is None:
                                return
                            self._task = asyncio.current_task()
                if run is None:
                    await asyncio.sleep(self.poll_sec)
                    continue
                break
        finally:
            self._host_waiting = False
        await self._run(run)

    async def _drop_pending(self, why: str) -> None:
        state = await self._read()
        # Used or withdrawn while the house was being looked at: nothing
        # to drop, and nothing to say about it.
        if state.pop("pending", None) is None:
            return
        # A run still going stays on the page, where Stop can reach it.
        if not (self._busy_running() and (state.get("run") or {}).get("state") == "running"):
            state["run"] = {"id": secrets.token_hex(8), "state": "stopped", "stop_reason": why,
                            "items": [], "started_at": _now_iso(), "finished_at": _now_iso(),
                            "source": "after_update", "sha": None}
        await self._write()
        log.warning("update all: rooms not upgraded after the house update (%s)", why)

    async def _wait_connected(self, ids: list[str], run: dict[str, Any] | None = None) -> None:
        give_up = time.monotonic() + self.reconnect_wait_sec
        while time.monotonic() < give_up and not (run or {}).get("stopping") and any(self._live(i) is None for i in ids):
            await asyncio.sleep(self.poll_sec)

    # ── a run ──────────────────────────────────────────────────────────

    async def _new_run(self, sha: str, source: str) -> dict[str, Any] | None:
        """A new run over what is behind now, saved; None with nothing
        behind. Offline ones wait at the end for their one chance; newer
        ones are listed as skipped."""
        plan = await self.plan(sha)
        if not plan["behind"] and not (source == "after_update" and plan["offline"]):
            return None
        state = await self._read()
        known = set(state.get("failed") or ())
        # Those that failed last time go last, so they can't hold up the rest.
        items = [{**i, "state": WAITING, "reason": None,
                  **({"failed_before": True} if i["satellite_id"] in known else {})}
                 for i in sorted(plan["behind"], key=lambda i: i["satellite_id"] in known)]
        items += [{**i, "state": WAITING, "reason": "offline",
                   **({"failed_before": True} if i["satellite_id"] in known else {})}
                  for i in plan["offline"]]
        items += [{**i, "state": SKIPPED, "reason": "newer"} for i in plan["newer"]]
        run = {"id": secrets.token_hex(8), "state": "running", "stop_reason": None,
               "items": items, "started_at": _now_iso(), "finished_at": None,
               "source": source, "sha": sha}
        state["run"] = run
        await self._write()
        self._log_start(run, "starts")
        return run

    async def start(self) -> dict[str, Any]:
        """"Upgrade all satellites" pressed. One run at a time."""
        async with self._lock:
            if self._busy_running():
                raise Refused("the satellites are already being upgraded")
            # A run the last core left, not picked up yet: a new one now
            # would take its place.
            last = (await self._read()).get("run") or {}
            if not self._boot_over and last.get("state") == "running":
                raise Refused("the satellites are already being upgraded")
            held = "moving" if self._moving else await self.holdoff()
            pending = (await self._read()).get("pending")
            if pending and not _fresh(pending.get("at"), PENDING_MAX_SEC):
                # Nothing on the page can withdraw it: it holds nothing.
                (await self._read()).pop("pending", None)
                await self._write()
                pending = None
            if held is None and pending and await self.host_half(str(pending.get("at"))) is not None:
                held = "host_update"
            if held is not None:
                raise Refused(_HELD[held])
            sha = await self.house_sha()
            if sha is None:
                if not await self.git_answers():
                    raise Refused("couldn't check which version the house is running; try again in a minute")
                raise Refused(_FINISH_FIRST)
            run = await self._new_run(sha, "button")
            if run is None:
                raise Refused("no connected satellite is behind the house")
            # Pressed while a choice from the update still waited: this is it.
            (await self._read()).pop("pending", None)
            await self._write()
            self._task = asyncio.create_task(self._run(run), name="satellite-update-all")
        return run

    async def request_stop(self) -> dict[str, Any]:
        """"Stop" pressed: no further satellite is started. The one being
        upgraded is never interrupted."""
        async with self._lock:
            run = (await self._read()).get("run")
            if not run or run.get("state") != "running":
                raise Refused("no satellite upgrade is running")
            run["stopping"] = True
            if self._boot_over and not self._busy_running():
                await self._abandon(run, "stopped_by_admin")
            else:
                await self._write()
        return run

    async def stop(self) -> None:
        """At shutdown: the run stays stored as it is, for :meth:`boot`."""
        for task in (self._watcher, self._task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    async def _abandon(self, run: dict[str, Any], why: str) -> None:
        """Close a run nothing is carrying."""
        for item in run["items"]:
            if item["state"] == UPGRADING:
                item.update(state=FAILED, reason="interrupted")
        await self._finish(run, why)

    async def _finish(self, run: dict[str, Any], why: str | None) -> None:
        self._late_rollbacks(run)
        run.pop("stopping", None)
        for item in run["items"]:
            if item["state"] == WAITING:
                item.update(state=SKIPPED, reason=item.get("reason") if why is None else why)
        run.update(state="done" if why is None else "stopped", stop_reason=why,
                   finished_at=_now_iso())
        state = await self._read()
        failed = set(state.get("failed") or ())
        for item in run["items"]:
            if item["state"] == DONE:
                failed.discard(item["satellite_id"])
            elif item["state"] == FAILED and item.get("reason") in ("not_back", "rolled_back"):
                failed.add(item["satellite_id"])
        state["failed"] = sorted(failed)
        log.info("update all: run %s ended (%s): %s", run.get("id"), why or "done",
                 ", ".join(f"{i['satellite_id']}={i['state']}"
                           + (f"/{i['reason']}" if i.get("reason") else "")
                           for i in run["items"]) or "-")
        await self._write()

    def _late_rollbacks(self, run: dict[str, Any]) -> None:
        """Satellites counted done whose watchdog has since put the old code
        back (its record flips): failed after all. Looked at before every
        next room, while the records are still kept."""
        for item in run["items"]:
            if item["state"] == DONE and self._record(item["satellite_id"]) == satellite_upgrades.ROLLED_BACK:
                item.update(state=FAILED, reason="rolled_back")

    async def _run(self, run: dict[str, Any]) -> None:
        why: str | None = None
        failures = 0
        try:
            todo = [i for i in run["items"] if i["state"] == WAITING]
            deferred: list[dict[str, Any]] = []
            retrying = False
            busy_until = 0.0
            absent_until: dict[str, float] = {}
            logged: set[tuple[str, str]] = set()

            def waited_for(sid: str) -> bool:
                """In the retry: each absent one gets its own bound, from
                when the retry first finds it away."""
                now = time.monotonic()
                return now >= absent_until.setdefault(sid, now + self.offline_wait_sec)

            def skip_or_defer(item: dict[str, Any], why_not: str, skip: bool) -> None:
                sid = item["satellite_id"]
                reason = why_not if why_not == "offline" else f"busy_{why_not}"
                item.update(state=SKIPPED if skip else WAITING, reason=reason)
                if not skip:
                    deferred.append(item)
                said = (sid, "skipped" if skip else "waits")
                if said not in logged:      # a flapping one says it once
                    logged.add(said)
                    log.info("update all: run %s: %s %s (%s): %s", run.get("id"), sid,
                             said[1], reason, self._seen(sid))

            while todo or deferred:
                if run.get("stopping"):
                    why = "stopped_by_admin"
                    break
                if not todo:
                    # The one retry: each busy or absent one as soon as it
                    # is free, and each given up on at its own bound.
                    now = time.monotonic()
                    if not retrying:
                        retrying = True
                        busy_until = now + self.retry_wait_sec
                    blocks = [(i, self._blocked(i)) for i in deferred]
                    given_up = [i for i, b in blocks
                                if (waited_for(i["satellite_id"]) if b == "offline"
                                    else b is not None and now >= busy_until)]
                    todo = [i for i, b in blocks if b is None] or given_up
                    if not todo:
                        await asyncio.sleep(self.poll_sec)
                        continue
                    deferred = [i for i in deferred if i not in todo]
                self._late_rollbacks(run)
                if sum(i.get("reason") == "rolled_back" and not self._known_broken(i, run)
                       for i in run["items"]) >= MAX_ROLLBACKS:
                    why = "stopped_after_failures"
                    break
                item = todo.pop(0)
                # The house first: never a satellite on a version the house
                # isn't running.
                held_until = time.monotonic() + self.house_wait_sec
                while (not run.get("stopping") and time.monotonic() < held_until
                       and (self._moving or await self.holdoff())):
                    await asyncio.sleep(self.poll_sec)
                if run.get("stopping"):
                    todo.insert(0, item)
                    continue
                why = ("house_changed" if self._moving or await self.holdoff()
                       else await self._check_house(run))
                if why is not None:
                    todo.insert(0, item)
                    break
                blocked = await self._settled(item)
                # self._moving last: nothing is awaited between it and the ask.
                if run.get("stopping") or (blocked is None and (
                        await self.house_sha() != run["sha"] or await self.holdoff() or self._moving)):
                    # Stopped, or an update began while it settled: look again.
                    todo.insert(0, item)
                    continue
                outcome = None
                if blocked is None:
                    outcome = await self._one(item, run)
                    if outcome == "offline":    # gone before it could be asked
                        blocked = "offline"
                if blocked == "offline":
                    skip = retrying and waited_for(item["satellite_id"])
                    skip_or_defer(item, blocked, skip)
                    if retrying and not skip:
                        await asyncio.sleep(self.poll_sec)
                elif blocked is not None:
                    skip_or_defer(item, blocked, retrying)
                else:
                    if outcome == "again":
                        todo.insert(0, item)
                        continue
                    if outcome is not None:     # "frozen", "house_changed", ...
                        why = outcome
                        break
                    if item["state"] == DONE:
                        failures = 0
                    # One that couldn't be asked, or failed last time too,
                    # says nothing about the new version. Nor one left alone.
                    elif (item["state"] == FAILED and item["reason"] != "refused"
                          and not self._known_broken(item, run)):
                        failures += 1
                    if failures >= MAX_FAILURES_IN_A_ROW and (todo or deferred):
                        why = "stopped_after_failures"
                        break
                await self._write()
        except asyncio.CancelledError:
            # The core is stopping: the run stays "running" and boot resumes it.
            raise
        except Exception:  # noqa: BLE001
            log.exception("update all: the run failed")
            why = "error"
        await self._finish(run, why)

    async def _check_house(self, run: dict[str, Any]) -> str | None:
        """None while the house still runs the run's version; else why the
        run stops. A git that doesn't answer is asked again first, and an
        uncommitted file coming or going isn't another version."""
        answered = 0
        for attempt in range(HICCUP_TRIES):
            now = await self.house_sha()
            if now is not None:
                if _clean(now) != _clean(run["sha"]):
                    return "house_changed"
                run["sha"] = now
                return None
            if await self.git_answers():
                answered += 1
                if answered > 1:        # not just one slow call
                    return "house_changed"
            if attempt + 1 < HICCUP_TRIES:
                await asyncio.sleep(self.hiccup_sec)
        return "house_unknown"

    def _known_broken(self, item: dict[str, Any], run: dict[str, Any]) -> bool:
        """Failed last time and says nothing about this version: only once
        another satellite has shown that the version works."""
        if not item.get("failed_before"):
            return False
        synced = getattr(self.app.state, "satellite_synced_sha", None) or {}
        return run["sha"] in synced.values() or any(i["state"] == DONE for i in run["items"])

    def _blocked(self, item: dict[str, Any]) -> str | None:
        """Why this satellite can't be upgraded right now, else None."""
        sess = self._live(item["satellite_id"])
        if sess is None:
            return "offline"
        return busy_reason(self.app, sess)

    async def _settled(self, item: dict[str, Any]) -> str | None:
        give_up = time.monotonic() + self.settle_wait_sec
        blocked = self._blocked(item)
        while blocked in _SOFT and time.monotonic() < give_up:
            await asyncio.sleep(self.poll_sec)
            blocked = self._blocked(item)
        return blocked

    async def _one(self, item: dict[str, Any], run: dict[str, Any]) -> str | None:
        from fastapi import HTTPException

        sha = run["sha"]
        sid = item["satellite_id"]
        synced = getattr(self.app.state, "satellite_synced_sha", None) or {}
        if synced.get(sid) == sha:
            item.update(state=DONE, reason="already")
            return None
        # One that was away when the run was made was never looked at.
        sess = self._live(sid)
        if sess is None:
            return "offline"
        if not sess.abilities.allows("code_sync"):
            item.update(state=SKIPPED, reason="no_code_sync")
            return None
        have = synced.get(sid)
        # As `plan()`: one that names no version is never offered, since the
        # house can't tell whether its code is newer.
        if not have:
            item.update(state=SKIPPED, reason="no_version")
            return None
        if await asyncio.to_thread(self.is_newer, have, sha):
            item.update(state=SKIPPED, reason="newer")
            return None
        music = self._music_of(sid)
        item.update(state=UPGRADING, reason=None)
        await self._write()
        # Saved as upgrading (the tray's update reads that): look once more
        # for one that started meanwhile.
        try:
            held = bool(await self.holdoff())
        except Exception as e:  # noqa: BLE001 — can't tell: hold
            log.warning("update all: can't tell whether an update is going: %s", e)
            held = True
        # Stop pressed during that look: this one isn't sent either.
        if held or self._moving or run.get("stopping"):
            item.update(state=WAITING, reason=None)
            await self._write()     # nothing is being upgraded
            return "again"
        try:
            await self._upgrade(sid, expect=sha)
        except Exception as e:  # noqa: BLE001 — one satellite never ends the run
            status = e.status_code if isinstance(e, HTTPException) else None
            # The send failed: the socket may be dead and not yet noticed.
            # Give it a moment to go, and then it is waited for.
            if status == 502:
                give_up = time.monotonic() + self.settle_wait_sec
                while (self._live(sid) is sess and time.monotonic() < give_up
                       and not run.get("stopping")):
                    await asyncio.sleep(self.poll_sec)
            if status == 423:
                item.update(state=WAITING, reason=None)
                return "frozen"
            # A record still running: the request is out (its own Upgrade was
            # pressed, or only what follows the send failed). Follow it.
            if self._record(sid) != satellite_upgrades.RUNNING:
                if status == 409 and await self.house_sha() != sha:
                    item.update(state=WAITING, reason=None)
                    why = await self._check_house(run)
                    if why is None and not item.get("asked_again"):
                        item["asked_again"] = True
                        return "again"
                    return why or "house_changed"
                # It left between the look and the ask: waited for, not failed.
                if status in (404, 502, 503) and self._live(sid) is not sess:
                    item.update(state=WAITING, reason="offline")
                    return "offline"
                log.warning("update all: %s refused: %s", sid, getattr(e, "detail", e))
                item.update(state=FAILED, reason="refused")
                return None
        state = self._record(sid)
        while state == satellite_upgrades.RUNNING:
            await asyncio.sleep(self.poll_sec)
            state = self._record(sid)
        if state == satellite_upgrades.DONE:
            # A hello is not the end of it: new code that dies right after
            # must not send the run on to the next room.
            await asyncio.sleep(self.stable_sec)
            # A Wi-Fi blip at that moment gets the same time again to return.
            give_up = time.monotonic() + self.stable_sec
            while (self._record(sid) == satellite_upgrades.DONE
                   and (self._live(sid) is None or synced.get(sid) != sha)
                   and time.monotonic() < give_up):
                await asyncio.sleep(self.poll_sec)
            state = self._record(sid)
            if state == satellite_upgrades.DONE and (self._live(sid) is None or synced.get(sid) != sha):
                state = satellite_upgrades.NO_NEWS
        if state == satellite_upgrades.DONE:
            item.update(state=DONE, reason=None)
            await self._restore_music(sid, music)
        else:
            item.update(state=FAILED, reason=(
                "rolled_back" if state == satellite_upgrades.ROLLED_BACK else "not_back"))
        return None

    def _record(self, sid: str) -> str | None:
        table = getattr(self.app.state, "satellite_upgrades", None) or {}
        rec = satellite_upgrades.view(table, time.time()).get(sid)
        return rec["state"] if rec else None

    def _music_of(self, sid: str) -> tuple[str, str] | None:
        """(room, stream URL) when this satellite is playing its room's
        music, not paused by a person."""
        sess = self._live(sid)
        room = getattr(sess, "room_id", None)
        url = (getattr(self.app.state, "resumable_music", None) or {}).get(room)
        speaker = (getattr(self.app.state, "active_sessions", None) or {}).get(room)
        paused = getattr(self.app.state, "music_paused_by_person", None) or set()
        if not url or speaker is not sess or room in paused:
            return None
        return room, url

    async def _restore_music(self, sid: str, music: tuple[str, str] | None) -> None:
        if music is None:
            return
        room, url = music
        sess = self._live(sid)
        # Stopped or changed meanwhile: what the household chose stands.
        if sess is None or (getattr(self.app.state, "resumable_music", None) or {}).get(room) != url:
            return
        try:
            await sess.start_music(url)
        except Exception as e:  # noqa: BLE001 — the next request brings it back
            log.warning("update all: couldn't restart the music in %s: %s", room, e)


def _sound(value: Any) -> dict[str, Any]:
    """The stored state, with anything that isn't its shape left out."""
    value = value if isinstance(value, dict) else {}
    out: dict[str, Any] = {}
    if isinstance(value.get("pending"), dict):
        out["pending"] = value["pending"]
    if isinstance(value.get("failed"), list):
        out["failed"] = [s for s in value["failed"] if isinstance(s, str)]
    run = value.get("run")
    if isinstance(run, dict) and isinstance(run.get("items"), list) and all(
            isinstance(i, dict) and "satellite_id" in i and "state" in i for i in run["items"]):
        out["run"] = run
    return out


def busy_reason(app: Any, sess: Any) -> str | None:
    """Why a restart of this satellite would interrupt someone, else None."""
    block = sess.announce_block()
    if block is not None:
        return block[0]
    if getattr(sess, "conversational_mode", False):
        return "chat"
    state = app.state
    room = getattr(sess, "room_id", None)
    if room in (getattr(state, "calls_ringing", None) or {}):
        return "in_call"
    support = getattr(state, "support_sessions", None)
    if support is not None and support.open_on(sess):
        return "support"
    calibration = getattr(getattr(state, "room_playout", None), "calibration", None)
    if room in getattr(calibration, "_running", ()):
        return "tuning"
    return None
