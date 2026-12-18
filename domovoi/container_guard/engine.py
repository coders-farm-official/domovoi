"""The guard itself: one check = gather the expected set, look at Docker,
run the rules, debounce, and write incidents.

**Debounce — conservative about what counts, loud about what does.**

* Nothing is judged in the first ``container_guard_boot_grace_sec``
  (180 s) after the core starts, while a restart or update is under way
  (the update unit stops and starts everything), or for two minutes after
  Docker comes back from being unreachable (``restart: unless-stopped``
  containers are coming back up). Open incidents are left as they are.
* Held containers (a room starting, a plugin being installed, upgraded or
  recreating its container) are skipped (domovoi/container_guard/holds.py).
* A failure opens only after it was seen on two checks in a row AND has
  lasted ``container_guard_failure_grace_sec`` (120 s): a ``docker
  restart`` or a crash that ``restart: unless-stopped`` heals in seconds
  never pages anyone. Docker itself not answering needs
  ``container_guard_daemon_grace_sec`` (5 min): Docker Desktop restarting
  is not an outage.
* A tamper finding opens after two checks in a row at least
  ``container_guard_tamper_confirm_sec`` (25 s) apart.
* A failure resolves after two clean checks in a row, or at once when the
  container is no longer expected (its plugin was disabled, its room
  removed, chat mode turned off). A tamper incident never resolves by
  itself: an admin clears it. A cleared finding that is still there stays
  accepted instead of reopening; anything different opens anew.

When Docker doesn't answer the check backs off (doubling, at most five
minutes between looks) — cheap on a Pi, and Docker that is down for
longer than that is already an open incident.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
import os
import re
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from domovoi import git_run
from domovoi.container_guard import holds, store
from domovoi.container_guard.compose import ComposeService, parse_services, project_name, read_services
from domovoi.container_guard.detect import (
    DOCKER_KEY,
    NO_DATA,
    OK,
    Detection,
    RestartMemory,
    _config_finding,
    _image_finding,
    detect,
    image_verdict,
    room_player_shape,
)
from domovoi.container_guard.docker_cli import Claimer, DockerCli
from domovoi.container_guard.expected import (
    ExpectedSet,
    compose_expectations,
    compose_is_ours,
    failing_resolvers,
    mpd_expectations,
    tor_expectations,
    listener_expectation,
    direct_expectation,
    photos_decoder_expectations,
    decoder_expectations,
    plugin_expectations,
)
from domovoi.container_guard.model import FAILURE, ONESHOT, RUNNING, TAMPER, Finding

log = logging.getLogger(__name__)

MPD_BASELINE_KEY = "mpd_image_id"
# The Friend Houses Tor image the core built (note_tor_image).
TOR_BASELINE_KEY = "friend_houses_tor_image_id"
# ...and the image of its inbound listener (note_listener_image).
LISTENER_BASELINE_KEY = "friend_houses_listener_image_id"
# ...and the fast-transfer helper's (note_direct_image).
DIRECT_BASELINE_KEY = "friend_houses_direct_image_id"
# ...and friend photos' decode-only image (note_photos_image, 1.6.0).
PHOTOS_BASELINE_KEY = "friend_houses_photos_image_id"
# ...and each plugin's decode-only image (note_decoder_image), by slug.
DECODER_BASELINE_PREFIX = "plugin_decoder_image_id:"
# The baseline before the current one, kept when a rebuild Domovoi vouched
# for (or an admin's clear) moved it: rooms still on Domovoi's previous
# build wait to be recreated, they aren't tampering.
MPD_PREVIOUS_KEY = "mpd_image_id_previous"
MAX_BACKOFF_SEC = 300.0
# A room's music player found stopped is started again once before it is
# reported (_auto_start); a start that fails is tried again after this,
# doubling up to AUTO_START_MAX_SEC, while the incident stays open.
AUTO_START_FIRST_RETRY_SEC = 60.0
AUTO_START_MAX_SEC = 900.0
# The "started it again" notes kept for the status (newest last).
AUTO_START_NOTES = 20
# A container started this many times in this window is reported instead
# of started again: it keeps stopping.
AUTO_START_CAP = 3
# What a stopped room player that isn't provably this house's own says
# (DKR-4): fixed words, since every Health reader and the voice get it.
NOT_OURS_NOTE = ("Not started: it isn't provably this house's own player (an admin can see why "
                 "in Health).")
AUTO_START_WINDOW_SEC = 30 * 60.0
# Resolved incidents past the retention are pruned about once a day.
PRUNE_EVERY_SEC = 24 * 3600.0


@dataclass(frozen=True)
class GuardConfig:
    enabled: bool = True
    interval_sec: float = 30.0
    boot_grace_sec: float = 180.0
    failure_grace_sec: float = 120.0
    daemon_grace_sec: float = 300.0
    tamper_confirm_sec: float = 25.0
    docker_recover_sec: float = 120.0
    recover_checks: int = 2
    compose: str = "auto"

    @classmethod
    def from_settings(cls, s: Any | None = None) -> "GuardConfig":
        if s is None:
            from domovoi.config import settings as s  # noqa: N813
        return cls(
            enabled=bool(getattr(s, "container_guard_enabled", True)),
            interval_sec=float(getattr(s, "container_guard_interval_sec", 30.0)),
            boot_grace_sec=float(getattr(s, "container_guard_boot_grace_sec", 180.0)),
            failure_grace_sec=float(getattr(s, "container_guard_failure_grace_sec", 120.0)),
            daemon_grace_sec=float(getattr(s, "container_guard_daemon_grace_sec", 300.0)),
            tamper_confirm_sec=float(getattr(s, "container_guard_tamper_confirm_sec", 25.0)),
            compose=str(getattr(s, "container_guard_compose", "auto")),
        )


# ─── debounce ─────────────────────────────────────────────────────────────

@dataclass
class _Pending:
    finding: Finding
    first_seen: float
    count: int = 0


@dataclass
class Plan:
    """What one check writes."""

    to_open: list[Finding] = field(default_factory=list)
    to_touch: list[tuple[int, Finding, bool]] = field(default_factory=list)
    to_resolve: list[tuple[int, str]] = field(default_factory=list)
    accepted: list[str] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.to_open or self.to_touch or self.to_resolve or self.accepted)


class Debouncer:
    """Turns findings over time into opens, touches and resolutions."""

    def __init__(self, cfg: GuardConfig) -> None:
        self.cfg = cfg
        self.pending: dict[str, _Pending] = {}
        self.clean: dict[int, int] = {}

    def snapshot(self) -> tuple[dict, dict]:
        return copy.copy(self.pending), dict(self.clean)

    def restore(self, snap: tuple[dict, dict]) -> None:
        self.pending, self.clean = snap

    def _grace(self, f: Finding) -> float:
        if f.cls == TAMPER:
            return self.cfg.tamper_confirm_sec
        if f.kind == "daemon":
            return self.cfg.daemon_grace_sec
        return self.cfg.failure_grace_sec

    def plan(
        self,
        det: Detection,
        open_rows: list[dict[str, Any]],
        expected: ExpectedSet,
        now: float,
        accepted: set[str] | None = None,
    ) -> Plan:
        accepted = accepted or set()
        plan = Plan()
        by_key = {f.key: f for f in det.findings}
        open_by_key = {r["incident_key"]: r for r in open_rows}

        for key, row in open_by_key.items():
            iid = int(row["id"])
            f = by_key.get(key)
            if f is not None:
                plan.to_touch.append((iid, f, f.kind != row["kind"]))
                self.clean.pop(iid, None)
                continue
            if row["class"] == TAMPER:
                continue
            if row.get("kind") == ADOPTED_KIND:
                # An adoption to look at (G2): open until an admin
                # acknowledges it, then closed at the next check.
                if row.get("acknowledged_at") is not None:
                    plan.to_resolve.append((iid, "recovered"))
                    self.clean.pop(iid, None)
                continue
            if key == DOCKER_KEY:
                if det.daemon_ok:
                    self._count_clean(iid, plan, "recovered")
                continue
            if not det.daemon_ok:
                continue
            if row.get("kind") == "outdated":
                # An older image on a container that may not be expected at
                # all (M4): it resolves when the guard has looked and the
                # container is gone, stopped or recreated on the pin.
                if row.get("container") in det.image_evaluated:
                    self._count_clean(iid, plan, "recovered")
                continue
            e = expected.containers.get(row.get("container") or "")
            if e is None or e.state not in (RUNNING, ONESHOT):
                plan.to_resolve.append((iid, "no_longer_expected"))
                self.clean.pop(iid, None)
                continue
            if e.name in det.evaluated:
                self._count_clean(iid, plan, "recovered")

        open_ids = {int(r["id"]) for r in open_rows}
        for iid in [i for i in self.clean if i not in open_ids]:
            del self.clean[iid]

        seen: set[str] = set()
        for f in det.findings:
            if f.key in open_by_key:
                continue
            if f.cls == TAMPER and f.key in accepted:
                plan.accepted.append(f.key)
                continue
            seen.add(f.key)
            p = self.pending.get(f.key)
            if p is None:
                p = self.pending[f.key] = _Pending(finding=f, first_seen=now)
            p.count += 1
            p.finding = f
            if p.count >= 2 and now - p.first_seen >= self._grace(f):
                plan.to_open.append(f)
                del self.pending[f.key]
        for key in [k for k in self.pending if k not in seen]:
            del self.pending[key]
        return plan

    def _count_clean(self, iid: int, plan: Plan, resolution: str) -> None:
        n = self.clean.get(iid, 0) + 1
        if n >= self.cfg.recover_checks:
            plan.to_resolve.append((iid, resolution))
            self.clean.pop(iid, None)
        else:
            self.clean[iid] = n


# ─── the guard ────────────────────────────────────────────────────────────

SessionFactory = Callable[[], Any]


def _default_session_factory() -> Any:
    from domovoi.db.session import session_scope

    return session_scope()


class ContainerGuard:
    """One per core process (:func:`get_guard`). Tests build their own with
    a fake Docker, a fixed clock and their own expected-set source."""

    def __init__(
        self,
        *,
        docker: Any | None = None,
        config: Callable[[], GuardConfig] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        session_factory: SessionFactory | None = None,
        gather: Callable[["ContainerGuard", GuardConfig], Awaitable[ExpectedSet]] | None = None,
        global_hold: Callable[["ContainerGuard", GuardConfig], Awaitable[str | None]] | None = None,
        starter: Callable[[str, str], Awaitable[str]] | None = None,
    ) -> None:
        self.docker = docker or DockerCli()
        self._config = config or GuardConfig.from_settings
        self.clock = clock
        self.wall = wall
        self.session_factory = session_factory or _default_session_factory
        self._gather = gather or gather_expected
        self._global_hold = global_hold or default_global_hold
        # Starts a room's stopped music player: (room_id, container ID) ->
        # "started", or another word for what it found; raises when Docker
        # refuses the start (_auto_start).
        self._starter = starter or default_room_starter
        # container -> (monotonic time the next start is allowed, the wait
        # before it, Docker's words for why the last start failed).
        self._start_backoff: dict[str, tuple[float, float, str]] = {}
        self.restarted: list[dict[str, Any]] = []
        # container ID -> monotonic times the guard started it (the cap).
        self._auto_starts: dict[str, list[float]] = {}
        self.started_mono = clock()
        self.started_wall = wall()
        self.debouncer = Debouncer(self._config())
        self.memory = RestartMemory()
        self.compose_boot: dict[str, ComposeService] | None = None
        self._compose_now: tuple[float, dict[str, ComposeService]] | None = None
        self._git_cache: tuple[str, dict[str, ComposeService]] | None = None
        self._last_prune: float | None = None
        # What the boot found about the music player image (H1), for the status.
        self.mpd_note: str | None = None
        self._docker_was_ok = True
        self._last_listed: set[str] = set()
        self._fail_streak = 0
        self._next_due = 0.0
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self.pending_baseline: tuple[str, str] | None = None
        # Domovoi's previous music player build, once no room runs it: the
        # next write forgets it (its exemption ends).
        self._drop_previous: str | None = None
        self._warned: dict[str, str] = {}
        self.status: dict[str, Any] = {"state": "starting", "checked_at": None}

    def _warn_once(self, what: str, message: str) -> None:
        """A database that stays away (or V024 not applied yet) is logged
        once, not every 30 seconds; the next success re-arms it."""
        if self._warned.get(what) != message:
            self._warned[what] = message
            log.warning("%s", message)
        else:
            log.debug("%s", message)

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock, self._lock_loop = asyncio.Lock(), loop
        return self._lock

    # ── the compose file, as it was at boot and as it is now ──

    def compose_file(self) -> Path:
        from domovoi.config import settings

        return Path(settings.repo_dir) / "domovoi" / "docker-compose.yml"

    def compose_services(self) -> tuple[dict[str, ComposeService], dict[str, ComposeService]]:
        """``(at boot, now)``: the compose file's services as COMMITTED —
        ``git show HEAD:domovoi/docker-compose.yml`` when this process
        started, and at HEAD now (a pull moves HEAD before the update unit
        recreates the containers, so both are accepted). An uncommitted
        edit of the file is ignored: editing a pin on disk and running
        ``compose up`` must not make another image look right (M5). Without
        git (a checkout that isn't a clone), the file on disk is all there
        is. Blocking (git): callers on the event loop use a thread."""
        committed = self._git_compose()
        if committed is not None:
            if self.compose_boot is None:
                self.compose_boot = committed
            return self.compose_boot, committed
        path = self.compose_file()
        if self.compose_boot is None:
            self.compose_boot = read_services(path)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return self.compose_boot, {}
        if self._compose_now is None or self._compose_now[0] != mtime:
            self._compose_now = (mtime, read_services(path))
        return self.compose_boot, self._compose_now[1]

    def _git_compose(self) -> dict[str, ComposeService] | None:
        """The compose file's services at HEAD, cached per HEAD; None when
        git can't say (no git, not a clone, the file not committed)."""
        repo = self.compose_file().parent.parent
        try:
            head = git_run.run(["git", "-C", str(repo), "rev-parse", "HEAD"], timeout=10)
            if head.returncode != 0 or not head.stdout.strip():
                return None
            sha = head.stdout.strip()
            if self._git_cache is not None and self._git_cache[0] == sha:
                return self._git_cache[1]
            show = git_run.run(
                ["git", "-C", str(repo), "show", "HEAD:./domovoi/docker-compose.yml"], timeout=10
            )
            if show.returncode != 0 or not show.stdout.strip():
                return None
        except (OSError, subprocess.TimeoutExpired):
            return None
        services = parse_services(show.stdout)
        self._git_cache = (sha, services)
        return services

    # ── one check ──

    async def check(self, *, force: bool = False) -> dict[str, Any]:
        async with self._get_lock():
            return await self._check(force=force)

    async def _check(self, *, force: bool) -> dict[str, Any]:
        cfg = self._config()
        self.debouncer.cfg = cfg
        if not cfg.enabled:
            self.status = {"state": "disabled", "checked_at": None}
            return self.status
        now = self.clock()
        if not force and now < self._next_due:
            return self.status

        hold = await self._global_hold(self, cfg)
        db_ok = True
        try:
            expected = await self._gather(self, cfg)
        except Exception as e:  # noqa: BLE001 — the DB may be the thing that's down
            self._warn_once("read", f"container guard: could not read what Domovoi expects: {e}")
            db_ok = False
            expected = await gather_expected(self, cfg, with_db=False)
        view = await self.docker.observe(
            claim=Claimer(
                expected.claimed_names(),
                compose_project=expected.compose_project,
                prefixes=expected.prefixes(),
                house=expected.house,
            ),
            image_refs=expected.image_refs(),
        )
        self._last_listed = set(view.listed) if view.ok else self._last_listed
        if view.ok:
            # Docker answers: the house's names may be settled now rather
            # than at the next retry (domovoi/docker_names.py).
            from domovoi import docker_names

            docker_names.docker_answered()
        if view.ok and not self._docker_was_ok:
            holds.hold("docker", cfg.docker_recover_sec, "Docker just came back")
        self._docker_was_ok = view.ok or view.cli_missing
        recovering = holds.held("docker") if view.ok else None

        if hold is not None:
            # Booting, or a restart/update under way: judge nothing, write
            # nothing, leave every open incident as it is.
            det = Detection(daemon_ok=view.ok, error=view.error)
            self.debouncer.pending.clear()
        elif recovering is not None:
            # Docker is back and its containers are coming back up: the
            # daemon incident may resolve, every container waits.
            det = Detection(daemon_ok=True, held={n: recovering for n in expected.containers})
            self.debouncer.pending.clear()
        else:
            await self._adopt_mpd_image(expected, view)
            det = detect(expected, view, now_wall=self.wall(), boot_wall=self.started_wall,
                         memory=self.memory, now_mono=self.clock())
            await self._auto_start(det, expected, view)
            if self._previous_unused(expected, view):
                self._drop_previous = expected.mpd_image_previous
                _forget_previous(expected)

        written: dict[str, Any] = {"opened": [], "resolved": []}
        if hold is None and db_ok:
            snap = self.debouncer.snapshot()
            try:
                written = await self._persist(det, expected, now)
            except Exception as e:  # noqa: BLE001 — try again next check
                self.debouncer.restore(snap)
                db_ok = False
                self._warn_once("write", f"container guard: could not record incidents: {e}")

        if db_ok:
            self._warned.clear()
        if not view.ok and not view.cli_missing:
            self._fail_streak += 1
            self._next_due = now + min(cfg.interval_sec * (2 ** self._fail_streak), MAX_BACKOFF_SEC)
        else:
            self._fail_streak = 0
            self._next_due = 0.0

        self.status = self._status(cfg, expected, view, det, hold, db_ok, written)
        return self.status

    async def _adopt_mpd_image(self, exp: ExpectedSet, view: Any) -> None:
        """The music player tag names another image than the recorded one
        while the core runs, and a root-owned record of a rebuild Domovoi
        made itself names exactly that image, built after the baseline
        (:func:`vouched_rebuild`: the installer's provision.sh, or the
        update unit's rebuild-mpd). Take it on as the baseline at once,
        before the rules run, so a room created from the new tag before the
        core restarts (a room set up right after a rebuild) is not reported.
        Any image no record names is left to the rules: a ``docker build``
        by hand is still tampering. An admin's clear of the tag's own
        incident is the other way an image becomes the expected one
        (:func:`adopt_cleared_tag`, at the clear itself).

        Incidents already open about exactly that image are NOT closed: a
        record is root's, but anyone in the docker group can write one
        through a container (docs/SECURITY_PRIVACY.md), so lifting a freeze
        stays the admin's call. They get a note naming the record."""
        ref, baseline = exp.mpd_tag_ref, exp.mpd_image_id
        if not ref or not baseline or exp.mpd_tag_hold or not view.ok:
            return
        tag_id = view.tag_ids.get(ref)
        if not tag_id or tag_id == baseline:
            return
        try:
            by = await asyncio.to_thread(vouched_rebuild, exp.mpd_image_at, tag_id)
        except Exception as e:  # noqa: BLE001 — no evidence, then
            log.debug("container guard: rebuild records unreadable: %s", e)
            by = None
        if by is None:
            return
        source = MPD_SOURCES[by]
        try:
            verified = await asyncio.to_thread(built_from_verified_copy, by, tag_id)
        except Exception:  # noqa: BLE001 — then it is flagged
            verified = False
        note = MPD_NOTES[by] + ("" if verified else _FLAGGED_NOTE)
        try:
            async with self.session_factory() as s:
                await _move_baseline(s, tag_id, source, baseline)
                await _note_vouched(s, tag_id, by, exp.mpd_prefix)
                note = await _settle_adoption(s, tag_id, by, verified, baseline)
        except Exception as e:  # noqa: BLE001 — the database may be away
            # Root's record vouches whatever the database says: this check
            # doesn't report it, the next one records it.
            log.warning("container guard: rebuilt music player image not recorded yet: %s", e)
        _take_on(exp, tag_id, previous=baseline)
        self.mpd_note = note
        log.warning("container guard: music player image %s taken on (%s); it was %s",
                    tag_id[:19], source, baseline[:19])

    def _previous_unused(self, exp: ExpectedSet, view: Any) -> bool:
        """Whether Domovoi's previous music player build may be forgotten:
        Docker answered and no room's player (an ``mpd_rooms`` room's
        container) runs it any more. From then on a room on it is reported
        like any other image: the exemption covers only the players that
        were already on it when the baseline moved."""
        previous = exp.mpd_image_previous
        if not previous or not view.ok:
            return False
        for name, e in exp.containers.items():
            if e.role != "mpd" or e.owner != "core":
                continue
            obs = view.containers.get(name)
            if obs is not None and obs.image_id == previous:
                return False
        return True

    async def _auto_start(self, det: Detection, exp: ExpectedSet, view: Any) -> None:
        """A room's music player found stopped (F3: exited or created): start
        it once before anyone is told, since Docker's ``unless-stopped``
        never retries a start that failed (2026-11-11: five rooms down for
        14 hours after a WSL restart, each "stopped (exit code 128)").

        Only a container that is a room player Domovoi made is started, by
        its ID: the image the guard expects (:func:`detect.image_verdict`),
        no security setting its declaration doesn't allow, and the
        provisioner's restart policy and mounts
        (:func:`detect.room_player_shape`). Anything else under a room's
        name is never started: another image or a risky setting is reported
        as tampering (as it would be if it ran), another shape keeps the
        "stopped" finding with the reason.

        * It starts: its finding leaves this check, so no incident opens and
          no phone is told; the guard keeps a short note (``restarted`` in
          the status) and logs it. The starter holds the room for the guard
          while it starts and for a minute after (``room:<id>``).
        * It doesn't: the finding stays, with Docker's reason added, and
          opens the incident on the usual debounce. The next start waits
          :data:`AUTO_START_FIRST_RETRY_SEC`, doubling up to
          :data:`AUTO_START_MAX_SEC`, while the room stays down.
        * It keeps stopping: after :data:`AUTO_START_CAP` starts of one
          container in :data:`AUTO_START_WINDOW_SEC`, it is reported
          ("started N times; it keeps stopping") instead of started again.
        * A tamper incident is open (the freeze), or the freeze can't be
          read: nothing is started. A paused player is left alone, and so is
          everything that isn't a room's player."""
        running = {n for n, o in view.containers.items() if o.running}
        for name in [n for n in self._start_backoff if n in running]:
            del self._start_backoff[name]
        now = self.clock()
        for cid in list(self._auto_starts):
            self._auto_starts[cid] = [t for t in self._auto_starts[cid]
                                      if now - t < AUTO_START_WINDOW_SEC]
            if not self._auto_starts[cid]:
                del self._auto_starts[cid]
        candidates: list[tuple[int, Finding, Any, Any]] = []
        notes: dict[int, str] = {}
        extra_findings: list[Finding] = []
        for i, f in enumerate(det.findings):
            if f.cls != FAILURE or f.kind != "stopped" or not f.container:
                continue
            e = exp.containers.get(f.container)
            if e is None or e.role != "mpd" or e.owner != "core" or not e.room_id:
                continue
            obs = view.containers.get(f.container)
            if obs is None or obs.paused or obs.running:
                continue
            verdict = image_verdict(e, obs, view)
            if verdict == NO_DATA:
                notes[i] = "Not started: its image couldn't be checked."
                continue
            if verdict != OK:
                # A container under the room's name that isn't Domovoi's
                # music player: never started, reported as it would be if
                # it ran.
                extra_findings.append(_image_finding(e, obs, view))
                notes[i] = "Not started: it runs another image than Domovoi's music player."
                continue
            risky = sorted(set(obs.security()) - e.allow)
            if risky:
                extra_findings.append(_config_finding(e, obs, risky))
                notes[i] = "Not started: it runs with settings Domovoi's music players never have."
                continue
            shape = room_player_shape(obs)
            if shape:
                notes[i] = f"Not started: {shape}."
                continue
            # Only this house's own player (DKR-4: a restored copy of the
            # house shares its names until it takes an identity of its own).
            from domovoi import docker_names

            # Fixed words: the summary reaches every Health reader and the
            # voice, so no folder or suffix; an admin sees the reason in
            # Health's Docker names line.
            whose = docker_names.player_refusal(obs.labels)
            if whose is not None:
                from domovoi import mpd_provisioner

                mpd_provisioner.note_left_alone(obs.name.lstrip("/"), "starting it", whose)
                notes[i] = NOT_OURS_NOTE
                continue
            starts = self._auto_starts.get(obs.id, [])
            if len(starts) >= AUTO_START_CAP:
                notes[i] = (f"Domovoi started it {len(starts)} times in the last "
                            f"{int(AUTO_START_WINDOW_SEC // 60)} minutes; it keeps stopping.")
                continue
            candidates.append((i, f, e, obs))
        due = [(i, f, e, obs) for i, f, e, obs in candidates
               if now >= self._start_backoff.get(f.container or "", (0.0, 0.0, ""))[0]]
        frozen = False
        if due:
            why_frozen = await self._frozen()
            if why_frozen:
                frozen = True
                log.warning("container guard: %d stopped music player(s) not started: %s",
                            len(due), why_frozen)
        drop: set[int] = set()
        for i, f, e, obs in ([] if frozen else due):
            name = f.container or ""
            exit_code = (f.found or {}).get("exit_code")
            stopped = ("stopped" if exit_code in (None, 0)
                       else f"stopped (exit code {exit_code})")
            try:
                outcome = await self._starter(e.room_id, obs.id)
            except Exception as err:  # noqa: BLE001 — reported with the finding
                last_wait = self._start_backoff.get(name, (0.0, 0.0, ""))[1]
                wait = min(max(last_wait * 2, AUTO_START_FIRST_RETRY_SEC), AUTO_START_MAX_SEC)
                why = str(err).strip()[:240] or type(err).__name__
                self._start_backoff[name] = (now + wait, wait, why)
                log.warning("container guard: %s %s; starting it again failed: %s",
                            e.label, stopped, why)
                continue
            if outcome != "started":
                log.info("container guard: %s %s, not started (%s)", e.label, stopped, outcome)
                continue
            drop.add(i)
            self._start_backoff.pop(name, None)
            self._auto_starts.setdefault(obs.id, []).append(now)
            self.debouncer.pending.pop(f.key, None)
            note = {
                "container": name, "room": e.room_id, "exit_code": exit_code, "at": self.wall(),
                "summary": f"{capitalize_first(e.label)} had {stopped}; the guard started it again.",
            }
            self.restarted = (self.restarted + [note])[-AUTO_START_NOTES:]
            log.warning("container guard: %s", note["summary"])
        # Every room still down says why, on every check until it runs (the
        # incident opens on whichever check the debounce allows, often one
        # between two tries).
        for i in range(len(det.findings)):
            if i in drop:
                continue
            f = det.findings[i]
            why = self._start_backoff.get(f.container or "", (0.0, 0.0, ""))[2] \
                if any(i == c[0] for c in candidates) else ""
            note = notes.get(i) or (f"Starting it again failed: {why}" if why else "")
            if note:
                found = dict(f.found or {})
                if why:
                    found["start_error"] = why
                if i in notes:
                    found["not_started"] = notes[i]
                det.findings[i] = dataclasses.replace(f, summary=f"{f.summary} {note}", found=found)
        if drop:
            det.findings = [f for i, f in enumerate(det.findings) if i not in drop]
        det.findings.extend(extra_findings)

    async def _frozen(self) -> str | None:
        """Why nothing may be started now: an open tamper incident, or a
        freeze state that can't be read (fails closed: a start needs only
        Docker, not the database)."""
        try:
            async with self.session_factory() as s:
                rows = await store.frozen_by(s)
        except Exception as e:  # noqa: BLE001
            return f"the freeze state can't be read ({str(e)[:120]})"
        return f"incident #{rows[0].get('id')} freezes risky operations" if rows else None

    async def _with_rebuild_hint(self, f: Finding, exp: ExpectedSet) -> Finding:
        """A music player image incident about to open: when the update
        unit's own record says its last run rebuilt the image without
        recording which one (:func:`rebuild_hint`), say so and what to
        check. Otherwise unchanged."""
        if f.cls != TAMPER or f.kind != "image" or not exp.mpd_image_id:
            return f
        if not _is_mpd_image_finding(f.key, f.container, exp.mpd_prefix):
            return f
        found_id = (f.found or {}).get("image_id")
        if not isinstance(found_id, str):
            return f
        try:
            hint = await asyncio.to_thread(rebuild_hint, found_id, exp.mpd_image_at)
        except Exception as e:  # noqa: BLE001 — the plain words, then
            log.debug("container guard: no rebuild hint: %s", e)
            return f
        if not hint:
            return f
        return dataclasses.replace(f, summary=f"{f.summary} {hint}")

    async def _persist(self, det: Detection, expected: ExpectedSet, now: float) -> dict[str, Any]:
        opened: list[int] = []
        resolved: list[int] = []
        async with self.session_factory() as s:
            if self.pending_baseline is not None:
                await store.set_baseline(s, MPD_BASELINE_KEY, *self.pending_baseline)
                self.pending_baseline = None
            if self._drop_previous is not None:
                await store.drop_baseline(s, MPD_PREVIOUS_KEY, self._drop_previous)
                log.info("container guard: no room runs the previous music player image %s "
                         "any more; forgotten", self._drop_previous[:19])
                self._drop_previous = None
            open_rows = await store.open_incidents(s)
            accepted_rows = await store.accepted(s)
            accepted = {k for k, _ in accepted_rows}
            plan = self.debouncer.plan(det, open_rows, expected, now, accepted)
            # A cleared finding stays accepted until the guard has looked and
            # it is gone (M3): the container judged without it, or not there
            # at all; the music player tag judged without it.
            present = {f.key for f in det.findings}
            release = [
                key for key, container in accepted_rows
                if key not in present and det.daemon_ok and (
                    (container is None and det.tag_evaluated)
                    or (container is not None and (container in det.image_evaluated
                                                   or container not in self._last_listed))
                )
            ]
            await store.release_acceptance(s, release)
            for f in plan.to_open:
                f = await self._with_rebuild_hint(f, expected)
                iid, created = await store.open_incident(s, f)
                if created:
                    opened.append(iid)
                    (log.error if f.cls == TAMPER else log.warning)(
                        "container guard: incident #%s opened (%s/%s): %s",
                        iid, f.cls, f.kind, f.summary,
                    )
            for iid, f, changed in plan.to_touch:
                await store.touch_incident(s, iid, f, changed=changed)
            for iid, resolution in plan.to_resolve:
                if await store.resolve_incident(s, iid, resolution):
                    resolved.append(iid)
                    log.info("container guard: incident #%s resolved (%s)", iid, resolution)
            await store.touch_accepted(s, plan.accepted)
            if self._last_prune is None or now - self._last_prune >= PRUNE_EVERY_SEC:
                pruned = await store.prune(s)
                self._last_prune = now
                if pruned:
                    log.info("container guard: pruned %d resolved incidents", pruned)
        return {"opened": opened, "resolved": resolved}

    def _status(self, cfg: GuardConfig, expected: ExpectedSet, view: Any, det: Detection,
                hold: str | None, db_ok: bool, written: dict[str, Any]) -> dict[str, Any]:
        watched = []
        for name in sorted(expected.containers):
            e = expected.containers[name]
            obs = view.containers.get(name) if view.ok else None
            entry = e.as_dict()
            entry["observed"] = (
                {"status": obs.status, "health": obs.health, "image": obs.config_image,
                 "image_id": obs.image_id, "restart_count": obs.restart_count}
                if obs is not None else ({"status": "missing"} if view.ok else None)
            )
            watched.append(entry)
        state = "ok"
        if view.cli_missing:
            state = "docker_missing"
        elif not view.ok:
            state = "docker_unreachable"
        elif hold is not None or det.held and not det.evaluated and not det.findings:
            state = "holding"
        return {
            "state": state,
            "checked_at": self.wall(),
            "interval_sec": cfg.interval_sec,
            "hold": hold,
            "holds": holds.active(),
            "database_ok": db_ok,
            "docker": {"ok": view.ok, "error": view.error, "cli_missing": view.cli_missing},
            "compose_project": expected.compose_project,
            "watched": watched,
            "held": det.held,
            "unrecognized": det.unrecognized,
            "unwatched_plugins": list(expected.unwatched_plugins),
            # L5: a plugin resolver that kept failing: its container is known,
            # not watched, until the resolver answers again.
            "failing_resolvers": failing_resolvers(),
            # H1: how the boot placed the music player image.
            "mpd_image": self.mpd_note,
            "pending": [
                {"key": k, "class": p.finding.cls, "kind": p.finding.kind,
                 "container": p.finding.container, "seen": p.count,
                 "for_sec": round(self.clock() - p.first_seen, 1)}
                for k, p in sorted(self.debouncer.pending.items())
            ],
            "findings": [
                {"key": f.key, "class": f.cls, "kind": f.kind, "container": f.container,
                 "summary": f.summary}
                for f in det.findings
            ],
            # Music players the guard found stopped and started again
            # (_auto_start): a note, not an incident.
            "restarted": list(self.restarted),
            "last_opened": written.get("opened", []),
            "last_resolved": written.get("resolved", []),
        }


def capitalize_first(text: str) -> str:
    return text[:1].upper() + text[1:]


async def default_room_starter(room_id: str, container_id: str) -> str:
    """The guard's start of a stopped room player, by its container ID:
    mpd_provisioner.start_stopped_room (which checks the container, the
    freeze and the room's holds again, and holds the room), then the
    post-start work (volume pin, internet-off purge) in the background, so
    the check isn't held up waiting for MPD's greeting."""
    from domovoi import mpd_provisioner
    from domovoi.clients import mpd as mpd_module

    outcome = await mpd_provisioner.start_stopped_room(
        room_id, why="the container guard found it stopped", container_id=container_id)
    ports = mpd_module._room_ports.get(room_id)
    if outcome == "started" and ports is not None:
        mpd_provisioner.schedule_after_start(room_id, int(ports[0]))
    return outcome


# ─── what the running core expects, and when it holds everything ──────────

async def default_global_hold(guard: ContainerGuard, cfg: GuardConfig) -> str | None:
    up = guard.clock() - guard.started_mono
    if up < cfg.boot_grace_sec:
        return f"the core started {int(up)} s ago"
    try:
        from domovoi import self_restart

        if await asyncio.to_thread(self_restart.underway):
            return "a restart or update is under way"
    except Exception as e:  # noqa: BLE001
        log.debug("container guard: restart state unknown: %s", e)
    return None


async def gather_expected(guard: ContainerGuard, cfg: GuardConfig, *, with_db: bool = True) -> ExpectedSet:
    """The expected set of the running core (module docstring of
    :mod:`domovoi.container_guard.expected`). Raises when the database
    can't be read and ``with_db`` is set; the caller then asks again
    without it and records nothing that check."""
    from domovoi import egress, searxng_service
    from domovoi.config import settings

    from domovoi import docker_names

    exp = ExpectedSet(house=docker_names.suffix())
    if compose_is_ours(cfg.compose, settings.database_url):
        boot, now = await asyncio.to_thread(guard.compose_services)
        project = project_name(guard.compose_file())
        searxng_hold = holds.held("core:searxng")
        if searxng_hold is None and await asyncio.to_thread(_transient_unit_active, SEARXNG_START_UNIT):
            # The update unit hands a first SearXNG start (a pull) to a
            # transient unit and doesn't wait for it (apply-update.sh).
            searxng_hold = "the update is starting the web search helper"
        try:
            status = searxng_service.status()
            if status.get("state") in ("starting", "stopping"):
                searxng_hold = searxng_hold or "the web search helper is being started or stopped"
        except Exception:  # noqa: BLE001
            pass
        exp.compose_project = project
        exp.compose_services = frozenset(boot) | frozenset(now)
        exp.add(
            compose_expectations(
                boot, now, project=project, internet_policy=egress.policy(),
                manage_searxng=searxng_service.managed(),
                chat_mode=bool(settings.chat_mode_enabled), searxng_hold=searxng_hold,
            )
        )
    exp.mpd_prefix = settings.mpd_container_prefix or None
    exp.mpd_tag_ref = settings.mpd_image_tag or None
    exp.mpd_tag_hold = holds.held("mpd-image")
    if not with_db:
        return exp

    from sqlalchemy import text

    from domovoi.plugins_runtime import registry as reg
    from domovoi.plugins_runtime.loader import LOADER

    async with guard.session_factory() as s:
        rows = (await s.execute(
            text("SELECT m.room_id, m.container_name, NULLIF(btrim(r.name), m.room_id) "
                 "FROM mpd_rooms m LEFT JOIN rooms r ON r.room_id = m.room_id "
                 "ORDER BY m.room_id")
        )).all()
        rooms = [(str(r[0]), str(r[1])) for r in rows]
        room_names = {str(r[0]): str(r[2]) for r in rows if r[2]}
        baseline = await store.get_baseline(s, MPD_BASELINE_KEY)
        previous = await store.get_baseline(s, MPD_PREVIOUS_KEY)
    exp.mpd_image_id = (baseline or {}).get("value") or None
    exp.mpd_image_at = (baseline or {}).get("recorded_at")
    exp.mpd_image_previous = (previous or {}).get("value") or None
    exp.add(
        mpd_expectations(
            rooms, tag_ref=settings.mpd_image_tag, image_id=exp.mpd_image_id, warm_done=True,
            image_id_previous=exp.mpd_image_previous, names=room_names,
        )
    )
    # Friend Houses' Tor daemon: always expected, running or stopped, so a
    # container under its name is never "unknown" and never runs another
    # image (domovoi/friend_houses/service.py decides which).
    from domovoi.friend_houses import service as fh_service

    if docker_names.loaded() and docker_names.decision(docker_names.CORE, docker_names.FH_GROUP) is None:
        # Docker wasn't answering at boot: decide now, so the guard expects
        # the names Friend Houses will use (an older core's adopted, bare).
        try:
            await docker_names.adopt_core_legacy()
        except Exception as e:  # noqa: BLE001 — tried again next check
            log.warning("container guard: Friend Houses' names not decided yet: %s", e)

    async with guard.session_factory() as s:
        tor_baseline = await store.get_baseline(s, TOR_BASELINE_KEY)
        listener_baseline = await store.get_baseline(s, LISTENER_BASELINE_KEY)
        direct_baseline = await store.get_baseline(s, DIRECT_BASELINE_KEY)
        photos_baseline = await store.get_baseline(s, PHOTOS_BASELINE_KEY)
    exp.add(photos_decoder_expectations(
        image_id=(photos_baseline or {}).get("value") or None,
        hold=holds.held(fh_service.GUARD_HOLD),
    ))
    exp.add([
        *tor_expectations(
            running=fh_service.tor_wanted(),
            image_id=(tor_baseline or {}).get("value") or None,
            hold=holds.held(fh_service.GUARD_HOLD),
        ),
        listener_expectation(
            image_id=(listener_baseline or {}).get("value") or None,
            hold=holds.held(fh_service.GUARD_HOLD),
        ),
        direct_expectation(
            image_id=(direct_baseline or {}).get("value") or None,
            hold=holds.held(fh_service.GUARD_HOLD),
        ),
    ])
    plugin_rows = await reg.list_plugins()
    # Plugins' decode-only containers: the core's own, before the plugins'
    # declared ones (the first claim wins).
    from domovoi.plugins_runtime import isolated as _isolated

    left_behind = sorted(_isolated.LEFT_BEHIND)
    decoder_slugs = [r.slug for r in plugin_rows
                     if isinstance((getattr(r, "manifest", None) or {}).get("isolated"), dict)]
    decoder_slugs += [s_ for s_ in left_behind if s_ not in decoder_slugs]
    decoder_ids: dict[str, str | None] = {}
    if decoder_slugs:
        async with guard.session_factory() as s:
            for slug in decoder_slugs:
                b = await store.get_baseline(s, DECODER_BASELINE_PREFIX + slug)
                decoder_ids[slug] = (b or {}).get("value") or None
    exp.add(decoder_expectations(plugin_rows, decoder_ids, left_behind))
    expected, names, unwatched = await plugin_expectations(
        plugin_rows, dict(LOADER.loaded),
        pending_restart=set(LOADER.pending_restart),
        image_present=getattr(guard.docker, "image_present", None),
    )
    exp.add(expected)
    exp.plugin_names = names
    exp.unwatched_plugins = unwatched
    return exp


# ─── the music player image baseline ──────────────────────────────────────

# How the baseline moved, by what vouched for the new image: the
# container_guard_baselines.source written, and the line on Settings → Health.
MPD_SOURCES = {
    "provision": "provision",
    "update": "update-unit:record",
}
MPD_NOTES = {
    "provision": "rebuilt by Domovoi's installer (provision.sh); adopted",
    "update": "rebuilt by the update unit (its record names the image); adopted",
    "admin": "kept by an admin who cleared the tag's incident after review; adopted",
}


async def _move_baseline(s: Any, image_id: str, source: str, previous: str | None) -> None:
    """Record ``image_id`` as the music player image, keeping the one it
    replaces as the previous build (rooms still on it are recreated, not
    reported)."""
    if previous and previous != image_id:
        await store.set_baseline(s, MPD_PREVIOUS_KEY, previous, "previous")
    await store.set_baseline(s, MPD_BASELINE_KEY, image_id, source)


def _take_on(exp: ExpectedSet, image_id: str, *, previous: str | None) -> None:
    """The expected set of this check, with ``image_id`` as the music
    player image (the rooms' expectations too)."""
    from datetime import datetime, timezone

    exp.mpd_image_id = image_id
    exp.mpd_image_at = datetime.now(timezone.utc)
    if previous and previous != image_id:
        exp.mpd_image_previous = previous
    for name, e in list(exp.containers.items()):
        if e.role == "mpd" and e.owner == "core":
            exp.containers[name] = dataclasses.replace(
                e, image_id=image_id,
                image_id_previous=(exp.mpd_image_previous
                                   if exp.mpd_image_previous != image_id else None),
            )


def _is_mpd_image_finding(key: str, container: str | None, prefix: str | None) -> bool:
    """A tamper finding about the music player image: the tag's, or a
    room's container (named with the music player prefix)."""
    if container is None:
        return key.startswith("tamper:mpd-image:")
    return bool(prefix) and container.startswith(prefix or "") and key.startswith("tamper:image:")


def _forget_previous(exp: ExpectedSet) -> None:
    """This check's expected set without Domovoi's previous build."""
    exp.mpd_image_previous = None
    for name, e in list(exp.containers.items()):
        if e.role == "mpd" and e.owner == "core" and e.image_id_previous:
            exp.containers[name] = dataclasses.replace(e, image_id_previous=None)


_BUILDERS = {"provision": "Domovoi's installer (provision.sh)", "update": "Domovoi's update"}


async def _note_vouched(s: Any, image_id: str, by: str, prefix: str | None) -> list[int]:
    """The open music player image incidents about exactly ``image_id``,
    which a root-owned record of Domovoi's own rebuild names: each gets a
    sentence saying so, and stays open for the admin (a record can be
    written by anyone in the docker group, so it never lifts a freeze by
    itself)."""
    who = _BUILDERS.get(by, by)
    note = (f"{who} recorded building this image ({image_id[:19]}) in its root-owned "
            "record; check that nobody built it by hand, then clear.")
    out: list[int] = []
    for row in await store.open_incidents(s):
        if row["class"] != TAMPER or row["kind"] != "image":
            continue
        if (row.get("found") or {}).get("image_id") != image_id:
            continue
        if not _is_mpd_image_finding(row["incident_key"], row.get("container"), prefix):
            continue
        if await store.note_incident(s, int(row["id"]), note):
            log.warning("container guard: incident #%s: %s recorded building %s; left for the admin",
                        row["id"], who, image_id[:19])
            out.append(int(row["id"]))
    return out


async def adopt_cleared_tag(s: Any, incident: dict[str, Any], tag_id: str | None) -> str | None:
    """An admin just cleared an incident (the clear route, in its
    transaction). When it was the music player TAG's own finding
    (``tamper:mpd-image:<id>``: "The music player image was replaced
    outside Domovoi") and the tag names that very image right now
    (``tag_id``, read by the caller), the admin chose to keep it: it becomes
    the baseline ("admin-cleared"), the one it replaces kept as Domovoi's
    previous build, so the next room set up from it isn't reported. Once,
    here, and nowhere else: a room's incident covers only that container,
    and an image the tag no longer names is not adopted. Returns the image
    adopted, or None."""
    key = str(incident.get("incident_key") or "")
    if incident.get("container") is not None or not key.startswith("tamper:mpd-image:"):
        return None
    image_id = key.removeprefix("tamper:mpd-image:")
    if not _IMAGE_ID_RE.match(image_id) or tag_id != image_id:
        return None
    current = await store.get_baseline(s, MPD_BASELINE_KEY)
    previous = (current or {}).get("value")
    if previous == image_id:
        return None
    await _move_baseline(s, image_id, "admin-cleared", previous)
    get_guard().mpd_note = MPD_NOTES["admin"]
    log.warning("container guard: music player image %s kept by the admin's clear of #%s; it was %s",
                image_id[:19], incident.get("id"), str(previous)[:19])
    return image_id


def _mpd_prefix_setting() -> str | None:
    from domovoi.config import settings

    return settings.mpd_container_prefix or None


async def note_tor_image(image_id: str) -> None:
    """Record the Friend Houses Tor image the core just built as the one its
    container may run (domovoi/friend_houses/tor_runtime.py). Only the core
    builds it, so every build moves the baseline; any other image under the
    container is reported (rule T1)."""
    guard = get_guard()
    async with guard.session_factory() as s:
        await store.set_baseline(s, TOR_BASELINE_KEY, image_id, "core-build")


async def note_listener_image(image_id: str) -> None:
    """Record the Friend Houses listener image the core just built
    (domovoi/friend_houses/listener_runtime.py), like :func:`note_tor_image`."""
    guard = get_guard()
    async with guard.session_factory() as s:
        await store.set_baseline(s, LISTENER_BASELINE_KEY, image_id, "core-build")


async def note_direct_image(image_id: str) -> None:
    """Record the fast-transfer helper image the core just built
    (domovoi/friend_houses/direct_runtime.py), like :func:`note_tor_image`."""
    guard = get_guard()
    async with guard.session_factory() as s:
        await store.set_baseline(s, DIRECT_BASELINE_KEY, image_id, "core-build")


async def direct_image_record() -> str | None:
    """The fast-transfer helper image ID on record (:func:`note_direct_image`)."""
    guard = get_guard()
    async with guard.session_factory() as s:
        b = await store.get_baseline(s, DIRECT_BASELINE_KEY)
    return (b or {}).get("value") or None


async def note_photos_image(image_id: str) -> None:
    """Record the friend photos decoder image the core just built
    (domovoi/friend_houses/photo_decoder.py), like :func:`note_direct_image`."""
    guard = get_guard()
    async with guard.session_factory() as s:
        await store.set_baseline(s, PHOTOS_BASELINE_KEY, image_id, "core-build")


async def photos_image_record() -> str | None:
    """The friend photos decoder image ID on record (:func:`note_photos_image`)."""
    guard = get_guard()
    async with guard.session_factory() as s:
        b = await store.get_baseline(s, PHOTOS_BASELINE_KEY)
    return (b or {}).get("value") or None


async def note_decoder_image(slug: str, image_id: str) -> None:
    """Record the decode-only image the core just built for plugin ``slug``
    (domovoi/plugins_runtime/isolated.py), like :func:`note_tor_image`."""
    guard = get_guard()
    async with guard.session_factory() as s:
        await store.set_baseline(s, DECODER_BASELINE_PREFIX + slug, image_id, "core-build")


async def tor_image_record() -> str | None:
    """The Friend Houses Tor image ID on record (:func:`note_tor_image`):
    tor_runtime runs no image the guard has no record of."""
    guard = get_guard()
    async with guard.session_factory() as s:
        b = await store.get_baseline(s, TOR_BASELINE_KEY)
    return (b or {}).get("value") or None


async def listener_image_record() -> str | None:
    """The Friend Houses listener image ID on record (:func:`note_listener_image`)."""
    guard = get_guard()
    async with guard.session_factory() as s:
        b = await store.get_baseline(s, LISTENER_BASELINE_KEY)
    return (b or {}).get("value") or None


async def decoder_image_record(slug: str) -> str | None:
    """The decode-only image ID on record for plugin ``slug``: the core
    runs no decoder image the guard has no record of."""
    guard = get_guard()
    async with guard.session_factory() as s:
        b = await store.get_baseline(s, DECODER_BASELINE_PREFIX + slug)
    return (b or {}).get("value") or None


async def note_mpd_image(image_id: str | None, *, built: bool) -> str:
    """Record or check the music player image the core runs rooms from.

    Called by ``mpd_provisioner.ensure_image`` at boot (and by the admin's
    rebuild). ``built``: the core just built it, so it is the baseline.
    Otherwise the existing image is adopted when there is no baseline yet
    (the first boot with the guard), or when Domovoi's installer or the
    update unit rebuilt it (:func:`mpd_rebuild_evidence`: a root-owned
    record says so, or on an update-unit host the unit's record can't be
    read). Any other change is left for the guard's check to report (and
    for an admin to keep by clearing the tag's incident,
    :func:`adopt_cleared_tag`): the image under the tag is not the one
    Domovoi built. Whenever the baseline moves, the one it replaces is kept
    as the previous build. Returns what it did
    ("built", "adopted", "same", "provision", "update", "unverified",
    "changed", "unrecorded")."""
    if not image_id:
        return "unrecorded"
    guard = get_guard()
    try:
        async with guard.session_factory() as s:
            current = await store.get_baseline(s, MPD_BASELINE_KEY)
            previous = (current or {}).get("value")
            if built:
                await _move_baseline(s, image_id, "core-build", previous)
                return "built"
            if current is None:
                await store.set_baseline(s, MPD_BASELINE_KEY, image_id, "first-seen")
                return "adopted"
            if current["value"] == image_id:
                return "same"
            evidence = await asyncio.to_thread(
                mpd_rebuild_evidence, current.get("recorded_at"), image_id,
            )
            if evidence in ("provision", "update-record"):
                by = "provision" if evidence == "provision" else "update"
                await _move_baseline(s, image_id, MPD_SOURCES[by], previous)
                await _note_vouched(s, image_id, by, _mpd_prefix_setting())
                verified = await asyncio.to_thread(built_from_verified_copy, by, image_id)
                guard.mpd_note = await _settle_adoption(s, image_id, by, verified, previous)
                return by
            if evidence in ("finished", "in-flight"):
                await _move_baseline(s, image_id, f"update-unit:{evidence}", previous)
                await _flag_adoption(s, image_id, f"update-unit:{evidence}", previous)
                guard.mpd_note = f"rebuilt by the update unit ({evidence}); adopted" + _FLAGGED_NOTE
                return "update"
            if evidence is not None:
                await _move_baseline(s, image_id, f"unverified:{evidence}", previous)
                await _flag_adoption(s, image_id, f"unverified:{evidence}", previous)
                guard.mpd_note = (
                    "changed while the core was down; the update unit's record of the "
                    f"run can't be read ({evidence}), so it was adopted unverified" + _FLAGGED_NOTE
                )
                log.warning("container guard: music player image %s adopted unverified (%s)",
                            image_id[:19], evidence)
                return "unverified"
            guard.mpd_note = "changed outside Domovoi (reported)"
            log.error(
                "container guard: the music player image (%s) is not the one Domovoi "
                "built (%s); the next check reports it", image_id[:19], str(current["value"])[:19],
            )
            return "changed"
    except Exception as e:  # noqa: BLE001 — the first check writes it instead
        log.warning("container guard: music player image not recorded yet: %s", e)
        if built:
            guard.pending_baseline = (image_id, "core-build")
        return "unrecorded"


_UNIT_BUSY = frozenset({"activating", "active", "deactivating", "reloading"})


def mpd_rebuild_evidence(recorded_at: Any, image_id: str | None = None) -> str | None:
    """Blocking. Why a changed music player image (``image_id``, what the
    tag names now) is Domovoi's own rebuild, or None (no evidence: the
    guard reports it).

    * ``provision`` — Domovoi's installer (scripts/linux/provision.sh, run
      by Setup on Windows, a repair included) recorded building exactly
      this image after the baseline was recorded
      (:func:`provision_evidence`);
    * ``update-record`` — the update unit's rebuild-mpd step recorded
      building exactly this image after the baseline was recorded
      (:func:`update_record_evidence`);
    * ``finished`` — the update unit's record of a finished run says it
      rebuilt the image (``mpd_changed``) after the baseline was recorded,
      and that run left no record of which image it built (an update script
      from before 2026-10-25);
    * ``in-flight`` — the record of the run under way (``status: running``,
      which the unit writes before it rebuilds and starts the core) says
      ``mpd_changed`` and names the SHA this core runs: ``to_sha`` for the
      update itself, ``from_sha`` for its rollback (rollback-mpd rebuilds
      the old image and the core starts on the previous SHA); again only
      when that run recorded no image;
    * ``record-missing:<why>`` (``unit-running`` when systemd says the unit
      is running) — this host has the update unit but its record can't be
      read. Adopted without paging, and said so on the status. This opens
      no hole an attacker without root has: the record lives in the
      root-owned /var/lib/domovoi-update, so only root can remove or spoil
      it, and replacing the image needs Docker access, which is root's
      equal and outside what the guard can stop anyway; a change while the
      core runs is still caught by the tag and per-room checks.

    A READABLE record that doesn't say so is no evidence: an update that
    didn't touch the music player never vouches for a new image, a run that
    recorded the image it built vouches for that image alone, and the
    installer's record vouches only for the image it names."""
    from domovoi import git_version, self_restart

    if image_id:
        by = vouched_rebuild(recorded_at, image_id)
        if by == "provision":
            return "provision"
        if by == "update":
            return "update-record"
    try:
        last, problem = git_version.load_last_update()
    except Exception:  # noqa: BLE001
        last, problem = None, "unreadable"
    if isinstance(last, dict):
        if not last.get("mpd_changed"):
            return None
        if _run_recorded_its_build(last):
            # That run named the image it built, and it isn't this one.
            return None
        if last.get("status") == "running":
            running = git_version.boot_sha().removesuffix("-dirty")
            if running and running != "unknown":
                for sha in (last.get("to_sha"), last.get("from_sha")):
                    if isinstance(sha, str) and sha.startswith(running):
                        return "in-flight"
            return None
        return "finished" if _stamped_after(last.get("finished_at"), recorded_at) else None
    try:
        installed = self_restart.update_unit_installed()
    except Exception:  # noqa: BLE001
        installed = False
    if not installed:
        return None
    try:
        state = self_restart.update_unit_state()
    except Exception:  # noqa: BLE001
        state = None
    if state in _UNIT_BUSY:
        return "record-missing:unit-running"
    return f"record-missing:{problem or 'unreadable'}"


def _parse_stamp(stamp: Any) -> Any:
    """``YYYY-MM-DDTHH:MM:SSZ`` (as the root scripts write it) as an aware
    datetime, or None."""
    from datetime import datetime, timezone

    if not isinstance(stamp, str):
        return None
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _aware(value: Any) -> Any:
    """A datetime with a zone (UTC when it had none), or None."""
    from datetime import datetime, timezone

    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _stamped_after(stamp: Any, recorded_at: Any) -> bool:
    """Whether ``stamp`` (``YYYY-MM-DDTHH:MM:SSZ``, as the root scripts write
    it) is at or after the baseline's ``recorded_at`` (None: no baseline
    time to compare, so any valid stamp is after)."""
    when = _parse_stamp(stamp)
    if when is None:
        return False
    if recorded_at is None:
        return True
    at = _aware(recorded_at)
    return at is not None and when >= at


# What scripts/linux/provision.sh writes each time it builds the music
# player image, and what the update unit's rebuild-mpd step
# (scripts/linux/apply-update.sh) writes each time it does: root's, 0644,
# each in its own root-owned state directory. Not settings: the .env is the
# service user's, and the evidence must stay where only root writes.
PROVISION_MPD_RECORD = "/var/lib/domovoi-provision/mpd-image.json"
UPDATE_MPD_RECORD = "/var/lib/domovoi-update/mpd-image.json"
_RECORD_MAX_BYTES = 4096
_IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")


def _root_only(st: os.stat_result) -> bool:
    """A file or directory only root can change: root's, and not writable
    by its group or anyone else."""
    return st.st_uid == 0 and not (st.st_mode & 0o022)


def _trusted_record(path: Path) -> bool:
    """Blocking. Whether ``path`` is a regular file (not a link) that only
    root can have written: it and its directory are root's alone. Never on
    Windows, which has no provision.sh, no update unit and no such owners."""
    if sys.platform == "win32":
        return False
    try:
        st = os.lstat(path)
        parent = os.stat(path.parent)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and _root_only(st) and _root_only(parent)


def _read_root_record(where: str) -> dict | None:
    """Blocking. The JSON object in a record only root can have written, or
    None (missing, not root's alone, oversized, unreadable, not an object)."""
    path = Path(where)
    if not _trusted_record(path):
        return None
    try:
        with path.open("rb") as f:
            raw = f.read(_RECORD_MAX_BYTES + 1)
        doc = json.loads(raw.decode("utf-8")) if len(raw) <= _RECORD_MAX_BYTES else None
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _record_vouches(where: str, by: str, recorded_at: Any, image_id: str) -> bool:
    if not _IMAGE_ID_RE.match(image_id or ""):
        return False
    doc = _read_root_record(where)
    if doc is None or doc.get("by") != by or doc.get("image_id") != image_id:
        return False
    return _stamped_after(doc.get("built_at"), recorded_at)


def provision_evidence(recorded_at: Any, image_id: str) -> bool:
    """Blocking. True when the installer's record (:data:`PROVISION_MPD_RECORD`)
    says it built exactly ``image_id``, at or after the baseline's
    ``recorded_at``. Anything else is no evidence: a missing, unreadable or
    malformed record, one root doesn't own alone, one that names another
    image (a ``docker build`` by hand after the installer's) or an older
    build (the installer's image re-tagged after a later one)."""
    return _record_vouches(PROVISION_MPD_RECORD, "provision", recorded_at, image_id)


def update_record_evidence(recorded_at: Any, image_id: str) -> bool:
    """Blocking. The same for the update unit's record
    (:data:`UPDATE_MPD_RECORD`, ``"by": "update"``), which its rebuild-mpd
    step writes right after the build, while the core is stopped: before
    any room's player can be created from the new image."""
    return _record_vouches(UPDATE_MPD_RECORD, "update", recorded_at, image_id)


# ─── adoptions an admin should look at (security review round 7, G2) ─────
#
# A root-owned record says which root run built an image; it doesn't say
# what that run built it FROM. A build from the checkout's working tree
# (a rollback's, an older script's) read a Dockerfile.mpd the service user
# can edit. So an adoption is quiet only when the record says the build
# input was root's verified copy of the commit (``"input":
# "verified-copy"``, provision.sh and apply-update.sh since round 7);
# every other adoption (a record without it, the update unit's run record,
# an unverified one) takes the image on as before AND opens an amber
# failure incident, ``kind`` "adopted", that stays open until an admin
# acknowledges it. It never freezes anything.
#
# One exception, a routine update (:func:`routine_update_build`): the
# update unit's own record names exactly this image and the commit this
# core runs. Every house sees that once, at its first update into 1.5.0:
# the run is driven by the update verifier installed before it, whose
# verified copy didn't hold Dockerfile.mpd yet, so rebuild-mpd read the
# checkout. That gets a calm line on Settings -> Health and the log, no
# incident. A rollback's build (the record names the commit that failed,
# not the one running), the installer's, the unit's run record without an
# image record, and an unreadable record keep the amber incident. So does
# any unverified update build after a verified one was recorded once
# (:data:`MPD_VERIFIED_SEEN_KEY`).
ADOPTED_KIND = "adopted"
VERIFIED_INPUT = "verified-copy"
ROUTINE_UPDATE_NOTE = (
    "Updated the music player for this version. Nothing to do unless you changed its "
    "files yourself (this one build read domovoi/Dockerfile.mpd from the checkout, as "
    "every house's first update into 1.5.0 does; docs/CONTAINER_GUARD.md)"
)


def routine_update_build(image_id: str) -> bool:
    """Blocking. Whether the update unit's record (:data:`UPDATE_MPD_RECORD`)
    says it built exactly ``image_id`` for the commit this core runs (its
    ``to_sha`` starts with :func:`git_version.boot_sha`): a forward update's
    rebuild, not a rollback's (whose record names the commit that failed)
    and not one this core can't tie to itself (an unknown boot SHA)."""
    from domovoi import git_version

    doc = _read_root_record(UPDATE_MPD_RECORD)
    if doc is None or doc.get("by") != "update" or doc.get("image_id") != image_id:
        return False
    running = git_version.boot_sha().removesuffix("-dirty")
    to_sha = doc.get("to_sha")
    if not running or running == "unknown" or not _SHA_RE.match(running):
        return False
    return isinstance(to_sha, str) and _SHA_RE.match(to_sha) is not None and to_sha.startswith(running)


_SHA_RE = re.compile(r"[0-9a-f]{7,40}\Z")

# The calm line is for the house's first update into 1.5.0 only. Once any
# record has said a build read root's verified copy, this house's update
# verifier copies Dockerfile.mpd, so an update build that didn't read it is
# the abnormal case the amber incident is for: the marker (a baseline row,
# value = the verified image, source = whose build) closes the calm path
# for good. Never removed.
MPD_VERIFIED_SEEN_KEY = "mpd_verified_build_seen"


def _provision_record_verified() -> bool:
    """Blocking. Whether the installer's record says its build read root's
    verified copy (a 1.5.0 install or repair: its update verifier is the
    new one too)."""
    doc = _read_root_record(PROVISION_MPD_RECORD)
    return doc is not None and doc.get("by") == "provision" and doc.get("input") == VERIFIED_INPUT


async def _verified_build_seen(s: Any) -> bool:
    """Whether a verified music player build has been recorded once for
    this house: the marker, or the installer's record saying so (which
    sets the marker). Unreadable counts as seen: then it is flagged."""
    try:
        if await store.get_baseline(s, MPD_VERIFIED_SEEN_KEY) is not None:
            return True
        doc_ok = await asyncio.to_thread(_provision_record_verified)
    except Exception:  # noqa: BLE001
        return True
    if doc_ok:
        doc = await asyncio.to_thread(_read_root_record, PROVISION_MPD_RECORD)
        await store.set_baseline(s, MPD_VERIFIED_SEEN_KEY, str((doc or {}).get("image_id") or "?"),
                                 MPD_SOURCES["provision"])
    return doc_ok


async def _settle_adoption(
    s: Any, image_id: str, by: str, verified: bool, previous: str | None,
) -> str:
    """After Domovoi's own rebuild (``by``) was taken on: the amber
    incident when nothing says the build read a verified copy, except a
    routine update's (see above). Returns the Health line."""
    if verified:
        await store.set_baseline(s, MPD_VERIFIED_SEEN_KEY, image_id, MPD_SOURCES[by])
        return MPD_NOTES[by]
    if by == "update" and not await _verified_build_seen(s):
        try:
            routine = await asyncio.to_thread(routine_update_build, image_id)
        except Exception:  # noqa: BLE001 — then it is flagged
            routine = False
        if routine:
            log.info("container guard: music player image %s rebuilt by this version's update "
                     "from the checkout (the previous update verifier's copy had no "
                     "Dockerfile.mpd); taken on, nothing to acknowledge", image_id[:19])
            return ROUTINE_UPDATE_NOTE
    await _flag_adoption(s, image_id, MPD_SOURCES[by], previous)
    return MPD_NOTES[by] + _FLAGGED_NOTE


def built_from_verified_copy(by: str, image_id: str) -> bool:
    """Blocking. Whether root's record of ``by``'s build (``provision`` or
    ``update``) names exactly ``image_id`` and says it was built from root's
    verified copy of the commit."""
    where = {"provision": PROVISION_MPD_RECORD, "update": UPDATE_MPD_RECORD}.get(by)
    if where is None:
        return False
    doc = _read_root_record(where)
    return doc is not None and doc.get("image_id") == image_id and doc.get("input") == VERIFIED_INPUT


def adoption_finding(image_id: str, how: str, previous: str | None) -> Finding:
    """The amber incident an adoption opens when nothing says the image was
    built from a verified copy (see above)."""
    from domovoi.container_guard.model import SEVERITY_WARN

    return Finding(
        key=f"failure:mpd-adopted:{image_id}",
        cls=FAILURE,
        kind=ADOPTED_KIND,
        severity=SEVERITY_WARN,
        container=None,
        owner="core",
        label="the music player image",
        summary=(
            f"The music player image was rebuilt and taken on as Domovoi's ({how}), but not "
            "from a verified copy of Domovoi's code. Check that nobody changed "
            "domovoi/Dockerfile.mpd by hand (docs/CONTAINER_GUARD.md), then acknowledge."
        ),
        expected={"image_id": previous},
        found={"image_id": image_id, "adopted": how},
    )


async def _flag_adoption(s: Any, image_id: str, how: str, previous: str | None) -> None:
    iid, created = await store.open_incident(s, adoption_finding(image_id, how, previous))
    if created:
        log.warning("container guard: incident #%s: music player image %s taken on (%s) "
                    "without a verified build input; flagged for an admin", iid, image_id[:19], how)


_FLAGGED_NOTE = "; flagged for an admin to check (not built from a verified copy)"


def vouched_rebuild(recorded_at: Any, image_id: str) -> str | None:
    """Blocking. Which of Domovoi's own root-run builds recorded building
    exactly ``image_id`` after the baseline: ``provision``, ``update``, or
    None (a build by anyone else)."""
    if provision_evidence(recorded_at, image_id):
        return "provision"
    if update_record_evidence(recorded_at, image_id):
        return "update"
    return None


def _run_recorded_its_build(last: dict) -> bool:
    """Whether the update unit's record of its last run sits beside a
    record of the music player image that run built (the same
    ``started_at``): then that image, and only that one, is vouched for."""
    started = last.get("started_at")
    if not isinstance(started, str):
        return False
    doc = _read_root_record(UPDATE_MPD_RECORD)
    return doc is not None and doc.get("by") == "update" and doc.get("run_started_at") == started


def rebuild_hint(found_id: str, recorded_at: Any) -> str | None:
    """Blocking. The sentence a music player image incident gets when the
    update unit's root-owned result says its last run probably made this
    image without saying which one it made: that run rebuilt the music
    player (``mpd_changed: true``), left no record of the image it built
    (an update script from before 2026-10-25, or one that couldn't read
    the ID), and finished after the image Domovoi expected was recorded
    (or is still going). Nothing Docker says about the image counts (its
    ``Created`` time is whatever the builder chose). None whenever a record
    names another image built since the baseline (the installer's, or the
    update's): then something else explains the tag. The words ask for a
    check before the clear; they never say it is safe."""
    from domovoi import git_version

    try:
        last, _ = git_version.load_last_update()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(last, dict) or not last.get("mpd_changed"):
        return None
    if _run_recorded_its_build(last):
        return None
    for where in (UPDATE_MPD_RECORD, PROVISION_MPD_RECORD):
        doc = _read_root_record(where)
        if (doc is not None and doc.get("image_id") != found_id
                and _stamped_after(doc.get("built_at"), recorded_at)):
            return None
    running = last.get("status") == "running"
    if not running and not _stamped_after(last.get("finished_at"), recorded_at):
        return None
    start = _parse_stamp(last.get("started_at"))
    if start is None:
        return None
    at = start.strftime("%Y-%m-%d %H:%M UTC")
    if last.get("mpd_record") == "unconfirmed":
        # It built, but the ID its build wrote and root's look at the tag
        # didn't agree (apply-update.sh record_mpd_image): it can't say.
        said = f"Domovoi's update at {at} couldn't confirm which image it built"
    else:
        said = (f"Domovoi's update at {at} rebuilt the music player image without "
                "recording which image it built")
    return (
        f"{said}, so this may be that rebuild: check that nobody built or tagged "
        "domovoi-mpd:latest by hand (docs/CONTAINER_GUARD.md, \"Reviewing and clearing\"), "
        "then clear."
    )


SEARXNG_START_UNIT = "domovoi-searxng-start.service"


def _transient_unit_active(unit: str) -> bool:
    """Blocking. Whether a systemd unit is running (a plain read, no sudo);
    False without systemd."""
    import shutil
    import sys

    if sys.platform == "win32":
        return False
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return False
    try:
        proc = subprocess.run(
            [systemctl, "show", "--property=ActiveState", "--value", unit],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and proc.stdout.strip() in _UNIT_BUSY


_GUARD: ContainerGuard | None = None


def get_guard() -> ContainerGuard:
    """The core process's guard (created on first use)."""
    global _GUARD
    if _GUARD is None:
        _GUARD = ContainerGuard()
    return _GUARD


def reset_guard(guard: ContainerGuard | None = None) -> None:
    """Replace the process's guard (tests; a re-entered lifespan)."""
    global _GUARD
    _GUARD = guard
