"""WebSocket fanout + state poll loop + Postgres LISTEN bridge.

A single async task polls Postgres + the Domovoi server's admin
snapshot every ``WEB_POLL_INTERVAL_SEC`` seconds, diffs against the
previous snapshot, and pushes change events to subscribed WebSocket
clients. A second task runs ``LISTEN`` on a dedicated asyncpg
connection so events that need sub-second freshness — primarily
media-acquisition status flips — wake the snapshot pipeline immediately
instead of waiting for the next poll tick.

Channels emitted (core; enabled plugins add their own via manifest
``[[realtime]]`` entries — design §5.3):

* ``music.now_playing`` — per-room playback state (state + song)
* ``acquisitions`` — live rows in the generic media-acquisition queue
* ``satellites.presence`` — which rooms the Domovoi server counts as
  online (read from the admin snapshot when reachable; absent
  otherwise)
* ``satellites.wifi`` — per-room WiFi telemetry from the admin snapshot
* ``satellites.health`` — per satellite: when its latest health sample and
  outage report arrived, whether it is connected, the code version it
  reported and its upgrade's state (:func:`satellites_health_digest`);
  never a sample's content. The room cards re-read ``GET /api/rooms`` on it
* ``satellites.display`` — per-room screen/kiosk state video satellites
  report (display toggles, kiosk-browser death/recovery)
* ``satellites.media`` — which rooms show photo and video results on a
  screen now (1.5.0): ``{room: results id}``, a digest, never a caption;
  the kiosk page reads ``GET /api/satellites/{room}/media``
* ``satellites.pending`` — unprovisioned satellites presenting a USB
  adoption volume on the server (plug/unplug/status flips)
* ``people.last_seen`` — fires when a person's ``last_seen_at`` advances
* ``calendar.events`` — current 30-day window of events; emits any time
  the window changes
* ``library.indexer`` — library_tracks row count + newest added_at;
  fires when an indexer sweep inserts (upload / rescan) or a track is
  deleted, so the Library + Stats views refetch
* ``wake_words`` — the custom wake-word registry; fires on any
  wake_words mutation (web CRUD, a recorded clip landing via the
  Domovoi server's streaming path, a trainer status flip) so the Wake
  Words tab's clip-count / status pills refresh sub-second
* ``timers`` — every running timer and reminder in the house (the rows
  ``GET /api/timers`` lists, without its ``server_now``); fires when one
  is set, cancelled (by voice or from any dashboard) or goes off
* ``timer_fires`` — the timers and reminders that went off in the last
  hour (V018 fire history, newest first, at most 20) with where each was
  announced; fires when one goes off and as each room's announcement
  lands. Unmasked and whole, like ``timers``: this socket admits exactly
  the tier that reads the whole ledger over HTTP (rule F1,
  ``web.backend.api.satellites._READS_FIRE_LEDGER``)
* ``containers`` — the container guard's open and recent incidents in
  plain words, the banner every page shows and whether the freeze is on
  (V024, docs/CONTAINER_GUARD.md); fires on every incident write
* ``help_deliveries`` — results sent by voice to a person's phones in
  the last hour (a voice photo search's "Photos: …" chats; voice help's
  "Help: …" steps before 1.5.0) (V035: ``{id, person_id, thread_id,
  title, created_at}``,
  newest first, at most 20); fires when one is sent. A phone posts a
  notification for a row whose person is its owner ("This phone belongs
  to"); every other phone ignores it. Every socket gets it, so ``title``
  is never the chat's: "Photos from Domovoi" for a photo search's, else
  ``""`` (the app reads the rest from ``GET /api/help/deliveries``)
* ``chat`` — ``{"changed": <opaque digest>}``: a chat was written
  somewhere. Content-free (no count, time or id); each client reads its
  own thread list again
* ``lyrics`` — a digest of the lyrics tables (V021): counts, the newest
  ``updated_at`` and the lyrics workers' states. Never a title or a lyric:
  the words are household-tier HTTP reads (web/backend/api/lyrics.py); this
  only tells the Jobs card and a player that is still "looking for
  lyrics…" to read again
* ``room_battery`` — the phone rooms' batteries (V040,
  domovoi/room_battery.py): ``warnings``, the open low-battery warnings
  (``{id, room_id, name, threshold, percent, text, created_at}``, oldest
  first) of the rooms whose "Notify when the battery is low" is on, and
  ``rooms``, each phone room's last report (``{room_id, percent, charging,
  on_power}``); fires when a level, a warning or a room's switch changes.
  The phones' notification and the room cards ride it
* ``lists`` — the household's lists (V048, web/backend/api/lists.py): a
  digest (counts, id sums, the newest ``updated_at`` of lists and items),
  never a name or an item; fires on every list or item write, by voice or
  from any screen, and an open Lists page reads the lists again
* ``support_sessions`` — the satellite support sessions open now (1.5.0:
  ``{id, satellite_id, room_id, ends_at, state}``), from the admin
  snapshot; every page's "Support session open" banner rides it
* ``nav_layout`` — the household's web menu (V045, Settings → App layout):
  the layout ``GET /api/nav-layout`` returns, null for the default; fires
  when an admin saves or resets it, and every open dashboard redraws its
  sidebar. The same value is an open read over HTTP
* ``media_thumbs.ready`` — not a snapshot: pushed by the poster and
  thumbnail worker (``web/backend/api/media_thumbs.py``) as each picture
  is saved, ``{"data": {"items": [{kind, library_id, path, size?}]}}``
  naming it as the tile asked for it (``kind`` "poster" or "thumb"), so a
  tile showing a placeholder asks again

Snapshot diffs are coarse: we emit the full new value rather than a
field-level patch. The frontend rerenders on receipt; payloads are
small (a few KB each), and at 1.5s cadence the bandwidth is fine.

LISTEN/NOTIFY pipeline:

* Mutation sites (the core acquisition queue, web CRUD, voice adds)
  call ``SELECT pg_notify('<channel>', '<reason>')`` in the same
  transaction as their UPDATE/INSERT. Postgres delivers NOTIFY only
  on COMMIT, so a rollback never produces a phantom event.
* The web backend's ``ListenTask`` opens one long-lived asyncpg
  connection, runs ``LISTEN`` on every channel in the merged map
  (core + enabled plugins), and on each notification triggers the
  matching channel's snapshot through the existing diff-and-broadcast
  pipeline. Connection drops are recovered with exponential backoff;
  a plugin-registry change re-establishes the listener set live.
* The poll loop is still authoritative — LISTEN is an accelerator,
  not a replacement. If a notification is missed (network blip,
  asyncpg quirk), the next 1.5 s poll catches the change anyway.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from fastapi import WebSocket
from sqlalchemy import text

from domovoi import chat_access
from domovoi.config import settings as core_settings
from domovoi.db.session import connect_url
from domovoi.library_cover_version import cover_url

from web.backend import satellite_adoption, timer_fires
from web.backend.db import session_scope
from web.backend.domovoi_client import (
    fetch_admin_snapshot,
    get_cached_snapshot,
    service_auth_headers,
    set_cached_snapshot,
)

log = logging.getLogger(__name__)


# Default poll cadence. Env-tunable via WEB_POLL_INTERVAL_SEC.
DEFAULT_POLL_INTERVAL_SEC = 1.5

# The core's host media watcher (domovoi/host_media.py) NOTIFYs this with
# the changed libraries' setting names, as JSON (``["videos_dir"]``).
MEDIA_FILES_CHANGED_CHANNEL = "media_files_changed"


def invalidate_from_host(payload: str | None) -> list[str]:
    """Drop the cached listings of the core libraries a host media watcher
    said changed (``payload``: a JSON list of setting names, ``videos_dir``
    and so on); anything unreadable drops them all. Returns the library ids
    invalidated (``["*"]`` for all)."""
    from web.backend.api import listing_cache
    from web.backend.api.files_security import CORE_LIBRARIES

    try:
        names = json.loads(payload or "")
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ValueError("not a list of names")
    except (ValueError, TypeError):
        listing_cache.invalidate(None)
        return ["*"]
    by_attr = {attr: lib_id for lib_id, _label, _icon, attr, *_rest in CORE_LIBRARIES}
    done: list[str] = []
    for n in names:
        lib_id = by_attr.get(n)
        if lib_id is not None and lib_id not in done:
            listing_cache.invalidate(lib_id)
            done.append(lib_id)
    return done

# Maps a NOTIFY channel name (Postgres-side) to the realtime snapshot
# channel it should refresh. This dict holds the CORE channels only;
# plugin channels arrive via :func:`set_plugin_notify_channels` (design
# §5.3 — the web process wires them straight from manifest ``[[realtime]]``
# entries, never importing plugin code). The LISTEN task reads the merged
# view through :func:`notify_channel_map` to translate "this just changed
# in the DB" into "rerun this snapshot helper through the
# diff-and-broadcast pipeline."
NOTIFY_CHANNEL_TO_REALTIME: dict[str, str] = {
    # Generic media-acquisition queue (design §4.8). The core fires
    # `acquisitions_changed` on every enqueue/claim/done/fail; the web
    # Music page's Jobs readout rides the `acquisitions` realtime
    # channel. Provider plugins layer richer views on their own channels.
    "acquisitions_changed": "acquisitions",
    "calendar_changed": "calendar.events",
    # Playlists. Fires on create / rename / delete /
    # add-track / remove-track AND on a library_tracks.favorited
    # flip (since the virtual Favorites playlist's track_count
    # changes). One channel covers all three because the dashboard
    # refreshes the whole tab anyway — the payload is small.
    "playlists_changed": "playlists",
    # Library indexing. Fires from index_music_dir() whenever a sweep
    # inserts new rows (web Upload, voice "rescan", startup sweep with
    # fresh files). The Library tab + Stats refetch off the resulting
    # `library.indexer.changed` event so an upload surfaces the moment
    # indexing lands instead of after a timed guess.
    "library_changed": "library.indexer",
    # A library track's cover art changed (V059, domovoi/library_cover_version.py):
    # the Cover Art Archive wrote or cached it, an Undo took it out, or a
    # rescan found the file or its folder image changed. The resulting
    # `library.cover.changed` event names the tracks and their new
    # ``cover_v``, so a page or app swaps those pictures (the cover URL
    # carries ``?v=``) without re-reading whole lists.
    "library_cover_changed": "library.cover",
    # Custom wake words. Net-new realtime plumbing (the Voices
    # page it clones uses no realtime). Fires from THREE sites, each in
    # its own transaction: the web CRUD endpoints, the Domovoi server's
    # streaming clip-write (as each recorded positive clip bumps the
    # clip count), and the trainer worker (status flips). The Wake Words
    # tab subscribes via the resulting `wake_words.changed` event so the
    # live clip-count / status pills update without a poll-cadence lag.
    "wake_words_changed": "wake_words",
    # Spoken audio. `podcasts_changed` fires on any subscription /
    # episode / audiobook mutation (subscribe, unsubscribe, feed poll,
    # download landing, keep-N eviction, audiobook (re)index) so the
    # Podcasts + Audiobooks tabs refetch. `podcast_positions_changed` fires
    # on a resume-position save (browser or satellite) so a "continue"
    # affordance stays fresh across devices viewing the same library.
    "podcasts_changed": "podcasts",
    "podcast_positions_changed": "podcast_positions",
    # Videos. `video_positions_changed` fires on every resume-position
    # save/clear (browser or Android) so the Videos tab's "recently
    # played" strip stays fresh across clients viewing the same library.
    "video_positions_changed": "video_positions",
    # Models page pull jobs. Fires from web/backend/api/models.py's
    # pull task on each throttled progress write (and create / finish /
    # cancel) so the install progress bar tracks the Ollama download live
    # rather than on the poll cadence. The Models page subscribes via the
    # resulting `model_jobs.changed` event.
    "model_jobs_changed": "model_jobs",
    # Text chat. Fires on thread CRUD + each persisted message so a second
    # open dashboard's thread list stays fresh (the sending client renders
    # its own SSE stream and doesn't need the event).
    "chat_changed": "chat",
    # A video being watched in a chat (V064, domovoi/chat_video/runner.py):
    # each saved step and the pause for a voice turn. An open chat reads
    # the job again on `chat.video.changed`; the job's end (its reply in
    # the chat) fires `chat_changed` as any message does.
    "chat_video_changed": "chat.video",
    # Satellite media-prep builds (V004). Fires from the prepare/progress/
    # finish writes in web/backend/api/satellite_media.py so the card's
    # progress bar tracks the build live. Subscribers see the resulting
    # `satellites.media.changed` event.
    "satellite_media_jobs_changed": "satellites.media",
    # News. Fires on any topic/feed/item/briefing mutation (web CRUD,
    # the daily fetcher, a favorite toggle, a manual poll). The News page
    # subscribes via the resulting `news.changed` event and refetches the
    # selected person's topics / feeds / saved items / briefing.
    "news_changed": "news",
    # Timers and reminders. The core fires `timers_changed` when one is set
    # (TimerRepository.create), cancelled by voice (the timer and reminder
    # handlers) or goes off (pop_expired, only when a row fired); the web
    # fires it from both cancel routes. Home's timers section rides the
    # resulting `timers.changed` event.
    "timers_changed": "timers",
    # Timer fire history (V018). The core fires `timer_fires_changed` on
    # every ledger write — a timer going off, each room's announcement
    # being claimed / spoken / given up on, an acknowledgement, the fire
    # settling. The dashboard's alert stack and Home's "done" lines ride
    # the resulting `timer_fires.changed` event; Android's live
    # notifications too.
    "timer_fires_changed": "timer_fires",
    # The container guard (V024, docs/CONTAINER_GUARD.md). The core fires
    # `container_incidents_changed` when an incident opens, changes,
    # resolves, is acknowledged or cleared. Every page's banner, Home's
    # problems row and Android's notifications ride the resulting
    # `containers.changed` event (the household view: plain words, no
    # image references — an admin reads those over HTTP).
    "container_incidents_changed": "containers",
    # Results sent by voice to a person's phones (V035,
    # domovoi/help_desk/delivery.py: a voice photo search's since 1.5.0).
    # The app's notification rides the resulting `help_deliveries.changed`
    # event.
    "help_deliveries_changed": "help_deliveries",
    # A phone room's battery (V040, domovoi/room_battery.py): a new report
    # the core kept, a low-battery warning opening or closing, a room's
    # switches changing. The app's notification and the dashboard's room
    # list ride the resulting `room_battery.changed` event.
    "room_battery_changed": "room_battery",
    # Fonts an admin added for the house (V041, web/backend/api/fonts.py):
    # an editor on screen re-reads /api/fonts on `fonts.changed`.
    "fonts_changed": "fonts",
    # The household's web menu (V045, web/backend/api/nav_layout.py): a
    # save or reset in Settings → App layout redraws every open sidebar
    # on `nav_layout.changed`.
    "nav_layout_changed": "nav_layout",
    # Household lists (V048, domovoi/lists.py): every write, by voice (the
    # core's lists handler) or from the dashboard and the apps, fires
    # `lists_changed`; an open Lists page reads again on `lists.changed`.
    "lists_changed": "lists",
    # Media understanding (V078, domovoi/media_understanding/): the
    # runner's progress (at most every 10 s), its pause for a voice turn,
    # a catalogue walk, a switch or an excluded folder. Settings → Photos
    # and videos reads again on `media_understanding.changed`.
    "media_understanding_changed": "media_understanding",
    # A host media watcher's paths (domovoi/host_media.py, the Mac's
    # FSEvents): the payload names the core libraries that changed, their
    # cached listings are dropped here (:func:`invalidate_from_host`) and
    # `files.changed` tells the pages on screen.
    MEDIA_FILES_CHANGED_CHANNEL: "files",
}

# Plugin NOTIFY → realtime channel entries, replaced wholesale on every
# registry resync (web/backend/plugin_host.py). Kept separate from the
# core map so a disable cleanly drops a plugin's channels.
_PLUGIN_NOTIFY_CHANNELS: dict[str, str] = {}

# Registry-change NOTIFY channel: the ListenTask always listens on this
# and invokes ON_PLUGINS_CHANGED (installed by main.py → HOST.resync)
# so installs/enables/disables mount live without a web restart.
PLUGINS_CHANGED_CHANNEL = "plugins_changed"
ON_PLUGINS_CHANGED: Callable[[], Awaitable[None]] | None = None


def set_plugin_notify_channels(mapping: dict[str, str]) -> None:
    """Replace the plugin channel map (design §5.3)."""
    _PLUGIN_NOTIFY_CHANNELS.clear()
    _PLUGIN_NOTIFY_CHANNELS.update(mapping)


def notify_channel_map() -> dict[str, str]:
    """Merged NOTIFY→realtime view (core + currently-enabled plugins)."""
    return {**NOTIFY_CHANNEL_TO_REALTIME, **_PLUGIN_NOTIFY_CHANNELS}


class StateBroadcaster:
    """Tracks connected WebSocket clients + their subscriptions and
    fans out state-change events as they're emitted by the poll
    loop. Single instance, attached to ``app.state.broadcaster`` in
    main.py.

    Subscriptions are channel-scoped: a client subscribes to
    ``["music", "satellites"]`` and only sees events whose ``type``
    starts with one of those prefixes (e.g. ``music.now_playing.changed``).
    """

    def __init__(self) -> None:
        # ws → set of subscribed channels. Empty set = subscribed to
        # everything (server-side wildcard, simpler than enumerating).
        self._clients: dict[WebSocket, set[str]] = {}
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients[ws] = set()
        log.info("ws connected; total=%d", len(self._clients))

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.pop(ws, None)
        log.info("ws disconnected; total=%d", len(self._clients))

    def client_count(self) -> int:
        """How many sockets are registered to receive events. A socket the
        handshake refused (WEB-9) never gets here, which is what makes
        "pushed nothing at all" checkable from outside."""
        return len(self._clients)

    async def set_subscriptions(self, ws: WebSocket, channels: list[str]) -> None:
        async with self._lock:
            if ws in self._clients:
                self._clients[ws] = set(channels)

    async def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        """Push a single event to all subscribed clients. Drops clients
        whose send fails — the disconnect path will clean up the
        registry entry."""
        message = json.dumps({"type": event_type, **payload}, default=_json_default)
        async with self._lock:
            targets = [
                ws
                for ws, subs in self._clients.items()
                if not subs or any(event_type.startswith(c) for c in subs)
            ]
        for ws in targets:
            try:
                await ws.send_text(message)
            except Exception as e:
                log.debug("ws send failed (will clean up on disconnect): %s", e)


class StatePollLoop:
    """Background task that snapshots state on a cadence, diffs
    against the previous snapshot, and emits change events through
    the broadcaster.

    One tick:
      1. Fetch admin snapshot from domovoi (best-effort; cached
         for route handlers).
      2. Snapshot DB state (acquisitions, calendar window, people last_seen).
      3. Snapshot per-room MPD state (current song / state).
      4. Diff each channel against its previous snapshot.
      5. For each channel that changed, broadcast the new full value.

    The per-channel snapshot helpers are also reachable via
    :py:meth:`emit_for_channel`, which the LISTEN task uses to
    accelerate "this row just changed" feedback to ~50 ms instead
    of waiting for the next 1.5 s tick. Both call sites share the
    same ``_diff_lock`` so a poll-tick diff and a notify-driven diff
    can't race on ``_previous``.

    Exceptions in any one snapshot don't kill the loop — they're
    logged and the next tick proceeds.
    """

    # Channels with a per-channel snapshot helper. The LISTEN task
    # (and the poll tick) calls these by name through
    # :py:meth:`emit_for_channel`. Channels NOT in this map (e.g.
    # ``satellites.presence``, ``satellites.wifi``) are derived from
    # the Domovoi server admin snapshot inside ``_tick`` and only
    # update on the poll cadence.
    _CHANNEL_HELPERS: dict[str, Callable[[], Awaitable[Any]]] = {}

    def __init__(
        self,
        broadcaster: StateBroadcaster,
        interval_sec: float = DEFAULT_POLL_INTERVAL_SEC,
    ) -> None:
        self._broadcaster = broadcaster
        self._interval_sec = interval_sec
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._previous: dict[str, Any] = {}
        # Held around any "snapshot one channel + diff vs previous +
        # broadcast + update previous" sequence. Without it, a poll
        # tick and a NOTIFY-triggered emit could simultaneously read
        # the same `_previous` value, both decide their fresh
        # snapshot is "different," and double-broadcast the same
        # state.
        self._diff_lock = asyncio.Lock()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="web-state-poll")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except asyncio.TimeoutError:
                self._task.cancel()

    async def emit_for_channel(self, channel: str) -> None:
        """Run one channel's snapshot helper, diff against previous,
        broadcast if changed. Used both by the poll loop's full sweep
        and by the LISTEN task's NOTIFY-triggered wake-ups."""
        helper = self._CHANNEL_HELPERS.get(channel)
        if helper is None:
            return
        try:
            new_value = await helper()
        except Exception as e:
            log.debug("snapshot %s failed: %s", channel, e)
            return
        async with self._diff_lock:
            old_value = self._previous.get(channel)
            if new_value == old_value:
                return
            self._previous[channel] = new_value
        await self._broadcaster.broadcast(
            f"{channel}.changed", {"data": new_value}
        )

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception as e:
                log.warning("state poll tick failed: %s", e)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval_sec)
            except asyncio.TimeoutError:
                pass

    async def _tick(self) -> None:
        # The poll runs on a timer, so there is no caller credential to
        # forward — the process presents the household device token
        # instead (see domovoi_client.service_auth_headers).
        snapshot = await fetch_admin_snapshot(headers=await service_auth_headers())
        set_cached_snapshot(snapshot)

        # Per-channel helpers run via emit_for_channel so they share
        # the diff-lock with the LISTEN task. Concurrent gather is
        # safe — different channels never touch the same _previous key.
        await asyncio.gather(
            *(self.emit_for_channel(c) for c in self._CHANNEL_HELPERS),
            return_exceptions=True,
        )

        # Satellites presence/wifi come from the Domovoi server admin
        # snapshot (in-memory state, not the DB), so there's no
        # per-channel helper for them — diff inline.
        if snapshot is not None:
            for key, new_value in (
                ("satellites.presence", sorted(snapshot.get("active_rooms") or [])),
                ("satellites.wifi", snapshot.get("wifi_status") or {}),
                # When each room's latest health sample / outage report
                # arrived (2026-10-09; a digest, never the sample): one a
                # minute per satellite, so the diff fires about that often.
                # The page refetches the room's device-read /health, and
                # the room cards their GET /api/rooms. Also each device's
                # connection, code version and upgrade state, so an upgrade
                # or a reconnect (one of several devices in a room, which
                # `satellites.presence` doesn't see) moves the cards too.
                ("satellites.health", satellites_health_digest(snapshot)),
                # Live drop-in pairings (Feature 4). Normalized + sorted so
                # the diff only fires when a call actually starts or ends;
                # the page reacts by refetching /api/satellites (which
                # carries in_call_with and ringing_person). A room ringing
                # a person is listed with no target.
                (
                    "satellites.dropins",
                    sorted(
                        [
                            {"initiator": c.get("initiator"), "target": c.get("target")}
                            for c in (snapshot.get("active_dropins") or [])
                        ] + [
                            {"initiator": room, "target": None}
                            for room in (snapshot.get("ringing_rooms") or [])
                        ],
                        key=lambda c: (c["initiator"] or "", c["target"] or ""),
                    ),
                ),
                # Video-satellite screen/kiosk state ({room: {on, kiosk_alive,
                # brightness, idle_mode}}). Fires on display toggles and
                # kiosk-death/recovery; the satellites page (and the kiosk
                # display page itself) refetch on it.
                ("satellites.display", snapshot.get("satellite_display") or {}),
                # Photo and video results on a room's screen (1.5.0,
                # domovoi/room_media.py): a digest, {room: results id},
                # never a caption. The kiosk page reads its room's results
                # from GET /api/satellites/{room}/media on it. Its own topic:
                # it shared "satellites.media" with the SD-card build jobs
                # (a list), so every poll compared [] with {} and pushed a
                # change every ~3 s on an idle house (satellite board).
                ("satellites.room_media", room_media_digest(snapshot)),
                # Support sessions open now (1.5.0, domovoi/support_sessions.py):
                # ids, the satellite and when it ends. Every page's banner
                # rides `support_sessions.changed`.
                ("support_sessions", snapshot.get("support_sessions") or []),
            ):
                async with self._diff_lock:
                    old_value = self._previous.get(key)
                    if new_value == old_value:
                        continue
                    self._previous[key] = new_value
                await self._broadcaster.broadcast(
                    f"{key}.changed", {"data": new_value}
                )


# ─── Snapshot helpers ──────────────────────────────────────────────────────


def satellites_health_digest(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """What the ``satellites.health`` push carries: per satellite, when its
    latest health sample and outage report arrived (``received_at``,
    ``seq``, ``outage_reported_at``: the snapshot's ``satellite_health``),
    plus ``connected`` (a live session now), ``version`` (the code version
    its hello reported) and ``upgrade`` (the state of an upgrade asked of
    it: running, done, rolled_back, no_news).

    Those three are what a room card's health reads ("needs upgrade",
    "upgrading", offline) besides the sample. Without them an upgrade that
    ended in a quick reconnect moved nothing a dashboard listens to, and
    its cards kept "needs upgrade" until a reload (2026-11-30). Never a
    sample's content. Keys a field has no value for are left out, so a
    house with none of it pushes what it always did."""
    snap = snapshot or {}
    out: dict[str, dict[str, Any]] = {}
    health = snap.get("satellite_health")
    if isinstance(health, dict):
        for sid, entry in health.items():
            if isinstance(entry, dict):
                out[str(sid)] = dict(entry)
    live = snap.get("active_satellites")
    if isinstance(live, (list, tuple)):
        for sid in live:
            out.setdefault(str(sid), {})["connected"] = True
    versions = snap.get("satellite_synced_sha")
    if isinstance(versions, dict):
        for sid, sha in versions.items():
            if sha is not None:
                out.setdefault(str(sid), {})["version"] = str(sha)
    upgrades = snap.get("satellite_upgrades")
    if isinstance(upgrades, dict):
        for sid, rec in upgrades.items():
            state = rec.get("state") if isinstance(rec, dict) else None
            if isinstance(state, str):
                out.setdefault(str(sid), {})["upgrade"] = state
    return out


def room_media_digest(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """``{room: results id}`` for the rooms whose screen shows photo and
    video results now (the snapshot's ``room_media``): what the
    ``satellites.media`` push carries, never a caption or a thumbnail."""
    rooms = (snapshot or {}).get("room_media") or {}
    if not isinstance(rooms, dict):
        return {}
    out: dict[str, Any] = {}
    for room, m in rooms.items():
        rid = m.get("id") if isinstance(m, dict) else m
        if isinstance(rid, int) and not isinstance(rid, bool):
            out[str(room)] = rid
    return out



async def _snapshot_acquisitions() -> list[dict[str, Any]]:
    """Live media-acquisition queue rows (pending or claimed — design
    §4.8). Finished rows are stable enough that we don't stream their
    changes; the Jobs readout's list call refreshes them on demand.

    Every subscriber gets the same push, so the rows are redacted as for a
    household device (no ``requested_by``, a fixed error sentence); an
    admin reads the full rows from ``/api/acquisitions``."""
    from domovoi.acquisitions import redact_for_household

    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, kind, text, requested_by, status, claimed_by,
                       attempts, error, requested_at, completed_at
                FROM media_acquisitions
                WHERE status IN ('pending', 'claimed')
                ORDER BY requested_at DESC
                """
            )
        )
        return [
            redact_for_household({
                "id": int(r[0]),
                "kind": r[1],
                "text": r[2],
                "requested_by": r[3],
                "status": r[4],
                "claimed_by": r[5],
                "attempts": int(r[6]),
                "error": r[7],
                "requested_at": _isoformat(r[8]),
                "completed_at": _isoformat(r[9]),
            })
            for r in rows.all()
        ]


async def _snapshot_calendar() -> list[dict[str, Any]]:
    """Events in the next 30 days (rolling window).

    The Calendar page queries an explicit date range; this stream
    notifies that the window has changed without specifying *what* —
    the page re-fetches its own view.
    """
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=30)
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, title, starts_at, ends_at
                FROM calendar_events
                WHERE starts_at >= :start AND starts_at < :end
                ORDER BY starts_at ASC
                """
            ),
            {"start": now, "end": end},
        )
        return [
            {
                "id": int(r[0]),
                "title": r[1],
                "starts_at": _isoformat(r[2]),
                "ends_at": _isoformat(r[3]),
            }
            for r in rows.all()
        ]


async def _snapshot_people_last_seen() -> dict[str, str | None]:
    """``person_id → last_seen_at iso string`` for everyone known.

    Diff-on-value catches the "Sarah just spoke" case without
    streaming every utterance — the next tick after VoiceProfileHandler
    bumps last_seen_at, the dashboard reflects.
    """
    async with session_scope() as s:
        rows = await s.execute(
            text("SELECT id, last_seen_at FROM people")
        )
        return {str(int(r[0])): _isoformat(r[1]) for r in rows.all()}


async def _snapshot_playlists() -> list[dict[str, Any]]:
    """All playlists with track counts, plus the virtual Favorites
    row pinned at the head — the same shape ``GET /api/playlists``
    returns. The dashboard's Playlists tab subscribes via
    ``useApiList('/api/playlists', { eventTypes: ['playlists.changed'] })``
    and refetches when the diff fires."""
    async with session_scope() as s:
        fav_count = (
            await s.execute(
                text("SELECT COUNT(*) FROM library_tracks WHERE favorited")
            )
        ).scalar_one()
        rows = await s.execute(
            text(
                """
                SELECT p.id, p.name, p.created_at,
                       p.description, p.cover_color, p.cover_emoji,
                       COALESCE(c.track_count, 0)::bigint
                FROM playlists p
                LEFT JOIN (
                    SELECT playlist_id, COUNT(*) AS track_count
                    FROM playlist_tracks
                    GROUP BY playlist_id
                ) c ON c.playlist_id = p.id
                ORDER BY LOWER(p.name) ASC
                """
            )
        )
    out: list[dict[str, Any]] = [
        {
            "id": 0,
            "name": "Favorites",
            "created_at": None,
            "track_count": int(fav_count),
            "is_virtual": True,
            "description": None,
            "cover_color": None,
            "cover_emoji": None,
        }
    ]
    for r in rows.all():
        out.append(
            {
                "id": int(r[0]),
                "name": r[1],
                "created_at": _isoformat(r[2]),
                "description": r[3],
                "cover_color": r[4],
                "cover_emoji": r[5],
                "track_count": int(r[6]),
                "is_virtual": False,
            }
        )
    return out


async def _snapshot_library_index() -> dict[str, Any]:
    """Row count + newest ``added_at`` for ``library_tracks``.

    The Library and Stats views are paginated / filtered, so there's no
    single list to snapshot-and-diff — they just need a "the library
    changed, refetch" nudge. Count + latest-added is a cheap value that
    moves on every insert (upload, indexer sweep) and every delete, so
    the diff fires exactly when there's something new to show and stays
    quiet otherwise. The ``library_changed`` NOTIFY (emitted by
    ``index_music_dir``) accelerates this to sub-second; being in the
    poll loop's helper set means a missed NOTIFY still converges within
    one ~1.5 s tick.

    Deliberately excludes enrichment fields — the enricher updates rows
    continuously during a sweep, and folding ``enriched_at`` in here
    would fire a refetch on every tick of a long enrich run. Enrichment
    progress isn't what this channel is for.
    """
    async with session_scope() as s:
        row = (
            await s.execute(
                text("SELECT COUNT(*)::bigint, MAX(added_at) FROM library_tracks")
            )
        ).one()
    return {"count": int(row[0]), "latest_added": _isoformat(row[1])}


# How many of the most recent cover changes `library.cover` carries.
LIBRARY_COVER_RECENT = 50


async def _snapshot_library_covers() -> dict[str, Any]:
    """The most recent cover-art changes (V059): ``{"tracks": [{"id",
    "cover_v", "cover_url"}, ...]}``, newest first, at most
    :data:`LIBRARY_COVER_RECENT`. Moves only when a cover version does, so
    ``library.cover.changed`` fires exactly then; a client compares each
    ``cover_v`` with the one it holds and redraws the ones that moved.
    Read from a partial index (``cover_changed_at IS NOT NULL``)."""
    async with session_scope() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT id, cover_rev FROM library_tracks "
                    "WHERE cover_changed_at IS NOT NULL "
                    "ORDER BY cover_changed_at DESC, id DESC LIMIT :n"
                ),
                {"n": LIBRARY_COVER_RECENT},
            )
        ).all()
    return {"tracks": [
        {"id": int(r[0]), "cover_v": int(r[1]), "cover_url": cover_url(int(r[0]), int(r[1]))}
        for r in rows
    ]}


async def _snapshot_lyrics() -> dict[str, Any]:
    """A cheap digest of the lyrics tables (V021) for the ``lyrics`` channel:
    how many songs have a row, have lyrics, have timed lyrics, were asked
    about on LRCLIB, got a Domovoi .lrc, still wait for the search index,
    the newest ``updated_at`` — plus the three lyrics workers' states from
    the core snapshot. It moves when something a lyrics view or the Jobs
    card shows has moved (the core workers bump ``updated_at`` on every
    change they make), so ``lyrics.changed`` is the "read again" nudge.

    Counts only, never a title and never a lyric: the words are read over
    HTTP on the household tier (web/backend/api/lyrics.py), and nothing
    lyric-shaped is pushed down this socket (lyrics contract [C8]). ``{}``
    on a database without V021."""
    from web.backend.api import lyrics as lyrics_api

    async with session_scope() as s:
        if not await lyrics_api.tables_present(s):
            return {}
        row = (
            await s.execute(
                text(
                    f"""
                    SELECT count(*),
                           count(*) FILTER (WHERE eff_source IS NOT NULL),
                           count(*) FILTER (WHERE has_synced),
                           count(*) FILTER (WHERE lrclib_status IS NOT NULL),
                           count(*) FILTER (WHERE lrc_state = 'written'),
                           count(*) FILTER (WHERE {lyrics_api.INDEX_PENDING_SQL}),
                           max(updated_at)
                    FROM track_lyrics
                    """
                ),
                {"version": lyrics_api.lyric_norm_version()},
            )
        ).one()
    snapshot = get_cached_snapshot() or {}
    lyrics = snapshot.get("lyrics") if isinstance(snapshot.get("lyrics"), dict) else {}

    def state(part: Any) -> str | None:
        value = part.get("state") if isinstance(part, dict) else None
        return str(value)[:40] if isinstance(value, str) else None

    return {
        "count": int(row[0]),
        "with_lyrics": int(row[1]),
        "synced": int(row[2]),
        "asked": int(row[3]),
        "lrc_written": int(row[4]),
        "index_pending": int(row[5]),
        "max_updated": _isoformat(row[6]),
        "fetch_state": state(lyrics.get("fetch")),
        "scan_state": state(lyrics.get("scan")),
        "index_state": state(snapshot.get("lyrics_index")),
    }


async def _snapshot_wake_words() -> list[dict[str, Any]]:
    """The full custom wake-word registry, default first then
    alphabetical — the same shape ``GET /api/wake-words`` returns.

    Diff-on-value catches the three things the Wake Words tab watches
    live: a recorded clip landing (``clip_count`` bumps from the
    Domovoi server's streaming path), a training status flip (the trainer
    worker), and any web CRUD edit. The dashboard subscribes via
    ``useApiList('/api/wake-words', { eventTypes: ['wake_words.changed'] })``
    and refetches when the diff fires.

    Unlike most snapshot helpers this returns the repository rows
    directly rather than re-deriving the SELECT — wake_words is small and
    the repo already orders + maps the columns the API serves.
    """
    from domovoi.db.repositories import WakeWordsRepository

    async with session_scope() as s:
        return await WakeWordsRepository(s).all()


async def _snapshot_podcasts() -> dict[str, int]:
    """Coarse "spoken-audio library changed" nudge — subscription /
    episode / downloaded / audiobook counts. Diff-on-value fires exactly
    when something the Podcasts or Audiobooks tab shows has changed (a new
    subscription, a downloaded episode, a keep-N eviction, a (re)indexed
    book); the tabs refetch their own detailed lists on the event."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    """
                    SELECT
                      (SELECT COUNT(*) FROM podcast_subscriptions),
                      (SELECT COUNT(*) FROM podcast_episodes),
                      (SELECT COUNT(*) FROM podcast_episodes WHERE download_status = 'downloaded'),
                      (SELECT COUNT(*) FROM audiobooks)
                    """
                )
            )
        ).one()
    return {
        "subscriptions": int(row[0]),
        "episodes": int(row[1]),
        "downloaded": int(row[2]),
        "audiobooks": int(row[3]),
    }


async def _snapshot_podcast_positions() -> dict[str, Any]:
    """Row count + newest ``updated_at`` for ``playback_positions``. Moves on
    every resume-position save; the tabs refetch their per-item positions on
    the event."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text("SELECT COUNT(*)::bigint, MAX(updated_at) FROM playback_positions")
            )
        ).one()
    return {"count": int(row[0]), "latest": _isoformat(row[1])}


async def _snapshot_video_positions() -> dict[str, Any]:
    """Row count + newest ``updated_at`` for ``video_positions``. Moves on
    every resume save/clear; the Videos tab refetches its recent strip on
    the event (podcast_positions pattern)."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text("SELECT COUNT(*)::bigint, MAX(updated_at) FROM video_positions")
            )
        ).one()
    return {"count": int(row[0]), "latest": _isoformat(row[1])}


# A secret of this process alone, so the chat digest below says "something
# changed" and nothing else: not how many chats the house has, not when one
# was last written (it can't be reversed or compared across devices).
_CHAT_DIGEST_KEY = secrets.token_bytes(32)


async def _snapshot_chat() -> dict[str, Any]:
    """``{"changed": <opaque digest>}``: content-free (PRIVATE-CHATS.md
    §2.4). It moves on every message or thread change, and every socket
    gets it, so it carries no count, no time and no id: each client reads
    its own list again (``GET /api/chat/threads``), which shows it only
    the chats it may see.

    A rename, an archive, the internet chip or a share changes no count,
    time or id (a rename must not reorder the rail, which is by
    ``updated_at``), so each thread's title and flags are folded in too,
    as one md5 under the HMAC (F-036: a renamed chat kept its old name in
    every other open rail)."""
    async with session_scope() as s:
        follow = (" || '|' || COALESCE(follow_person_id::text, '')"
                  if await chat_access.has_follow_columns(s) else "")
        row = (
            await s.execute(
                text(
                    "SELECT COUNT(*)::bigint, MAX(updated_at), MAX(id), md5(COALESCE(string_agg("
                    "id::text || '|' || COALESCE(title, '') || '|' || archived::text || '|' "
                    "|| internet_allowed::text || '|' || shared::text || '|' "
                    f"|| COALESCE(owner_device_id, '') || '|' || COALESCE(owner_person_id::text, ''){follow}, "
                    "',' ORDER BY id), '')) FROM chat_threads"
                )
            )
        ).one()
    raw = f"{int(row[0])}|{_isoformat(row[1])}|{row[2]}|{row[3]}".encode()
    return {"changed": hmac.new(_CHAT_DIGEST_KEY, raw, hashlib.sha256).hexdigest()[:16]}


async def _snapshot_media_understanding() -> dict[str, Any]:
    """``{"changed": <opaque digest>}`` of what Settings' "Understand photos
    and videos" card shows (domovoi/media_understanding: its switches and
    progress counts, the same reads GET /api/media-understanding makes).
    Content-free, as chat's is: every socket gets it, and the card reads
    the state again on it.

    The ``media_understanding_changed`` NOTIFY was mapped to this channel
    but no snapshot answered for it, so ``emit_for_channel`` did nothing and
    the card kept "5 waiting" after the work was done (Testing's Settings
    board, 2026-12-04)."""
    import json as _json

    from domovoi.media_understanding import switches
    from domovoi.media_understanding.runner import progress

    async with session_scope() as s:
        sw = await switches.read(s)
        prog = await progress(s)
    raw = _json.dumps({"settings": sw, "progress": prog}, sort_keys=True, default=str).encode()
    return {"changed": hmac.new(_CHAT_DIGEST_KEY, raw, hashlib.sha256).hexdigest()[:16]}


async def _snapshot_media_jobs() -> list[dict[str, Any]]:
    """Active + just-finished satellite media-prep builds — the same shape
    ``GET /api/satellites/media/jobs`` returns (minus the server-local
    artifact path). The 30 s finished-window mirrors _snapshot_model_jobs."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, board, mic_profile, target_kind, target_ref,
                       status, phase, pct, status_text, error,
                       requested_at, completed_at,
                       (artifact_path IS NOT NULL) AS has_artifact
                FROM satellite_media_jobs
                WHERE status IN ('pending', 'running')
                   OR completed_at > now() - interval '30 seconds'
                ORDER BY requested_at DESC
                """
            )
        )
        return [
            {
                "id": int(r[0]),
                "board": r[1],
                "mic_profile": r[2],
                "target_kind": r[3],
                "target_ref": r[4],
                "status": r[5],
                "phase": r[6],
                "pct": int(r[7]) if r[7] is not None else None,
                "status_text": r[8],
                "error": r[9],
                "requested_at": r[10].isoformat() if r[10] else None,
                "completed_at": r[11].isoformat() if r[11] else None,
                "has_artifact": bool(r[12]),
            }
            for r in rows.all()
        ]


async def _snapshot_model_jobs() -> list[dict[str, Any]]:
    """Active + just-finished Ollama pull jobs — the same
    shape ``GET /api/models/jobs`` returns. Diff-on-value fires as a pull's
    pct advances, so the Models page's install progress bar tracks live. A
    30 s window on finished jobs lets the page reconcile a completed pull
    (flip the card to installed) before it drops off the stream."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, model, status, pct, status_text, error,
                       requested_at, updated_at, completed_at
                FROM model_jobs
                WHERE status IN ('pending', 'running')
                   OR completed_at > now() - interval '30 seconds'
                ORDER BY requested_at DESC
                """
            )
        )
        return [
            {
                "id": int(r[0]),
                "model": r[1],
                "status": r[2],
                "pct": int(r[3]) if r[3] is not None else None,
                "status_text": r[4],
                "error": r[5],
                "requested_at": _isoformat(r[6]),
                "updated_at": _isoformat(r[7]),
                "completed_at": _isoformat(r[8]),
            }
            for r in rows.all()
        ]


async def _snapshot_news() -> dict[str, Any]:
    """Coarse "news library changed" nudge — topic / feed / item / briefing
    counts plus newest item fetched_at. Diff-on-value fires exactly when
    something a News page view shows has changed (a topic added, a feed
    discovered, a fetch landing items, a favorite toggle, a briefing
    regenerated); the page refetches the selected person's detailed lists on
    the event."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    """
                    SELECT
                      (SELECT COUNT(*) FROM news_topics),
                      (SELECT COUNT(*) FROM news_feeds),
                      (SELECT COUNT(*) FROM news_items),
                      (SELECT COUNT(*) FROM news_items WHERE favorited),
                      (SELECT COUNT(*) FROM news_briefings)
                    """
                )
            )
        ).one()
        latest = (
            await s.execute(text("SELECT MAX(fetched_at) FROM news_items"))
        ).scalar()
    return {
        "topics": int(row[0]),
        "feeds": int(row[1]),
        "items": int(row[2]),
        "favorited": int(row[3]),
        "briefings": int(row[4]),
        "latest_fetched": _isoformat(latest) if latest else None,
    }


async def _snapshot_now_playing() -> dict[str, dict[str, Any]]:
    """Per-room playback state for the diff-and-broadcast pipeline.

    **Intentionally excludes** ``elapsed_sec``. The realtime layer
    diffs whole-snapshot values; if ``elapsed_sec`` were in here, the
    field would change every poll tick (~1.5 s) as a song plays and
    fire ``music.now_playing.changed`` continuously. Every subscriber
    (Satellites page, Music page) would then re-fetch its list every
    cycle — exactly the GET-flood reported on 2026-05-10.

    The frontend already extrapolates elapsed time with a local 1 Hz
    tick from the most recently fetched ``elapsed_sec``; the broadcast
    only needs to fire on real transitions (play / pause / stop /
    skip / new track / new stream). On event, ``useApiList`` re-fetches
    ``/api/music/now-playing`` which DOES return a fresh
    ``elapsed_sec``, so the local clock re-syncs to canonical state.

    Importing `_now_playing_for` here (not at module top) breaks an
    otherwise-cyclic relationship between realtime.py and music.py —
    both want to share the same MPD connection logic but only
    realtime should pull music.py at all.
    """
    from web.backend.api.music import _list_provisioned_rooms, _now_playing_for

    rooms = await _list_provisioned_rooms()
    out: dict[str, dict[str, Any]] = {}
    for room in rooms:
        np_model = await _now_playing_for(room)
        out[room[0]] = {
            "state": np_model.state,
            "song": np_model.song.model_dump() if np_model.song else None,
            # elapsed_sec deliberately omitted — see docstring above.
            "stream_url": np_model.stream_url,
            # A phone joining or leaving (listen along) is a change the
            # cards show ("… is listening along").
            "listeners": [x.device_id for x in np_model.listeners],
        }
    return out


async def _snapshot_timers() -> list[dict[str, Any]]:
    """Every timer and reminder, soonest first — the rows of
    ``GET /api/timers`` (web/backend/api/satellites.py). Its
    ``server_now`` is deliberately NOT here: a value that moves every tick
    would make this channel "change" on every poll. A page that needs the
    server clock takes it from the GET."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, expires_at, label, message, room_id, created_at
                FROM timers
                ORDER BY expires_at ASC, id ASC
                """
            )
        )
        return [
            {
                "id": int(r[0]),
                "expires_at": _isoformat(r[1]),
                "created_at": _isoformat(r[5]),
                "label": r[2],
                "message": r[3],
                "room_id": r[4],
                "is_reminder": r[3] is not None,
            }
            for r in rows.all()
        ]


async def _snapshot_containers() -> dict[str, Any]:
    """The container guard's household view (``containers.changed``)."""
    from web.backend.api.containers import snapshot

    return await snapshot()


async def _snapshot_files() -> dict[str, int]:
    """How often each files library changed (``files.changed``): a write
    through this process (Files upload / delete / move / import, a
    Documents save) or a change on disk under a listing someone is viewing
    (``listing_cache.sweep_in_use``, a few stats a tick). The Videos and
    Files pages, web and app, re-read their list when it moves: these
    libraries have no database index, so no NOTIFY says they changed."""
    from web.backend.api import listing_cache

    await asyncio.to_thread(listing_cache.sweep_in_use)
    return listing_cache.changes()


# The fires `timer_fires.changed` carries: the last hour, newest first.
TIMER_FIRES_PUSH_WINDOW_SEC = 3600
TIMER_FIRES_PUSH_MAX = 20


async def _snapshot_timer_fires() -> list[dict[str, Any]]:
    """What went off in the last hour and where it was heard — the Fire
    objects ``GET /api/timers/fires`` serves a household credential,
    UNMASKED and whole (the socket admits exactly that tier — rule F1 —
    like ``timers``; a caller with no credential never gets this socket
    and reads the cut-down open view over HTTP). Nothing in it moves on
    its own, so the diff stays quiet between ledger writes; a fire only
    drops out when it ages past the hour. ``[]`` when V018 is missing."""
    async with session_scope() as s:
        fires = await timer_fires.recent_fires(
            s, window_sec=TIMER_FIRES_PUSH_WINDOW_SEC, limit=TIMER_FIRES_PUSH_MAX
        )
    return [_fire_json(f) for f in fires or []]


def _fire_json(fire: dict[str, Any]) -> dict[str, Any]:
    out = {k: _isoformat(v) if isinstance(v, datetime) else v for k, v in fire.items()}
    out["deliveries"] = [
        {k: _isoformat(v) if isinstance(v, datetime) else v for k, v in d.items()}
        for d in fire.get("deliveries") or []
    ]
    out["heard_in"] = list(fire.get("heard_in") or [])
    return out


HELP_DELIVERIES_PUSH_WINDOW_SEC = 3600
HELP_DELIVERIES_PUSH_MAX = 20
# What the push says in place of a "Photos: …" chat's title (the apps'
# notification reads "Help: Photos from Domovoi" from it, as it read the
# whole title before); any other delivery's title is "".
HELP_DELIVERIES_PHOTOS_TITLE = "Photos from Domovoi"


async def _snapshot_help_deliveries() -> list[dict[str, Any]]:
    """Results sent by voice to phones in the last hour, newest first
    (``help_deliveries.changed``). ``[]`` when V035 is missing.

    Every socket gets this, so it carries no chat title (PRIVATE-CHATS.md
    §2.4): ``title`` is only the kind, :data:`HELP_DELIVERIES_PHOTOS_TITLE`
    for a "Photos: …" chat, else ``""``. ``person_id`` and ``thread_id``
    stay for the 1.4.x / 1.5.0 apps, which only post from a row that has
    them; the receiving app reads the title, and only what it may see,
    from ``GET /api/help/deliveries``."""
    try:
        async with session_scope() as s:
            rows = (
                await s.execute(
                    text(
                        "SELECT id, person_id, thread_id, created_at, "
                        "CASE WHEN title LIKE 'Photos:%' THEN :photos ELSE '' END AS kind_title "
                        "FROM help_deliveries "
                        "WHERE created_at > now() - make_interval(secs => :w) ORDER BY id DESC LIMIT :n"
                    ),
                    {"w": HELP_DELIVERIES_PUSH_WINDOW_SEC, "n": HELP_DELIVERIES_PUSH_MAX,
                     "photos": HELP_DELIVERIES_PHOTOS_TITLE},
                )
            ).mappings().all()
    except Exception:  # noqa: BLE001 — table missing (run Flyway, V035)
        return []
    return [
        {"id": int(r["id"]), "person_id": int(r["person_id"]), "thread_id": int(r["thread_id"]),
         "title": r["kind_title"], "created_at": _isoformat(r["created_at"])}
        for r in rows
    ]


async def _snapshot_room_battery() -> dict[str, Any]:
    """``room_battery.changed``: the open low-battery warnings to show,
    oldest first (``warnings``, what the phones' notification says), and
    each phone room's last report (``rooms``: ``{room_id, percent,
    charging, on_power}``) so a room card follows its level. Empty lists
    when V040 is missing."""
    from domovoi import room_battery

    try:
        async with session_scope() as s:
            rows = await room_battery.open_warnings(s, notify_only=True)
            reports = await room_battery.last_reports(s)
    except Exception:  # noqa: BLE001 — table missing (run Flyway, V040)
        return {"warnings": [], "rooms": []}
    return {
        "warnings": [room_battery.warning_json(r) for r in rows],
        "rooms": [
            {"room_id": room, "percent": rep["percent"], "charging": rep["charging"],
             "on_power": rep["on_power"]}
            for room, rep in sorted(reports.items())
        ],
    }


async def _snapshot_fonts() -> list[dict[str, Any]]:
    """The font families an admin added (``fonts.changed``): ``[{slug,
    fetched_at}]``; ``[]`` without V041."""
    from web.backend.api import fonts as fonts_api

    return await fonts_api.snapshot()


async def _snapshot_nav_layout() -> dict[str, Any] | None:
    """The household's web menu (``nav_layout.changed``): the layout the
    open ``GET /api/nav-layout`` returns, None for the default (and
    without V045)."""
    from web.backend.api import nav_layout as nav_layout_api

    return await nav_layout_api.snapshot()


async def _snapshot_lists() -> dict[str, Any]:
    """The household's lists (``lists.changed``): a digest that moves on
    every write, never a name or an item (web/backend/api/lists.py)."""
    from web.backend.api import lists as lists_api

    return await lists_api.snapshot()


# Bind the snapshot helpers to the StatePollLoop so emit_for_channel
# can resolve them by channel name. Done outside the class body
# because the helpers themselves are defined further down in the
# module and Python's class-body name resolution doesn't reach them
# at class-definition time.
StatePollLoop._CHANNEL_HELPERS = {
    "acquisitions":      _snapshot_acquisitions,
    "calendar.events":   _snapshot_calendar,
    "people.last_seen":  _snapshot_people_last_seen,
    "music.now_playing": _snapshot_now_playing,
    "playlists":         _snapshot_playlists,
    "library.indexer":   _snapshot_library_index,
    "library.cover":     _snapshot_library_covers,
    "lyrics": _snapshot_lyrics,
    "wake_words":        _snapshot_wake_words,
    "podcasts":          _snapshot_podcasts,
    "podcast_positions": _snapshot_podcast_positions,
    "video_positions":   _snapshot_video_positions,
    "chat":              _snapshot_chat,
    "model_jobs":        _snapshot_model_jobs,
    "news":              _snapshot_news,
    "timers":            _snapshot_timers,
    "timer_fires":       _snapshot_timer_fires,
    # USB satellite adoption: pending gadget volumes on the server's USB
    # ports (web/backend/satellite_adoption.py — TTL-cached scan, [] when
    # the feature is off). Plug/unplug/status flips push
    # `satellites.pending.changed` so the adopt card appears within a tick.
    "satellites.pending": satellite_adoption.snapshot_pending,
    # Satellite media-prep build jobs (progress bar on the prepare card).
    "satellites.media": _snapshot_media_jobs,
    # The container guard's open and recent incidents, the banner and the
    # freeze state (web/backend/api/containers.py: the household view).
    "containers": _snapshot_containers,
    # Results sent by voice to a person's phones (V035).
    "help_deliveries": _snapshot_help_deliveries,
    # Phone rooms' open low-battery warnings (V040).
    "room_battery": _snapshot_room_battery,
    # The filesystem libraries (Videos, Pictures, Documents, any Files
    # library): their change counts (listing_cache), pushed as
    # `files.changed` so a page on screen shows an upload, a delete or a
    # file a plugin wrote without being left and opened again.
    "files": _snapshot_files,
    # The added font families' slugs (V041): `fonts.changed`.
    "fonts": _snapshot_fonts,
    # The household's web menu layout (V045): `nav_layout.changed`.
    "nav_layout": _snapshot_nav_layout,
    # The household's lists (V048): `lists.changed`.
    "lists": _snapshot_lists,
    "media_understanding": _snapshot_media_understanding,
}

# The core realtime channels, frozen BEFORE any plugin mutates the helper
# map at resync. A plugin's [[realtime]] ``realtime_channel`` that collides
# with one of these is refused at mount time (web/backend/plugin_host.py) so
# a plugin declaring e.g. realtime_channel="news" can never overwrite or pop
# the core snapshot helper (design §5.3 namespacing corollary).
CORE_REALTIME_CHANNELS: frozenset[str] = frozenset(StatePollLoop._CHANNEL_HELPERS)


# ─── LISTEN task ───────────────────────────────────────────────────────────


class ListenTask:
    """Long-lived asyncpg connection running ``LISTEN`` on the channels
    declared in :py:data:`NOTIFY_CHANNEL_TO_REALTIME`.

    On each notification, schedules an immediate
    :py:meth:`StatePollLoop.emit_for_channel` for the realtime channel
    that maps to the NOTIFY channel. The poll loop's own diff
    machinery then decides whether to broadcast.

    Designed to be best-effort: if asyncpg raises or the connection
    drops, the task logs, sleeps with exponential backoff, and
    reconnects. The poll loop is still running underneath, so a
    completely-broken LISTEN just degrades us back to 1.5 s polling
    rather than breaking realtime entirely.

    asyncpg requires a bare ``postgresql://...`` DSN — sqlalchemy's
    ``postgresql+asyncpg://...`` form is sqla-specific. The conversion
    happens in :py:meth:`_asyncpg_dsn`.
    """

    _RECONNECT_INITIAL_SEC = 1.0
    _RECONNECT_MAX_SEC = 30.0

    def __init__(self, poll_loop: StatePollLoop) -> None:
        self._poll_loop = poll_loop
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._refresh = asyncio.Event()
        self._background: set[asyncio.Task] = set()

    def refresh_channels(self) -> None:
        """Bring the LISTEN set in line with the merged
        :func:`notify_channel_map` (design §5.3) — called after every
        plugin registry resync. The live session adds and removes
        listeners on its OWN connection; it never reconnects for this.

        It used to: the session closed its connection and the run loop
        connected again. The core writes the registry several times in a
        row for one action (an upgrade deletes the row, then inserts the
        new one; an install inserts it ``ok``, then marks it
        ``load_error``), and the resync of the first write asked for this
        refresh, so the next ``plugins_changed`` arrived while nothing
        listened. Postgres keeps no NOTIFY for a listener that isn't
        there: the dashboard's plugin list kept the half-done state (an
        upgraded plugin gone from the list, a refused one shown ``ok``;
        F-054, rc2 smoke)."""
        self._refresh.set()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="web-state-listen")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=2.0)
            except asyncio.TimeoutError:
                self._task.cancel()

    async def _run(self) -> None:
        backoff = self._RECONNECT_INITIAL_SEC
        while not self._stop.is_set():
            try:
                await self._listen_session()
                # Clean exit (stop event flipped). Reset backoff for
                # the next start cycle.
                backoff = self._RECONNECT_INITIAL_SEC
            except Exception as e:
                log.warning(
                    "listen session ended with %s: %s; retrying in %.1fs",
                    type(e).__name__, e, backoff,
                )
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 1.6, self._RECONNECT_MAX_SEC)

    async def _listen_session(self) -> None:
        """One connect-and-listen cycle. Exits cleanly when
        ``self._stop`` flips; raises on connection errors so ``_run``
        applies its backoff."""
        try:
            import asyncpg  # type: ignore[import]
        except ImportError:
            log.warning(
                "asyncpg not installed — LISTEN/NOTIFY accelerator disabled, "
                "falling back to %.1fs polling for realtime channels."
                " (Install via: pip install asyncpg)",
                self._poll_loop._interval_sec,
            )
            await self._stop.wait()
            return

        dsn = self._asyncpg_dsn()
        conn = await asyncpg.connect(dsn)
        try:
            # Cleared BEFORE the listeners are read from the channel map, so
            # a refresh asked for while they are being set up runs again.
            self._refresh.clear()
            # A connection the server drops (a Postgres restart, a killed
            # backend) wakes the park below, so the run loop reconnects
            # rather than waiting forever on a dead one.
            lost = asyncio.Event()
            conn.add_termination_listener(lambda _conn: lost.set())
            # The registry channel first, and for the whole session: any
            # plugins row mutation re-syncs the web host (mount/unmount,
            # manifest cache, realtime map) — design §3.2 step 15.
            await conn.add_listener(
                PLUGINS_CHANGED_CHANNEL, self._make_registry_callback()
            )
            listening: dict[str, tuple[str, Callable]] = {}
            await self._sync_listeners(conn, listening)
            log.info(
                "listen task connected; channels=%s",
                list(listening) + [PLUGINS_CHANGED_CHANNEL],
            )
            # Whatever changed in the registry while this process was not
            # listening (before the first connect, or while a dropped
            # connection was down) was announced to nobody: read it now.
            self._catch_up_registry()
            # Park here until stop; a channel-map refresh reconciles the
            # listeners on this same connection and parks again. asyncpg
            # pumps notifications via the event loop; the registered
            # callbacks fire without an explicit poll on this side.
            while not self._stop.is_set():
                waits = [
                    asyncio.create_task(self._stop.wait()),
                    asyncio.create_task(self._refresh.wait()),
                    asyncio.create_task(lost.wait()),
                ]
                try:
                    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for w in waits:
                        w.cancel()
                if self._stop.is_set():
                    break
                if lost.is_set() or conn.is_closed():
                    raise ConnectionError("the LISTEN connection was closed by the server")
                self._refresh.clear()
                await self._sync_listeners(conn, listening)
                log.info(
                    "listen channels refreshed; channels=%s",
                    list(listening) + [PLUGINS_CHANGED_CHANNEL],
                )
        finally:
            try:
                await asyncio.wait_for(conn.close(), timeout=2.0)
            except Exception:
                pass

    async def _sync_listeners(
        self, conn: Any, listening: dict[str, tuple[str, Callable]]
    ) -> None:
        """Make ``conn``'s listeners match :func:`notify_channel_map`:
        drop the channels that left it (a disabled plugin's) or now map
        elsewhere, add the new ones. ``listening`` is this session's
        notify channel → (realtime channel, callback) record, updated in
        place. The registry channel is not in the map and never touched."""
        want = notify_channel_map()
        for notify_channel, (realtime_channel, cb) in list(listening.items()):
            if want.get(notify_channel) != realtime_channel:
                await conn.remove_listener(notify_channel, cb)
                del listening[notify_channel]
        for notify_channel, realtime_channel in want.items():
            if notify_channel not in listening:
                cb = self._make_callback(realtime_channel)
                await conn.add_listener(notify_channel, cb)
                listening[notify_channel] = (realtime_channel, cb)

    def _catch_up_registry(self) -> None:
        """One registry resync, as if a ``plugins_changed`` had arrived.
        A resync that finds nothing new tells no dashboard anything
        (:meth:`web.backend.plugin_host.PluginHost.resync`)."""
        handler = ON_PLUGINS_CHANGED
        if handler is None:
            return
        task = asyncio.get_running_loop().create_task(
            handler(), name="listen-plugins-catch-up"
        )
        # The loop holds tasks weakly: keep this one until it is done.
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _make_callback(self, realtime_channel: str):
        """Build an asyncpg listener callback bound to the realtime
        channel. asyncpg invokes callbacks synchronously from the event
        loop, so we kick the actual snapshot work as a fresh task to
        keep the listener responsive to subsequent notifications."""
        loop = asyncio.get_event_loop()

        def _cb(_conn, _pid, _channel, _payload) -> None:
            if _channel == MEDIA_FILES_CHANGED_CHANNEL:
                # The listings go first, so the pages' re-read walks again.
                try:
                    invalidate_from_host(_payload)
                except Exception as e:  # noqa: BLE001 — never kills the listener
                    log.debug("media_files_changed: %s", e)
            # `loop.create_task` (rather than `asyncio.create_task`) so
            # we don't accidentally bind to a different event loop if
            # asyncpg ever surprises us by invoking the callback from
            # a worker thread.
            loop.create_task(
                self._poll_loop.emit_for_channel(realtime_channel),
                name=f"listen-emit-{realtime_channel}",
            )

        return _cb

    def _make_registry_callback(self):
        """Callback for ``plugins_changed``: run the plugin-host resync
        (installed by main.py as :data:`ON_PLUGINS_CHANGED`)."""
        loop = asyncio.get_event_loop()

        def _cb(_conn, _pid, _channel, _payload) -> None:
            handler = ON_PLUGINS_CHANGED
            if handler is None:
                return
            loop.create_task(handler(), name="listen-plugins-resync")

        return _cb

    @staticmethod
    def _asyncpg_dsn() -> str:
        """Convert the sqlalchemy DSN (``postgresql+asyncpg://...``) to
        the bare ``postgresql://...`` form asyncpg's ``connect``
        accepts. No-op if the DSN is already bare. A ``localhost`` host
        is dialed at 127.0.0.1, like every session's (connect_url)."""
        return re.sub(
            r"^postgresql\+asyncpg://",
            "postgresql://",
            connect_url(core_settings.database_url),
            count=1,
        )


# ─── JSON helpers ──────────────────────────────────────────────────────────


def _isoformat(value: Any) -> str | None:
    """``datetime`` → ISO 8601 string. Pass-through for ``None``."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _json_default(value: Any) -> Any:
    """Fallback for `json.dumps` so datetimes serialize without an
    explicit conversion at every snapshot site."""
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"unserializable: {type(value).__name__}")
