"""Core playback-state sweeper — the core half of the state-sweeper
split (design §4.7, locked 9).

Reconciles two pieces of per-room playback state against what each
room's MPD is *actually* doing, catching the one cleanup case the
dispatch paths can't: a track (or the last track of a queue) ending on
its own. MPD silently goes to ``state=stop`` with no event pushed back
to the core, so:

* **Now-playing stamps** (:data:`domovoi.now_playing.NOW_PLAYING`) go
  stale — the dashboard would keep showing an external source pill.
  Eviction rule per stamp: MPD state not play/pause, OR
  ``currentsong.file`` no longer equals the stamp's canonical
  "what's playing" field (``data["stream_url"]`` by convention).
* **The Pi keeps rendering silence**: MPD's httpd output is
  ``always_on``, so on a natural end the Pi's mpg123 never exits and
  its music LED never clears. ``_sweep_pi_music`` watches every room
  the core has told to play (``resumable_music``) and, once its MPD
  leaves play/pause, sends a one-shot ``music_stop`` frame.

Provider-specific staleness (e.g. expiring ~6 h stream tokens) is NOT
this worker's job — the owning plugin runs its own tick and calls
``NOW_PLAYING.clear(room, source=<its own>)`` (design §4.7 split).

Skipped under ``USE_STUBS=true`` — the suite doesn't run real MPD
daemons; the tick itself is unit-tested with patched clients.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from domovoi import stream_watchdog
from domovoi.clients.mpd import get_mpd_client_for
from domovoi.music_pause import paused_by_person
from domovoi.now_playing import NOW_PLAYING
from domovoi.workers.base import Worker

log = logging.getLogger(__name__)

#: A room told to play that has not played for this long has failed.
NEVER_PLAYED_SEC = 60.0


class PlaybackStateSweeper(Worker):
    # Declarative registration (design §4.5). Suppressed under stubs —
    # the suite doesn't run real MPD daemons; the tick is unit-tested
    # with patched clients (dossier §7 inv. 5).
    name = "playback_state_sweeper"
    enabled_setting = None
    interval_setting = "playback_sweeper_interval_sec"
    stub_suppressed = True

    def __init__(self, app: Any) -> None:
        self.app = app
        # Rooms whose MPD we've actually observed playing/paused this run.
        # Guards `_sweep_pi_music` against stopping a room in the brief
        # window between arming playback and MPD catching up.
        self._music_seen_playing: set[str] = set()
        # Rooms told to play whose MPD has been stopped since (monotonic)
        # without ever having played.
        self._never_played_since: dict[str, float] = {}

    async def tick(self) -> int:
        """Sweep once. Returns the total number of entries pruned across
        the now-playing stamps. Also runs
        `_sweep_pi_music` (a satellite push, not folded into the count)."""
        pruned = 0
        pruned += await self._sweep_stamps()
        await self._sweep_pi_music()
        # Groups (domovoi/music_groups.py): a shared queue whose host's
        # player ran dry ends, and a member offline 30 minutes leaves.
        from domovoi import music_groups

        try:
            await music_groups.upkeep(self.app)
        except Exception as e:  # noqa: BLE001 — never stops the sweep
            log.warning("sweeper: groups upkeep failed: %s", e)
        # Listen along (domovoi/music_listeners.py): a phone silent for a
        # minute is dropped, and a host whose queue ran out stops its phones.
        from domovoi import music_listeners

        try:
            await music_listeners.upkeep(self.app)
        except Exception as e:  # noqa: BLE001 — never stops the sweep
            log.warning("sweeper: listen-along upkeep failed: %s", e)
        # A room whose player was playing when the core's start found it on
        # an older mpd.conf is made again once it stops, one per tick
        # (mpd_provisioner, "the settings a room's player was made with").
        from domovoi import mpd_provisioner

        try:
            await mpd_provisioner.retry_conf_pending()
        except Exception as e:  # noqa: BLE001 — never stops the sweep
            log.warning("sweeper: music player settings retry failed: %s", e)
        return pruned

    async def _sweep_stamps(self) -> int:
        pruned = 0
        for room_id in NOW_PLAYING.rooms():
            stamp = NOW_PLAYING.get(room_id)
            if stamp is None:
                continue
            try:
                client = get_mpd_client_for(room_id)
                state = await client.state()
                song = await client.current_song() or {}
            except Exception as e:
                log.debug(
                    "sweeper: MPD probe for room=%s (now-playing) failed: %s",
                    room_id, e,
                )
                continue
            stamped_file = stamp.data.get("stream_url")
            if state not in ("play", "pause") or song.get("file") != stamped_file:
                # Either condition means the stamp no longer reflects
                # reality; drop it so the UI affordances fall back cleanly.
                if NOW_PLAYING.clear(room_id, source=stamp.source):
                    pruned += 1
        if pruned:
            log.debug("sweeper: pruned %d stale now-playing stamp(s)", pruned)
        return pruned

    async def _sweep_pi_music(self) -> int:
        """Push a one-shot ``music_stop`` to a room's satellite once its
        MPD has run dry, so the Pi kills mpg123 and clears its music LED.

        ``resumable_music`` is set on every ``music_start`` (library,
        external stream, and playlist alike) and popped on an explicit
        stop, so it is exactly the set of rooms whose Pi is currently
        rendering music. For each, one MPD ``status`` round-trip: while
        it reports play/pause the room is left alone (and remembered as
        having played); once it leaves play/pause the playback has ended
        on its own, so we drop the resume intent + dashboard state and
        send the Pi a ``music_stop``.

        The ``_music_seen_playing`` guard means a room is only stopped
        after we've observed it actually playing — without it, the window
        between ``music_start`` (which sets ``resumable_music``) and MPD
        actually starting could read as "already stopped" and kill the
        music the instant it begins. Returns the number of rooms stopped."""
        resumable: dict[str, str] = getattr(
            self.app.state, "resumable_music", None
        ) or {}
        # Forget rooms no longer armed (an explicit stop popped them via the
        # streaming layer) so the seen-set can't leak across songs.
        self._music_seen_playing &= set(resumable.keys())
        for gone in set(self._never_played_since) - set(resumable.keys()):
            self._never_played_since.pop(gone, None)
        if not resumable:
            return 0
        sessions: dict[str, Any] = getattr(
            self.app.state, "active_sessions", None
        ) or {}
        stopped = 0
        for room_id in list(resumable.keys()):
            if stream_watchdog.watching(self.app, room_id):
                # Its watch decides, and asks; no time counted here meanwhile.
                self._never_played_since.pop(room_id, None)
                continue
            try:
                state = await get_mpd_client_for(room_id).state()
            except Exception as e:
                log.debug("pi-music sweep: MPD probe for room=%s failed: %s", room_id, e)
                continue
            if state in ("play", "pause"):
                self._music_seen_playing.add(room_id)
                self._never_played_since.pop(room_id, None)
                continue
            if room_id not in self._music_seen_playing:
                # Armed but never yet observed playing — MPD is probably
                # still catching up to the music_start. Don't stop early.
                if not self._never_played(room_id):
                    continue
                # ... but not for ever: the satellite is playing silence
                # with its ring lit.
                log.info("room=%s was told to play and never did; stopping it", room_id)
                self._never_played_since.pop(room_id, None)
                await stream_watchdog.give_up(self.app, room_id, clear_queue=False)
                stopped += 1
                continue
            # Confirmed natural end. Clear resume intent + dashboard state
            # BEFORE the send so a racing turn can't re-arm behind us.
            self._music_seen_playing.discard(room_id)
            resumable.pop(room_id, None)
            NOW_PLAYING.clear(room_id)
            target = sessions.get(room_id)
            if target is None:
                # No live WS (Pi dropped). Nothing to notify; the entry is
                # already cleared so we won't retry endlessly.
                continue
            try:
                await target._safe_send_text({"type": "music_stop"})
                stopped += 1
                log.info(
                    "room=%s music ended (mpd state=%s); sent music_stop to satellite",
                    room_id, state,
                )
            except Exception as e:
                log.debug("pi-music sweep: music_stop to room=%s failed: %s", room_id, e)
        return stopped

    def _never_played(self, room_id: str) -> bool:
        """Whether ``room_id``, told to play and found stopped, has been
        so for :data:`NEVER_PLAYED_SEC`. A start still being handed over, or
        music a person or its satellite stopped, is not counted."""
        from domovoi.streaming import satellite_music_silent

        pending = getattr(self.app.state, "pending_music_start", None) or {}
        if (
            room_id in pending
            or paused_by_person(self.app, room_id)
            or satellite_music_silent(self.app, room_id)
        ):
            self._never_played_since.pop(room_id, None)
            return False
        now = time.monotonic()
        return now - self._never_played_since.setdefault(room_id, now) >= NEVER_PLAYED_SEC
