from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
from functools import partial
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncIterator, Literal
from urllib.parse import quote
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

# Bootstrap NVIDIA DLLs BEFORE any import that transitively loads ctranslate2 /
# faster-whisper. Safe no-op on non-Windows / when USE_STUBS=true.
from domovoi import mic_state  # noqa: E402
from domovoi import model_place  # noqa: E402
from domovoi import bootstrap  # noqa: E402

bootstrap.register_nvidia_dlls()

from pathlib import Path, PureWindowsPath  # noqa: E402

from fastapi import (  # noqa: E402
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
)
from fastapi.encoders import jsonable_encoder  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.responses import Response as FastAPIResponse  # noqa: E402
from sqlalchemy import text  # noqa: E402

from domovoi import admin_auth as admin_auth_mod  # noqa: E402
from domovoi import git_version  # noqa: E402
from domovoi import doc_sandbox  # noqa: E402
from domovoi import update_notice  # noqa: E402
from domovoi import self_restart  # noqa: E402
from domovoi import local_peer, windows_side  # noqa: E402
from domovoi import voice_activity  # noqa: E402
from domovoi import chat_access  # noqa: E402
from domovoi import house_id  # noqa: E402
from domovoi import held_announcements  # noqa: E402
from domovoi import turn_watchdog  # noqa: E402
from domovoi import join_problems, server_identity  # noqa: E402
from domovoi import web_hop  # noqa: E402
from domovoi import core_outside_policy, outside_gate  # noqa: E402
from domovoi.untrusted_text import address, shown  # noqa: E402
from domovoi import room_ids  # noqa: E402
from domovoi.room_devices import require_id_paths  # noqa: E402
from domovoi import crypto_backend  # noqa: E402
try:  # noqa: E402 — the satellite tree ships beside the core (it serves it to rooms)
    from satellite.pairing_proof import VERSION as PAIRING_PROOF_VERSION
except ImportError:  # pragma: no cover — a core without it advertises no proof
    PAIRING_PROOF_VERSION = None
from domovoi.container_guard import freeze as container_freeze  # noqa: E402
from domovoi.admin_auth import (  # noqa: E402
    GUEST_PLAYING_ENTRY_DETAIL,
    SlidingWindowLimiter,
    check_admin_request,
    check_outbound_fetch,
    require_admin_mutation,
    require_admin_read,
    require_admin_security,
    require_admin_security_read,
    require_chat_callback,
    require_device,
    require_device_read,
    token_sha256,
)
from domovoi.canned_sounds import _SOUNDS_DIR as SOUNDS_DIR  # noqa: E402
from domovoi.canned_sounds import regenerate_if_needed as regenerate_canned_sounds  # noqa: E402
from domovoi.canned_sounds import voice_dir  # noqa: E402
from domovoi.db.repositories import RoomsRepository, SatelliteApprovalRepository, SatellitesRepository  # noqa: E402
from domovoi.db.repositories import (  # noqa: E402
    SatelliteHealthRepository,
    SatelliteOutageRepository,
)
from domovoi.db.repositories import VoicesRepository  # noqa: E402
from domovoi import dropin_common, satellite_abilities, satellite_health  # noqa: E402
from domovoi import satellite_diagnostics  # noqa: E402
from domovoi import satellite_update_all  # noqa: E402
from domovoi import satellite_upgrades  # noqa: E402
from domovoi.guest_queue import (  # noqa: E402
    GUEST_ADD_MAX_TRACKS,
    GUEST_QUEUE_MAX_ENTRIES,
    GUEST_REMOVE_MAX_IDS,
    guest_activity,
    require_device_or_active_room_guest,
    require_device_read_or_active_room_guest,
)
from domovoi import llm_endpoint  # noqa: E402
from domovoi import config_env_writer, remembered_settings  # noqa: E402
from domovoi.clients import openai_compat  # noqa: E402
from domovoi.clients.ollama import get_ollama_client, reset_ollama_client  # noqa: E402
from domovoi.clients.tts import get_tts_client  # noqa: E402
from domovoi.clients.whisper import load_whisper_client, stt_status  # noqa: E402
from domovoi.config import settings  # noqa: E402
from domovoi.connectivity import ConnectivityProbe  # noqa: E402
from domovoi.db.session import session_scope  # noqa: E402
from domovoi.handlers import HANDLERS  # noqa: E402
from domovoi import disk_activity, lifecycle, log_offload  # noqa: E402
from domovoi.lifecycle import install_signal_handlers, signal_shutdown  # noqa: E402
from domovoi.models import MAX_CONFIG_CHANGES, MAX_ROOM_ID_CHARS  # noqa: E402
from domovoi.models import MAX_WAKE_PHRASE_CHARS, WAKE_PHRASE_PATTERN  # noqa: E402
from domovoi.models import (  # noqa: E402
    ConnectivityState,
    Context,
    HandlerInfo,
    Intent,
    Response,
)
from domovoi.acquisitions import ACQUISITIONS, redact_for_household  # noqa: E402
from domovoi.capabilities import CAPABILITIES  # noqa: E402
from domovoi.now_playing import NOW_PLAYING  # noqa: E402
from domovoi.router import TURN_FAILED_TEXT, route  # noqa: E402
from domovoi.streaming import StreamSession  # noqa: E402
from domovoi.transport_guard import (  # noqa: E402
    BodyLimitMiddleware,
    LanHostMiddleware,
    origin_allowed,
)
from domovoi.workers.timer_watcher import TimerWatcher  # noqa: E402
from domovoi.workers.playback_state_sweeper import PlaybackStateSweeper  # noqa: E402
from domovoi.workers.media_plays_pruner import MediaPlaysPruner  # noqa: E402

logging.basicConfig(
    level=settings.log_level,
    # ISO-ish timestamp with milliseconds + level + logger name + message.
    # Milliseconds matter for tracing the rtl_fm / ffmpeg / mpd race
    # window around a tune (everything finishes inside a few hundred ms).
    format="%(asctime)s.%(msecs)03d %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
# S5 (delta review 2026-10-16): no log line the core writes may carry a
# credential — uvicorn prints a WebSocket's ``?token=`` with its path, and
# stdout is the journal, kept on disk. Every record has credential values
# blanked as it is made (domovoi/log_privacy.py).
from domovoi import log_privacy  # noqa: E402

log_privacy.install()
# Recent problems (Settings → System → Health): the last warnings and
# errors, in memory only, redacted like the lines above
# (domovoi/recent_problems.py).
from domovoi import recent_problems  # noqa: E402

recent_problems.install()
log = logging.getLogger(__name__)


class _SuppressNoisyAccessPaths(logging.Filter):
    """Drop uvicorn access-log lines for endpoints that the web
    backend polls every ~1.5 s — without this filter the core
    log is 90 %+ snapshot/health spam and real interesting events
    (errors, rejected intents, slow turns) get drowned out. The
    requests still happen and still return 200; we just don't print
    a line per poll.

    Filtered paths are exact-match against the request path embedded
    in uvicorn's access-log format string. Any path NOT on this list
    logs as usual.
    """

    _SUPPRESSED_FRAGMENTS = (
        '"GET /v1/admin/snapshot ',
        '"GET /v1/health ',
    )

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            line = record.getMessage()
        except Exception:
            return True
        return not any(frag in line for frag in self._SUPPRESSED_FRAGMENTS)


logging.getLogger("uvicorn.access").addFilter(_SuppressNoisyAccessPaths())


async def seed_voices() -> None:
    """Ensure the voice registry is populated: the configured Piper voice
    plus — when ``SEED_VOICE_CATALOG`` is on — the three public-domain
    voices from ``domovoi.voice_catalog``, and the retired and Microsoft
    Edge voices removed. Idempotent (by name + model_ref); preserves any
    existing default that is still spoken."""
    from domovoi.db.repositories import VoicesRepository
    from domovoi.voice_catalog import seed_voices as seed_voice_registry

    async with session_scope() as s:
        created = await seed_voice_registry(
            VoicesRepository(s),
            include_catalog=settings.seed_voice_catalog,
            piper_voice=settings.tts_piper_voice,
        )
    if created:
        log.info(
            "voice registry: created %d voice(s) (catalog=%s)",
            created, settings.seed_voice_catalog,
        )


async def load_greeting_bank() -> tuple[list[str], dict[str, str]]:
    """The enabled wake-word greetings, with ``{name}`` resolved to the bot
    name — the same lines the satellites play on wake — as the list of
    texts and as a map from each rendered clip's file name
    (``greet_<hash>.mp3``, see canned_sounds._greeting_entries) to its
    text. Stamped into ``app.state.greeting_phrases`` /
    ``greeting_clips`` so the streaming layer can strip a greeting that
    bled past the array AEC out of a transcript, or drop a transcript that
    is only the greeting — against the exact clip the satellite says it
    played, when it says (see domovoi/greeting_filter.py). Best-effort: a
    DB hiccup yields ([], {})."""
    from domovoi.canned_sounds import _greeting_entries
    from domovoi.db.repositories import ClientGreetingsRepository

    try:
        async with session_scope() as s:
            rows = await ClientGreetingsRepository(s).all_enabled()
    except Exception as e:
        log.warning("could not load greeting phrases for transcript filtering: %s", e)
        return [], {}
    name = settings.bot_name
    phrases = [text.replace("{name}", name) for text, _ in rows]
    clips = {mp3: text for mp3, _sidecar, text in _greeting_entries(list(rows))}
    return phrases, clips


def _register_core_reapply_hooks() -> None:
    """Core ``tier="reapply"`` config fields → subsystem pokes, through
    the reapply-hook registry (design §4.6 — replaces the hardcoded
    if/elif that used to live in the config-write endpoint). Plugins
    register theirs via ``ctx.on_reapply``; core uses the same pattern.
    Keyed registration makes re-entering the lifespan idempotent."""
    import logging as _logging

    from domovoi import reapply
    from domovoi.clients.ollama import reset_ollama_client
    from domovoi.clients.tts import reset_tts_client
    from domovoi.llm_warmup import schedule_llm_warmup

    def _reapply_log_level() -> None:
        level = str(settings.log_level)
        _logging.getLogger().setLevel(level)
        _logging.getLogger("domovoi").setLevel(level)

    for field in ("tts_engine", "tts_speed"):
        reapply.on_reapply(field, reset_tts_client)
    # The think / keep_alive / num_ctx knobs are bound at client
    # construction like the model names, so they need the same reset.
    for field in (
        "ollama_model", "ollama_tool_model", "ollama_vision_model",
        "ollama_tool_think", "ollama_qa_think", "ollama_keep_alive",
        "ollama_tool_keep_alive", "ollama_num_ctx", "ollama_tool_num_ctx",
    ):
        reapply.on_reapply(field, reset_ollama_client)
    # Then load what the rebuilt client uses (domovoi/llm_warmup.py) — for
    # the settings that decide which model is loaded, and how: a new model
    # or context window is a fresh load, a new keep_alive re-arms the timer.
    for field in (
        "ollama_model", "ollama_tool_model", "ollama_keep_alive",
        "ollama_tool_keep_alive", "ollama_num_ctx", "ollama_tool_num_ctx",
    ):
        reapply.on_reapply(field, schedule_llm_warmup)
    # Memory use (domovoi/smart_memory.py): the loaded models get the new
    # choice's keep-alive at once, and load now when it wants them ready.
    from domovoi import smart_memory as _smart_memory

    reapply.on_reapply("memory_use", _smart_memory.on_mode_change)
    reapply.on_reapply("log_level", _reapply_log_level)
    # The AI switch (domovoi/ai_features.py): settings takes the value the
    # save left in .env, where both processes read it (a failed write
    # leaves it as it was), then turning it on loads the models ahead of
    # the first question; turning it off needs nothing — every caller asks
    # ai_features before it asks a model.
    from domovoi import ai_features as _ai

    def _reapply_ai_features() -> None:
        settings.ai_features = _ai.enabled()
        if settings.ai_features:
            schedule_llm_warmup()

    reapply.on_reapply("ai_features", _reapply_ai_features)
    # Saving fastlane_mode loads (shadow) or drops (off) the fast lane's
    # model on the spot (domovoi/fast_lane.py).
    from domovoi import fast_lane

    reapply.on_reapply("fastlane_mode", fast_lane.apply_mode)
    # Switching wake-word training on in Settings → Advanced starts its
    # worker now (it isn't started at boot while the setting is off); off
    # is read by the worker's own tick.
    def _start_wake_trainer() -> None:
        if settings.wake_word_trainer_enabled:
            from domovoi.plugins_runtime.workers import WORKERS as _W

            _W.start_worker("core", "wake_word_trainer")

    reapply.on_reapply("wake_word_trainer_enabled", _start_wake_trainer)
    # Friend Houses (domovoi/friend_houses/service.py): turning it on or off,
    # and the internet answer, start or stop its Tor daemon ("never" stops
    # the container, not just the calls).
    from domovoi.friend_houses import service as friend_houses_service

    reapply.on_reapply("friend_houses_enabled", friend_houses_service.schedule_reconcile)
    reapply.on_reapply(
        "internet_access", friend_houses_service.schedule_reconcile, key="friend_houses"
    )
    # Saving the internet answer starts the local search helper (SearXNG)
    # for always / sometimes and stops it for never, in the background
    # (domovoi/searxng_service.py). At boot only the stop under never runs
    # (schedule_boot_stop, below): a start pulls the image.
    from domovoi import searxng_service

    reapply.on_reapply(
        "internet_access", searxng_service.schedule_reconcile, key="searxng"
    )
    # ...and stops the trainer's downloads: a "Turn on wake-word training"
    # job (its build, the 18 GB download) and the update's image rebuild
    # (domovoi/wake_trainer_setup.py, on_internet_answer).
    from domovoi import wake_trainer_setup

    reapply.on_reapply(
        "internet_access", wake_trainer_setup.on_internet_answer, key="wake_trainer"
    )
    # Saving never also stops a room that is playing an internet station
    # and takes internet streams out of every room's queue: MPD fetches
    # them itself and resumes them after any container restart
    # (domovoi/mpd_internet.py).
    from domovoi import mpd_internet

    reapply.on_reapply(
        "internet_access", mpd_internet.schedule_purge, key="mpd_internet"
    )
    # Saving "Keep voice history" deletes what is now older than it at once
    # instead of at the next daily run (domovoi/voice_history.py).
    from domovoi import voice_history

    reapply.on_reapply("voice_history_keep", voice_history.schedule_retention_now)
    # Saving "Keep listening history" deletes what it no longer keeps at
    # once (domovoi/music_listens.py).
    from domovoi import music_listens

    reapply.on_reapply("music_listens_keep", music_listens.schedule_prune_now)


# At shutdown, how long a worker owner's (a plugin's, the core's) running
# ticks get to finish once told to stop, before they are cancelled.
_STOP_WORKERS_SEC = 3.0


def _warn_if_pairing_lenient() -> bool:
    """Log, at WARNING, what lenient satellite pairing leaves open (CORE-11).

    Strict is the field default; lenient only happens because the
    household's .env says ``SATELLITE_PAIRING_STRICT=false``. That is a
    legitimate choice for a hand-provisioned fleet that predates pairing,
    but whoever reads the journal should not have to remember what it
    costs. True when the warning was logged."""
    if settings.satellite_pairing_strict:
        return False
    log.warning(
        "satellite pairing is LENIENT (SATELLITE_PAIRING_STRICT=false): a "
        "LAN device can connect without a pairing token under any room name "
        "nobody has paired, and use it as that room (timers, music, voice "
        "commands; never a drop-in or an announcement to another room). "
        "Set SATELLITE_PAIRING_STRICT=true in domovoi/.env and approve each "
        "satellite once to close it."
    )
    return True


# How long the stop waits for in-flight turn writes before cancelling them
# (the lifespan teardown's first step, inside shutdown_teardown_sec).
TURN_WRITES_DRAIN_SEC = 2.0


async def _drain_turn_writes(timeout: float) -> None:
    """The lifespan teardown's "turn writes" step: what is still running
    after ``timeout`` is cancelled and rolls back (streaming.drain_writes)."""
    from domovoi import streaming

    late = await streaming.drain_writes(timeout=timeout)
    if late:
        log.warning("shutdown: %d turn write(s) still running were cancelled", late)


async def _load_held_off_switches() -> None:
    """At start, before anything reads a setting or goes online: hold again
    what was switched off and never saved (the records on this machine and in
    the database), and try to save it now."""
    from domovoi import egress, off_switches

    saved_answer = egress.read_policy()
    await _settle_remembered_settings()
    off_switches.load(settings)
    await off_switches.load_db(settings)
    for name, value in off_switches.held_all().items():
        remembered_settings.held(name, value)
    off_switches.on_late_hold = lambda names: _apply_held(names, saved_answer)
    held = off_switches.held_all()
    if not held:
        return
    off_switches.save_held(settings)
    await off_switches.save_db()
    if held.get("internet_access") == "never":
        _follow_held_never(saved_answer)


async def _settle_remembered_settings() -> None:
    """Settle the settings the file couldn't give (domovoi/remembered_settings.py):
    a house with an admin account is set up, so a missing or empty file there
    is a lost one, not a new house."""
    from domovoi import remembered_settings

    set_up: bool | None = None
    if remembered_settings.needs_database():

        async def claimed() -> bool:
            async with session_scope() as s:
                return await admin_auth_mod.has_admin_auth(s)

        try:
            set_up = await asyncio.wait_for(claimed(), 10)
        except Exception as e:  # noqa: BLE001 - counts as set up
            log.warning("settings: couldn't tell whether this house is set up: %s", type(e).__name__)
    remembered_settings.resolve(settings, set_up=set_up)
    _follow_live_switches()


def _follow_live_switches() -> None:
    """``settings`` was built from a file that couldn't give the switches read
    live: make it say what their readers say, so nothing decided from it at
    start is more open."""
    from domovoi import ai_features, config, egress, internet_profile, live_env, settings_file

    on = ai_features.enabled()
    answer = egress.policy()
    lookups = live_env.flag("lookup_always_allow", bool(settings.lookup_always_allow))
    if settings_file.problem() is None:
        return
    settings.ai_features = on
    settings.lookup_always_allow = lookups
    old = settings.internet_access
    if answer and egress.normalize_policy(old) != answer:
        settings.internet_access = answer
        internet_profile.apply_at_start(answer)
        if egress.apply_process_env():  # "never": no model downloads this run
            config.HF_HUB_OFFLINE_SET_BY_PROFILE = True  # so lifting it asks for a restart


def _follow_held_never(saved_answer: str) -> None:
    """``settings`` was built from the old answer: follow "never" instead."""
    from domovoi import config as config_mod
    from domovoi import internet_profile

    if not os.environ.get("HF_HUB_OFFLINE"):
        os.environ["HF_HUB_OFFLINE"] = "1"
        config_mod.HF_HUB_OFFLINE_SET_BY_PROFILE = True  # not set by hand
    internet_profile.apply_answer(saved_answer, "never")


def _apply_held(names: list[str], saved_answer: str) -> None:
    """The database answered after the start: what it held takes effect."""
    from domovoi import off_switches, reapply

    if "internet_access" in names:
        _follow_held_never(saved_answer)
    for name in names:
        remembered_settings.held(name, off_switches.held(name))
    reapply.run_for(names)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # A fresh start, then SIGTERM/SIGINT flip the shutdown event the moment
    # they land — wrapped around uvicorn's own handlers, never in their
    # place: replacing them is what kept every stop hanging until systemd's
    # SIGKILL (domovoi/lifecycle.py).
    lifecycle.reset()
    install_signal_handlers()
    # uvicorn's handlers exist by now; in the real server, writing a log
    # line never waits on the disk from here on (domovoi/log_offload.py).
    log_offload.install()
    _register_core_reapply_hooks()
    # Off switches that never made it into .env stay off (off_switches.py).
    await _load_held_off_switches()
    # Pillow's picture-size limit, set explicitly for this whole process,
    # plugins included (domovoi/image_safety.py; delta review S7, OPS-16).
    from domovoi import image_safety

    image_safety.configure_pillow()

    # Plugin git work folders a stopped or killed core left behind, before
    # any route can start a new one (domovoi/plugins_runtime/git_source.py).
    from domovoi.plugins_runtime import git_source

    git_source.sweep_at_start()

    # Which library signs and checks signatures here, said once at boot:
    # INFO with the cryptography and OpenSSL versions, ERROR on an install
    # without it (then nothing is signed; domovoi/crypto_backend.py).
    crypto_backend.backend()

    # The internet answer and where it came from, said once at boot, so a
    # log shows whether a download at start was allowed (retest 5, step 8).
    from domovoi import egress as _egress

    log.info("internet answer: %s", _egress.describe_policy())

    # Domovoi's own help (the manual, FAQ, troubleshooting) as the first
    # lookup source (domovoi/lookup.py, SDK 1.8): local, always on.
    from domovoi.help_desk.source import register_core_source

    register_core_source()
    # Wikipedia and Wikidata (through the search helper) and the open web:
    # the lookups that ask before they go online (domovoi/lookup_web.py).
    from domovoi.lookup_web import register_core_sources

    register_core_sources()

    # Pin the version label to the code this process actually imported,
    # before anything can pull underneath us. See git_version.capture_boot_state.
    await git_version.capture_boot_state()
    # The tray's Linux part on a Windows install runs in its own process
    # and records this as its rollback baseline (domovoi/windows_side.py).
    await asyncio.to_thread(windows_side.record_core_boot, git_version.boot_sha())

    # First-run admin setup code (design §7.2): while no admin credential
    # exists, write the 8-word code to ~/.domovoi/setup-code.txt — proof of
    # possession of the server for POST /api/auth/setup — and print it only
    # when stdout is a terminal (never into the journal). Deleted
    # automatically once setup completes.
    # Runs BEFORE any model loads: the admin claim is how a bad model
    # setting gets fixed from the dashboard, so nothing that can fail or
    # hang in a model load may stand between a fresh box and its code.
    try:
        await admin_auth_mod.ensure_setup_code_if_unclaimed()
    except Exception as e:
        log.warning("setup-code boot hook raised: %s", e)

    # Household device token (device tier): make sure the single row
    # exists and mirror it to ~/.domovoi/device-token.txt (0600) next to
    # the setup code. The web process runs the same hook; whichever boots
    # first mints, the other reads it back. Ahead of the model loads for
    # the same reason as the setup code.
    try:
        await admin_auth_mod.ensure_device_token()
    except Exception as e:
        log.warning("device-token boot hook raised: %s", e)

    # CORE-11: lenient pairing is a choice the household makes in .env,
    # never a default, and every boot says what it leaves open.
    _warn_if_pairing_lenient()

    # The connectivity probe starts here — before the voice seed and the
    # boot clip render, which ask it whether Microsoft voices are usable
    # (contract D14). One ≤ 2 s dial at boot; none at all when the
    # household answered INTERNET_ACCESS=never (it reports turned_off).
    probe = ConnectivityProbe()
    await probe.start()
    app.state.probe = probe
    # Module-level probe registration so the SDK's ConnectivityView and
    # connectivity-gated startup hooks can read it without an app ref.
    from domovoi import connectivity as connectivity_mod

    connectivity_mod.set_current_probe(probe)

    # Pre-warm the clients so first-request latency is bounded.
    # In stub mode these are instant; with real clients this blocks for
    # Whisper load (~30 s on large-v3).
    log.info("warming clients (use_stubs=%s)", settings.use_stubs)
    get_ollama_client()
    # Off the Piper voices Domovoi no longer offers (lessac and co.), before
    # the TTS client reads the setting: domovoi/voice_migration.py.
    from domovoi import voice_migration

    try:
        voice_migration.migrate_configured_voice()
        voice_migration.remove_retired_voice_files()
    except Exception as e:  # noqa: BLE001 - never fatal at boot
        log.warning("voice migration raised: %s", e)
    get_tts_client()
    # Whisper is the slow one; load before accepting traffic. Never fatal:
    # a config that can't load falls back to whisper_cpu_fallback_model on
    # cpu, and failing that the core runs without speech recognition (the
    # Models page shows why) — see domovoi/clients/whisper.py.
    load_whisper_client()
    # The streaming fast lane (domovoi/fast_lane.py): with fastlane_mode
    # =shadow, fetch its model on first enable and load it on a background
    # thread. Never blocks startup; off (the default) does nothing.
    from domovoi import fast_lane

    fast_lane.start()

    # Seed the voice registry from the live TTS settings if it's empty, so
    # the per-voice clip renderer and the streaming voice resolver have a
    # default to work from. DB-only + idempotent — safe under stubs.
    try:
        await seed_voices()
    except Exception as e:
        log.warning("voice registry seed raised: %s", e)
    # Norman to Kristin, the house voice since 2026-10-12, once and only
    # with her on disk (domovoi/voice_migration.py): in the background,
    # since it may fetch her first. Real speech only, like the list below.
    app.state.default_voice_move_task = None
    if not settings.use_stubs:
        app.state.default_voice_move_task = asyncio.create_task(
            voice_migration.run_default_voice_move(), name="voice-default-move")

    # The owner's "say it like" list into the text-to-phoneme converter
    # (domovoi/voice_settings.py). Real speech only: the stub TTS has no
    # converter to feed.
    if not settings.use_stubs:
        from domovoi.voice_settings import apply_pronunciations

        await apply_pronunciations()

    # Enabled greeting texts, for stripping a bled-in wake greeting out of
    # transcripts (greeting_filter). Refreshed by the regenerate endpoint
    # when the bank is edited.
    app.state.greeting_phrases, app.state.greeting_clips = await load_greeting_bank()

    # §12 startup-hook milestone: the boot DB work above (voice seed +
    # greeting load) has run, so plugin hooks with after="core.db_ready"
    # may proceed once the runner starts them below.
    from domovoi.plugins_runtime.workers import WORKERS as _WORKERS_EARLY

    _WORKERS_EARLY.mark_core_hook_done("core.db_ready")

    # Serializes background clip re-renders triggered by the web UI (adding a
    # voice / editing greetings) so overlapping triggers don't render at once.
    app.state.sounds_render_lock = asyncio.Lock()
    app.state.sounds_render_task = None
    # Serializes web-UI config saves so two concurrent PATCHes can't
    # interleave settings mutation + .env rewrite.
    app.state.config_apply_lock = asyncio.Lock()
    from domovoi import off_switches as _off

    _off.schedule_retry(app.state.config_apply_lock, settings)

    # Ensure the spoken-audio storage dirs exist so the MPD nested
    # bind mounts (podcasts/audiobooks → /music/…) succeed, the podcast
    # downloader can write episodes, and the audiobook indexer has a tree to
    # walk — all before the first satellite connects. Host-owned dirs.
    # NOTE: this pair is core's own MPD-mount prerequisite and must hold even
    # in a core-only run. The FULL set of browsable media libraries (music,
    # audiobooks, podcasts, documents, pictures, videos) is created at boot by
    # the web process from the CORE_LIBRARIES table — web/backend/api/files_security.py
    # :func:`ensure_core_library_dirs`, called from web/backend/main.py's
    # lifespan. Core cannot drive it from here: core never imports web.
    for _spoken_dir in (settings.podcasts_dir, settings.audiobooks_dir):
        try:
            Path(_spoken_dir).expanduser().mkdir(parents=True, exist_ok=True)
        except OSError as e:
            log.warning("could not create spoken-audio dir %s: %s", _spoken_dir, e)
    # Episodes provision.sh moved into the Windows Podcasts folder: their
    # rows pointed at the copies, the old copies removed once identical
    # (domovoi/podcast_relocate.py; a no-op everywhere else). In the
    # background: a start never waits on the file comparisons.
    from domovoi import podcast_relocate

    app.state.podcast_relocate_task = asyncio.create_task(
        podcast_relocate.relocate_episodes(), name="podcast-relocate"
    )

    # Ensure the wake-word artifact dirs exist (Feature 5) so the
    # /v1/wake-models channel can serve an empty manifest, the streaming
    # clip-writer can drop clips, and the trainer can write models — all
    # before the first model is trained. Server-private runtime dirs,
    # mirroring how sounds_dir / voice_models_dir are created lazily.
    for _wake_dir in (settings.wake_models_dir, settings.wake_clips_dir):
        try:
            Path(_wake_dir).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            log.warning("could not create wake dir %s: %s", _wake_dir, e)

    # The household's published wake word (domovoi/wake_default.py): a copy
    # that doesn't match its pin is dropped before any room can be served
    # it, and a new install fetches it now (the internet gate permitting),
    # then gives it to rooms that connected while it was missing. The room
    # map it gives to must exist first: on a fast boot the fetch finished
    # before the map was made further down, and the rooms waiting for the
    # word got it only at their next hello. Room → live StreamSession; the
    # note above `bind_active_sessions` below says who else uses it.
    app.state.active_sessions = {}
    app.state.wake_default_task = asyncio.create_task(
        _wake_default_boot(), name="wake-default-boot")

    # 1.4.1: the old news_location setting becomes the Home location, once
    # (domovoi/home_location.py); later boots only read it into the cache.
    try:
        from domovoi import home_location

        async with session_scope() as _s:
            await home_location.carry_over(_s, settings.news_location)
            await home_location.load(_s)
    except Exception as e:  # noqa: BLE001 — never blocks startup
        log.warning("home location carry-over failed: %s", e)
    # The offline kit's job state is in memory: a kit a restart cut short
    # leaves its half-made image and maybe its package container, removed
    # here (domovoi/kit_builder/jobs.py). In the background, off the loop.
    if not settings.use_stubs:
        # A restore cut short by a restart leaves its staging folder
        # (domovoi/house_backup/jobs.py); removed off the loop.
        from domovoi.house_backup import jobs as house_backup_jobs

        app.state.house_backup_tidy_task = asyncio.create_task(
            asyncio.to_thread(house_backup_jobs.tidy_at_start), name="house-backup-tidy")
        from domovoi.kit_builder import jobs as kit_jobs

        app.state.offline_kit_tidy_task = asyncio.create_task(
            asyncio.to_thread(kit_jobs.tidy_at_start), name="offline-kit-tidy")
        # An update from an offline kit that the update unit just applied:
        # the kit's phone app goes in and the uploaded copy goes
        # (domovoi/kit_update.py settle).
        from domovoi import kit_update

        app.state.offline_kit_update_settle_task = asyncio.create_task(
            asyncio.to_thread(kit_update.settle_at_start), name="offline-kit-update-settle")

    # Re-render the satellite-side canned MP3s (network_issues.mp3 today)
    # if the configured TTS voice has changed since the last render.
    # No-op when up-to-date; doesn't hit the network when nothing needs
    # regenerating. Skipped under stubs to keep tests deterministic.
    # In the background, bounded (2026-12-04, Testing's board: a hung
    # ffmpeg on the first clip held the whole boot for 10+ minutes). The
    # satellites keep the clips they have meanwhile and are told to re-sync
    # when it is done (_run_sounds_regenerate).
    if not settings.use_stubs:
        app.state.sounds_boot_task = asyncio.create_task(_boot_sounds(), name="sounds-boot")

    # The container guard (docs/CONTAINER_GUARD.md): one per process, made
    # now so its boot grace counts from here and it reads the compose file
    # the containers were started from. ensure_image below records the
    # music player image with it; the worker below runs its checks.
    from domovoi.container_guard import engine as container_guard_engine

    container_guard_engine.reset_guard(container_guard_engine.ContainerGuard())
    await asyncio.to_thread(container_guard_engine.get_guard().compose_services)

    # This house's Docker names (domovoi/docker_names.py, SDK 1.27): its
    # identity, and the decisions about the bare-named containers an older
    # core left (Friend Houses' adopted when they mount this house's
    # folder). BEFORE the music players warm, Friend Houses reconciles or
    # any plugin loads: nothing may name a container before the house
    # knows its names. Not under stubs: no container is made there, and
    # the suite's pinned names are the bare ones.
    if not settings.use_stubs:
        from domovoi import docker_names

        await docker_names.boot(use_docker=True)

    # MPD: ensure the image exists and restart any rooms provisioned
    # in past runs so a Pi reconnect doesn't have to wait for a fresh
    # `docker run`. Stub mode skips both — tests don't drive docker.
    if not settings.use_stubs:
        from domovoi.mpd_provisioner import ensure_image, warm_known_rooms

        # Don't block domovoi startup — non-music handlers (timer, QA,
        # library metadata) should still work even if docker is
        # misbehaving. Two tries, not one: an image check that fails
        # (Docker slow to answer at boot) must not also skip starting the
        # rooms that already exist, nor filling their port map. Rooms the
        # warm can't start are tried again in the background
        # (mpd_provisioner.schedule_warm_retry).
        try:
            await ensure_image()
        except Exception as e:
            log.warning("MPD image check at startup failed: %s", e)
        try:
            await warm_known_rooms()
            # The media folders moved on the host (Settings → Media
            # folders, or Setup): the Linux path is the same, the folder
            # behind it isn't, so the rooms' players are made again.
            from domovoi import media_folders

            if await asyncio.to_thread(media_folders.moved_since_last_boot):
                from domovoi.mpd_provisioner import recreate_rooms

                await recreate_rooms("the media folders moved")
        except Exception as e:
            log.warning("MPD startup warm failed: %s", e)
        # Under INTERNET_ACCESS=never: a room's MPD resumes whatever its
        # state file holds after a container restart, internet stations
        # included. Take those out of every queue, in the background
        # (a no-op for any other answer; domovoi/mpd_internet.py). Then,
        # under every answer, an internet entry that isn't relayed is
        # rewritten to a relay URL or removed (L20; domovoi/relay_queue.py,
        # which runs the purge first, room by room).
        from domovoi import relay_queue

        relay_queue.schedule_boot_scan()
        # The same answer, by hand in .env: stop the search helper that
        # `restart: unless-stopped` brought back (background, cheap).
        from domovoi import searxng_service

        searxng_service.schedule_boot_stop()
        # Under never, an image rebuild the update unit left running stops.
        from domovoi import wake_trainer_setup

        wake_trainer_setup.on_internet_answer()
        # Friend Houses (off by default): start its Tor daemon and listener
        # when it's on and wanted, or stop a daemon left running when it
        # isn't (domovoi/friend_houses/service.py). Background, and quiet
        # on a house that never turned it on.
        from domovoi.friend_houses import service as _friend_houses

        _friend_houses.schedule_reconcile()
    # Groups (domovoi/music_groups.py): the named groups, and the shared
    # queues that were playing before the restart (best-effort).
    from domovoi import music_groups

    await music_groups.load()
    # Listen along (domovoi/music_listeners.py): the phones that listened
    # before the restart, each given a minute to send its heartbeat.
    from domovoi import music_listeners

    await music_listeners.load()
    # §12 milestone: MPD image/room warm has been attempted (best-effort
    # by design) — plugin hooks with after="core.mpd_provisioner" run.
    _WORKERS_EARLY.mark_core_hook_done("core.mpd_provisioner")

    # room_id → currently-playing stream URL. Updated by streaming.py
    # when a response sets music_action="start" (recorded) or "stop"
    # (cleared). Read by streaming.py when a response has no explicit
    # music_action so playback can auto-resume after non-music turns
    # like "what time is it" — wake-word capture kills the Pi's mpg123
    # to free the mic, so without a resume frame the music stays dead.
    # In memory, but a core restart does NOT kill the music: the rooms'
    # players and the satellites' players run on. So the rooms whose
    # player (or shared queue's host's player) is still playing get their
    # stream back below, or the first turn after a restart leaves them
    # silent (room_music.restore_resume_intents).
    app.state.resumable_music = {}
    # Rooms whose music a person paused (domovoi/music_pause.py): the
    # music_ready handshake leaves their MPD paused.
    app.state.music_paused_by_person = set()
    try:
        from domovoi import room_music

        if not settings.use_stubs or room_music.RESTORE_AT_STARTUP_IN_STUBS:
            await room_music.restore_resume_intents(app)
    except Exception as e:  # noqa: BLE001 — best-effort; the next play sets it
        log.warning("room music: couldn't restore what was playing: %s", e)

    # room_id → {"url": str, "task": asyncio.Task} for the music_ready
    # handshake. Populated when the streaming layer sends `music_start`
    # to a Pi after a handler queued a paused song in MPD; cleared when
    # the Pi acks with `music_ready` (which also resumes MPD) or when
    # the fallback timer fires after `music_prepare_fallback_sec`. See
    # `streaming.schedule_music_resume_fallback` for the contract.
    app.state.pending_music_start = {}

    # room_id → active StreamSession. Populated by `StreamSession.run()`
    # on accept and torn down on disconnect. Used by IntercomHandler to
    # fan out "announce to the house" broadcasts and by the timer
    # watcher to deliver fired reminders to the originating room.
    # Misconfigured Pis sharing a room_id will overwrite each other —
    # the second connect wins and the first becomes unreachable for
    # broadcasts (still functional for its own request/response).
    # Must be initialized BEFORE the timer watcher starts ticking,
    # otherwise the first reminder dispatch race-loses on AttributeError,
    # and before the wake-default boot task: made above, where that task
    # is created (`app.state.active_sessions = {}`), and kept from there.
    # Bind the SDK speech plane to the live session map (SDK 1.1):
    # sdk.speech.announce rides the same StreamSession.announce fan-out
    # as /v1/admin/announce and the timers. Local import — this module's
    # top import order is bootstrap-sensitive (DLL preloading).
    from domovoi.sdk import speech as _sdk_speech

    _sdk_speech.bind_active_sessions(lambda: app.state.active_sessions)
    # 1.5.0: every live device by its own id, and the room registry over
    # both maps plus where each known device is (domovoi/room_devices.py).
    app.state.active_satellites = {}
    from domovoi import room_devices as _room_devices

    try:
        await _room_devices.registry(app).refresh()
    except Exception as e:  # noqa: BLE001 — filled in as devices say hello
        log.warning("rooms: could not load the satellites' rooms: %s", e)
    # sdk.speech.render reads each room's voice from here (SDK 1.9).
    _sdk_speech.bind_room_voices(lambda: app.state.satellite_voice)

    # "Read me …" (documents plan D7) decides from an in-memory index of
    # Documents' titles: walk it once now, in a worker thread, so the
    # first such turn doesn't walk the folder on the event loop.
    from domovoi.voice_docs import reading as _doc_reading

    app.state.documents_index_task = asyncio.create_task(_doc_reading.warm(), name="documents-index-warm")

    # Per-room external now-playing attribution lives in the generic
    # now-playing source registry (domovoi.now_playing.NOW_PLAYING,
    # design §4.7) — provider plugins stamp it via sdk.now_playing /
    # sdk.playback.play_url, the streaming layer clears it generically
    # on music_stop, and the playback-state sweeper prunes stale stamps.
    # No per-provider app.state dict exists anymore.

    # room_id → most-recent WiFi self-report from that room's Pi. Pushed
    # by the satellite's WiFiWatcher every poll (default 60 s) as a
    # `wifi_status` text frame, plus once on hello so a freshly-connected
    # Pi can answer "how's your wifi" right away. Read by WifiHandler
    # via Context.wifi_status, which the streaming layer stamps from
    # this dict before routing. Cleared on disconnect (the recorded
    # rate isn't trustworthy once the Pi has been gone for a while).
    app.state.wifi_status = {}

    # room_id → most-recent output-volume self-report (0-100) from that
    # room's satellite. Pushed as a `volume_status` text frame on connect
    # and after each `set_volume`. Read by MusicHandler via
    # Context.satellite_volume (stamped from this dict before routing) so a
    # relative "turn it up" bumps against the satellite's real hardware
    # level. Cleared on disconnect.
    app.state.satellite_volume = {}

    # room_id → the voice name that room's satellite reports speaking in
    # (voices registry). Pushed as a `voice_status` text frame on
    # connect and after a "switch voice" command's set_voice action lands.
    # Read by streaming when synthesizing that room's responses + announces
    # so each satellite speaks in its own voice; None / unknown falls back
    # to the registry default. Cleared on disconnect.
    app.state.satellite_voice = {}
    # Per-room cached config the Pi reports via config_status, for the web
    # dashboard's per-satellite Settings tab (Phase B).
    app.state.satellite_config = {}
    # Per-room full-duplex (on-chip AEC) capability from the hello frame —
    # gates two-way drop-in / open-mic to AEC-capable boards.
    app.state.satellite_full_duplex = {}
    # Per-room satellite type ("voice" | "video") from the hello frame; the
    # durable copy lives in the `satellites` table for offline display.
    app.state.satellite_sat_type = {}
    # Per-room voice-input state from the hello frame — false on mic-less
    # (e.g. video kiosk) builds; gates wake-recording/drop-in/chat.
    app.state.satellite_mic_enabled = {}
    # Per-room screen/kiosk state video satellites report via display_status
    # ({on, kiosk_alive, brightness, idle_mode}) — drives the dashboard's
    # Display controls. Cleared on disconnect.
    app.state.satellite_display = {}
    # Per-room XVF3800 DSP preset + read-back each satellite that declared
    # mic_dsp reports via mic_dsp_state (domovoi/mic_dsp.py). Cleared on
    # disconnect.
    app.state.satellite_mic_dsp = {}
    # Per-room health telemetry (domovoi/satellite_health.py): the latest
    # `health` sample ({received_at, sample}) and the last outage report a
    # hello carried as `prev_health` ({reported_at, prev_boot_id, report}).
    # Deliberately NOT cleared on disconnect — the last sample before an
    # outage is the one that explains it. The durable copies are
    # satellite_health / satellite_outages (V022).
    app.state.satellite_health = {}
    app.state.satellite_last_outage = {}
    # The retained per-room log files satellites push their lines into
    # (1 MB each plus one rotation), and the per-room push budget.
    app.state.satellite_retained_log = satellite_health.default_retained_log()
    # "Keep voice history" trims those files too, through this instance (its
    # lock is what keeps a trim and a push from interleaving).
    from domovoi import voice_history

    voice_history.use_retained_log(app.state.satellite_retained_log)
    # Voice turns the last run left "waiting for an answer" in the history
    # (V043, domovoi/turn_history.py) say the core restarted instead. No
    # turn of this run exists yet. Bounded, and never blocks a start.
    from domovoi import turn_history

    await turn_history.sweep_pending()
    app.state.log_push_limiter = satellite_health.LogPushLimiter()
    # A phone room's battery (domovoi/room_battery.py, V040): its last
    # report and the 20 % / 10 % low-battery warnings, spoken in the room
    # itself through its own session.
    from domovoi import room_battery

    app.state.room_battery = room_battery.BatteryWatch(speaker=room_battery.session_speaker(app))
    # Per-room code version (the synced_sha the Pi reports in its hello frame
    # after a satellite-code sync) so the dashboard can show which satellites
    # are behind the core's current SHA. None means the Pi has never
    # synced. Cleared on disconnect.
    app.state.satellite_synced_sha = {}
    # Per-room wake word (the slug each satellite named in its hello), for
    # the user manual's "say ...". Kept across a disconnect: a room's last
    # known word (streaming.py).
    app.state.satellite_wake_word = {}
    # Several words per room (1.4.0): the words each satellite's hello said
    # it listens for, and how many it can run (None: it didn't say, so one).
    # Kept across a disconnect, like the word above.
    app.state.satellite_wake_words = {}
    app.state.satellite_wake_max = {}
    # Which open sessions hold those facts (TURN-23, streaming.py
    # `_hold_wake_facts`): reset with them, so a holder left from before
    # this start can't keep a room's words alive with nobody connected.
    app.state.satellite_wake_holders = {}
    # "Tune Domovoi": the trainer worker moves the rooms to the household's
    # copy when it finishes training (domovoi/wake_tuning.py).
    from domovoi import wake_tuning as _wake_tuning

    _wake_tuning.attach(app)
    from domovoi.friend_houses import messages as _wake_words

    _wake_words.attach(app)
    await _wake_words.load_trained()      # the trained words, for the first turn (bounded)
    # The satellite upgrades this core asked for and how each ended
    # (domovoi/satellite_upgrades.py): room → record, from the request until
    # the satellite says hello again, then kept a while. NOT cleared on
    # disconnect: the restart in the middle of an upgrade is one.
    app.state.satellite_upgrades = {}
    app.state.satellite_update_all = None
    # Live drop-in pairings: room_id → peer room_id (both directions).
    app.state.active_dropins = {}
    app.state.dropin_lock = asyncio.Lock()
    # Callers that have RUNG a room and are waiting for it to say yes
    # (dropin_accept_mode='ring'), keyed by the caller's id. Phones live
    # here and nowhere else — they are not satellites, so active_sessions
    # can't hold them — which is how the target's accept turn finds the
    # peer to pair with. Entries are removed when the caller gives up or
    # the socket closes; a ringing caller is NOT in active_dropins,
    # because no bridge exists yet.
    app.state.pending_dropins = {}
    # Calls (1.6.0, domovoi/calls.py): the phones' ringing lines, the rooms
    # ringing a person, the audio sockets they wait for. Memory only: when
    # a phone could be rung is never written anywhere.
    from domovoi import calls as _calls

    _calls.registry(app)
    # No call survives a restart: a call-log row a crash left open is closed
    # as failed, so the history never shows a call "live" forever.
    try:
        from domovoi import calls_store as _calls_store

        async with session_scope() as _s:
            _closed = await _calls_store.close_open_calls(_s)
        if _closed:
            log.info("calls: closed %d call(s) left open by the last run", _closed)
    except Exception as _e:  # noqa: BLE001 — the history's tidiness never blocks a start
        log.warning("calls: open call rows not closed at start (%s)", type(_e).__name__)

    # ── Core background work — the declarative worker registry (§4.5) ──
    # Worker start/stop is data, not hand-wired code: every core
    # worker registers against owner="core" and the shared WorkerRunner
    # owns the poll loops, stub suppression (Worker.stub_suppressed),
    # enabled gating (Worker.enabled_setting — resolved live each tick,
    # so flipping e.g. news_enabled in the dashboard takes effect on the
    # next tick without a restart for an already-running worker), and
    # reverse-registration-order shutdown. Plugin workers ride the SAME
    # runner (owner=<slug>, started by the loader) — one lifecycle
    # implementation, tested once (dossier §7 inv. 5).
    #
    # Registration order is the canonical start order (shutdown reverses it):
    #   timer_watcher → routine_scheduler → playback_state_sweeper → media_plays_pruner →
    #   up_next_extender → music_listens_pruner →
    #   memory_extractor → lyrics_index → news_fetcher → wake_word_trainer →
    #   podcast_feed_poller → calendar_feed_refresher →
    #   audiobook_indexer →
    #   room_book_positions →
    #   command_capture_pruner → support_session_pruner →
    #   acquisition_budget_sweeper → guests_seen_pruner →
    #   printer_status → print_jobs →
    #   print_history → voice_history_pruner → smart_memory → container_guard →
    #   media_catalog → media_understanding → scan_reader →
    #   listenbrainz_fetch →
    #   library_alias_fetch → lyrics_scan → lyrics_fetch →
    #   library_tag_backfill → library_year_fetch → library_cover_art.
    #
    # Per-worker rationale lives on each class (workers/*.py); the radio
    # feature (stations, passive detection, SDR/FM, FCC import) is a
    # PLUGIN and registers its own workers through the plugin runtime.
    from domovoi.plugins_runtime.workers import WORKERS
    from domovoi.workers.audiobook_indexer import AudiobookIndexer
    from domovoi.workers.command_capture_pruner import CommandCapturePruner
    from domovoi.workers.library_alias_fetch import LibraryAliasFetcher
    from domovoi.workers.memory_extractor import MemoryExtractor
    from domovoi.workers.news_fetcher import NewsFetcher
    from domovoi.workers.podcast_feed_poller import PodcastFeedPoller
    from domovoi.workers.wake_word_trainer import WakeWordTrainer

    # `app` refs: the watcher hands each tick to the house-wide timer
    # delivery (domovoi/timer_delivery.py), which announces fired timers
    # and reminders through every eligible room's StreamSession.announce;
    # the sweeper prunes app.state playback dicts; the news fetcher reads
    # the shared probe.
    from domovoi.timer_delivery import TimerDelivery

    app.state.timer_delivery = TimerDelivery(app)
    WORKERS.add_worker(TimerWatcher(app=app), owner="core")
    # Scheduled routines (1.6.0, domovoi/routines/scheduler.py), on the same
    # runner as the timers: a DB poll that claims each time once.
    from domovoi.workers.routine_scheduler import RoutineScheduler

    WORKERS.add_worker(RoutineScheduler(app=app), owner="core")
    WORKERS.add_worker(PlaybackStateSweeper(app), owner="core")
    WORKERS.add_worker(MediaPlaysPruner(), owner="core")
    # The listening history (V051, Up next P1): each room's songs as they
    # end, and the retention (domovoi/music_listens.py). The extender is the
    # listen logger with the rooms' Up next on top (V053, P4): one read of
    # each room's player per tick for both.
    from domovoi.workers.music_listens_pruner import MusicListensPruner
    from domovoi.workers.up_next_extender import UpNextExtender

    WORKERS.add_worker(UpNextExtender(), owner="core")
    WORKERS.add_worker(MusicListensPruner(), owner="core")
    WORKERS.add_worker(MemoryExtractor(), owner="core")
    # Lyric search's line index (V021 track_lyric_lines; domovoi/workers/lyrics_index.py).
    from domovoi.workers.lyrics_index import LyricsIndexer

    WORKERS.add_worker(LyricsIndexer(), owner="core")
    WORKERS.add_worker(NewsFetcher(app=app), owner="core")
    WORKERS.add_worker(WakeWordTrainer(), owner="core")
    WORKERS.add_worker(PodcastFeedPoller(), owner="core")
    # Calendars added by link (V055): read on schedule through the outbound
    # gate, never under INTERNET_ACCESS=never (domovoi/calendar_feeds.py).
    from domovoi.workers.calendar_feed_refresher import CalendarFeedRefresher

    WORKERS.add_worker(CalendarFeedRefresher(), owner="core")
    # No plugin update worker (owner decision 2026-12-09): plugin update
    # checks run only when an admin clicks Check for updates or Check all
    # (domovoi/plugins_runtime/update_check.py, git_source.py).
    # Update notices (1.5.0): a new signed Domovoi release, looked for once
    # a day and at start, only under the internet answer Yes and with
    # "Check for updates by itself" ticked (workers/update_notice_check.py).
    # Its own settings source: the first wait is the 2-minute start delay.
    from domovoi.workers.update_notice_check import UpdateNoticeChecker

    _update_notice_worker = UpdateNoticeChecker()
    WORKERS.add_worker(_update_notice_worker, owner="core", settings_source=_update_notice_worker)
    WORKERS.add_worker(AudiobookIndexer(), owner="core")
    # The place in the book of a room playing one, every 30 s
    # (domovoi/workers/room_book_positions.py).
    from domovoi.workers.room_book_positions import RoomBookPositions

    WORKERS.add_worker(RoomBookPositions(), owner="core")
    # Opt-in command recordings: 14-day retention, the disk cap, and the
    # sweep of rooms no longer opted in (domovoi/command_captures.py).
    WORKERS.add_worker(CommandCapturePruner(), owner="core")
    # Support sessions (1.5.0): a row left open by the last run ends as
    # "server restarted"; transcripts kept 30 days and 200 MB in all
    # (domovoi/support_sessions.py).
    from domovoi import support_sessions as _support_sessions
    from domovoi.workers.support_session_pruner import SupportSessionPruner

    try:
        await _support_sessions.mark_left_open()
    except Exception as e:  # noqa: BLE001
        log.warning("support sessions: startup cleanup failed: %s", e)
    WORKERS.add_worker(SupportSessionPruner(), owner="core")
    # The acquisition time budget: a claimed acquisition past
    # acquisition_max_seconds fails for good (domovoi/acquisitions.py).
    from domovoi.workers.acquisition_budget import AcquisitionBudgetSweeper

    WORKERS.add_worker(AcquisitionBudgetSweeper(), owner="core")
    # Guests seen (V023): a guest's id, address and user agent, deleted 30
    # days after its last action (domovoi/workers/guests_seen_pruner.py).
    from domovoi.workers.guests_seen_pruner import GuestsSeenPruner

    WORKERS.add_worker(GuestsSeenPruner(), owner="core")
    # Printers and scanners (V033): printer status, jobs in flight, and the
    # 90-day job log (domovoi/workers/printing.py).
    from domovoi.workers import printing as printing_workers

    printing_workers.register(WORKERS)
    # Keep voice history (owner, 2026-10-17): once a day, what people said
    # longer ago than the setting goes; also finishes an open "Delete all
    # voice history" (domovoi/workers/voice_history_pruner.py).
    from domovoi.workers.voice_history_pruner import VoiceHistoryPruner

    WORKERS.add_worker(VoiceHistoryPruner(), owner="core")
    # Memory use: Smart (1.6.0): the talking hours counted again, and the
    # models loaded as a block of them begins (domovoi/smart_memory.py).
    from domovoi.workers.smart_memory import SmartMemoryWorker

    WORKERS.add_worker(SmartMemoryWorker(), owner="core")
    # The container guard's checks (domovoi/container_guard/): failures and
    # signs of tampering in the containers Domovoi expects.
    from domovoi.workers.container_guard import ContainerGuardWorker

    WORKERS.add_worker(ContainerGuardWorker(), owner="core")
    # Media understanding (V078): the stat()-only catalogue of Pictures and
    # Videos, and one runner for all understanding work, voice first. It
    # runs the videos attached in chat (V064) first, then library work in
    # the night window and the daytime trickle
    # (domovoi/media_understanding/; it replaced the chat_video worker).
    from domovoi.workers.media_understanding import MediaCatalogWorker
    from domovoi.workers.media_understanding import MediaUnderstandingWorker

    WORKERS.add_worker(MediaCatalogWorker(), owner="core")
    WORKERS.add_worker(MediaUnderstandingWorker(), owner="core")
    # Reading scans (V065): Tesseract OCR first, the vision model for a page
    # OCR can't read, one read at a time, holding off for voice the same way
    # (domovoi/scan_reader/runner.py). Registered as the scan reader the
    # "scan this" flow and the Scan sheet use; whether a scan can be read
    # is asked per scan (tesseract may arrive with an update after start).
    from domovoi.printing import scans as _scans
    from domovoi.scan_reader import answer_for_voice as _scan_answer
    from domovoi.workers.scan_reader import ScanReaderWorker

    WORKERS.add_worker(ScanReaderWorker(), owner="core")
    _scans.register_reader(_scan_answer)
    # Up next P7 (V056): similar artists and song popularity from
    # ListenBrainz, each behind its own switch, the internet answer and the
    # probe; the ONLY code that asks ListenBrainz (the picker reads the
    # stored answers). domovoi/workers/listenbrainz_fetch.py
    from domovoi.workers.listenbrainz_fetch import ListenBrainzFetch

    WORKERS.add_worker(ListenBrainzFetch(), owner="core")
    # Opt-in (off by default) MusicBrainz "also called" names for the
    # library's artists; self-gated per tick on music_alias_fetch_enabled
    # and the connectivity probe (domovoi/workers/library_alias_fetch.py).
    WORKERS.add_worker(LibraryAliasFetcher(), owner="core")
    # Lyrics (V021): the local scan reads .lrc files and the songs' own tags;
    # the opt-in LRCLIB fetch is self-gated per tick on lyrics_lrclib_enabled,
    # INTERNET_ACCESS and the probe, and saves Domovoi-marked .lrc files.
    from domovoi.workers.lyrics_fetch import LyricsFetcher
    from domovoi.workers.lyrics_scan import LyricsScanner

    WORKERS.add_worker(LyricsScanner(), owner="core")
    WORKERS.add_worker(LyricsFetcher(), owner="core")
    # Genre and year for the tracks already in the library (V050): a paced,
    # local re-read of their tags; then, for tracks whose tags give no year
    # but which have a MusicBrainz recording id, that id's first-release
    # year — self-gated per tick on library_enricher_enabled,
    # INTERNET_ACCESS and the probe (domovoi/workers/library_tag_backfill.py,
    # library_year_fetch.py).
    from domovoi.workers.library_tag_backfill import LibraryTagBackfill
    from domovoi.workers.library_year_fetch import LibraryYearFetch

    WORKERS.add_worker(LibraryTagBackfill(), owner="core")
    WORKERS.add_worker(LibraryYearFetch(), owner="core")
    # Cover art from the Cover Art Archive for identified tracks (V058),
    # written into MP3 / FLAC files; self-gated per tick on
    # library_cover_art_enabled, INTERNET_ACCESS and the probe
    # (domovoi/workers/library_cover_art.py).
    from domovoi.workers.library_cover_art import LibraryCoverArt

    WORKERS.add_worker(LibraryCoverArt(), owner="core")
    # (The former office-suite stale-lock sweeper is gone with the
    # OnlyOffice/Collabora engines — the homegrown editors don't lock.)

    # ── Boot-time startup hooks (§4.5) ──────────────────────────────────
    # Boot work runs as NAMED, ordered,
    # connectivity-gated hooks: the library index → enrich chain (the
    # enricher must see library_tracks fully populated, and enriching
    # offline would burn the polite rate-limit window against failing
    # endpoints — it now waits for the first online transition instead
    # of being skipped outright), plus the one-shot audiobook sweep.
    # Registered only outside stub mode (the suite never
    # runs boot sweeps); the §12 milestone names are marked done under
    # stubs so a plugin hook's after="core.library_index" can't hang.
    if settings.use_stubs:
        WORKERS.mark_core_hook_done("core.library_index")
        WORKERS.mark_core_hook_done("core.library_enrich")
    else:
        async def _startup_library_index() -> None:
            from domovoi.workers.library_indexer import index_music_dir

            await index_music_dir()

        async def _startup_library_enrich() -> None:
            from domovoi.workers.library_enricher import enrich_library

            await enrich_library()

        WORKERS.add_startup_hook(
            _startup_library_index, owner="core", name="library_index"
        )
        WORKERS.add_startup_hook(
            _startup_library_enrich,
            owner="core",
            name="library_enrich",
            after="core.library_index",
            requires_online=True,
        )
        if settings.audiobook_indexer_enabled:
            async def _startup_audiobook_index() -> None:
                from domovoi.workers.audiobook_indexer import index_audiobooks_dir

                await index_audiobooks_dir()

            WORKERS.add_startup_hook(
                _startup_audiobook_index, owner="core", name="audiobook_index"
            )

        # The spoken-name index ("play suicide boys" → $uicideboy$) over the
        # freshly indexed library, so the first "play …" after a boot does
        # not wait for it (library_match.warm; never raises).
        async def _startup_spoken_index() -> None:
            from domovoi.handlers.shared.library_match import warm

            await warm()

        WORKERS.add_startup_hook(
            _startup_spoken_index,
            owner="core",
            name="spoken_index",
            after="core.library_index",
        )

    await WORKERS.start_owner("core")

    # Plugin runtime (design §3.7, §4.1 loader ordering): discover bundled
    # + installed plugins and hot-load every enabled one. Runs strictly
    # AFTER the DLL bootstrap (module import order guarantees it; the
    # loader asserts the flag), after the core registries (handlers /
    # capabilities / workers / config) exist, after the connectivity
    # probe is registered so requires_online startup hooks gate
    # correctly, and BEFORE uvicorn starts serving (we're still inside
    # lifespan startup). Exception-isolated — plugin trouble must never
    # take the core down.
    from domovoi.plugins_runtime.loader import LOADER

    LOADER.bind_app(app)
    try:
        # Plugin installs staged and never confirmed (PLG-5): a day old
        # and they go. Nothing is staged in this process yet.
        from domovoi.plugins_runtime.installer import sweep_stale_staging

        sweep_stale_staging()
    except Exception as e:  # noqa: BLE001 — never blocks startup
        log.warning("could not sweep old plugin stagings: %s", e)
    try:
        await LOADER.discover_and_load_all()
    except Exception as e:
        log.error("plugin discovery failed: %s", e)
    if not settings.use_stubs:
        # Friend Houses plugin mail (1.5.0): a fresh restore marker (M1),
        # then mail found mid-work from an unclean stop is charged (H1)
        # before the dispatcher runs. Background; never blocks startup.
        from domovoi.friend_houses import plugin_mail as _fh_plugin_mail
        from domovoi.friend_houses import service as _fh_service

        async def _fh_plugin_mail_start() -> None:
            await _fh_service.refresh_marker()
            await _fh_plugin_mail.start()

        app.state.fh_plugin_mail_task = asyncio.create_task(_fh_plugin_mail_start())

    # Chat-tool milestone (§12): boot performs no eager Letta resync —
    # the install/enable/disable pipeline resyncs on change and
    # /v1/admin/chat/resync is the manual trigger — so the milestone
    # fires once plugin loading has settled the handler registry.
    WORKERS.mark_core_hook_done("core.letta_sync")

    # Tell the plugins just loaded about voice history deleted while the
    # core was down (People -> delete person in the web process): SDK 1.18,
    # core.voice_history_deleted. In the background; the hourly
    # voice-history tick retries (domovoi/voice_history.py).
    from domovoi import voice_history as _voice_history

    _voice_history.schedule_announce()

    # Load the voice models into Ollama in the background, now that plugin
    # handlers are registered and the router's tool list is final — so the
    # first question after a restart doesn't pay the cold start. Never
    # blocks boot (domovoi/llm_warmup.py). Memory use (1.6.0,
    # domovoi/smart_memory.py) decides whether: inside the household's
    # talking hours or in Always ready, so they are counted first; and
    # they are forgotten whenever voice history is deleted.
    from domovoi import smart_memory as _smart_memory
    from domovoi.llm_warmup import cancel_warm_up, schedule_warm_up

    _smart_memory.subscribe_forgets()
    if not settings.use_stubs:
        await _smart_memory.refresh_hours()
    schedule_warm_up("boot")
    # The model queue (voice first) and how many answers at once, checked
    # again every few minutes (domovoi/model_slots.py). Not under stubs:
    # the suite's model calls go straight through, as before.
    from domovoi import model_slots

    if not settings.use_stubs:
        model_slots.start()
    # Likewise the voice encoder and the default Piper voice, in worker
    # threads: the first turn after a restart used to load both, the
    # encoder on the event loop (domovoi/speech_warmup.py). Each room's own
    # voice follows when the room reports it.
    from domovoi.speech_warmup import cancel_speech_warm_up, schedule_speech_warm_up

    schedule_speech_warm_up("boot")
    # The Mac's speech service, when one is configured: a /health look every
    # whisper_remote_probe_sec, so Health follows it between turns
    # (domovoi/clients/whisper_remote.py). No task anywhere else.
    from domovoi.clients.whisper_remote import cancel_probe as cancel_stt_probe, schedule_probe as schedule_stt_probe

    schedule_stt_probe()

    # The Android app phones install from here: after an update brought a
    # new release, fetch it in the background where the household allows
    # it (domovoi/android_app.py auto_refresh; the old one serves meanwhile).
    from domovoi import android_app as _android_app

    _android_app.schedule_auto_refresh(frozen=container_freeze.is_frozen)

    # The server's name on the home network (domovoi/lan_name/): the core
    # announces it on Linux, DomovoiHost on the Windows install (told by a
    # request file). Not under stubs: the suite never binds UDP 5353.
    from domovoi.lan_name import service as _lan_name

    if not settings.use_stubs:
        await _lan_name.start()

    log.info("domovoi started; bot_name=%s", settings.bot_name)
    # Satellites can connect from here on: a timer that went off during
    # startup (or while the server was down) waits for its rooms to
    # reconnect, and its grace window counts from now.
    app.state.timer_delivery.set_accepting()
    # What the last run was still holding for a call, or waiting to say
    # about a failed print: its senders are told, and the print failures
    # are tried again. Telling runs in the background.
    from domovoi.printing.jobs import resume_failure_notices

    for name, step in (("held announcements", held_announcements.close_open(app)),
                       ("print notices", resume_failure_notices())):
        try:
            await asyncio.wait_for(step, 5.0)
        except Exception as e:  # noqa: BLE001 — never blocks startup
            log.warning("%s from the last run not read: %s", name, type(e).__name__)
    # Startup is done: the loop watchdog (installed by main(), never by a
    # test) starts watching this loop, and systemd hears READY=1
    # (domovoi/loop_watchdog.py).
    from domovoi import loop_watchdog

    log_offload.install()  # what plugins added while loading
    loop_watchdog.attach_running_loop()
    from domovoi import link_history

    # Carry out "upgrade the satellites after this update", or resume a run
    # (domovoi/satellite_update_all.py). It waits for the house to be healthy
    # by itself, so start-up never waits on it.
    async def _update_all_at_boot() -> None:
        try:
            await _update_all().boot()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — the dashboard's offer still works
            log.warning("update all: couldn't pick up at start: %s", e)

    update_all_boot = asyncio.create_task(_update_all_at_boot(), name="satellite-update-all-boot")

    async def _stop_update_all() -> None:
        update_all_boot.cancel()
        await _update_all().stop()
        await asyncio.gather(update_all_boot, return_exceptions=True)

    try:
        yield
    finally:
        # A stop is not a stall: lifecycle's exit watchdog bounds it.
        loop_watchdog.detach()
        # By now uvicorn has closed every satellite socket (1012) and waited
        # out, or cancelled, what was in flight (shutdown_grace_sec). This
        # teardown is bounded as a whole (shutdown_teardown_sec) and step by
        # step: a step that overruns is cancelled and left behind, so no
        # plugin or worker can hold the stop open (domovoi/lifecycle.py).
        signal_shutdown("lifespan teardown")  # no-op after a signal
        from domovoi import off_switches as _off_at_stop

        if _off_at_stop.held_all():
            await _off_at_stop.before_restart(settings)  # one more try
        _off_at_stop.stop_retry()
        from domovoi.wake_preview import shutdown as wake_preview_shutdown
        from domovoi.wake_trainer_setup import shutdown as wake_trainer_setup_shutdown
        from domovoi.friend_houses.service import shutdown as friend_houses_shutdown
        from domovoi.printing.jobs import cancel_retries as cancel_print_notices
        from domovoi.streaming import drop_held_announcements

        teardown_started = asyncio.get_running_loop().time()
        await lifecycle.run_teardown(
            [
                # First: the turns' history, timing and recording writes
                # still in flight finish, or are cancelled (and roll back):
                # the loop must not close under one between its UPDATE and
                # its COMMIT, which left its row locked (domovoi/streaming.py).
                # Quick and independent of the rest, so it runs before a slow
                # plugin can use up the budget and leave it only the cancel
                # grace, too short to cancel anything.
                ("turn writes", lambda: _drain_turn_writes(TURN_WRITES_DRAIN_SEC),
                 TURN_WRITES_DRAIN_SEC + 1.5),
                # The closes of the sockets the stop just dropped.
                ("link history", lambda: link_history.drain(app), 2.5),
                ("satellite upgrades", _stop_update_all, 1.0),
                ("LLM warm-up", cancel_warm_up, 1.0),
                ("model slots", model_slots.stop, 1.0),
                ("speech warm-up", cancel_speech_warm_up, 1.0),
                ("speech service probe", cancel_stt_probe, 1.0),
                ("Android app refresh", _android_app.cancel_auto_refresh, 1.0),
                # The goodbye for the network name, so caches drop it now.
                ("network name", _lan_name.stop, 2.0),
                # Plugins first (reverse of startup: they loaded last), then
                # the core worker set, then the probe.
                ("plugins", lambda: LOADER.shutdown(worker_timeout=_STOP_WORKERS_SEC),
                 _STOP_WORKERS_SEC + 1.0),
                ("core workers", lambda: WORKERS.stop_owner("core", timeout=_STOP_WORKERS_SEC),
                 _STOP_WORKERS_SEC + 1.0),
                # Lines still waiting for a room are logged as never said.
                ("held announcements", lambda: drop_held_announcements(app), 1.0),
                ("held announcement records", held_announcements.settle, 2.0),
                ("print notices", cancel_print_notices, 1.0),
                # A "Turn on wake-word training" job still building or
                # downloading: stop its docker child and container.
                ("wake-word training setup", wake_trainer_setup_shutdown, 3.0),
                # "Hear the training voices": its container stops too.
                ("wake-word voice preview", wake_preview_shutdown, 3.0),
                # Friend Houses' listener process (its Tor container stays up
                # so a restart doesn't take the house offline).
                ("Friend Houses listener", friend_houses_shutdown, 12.0),
                # Announcements still in flight stop here; their rows stay
                # pending/sending and the next boot resumes them.
                ("timer delivery", app.state.timer_delivery.shutdown, 2.0),
                # Drop the core registrations so a re-entered lifespan (tests
                # enter it repeatedly in one process) registers a fresh set
                # instead of accumulating duplicates.
                ("core registrations", lambda: WORKERS.remove_owner("core"), 1.0),
                ("fast lane", fast_lane.shutdown, 1.0),
                ("connectivity probe", probe.stop, 1.0),
            ],
            budget_sec=float(settings.shutdown_teardown_sec),
        )
        connectivity_mod.set_current_probe(None)
        log.info(
            "domovoi stopped (teardown %.1f s)",
            asyncio.get_running_loop().time() - teardown_started,
        )


app = FastAPI(title="Voice Domovoi", lifespan=log_offload.around(lifespan))

# CORE-42. Innermost: an admin write restarts the idle hour only once the
# route answered 2xx; a refused write (422, 404, 409...) changes nothing.
app.add_middleware(admin_auth_mod.AdminActivityMiddleware)
# A caller from outside the home network is paired or signed in before they
# get anything (domovoi/outside_gate.py); room devices' sockets and downloads
# by their pairing (domovoi/core_outside_policy.py). Inside the house-cookie
# middleware and the dashboard's hop, so it sees this house's cookies and the
# caller's own address.
app.add_middleware(
    outside_gate.OutsideGate,
    is_open=core_outside_policy.is_open,
    socket_token=admin_auth_mod.device_token_from_websocket,
    origin_ok=lambda conn: origin_allowed(conn.headers.get("origin")),
    room_socket=core_outside_policy.room_socket,
    room_fetch=core_outside_policy.room_fetch,
)
# The device cookies are named per house (domovoi/house_id.py).
app.add_middleware(house_id.HouseCookieMiddleware)
# CORE-8. The core has no browser UI of its own, which is exactly why it
# was reachable: a page anywhere on the internet could point a name it
# owns at this box (DNS rebinding) and then read /v1/admin/snapshot,
# /v1/admin/hardware and the pre-setup config from the victim's browser as
# same-origin. Answer only to names that mean this machine on this LAN.
app.add_middleware(LanHostMiddleware)
# CORE-7. Added last, so it wraps the host check: the cheapest possible
# refusal for a body nobody is going to read anyway.
app.add_middleware(BodyLimitMiddleware)
# Outermost (added last): the dashboard's hop on a WSL host, where the
# caller's address is taken only with its secret (domovoi/web_hop.py).
app.add_middleware(web_hop.WebHopMiddleware)


@app.exception_handler(RequestValidationError)
async def _validation_error_body(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's own 422, minus what the caller sent. Its default body
    carries each error's ``input`` (and ``ctx``), so a friend file wrapped
    in a list or an object came straight back in the refusal, and so would
    any other secret posted in the wrong shape. Where and why stay."""
    errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


# Plugin management API (install/confirm/enable/disable/uninstall/upgrade)
# — every mutation depends on domovoi.auth.require_admin (structurally
# gated from day one; the auth stage only adds the setup/login endpoints).
from domovoi.plugins_runtime.installer import plugins_admin_router  # noqa: E402

app.include_router(plugins_admin_router)

# Plugin update checks (domovoi/plugins_runtime/update_check.py): the open
# read of each GitHub-sourced plugin's answer, and the admin's "check now".
from domovoi.plugins_runtime.update_check import update_check_router  # noqa: E402

app.include_router(update_check_router)

# Printers, printing and scanning (domovoi/printing/routes.py): device-read,
# device and admin tiers on their own routes.
from domovoi.printing.routes import router as printing_router  # noqa: E402

app.include_router(printing_router)

# The guest Wi-Fi card (domovoi/guest_wifi_routes.py): household read and
# print, admin set-up and chosen screens.
from domovoi.guest_wifi_routes import router as guest_wifi_router  # noqa: E402

app.include_router(guest_wifi_router)

# Recipes and cooking mode (domovoi/recipes/routes.py): add a recipe from a
# link (the one outbound fetch, on request), and a room's cooking step.
from domovoi.recipes.routes import router as recipes_router  # noqa: E402

app.include_router(recipes_router)

# Reading scans (domovoi/scan_reader/routes.py): "What does it say?".
from domovoi.scan_reader.routes import router as scan_reader_router  # noqa: E402

app.include_router(scan_reader_router)

# Groups: named sets of rooms and the shared queues (domovoi/music_groups.py,
# domovoi/music_groups_routes.py).
from domovoi.music_groups_routes import router as music_groups_router  # noqa: E402

app.include_router(music_groups_router)

# Routines (1.6.0, domovoi/routines/): make, change and run them.
from domovoi.routines.routes import router as routines_router  # noqa: E402

app.include_router(routines_router)

# A room's player fetching a remote stream or file through the core (SDK
# 1.17, domovoi/player_relay.py): open, the one-use token is the credential.
from domovoi.player_relay import router as player_relay_router  # noqa: E402
from domovoi.player_relay import redact as redact_relay  # noqa: E402

app.include_router(player_relay_router)

# Satellite support sessions (1.5.0): an admin's shell on one satellite
# (domovoi/support_sessions.py, domovoi/support_routes.py).
from domovoi.support_routes import router as support_router  # noqa: E402

app.include_router(support_router)

# The house identity backup (1.5.0, S3-4; domovoi/identity_backup_routes.py).
from domovoi.identity_backup_routes import router as identity_backup_router  # noqa: E402

app.include_router(identity_backup_router)

# Whole-house backup and move (1.6.0, domovoi/house_backup/): admin-only
# routes, and the "last backup" line of "Is my house OK?".
from domovoi import house_backup  # noqa: E402
from domovoi.house_backup.routes import router as house_backup_router  # noqa: E402

app.include_router(house_backup_router)
house_backup.register()

# Away chat (1.5.0, domovoi/away/routes.py): the web says the phones
# changed, and asks whether the away onion is up.
from domovoi.away.routes import admin_router as away_admin_router  # noqa: E402
from domovoi.away.routes import router as away_router  # noqa: E402

app.include_router(away_router)
app.include_router(away_admin_router)

# Faster direct connections between friend houses (1.6.0,
# domovoi/friend_houses/direct_routes.py): settings, per friend, Test.
from domovoi.friend_houses.direct_routes import router as fh_direct_router  # noqa: E402

app.include_router(fh_direct_router)

# Photos between friend houses (1.6.0, P2; domovoi/friend_houses/share_routes.py).
from domovoi.friend_houses.share_routes import router as fh_share_router  # noqa: E402

app.include_router(fh_share_router)

# Recent problems (Settings → System → Health): this process's last
# warnings and errors, an admin read (domovoi/recent_problems_routes.py).
from domovoi.recent_problems_routes import router as recent_problems_router  # noqa: E402

app.include_router(recent_problems_router)

# Freezes and restarts for Settings → System → Health, an admin read
# (domovoi/freeze_report.py).
from domovoi.freeze_routes import router as freeze_router  # noqa: E402

app.include_router(freeze_router)

# "This is the house now": an admin undoes a wrong copy mark once the old
# data folder is gone (domovoi/house_copy_routes.py).
from domovoi.house_copy_routes import router as house_copy_router  # noqa: E402

app.include_router(house_copy_router)

# The model queue: the web's hold on a slot, and the Models page's status
# line (domovoi/model_slots_routes.py).
from domovoi.model_slots_routes import router as model_slots_router  # noqa: E402

app.include_router(model_slots_router)


@app.get("/v1/voice/activity", dependencies=[Depends(require_device)])
async def get_voice_activity() -> dict[str, Any]:
    """Whether a voice turn is being answered now (domovoi/voice_activity.py):
    ``{"busy"}`` and nothing else (review round 1: no counts or timings
    over the device tier). The web process's document jobs ask before
    every model call (parts and the combine step) and wait while it is
    true, so a question in a room waits at most for the one call already
    running. Device tier, like the turns themselves."""
    return {"busy": bool(voice_activity.snapshot()["busy"])}


@app.post(
    "/v1/intent",
    # Device tier: a turn here runs handlers as any room (it can play
    # music, set timers, read back memory), so it takes the household
    # token or an admin Bearer. Satellites present the token; the
    # pre-setup LAN grace keeps a fresh install talking.
    dependencies=[Depends(require_device)],
)
async def post_intent(intent: Intent):
    probe: ConnectivityProbe = app.state.probe
    ctx = Context(
        room_id=intent.room_id,
        session_id=intent.session_id,
        online=probe.online,
        bot_name=settings.bot_name,
        # Room and session are the body's word, not a proven room (round 7
        # R7-VOICE-2): no answer to a room's voice or microphone question.
        caller_named_session=True,
    )
    # A voice turn in progress for its routing (voice_activity.py): a
    # home-server document job waits between its parts while it runs.
    async with voice_activity.turn("intent"):
        try:
            async with session_scope() as s:
                response = await route(intent, ctx, s)
        except Exception:
            # route() answers a handler's or a plugin's failure itself; this
            # is what is left (the commit, the database gone): the same
            # honest line in the ordinary reply, not a 500 with a traceback
            # (capability N5). Not a cancellation: that stays one.
            from domovoi.log_privacy import said

            log.exception("POST /v1/intent: the turn %r failed", said(intent.transcript))
            response = Response(
                text=TURN_FAILED_TEXT,
                session_id=intent.session_id,
                matched_handler=None,
                matched_path="error",
                online=ctx.online,
                expect_followup=False,
            )

    if not intent.synthesize:
        return response

    # Synthesize the response text to audio and return as WAV bytes. The
    # response text and metadata come back in headers so the client can log
    # or subtitle without re-parsing.
    tts = get_tts_client()
    audio_bytes = await tts.synthesize(response.text)
    headers = {
        "X-Response-Text": quote(response.text, safe=""),
        "X-Session-Id": str(response.session_id) if response.session_id else "",
        "X-Matched-Handler": response.matched_handler or "",
        "X-Matched-Path": response.matched_path or "",
        "X-Online": "true" if response.online else "false",
    }
    return FastAPIResponse(
        content=audio_bytes, media_type="audio/wav", headers=headers
    )


@app.post(
    "/v1/phone/voice",
    # Device tier without the pre-setup grace — the drop-in socket's gate
    # (check_live_mic_websocket) for a request: the household token or an
    # admin Bearer, 501 before an admin exists. A recording of someone in
    # the house, answered as any room would be.
    dependencies=[Depends(admin_auth_mod.require_device_after_setup)],
)
async def phone_voice_turn(
    audio: UploadFile = File(..., description="16 kHz mono PCM16, raw or as a WAV file"),
    phone_id: str = Form(..., max_length=64),
    # chat_threads.id is a BIGINT: a bigger number is refused here (422)
    # rather than reaching the database as an overflow.
    thread_id: int = Form(..., ge=1, le=2**63 - 1),
    player: str | None = Form(None, max_length=2048),
    # False: the phone speaks the reply itself (its own voice pick), so no
    # audio is rendered for it. Default true, as before.
    speak: bool = Form(True),
    viewer: Any = chat_access.VIEWER,
    request: Request = None,  # type: ignore[assignment]
) -> Any:
    """One push-to-talk turn from the app's chat mic: speech-to-text, voice
    identification, the router satellites use, text-to-speech (unless
    ``speak`` is false), and both turns written into chat thread
    ``thread_id``. Never registers a satellite session. See
    ``domovoi/phone_voice.py`` for the request and the answer."""
    from domovoi import phone_voice

    data = await audio.read(phone_voice.MAX_CLIP_BYTES + 4096)
    try:
        return await phone_voice.run_phone_turn(
            app,
            phone_id=phone_id,
            thread_id=thread_id,
            audio=data,
            player=phone_voice.parse_player(player),
            speak=speak,
            viewer=viewer,
            # What a keyless caller's announcements count against.
            caller_addr=admin_auth_mod.request_source(request) if request is not None else None,
        )
    except phone_voice.PhoneTurnRefused as e:
        return JSONResponse(status_code=e.status, content={"detail": e.detail, "code": e.code})


class _PhoneTextBody(BaseModel):
    # What was typed (domovoi/phone_voice.py MAX_TEXT_CHARS).
    text: str = Field(..., max_length=2000)
    # The app's device id: names the routing session (phone-<id>), as on
    # the voice turn; a caller with a device key may only name its own.
    phone_id: str = Field(..., max_length=64)
    # chat_threads.id is a BIGINT: anything past it is refused (422).
    thread_id: int = Field(..., ge=1, le=2**63 - 1)
    # The typed row already in the thread (the web's send wrote it): only
    # the reply is written. Omitted: both rows are.
    user_message_id: int | None = Field(None, ge=1, le=2**63 - 1)
    # What the client's own player is doing ({"title", "artist", "kind",
    # "playing"}), for "what's playing".
    player: dict[str, Any] | None = None
    # True: the client plays the returned actions itself, as the app does
    # for the mic. False (the web): media for a phone's player isn't
    # played, and the reply says so.
    plays_here: bool = False
    # No "fast_paths_only" field (round 7 R7-CHAT-2/3): every typed turn is
    # fast paths only, never the client's choice. One sent anyway (an older
    # web) is ignored, as any unknown field is.


@app.post(
    "/v1/phone/text",
    # The voice turn's gate: the device tier without the pre-setup grace.
    dependencies=[Depends(admin_auth_mod.require_device_after_setup)],
)
async def phone_text_turn(body: _PhoneTextBody, request: Request, viewer: Any = chat_access.VIEWER) -> Any:
    """One TYPED turn from a chat, answered as the chat mic answers a
    spoken one (``/v1/phone/voice``) without speech-to-text or
    text-to-speech: the same router, the phone's session for this thread,
    confirmations, guests and private chats. Fast paths only, always: no
    model and none of the chat's own handlers ("forget me" among them).
    The web's typed send hands house commands here (web/backend/api/chat.py). See
    ``domovoi/phone_voice.py`` ``run_phone_text_turn``."""
    from domovoi import phone_voice

    try:
        # The web's hop for a phone's away turn names the device its away
        # key proved (chat_access.bridge_viewer); anyone else is as resolved.
        viewer = await chat_access.bridge_viewer(request, viewer)
        player = phone_voice.parse_player(json.dumps(body.player)) if body.player else {}
        return await phone_voice.run_phone_text_turn(
            app,
            phone_id=body.phone_id,
            thread_id=body.thread_id,
            text_=body.text,
            player=player,
            viewer=viewer,
            user_message_id=body.user_message_id,
            plays_here=body.plays_here,
            # The web forwards the client's address (X-Forwarded-For): a
            # keyless caller's announcements count against it.
            caller_addr=admin_auth_mod.request_source(request),
            # The chat path's guest rule (no household credential at all):
            # a guest's typed turn never runs a routine (handlers/routines.py).
            guest=await admin_auth_mod.request_is_guest(request),
        )
    except phone_voice.PhoneTurnRefused as e:
        return JSONResponse(status_code=e.status, content={"detail": e.detail, "code": e.code})


# ─── Lookups (assistant plan part 5, W1; domovoi/lookup_web.py) ──────────


class _LookupBody(BaseModel):
    # Search words, or the https address of a page the person named. One
    # of the two.
    query: str | None = Field(None, max_length=300)
    url: str | None = Field(None, max_length=2000)
    # False: this server's own sources only (its manual, an offline
    # library): no question needed, and it works with internet off. True:
    # the person allowed the internet for this lookup.
    internet: bool = True
    limit: int = Field(3, ge=1, le=3)
    # With internet: the web sources only (a second round when the first
    # found nothing that answers).
    web_only: bool = False


@app.post(
    "/v1/phone/lookup",
    # Device tier without the pre-setup grace, like the phone's voice turn:
    # the household token or an admin Bearer, 501 before an admin exists.
    # It sends the words (or fetches the page) on the household's behalf.
    dependencies=[Depends(admin_auth_mod.require_device_after_setup)],
)
async def phone_lookup(body: _LookupBody, request: Request) -> Any:
    """Look something up for a phone chat (or the dashboard's chat, which
    calls this too): at most 3 results, each ``{title, url, site,
    snippet, extract, source, source_name, source_class, licence}``, plus
    ``internet_used`` and a plain ``notice`` when the household's own
    search failed and Wikipedia answered instead.

    ``query`` searches the sources in the core's order (this server's own
    first, then Wikipedia and Wikidata through its search helper, then the
    open web or the household's own search); with ``internet`` false only
    this server's own sources are asked. ``url`` reads that page (HTTPS
    only, no cookies, no JavaScript, 2 MB at most, its main text).

    The household's internet answer "never" refuses anything that would
    leave the house with the standard refusal (409, ``X-Domovoi-Refusal:
    internet-off``); a local-only search still answers. The AI switch
    doesn't apply: nothing here asks a model. 429 past 30 lookups a minute
    for everyone together or 10 for one caller (a local-only search isn't
    counted); 422 for a page that isn't HTTPS or can't be read
    (``{detail, code}``)."""
    from domovoi import egress, lookup_web

    query = " ".join((body.query or "").split())
    url = (body.url or "").strip()
    if bool(query) == bool(url):
        raise HTTPException(status_code=422, detail="send query or url (one of them)")
    needs_internet = bool(url) or body.internet
    if needs_internet and egress.internet_turned_off():
        raise egress.http_exception("a lookup")
    # Paced only when something would leave the house: for the house and for
    # each caller (a local-only search costs nobody's minute).
    key = lookup_web.caller_key(request.headers, admin_auth_mod.request_source(request))
    if needs_internet and not lookup_web.PACE.allow(key=key):
        return JSONResponse(status_code=429, content={"detail": "Too many lookups this minute. Try again shortly.",
                                                      "code": "too_many"})
    try:
        if url:
            outcome = await lookup_web.read_page(url, query=query)
        else:
            outcome = await lookup_web.run_lookup(query, internet=body.internet, limit=body.limit,
                                                   web_only=body.web_only and body.internet)
    except egress.InternetTurnedOff:
        raise egress.http_exception("a lookup")
    except lookup_web.LookupRefused as e:
        return JSONResponse(status_code=422, content={"detail": str(e), "code": e.code})
    out = outcome.as_dict()
    out["destination"] = lookup_web.destination("page" if url else "search", url or None, own_host=False)
    return out


@app.get("/v1/lookup/sources", dependencies=[Depends(admin_auth_mod.require_device_read)])
async def lookup_sources() -> dict[str, Any]:
    """The lookup sources in the order they are asked (Settings → Chat & AI
    → Search, and the chat): ``{sources: [{slug, registered_as, name,
    lookup_class, needs_permission, core}], order, always_allow,
    own_search, destination, internet}``. No key, no address."""
    from domovoi import egress, lookup, lookup_web

    order = lookup_web.household_order()
    return {
        "sources": lookup.describe_sources(household_order=order),
        "order": order,
        "always_allow": bool(settings.lookup_always_allow),
        "own_search": lookup_web.own_search(),
        "destination": lookup_web.destination("search", own_host=False),
        "internet": egress.policy() or "",
    }


class _SearchTestBody(BaseModel):
    kind: Literal["brave", "searxng"]
    # A key or address typed but not saved yet; absent tests the saved one.
    key: str | None = None
    url: str | None = None


@app.post(
    "/v1/admin/config/search-test",
    # The security tier, like the AcoustID test: it sends the household's
    # key (or one an admin pasted) out of the house.
    dependencies=[Depends(require_admin_security)],
)
async def admin_search_test(body: _SearchTestBody) -> dict[str, Any]:
    """Settings → Chat & AI → Search → "Use your own search" → Test: one
    search of a fixed word with the typed key or address, else the saved
    one. ``{result: works|refused|unreachable|error, detail}``; 409 under
    internet "never"; 422 with nothing to test. The key is never echoed,
    logged or stored here."""
    from domovoi import egress, lookup_web
    from domovoi.config_schema import FIELD_BY_NAME, coerce_and_validate

    if egress.internet_turned_off():
        raise egress.http_exception("the search test")
    if body.kind == "brave":
        typed = (body.key or "").strip()
        if len(typed) > 256:
            raise HTTPException(status_code=422, detail="that is longer than a Brave Search key")
        if typed:
            try:
                key = str(coerce_and_validate(FIELD_BY_NAME["lookup_brave_key"], typed))
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e))
        else:
            key = str(settings.lookup_brave_key or "").strip()
        if not key:
            raise HTTPException(status_code=422, detail="no Brave Search key to test: paste one, or save one first")
        try:
            return await lookup_web.test_own_search("brave", key=key)
        except egress.InternetTurnedOff:
            raise egress.http_exception("the search test")
    typed_url = (body.url or "").strip()
    if typed_url:
        try:
            url = str(coerce_and_validate(FIELD_BY_NAME["lookup_own_searxng_url"], typed_url))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    else:
        url = str(settings.lookup_own_searxng_url or "").strip()
    if not url:
        raise HTTPException(status_code=422, detail="no SearXNG address to test: type one, or save one first")
    try:
        return await lookup_web.test_own_search("searxng", url=url)
    except egress.InternetTurnedOff:
        raise egress.http_exception("the search test")


# Said once per process: an unbound challenge means a satellite still on
# code from before the address binding. It takes the new code on its next
# upgrade; the line is how an operator sees the transition is not over.
_UNBOUND_CHALLENGE_SEEN = False


@app.get("/v1/alive")
async def alive() -> dict[str, Any]:
    """Liveness, and nothing else: answered by the event loop itself, with
    no database, no lock and no credential behind it. A core that answers
    here is running, however slow or sick ``/v1/health`` says it is (a
    database that is down answers 503 there). The dashboard's "Restart the
    core" ends a core only when this has stayed silent for longer than the
    core's own loop watchdog waits (web/backend/core_restart.py), which
    takes the process id from systemd, never from here: the answer no
    longer carries the pid (security review round 7, R7-ROUTE-16; an open
    read has no use for it)."""
    return {"alive": True}


def _arrival_ports(request: Any) -> set[int] | None:
    """The port a request reached this core at (the listening socket's), or
    None when it cannot be told (a direct call): the identity proof is
    signed for this box's own addresses at that port only."""
    try:
        server = request.scope.get("server") if request is not None else None
        port = int(server[1]) if server and server[1] else None
    except (AttributeError, TypeError, ValueError, IndexError):
        port = None
    return {port} if port else None


def _from_outside(request: Any) -> bool:
    """Whether a request comes from outside the home, for what gets logged
    about it. A stand-in with no connection (an in-process call) is not."""
    try:
        return outside_gate.is_outside(request)
    except AttributeError:
        return False


def _room_device_source(conn: Any) -> str | None:
    """The address one room device is calling from, for the "set up for a
    different server" inference (join_problems.identity_checked), or None
    when it can't be told. A trusted proxy with no forwarded address (the
    web process, a host's forwarder) stands for every device at once, and
    naming it would be wrong. Never raises."""
    try:
        if conn is None or conn.client is None:
            return None
        if ((conn.client.host in admin_auth_mod.LOOPBACK_PEERS
                or conn.client.host in admin_auth_mod.TRUSTED_PROXIES)
                and not conn.headers.get("x-forwarded-for")):
            return None
        source = admin_auth_mod.request_source(conn)
        # A caller from the internet is no room device of this house to warn
        # about (domovoi/outside_gate.py).
        return None if outside_gate.address_class(source) == "outside" else source
    except Exception:  # noqa: BLE001 — a hint must never break the caller
        return None


@app.get("/v1/health")
async def health(
    challenge: str | None = None, addr: str | None = None,
    request: Request = None,  # type: ignore[assignment] — injected; None when called directly
) -> dict[str, Any]:
    """Liveness, plus this install's cryptographic identity.

    ``identity`` carries the Ed25519 public key and its fingerprint — the
    string a prepared satellite image is baked with and the dashboard
    shows. Pass ``?challenge=<nonce>`` and the answer also carries a
    signature over that nonce, which is what lets a satellite tell this
    household's server from anything else listening on 6370: a replayed
    answer signs somebody else's nonce and fails.

    Pass ``&addr=<host:port>`` — the address the caller dialed — and the
    signature covers that too, and is only given when the address is one
    of this box's own (an interface address, loopback, or a name listed in
    ``TRUSTED_HOSTS``). That is what stops a LAN host that merely forwards
    this request to the real core from passing the answer off as its own:
    the core will not sign for the relay's address, and an answer signed
    for the core's own address does not match what the satellite dialed.
    A refused address comes back as ``addr_refused`` with no signature.
    The address's PORT counts too (SAT-13): an address of this box is
    signed for only at the port this request arrived at (the core's own),
    so something else on this machine listening elsewhere and forwarding
    here is refused like any other relay; a host vouches for a changed
    port explicitly (``server_identity.VOUCHED_ADDRESS_SOURCES``).
    The bare ``challenge`` form is still answered, for satellites running
    code from before the binding; they take the new code on their next
    upgrade.

    A challenge that starts with ``pairing-proof.`` (1.4.0 devices) asks
    for the approval-proof advert to be signed: the bound answer then
    carries ``pairing_proof`` (the exchange version, 0 for none) and the
    signature covers ``pairing_proof=N`` as a last line, so a host in the
    middle that strips the field breaks the signature rather than passing
    this server off as one that cannot prove an approval. It rides in the
    challenge because a separate flag could be stripped too.

    The pre-identity fields are untouched, so a satellite that predates
    this (and any other caller) reads exactly what it always read.

    ``stt`` is the speech-recognition state alone (``ok`` / ``fallback`` /
    ``unavailable`` / ...; see ``clients.whisper.stt_status``). The core
    is healthy either way — it deliberately boots without STT rather than
    not at all — so this is a signal for the installer and tray, never a
    503. The details (models, the load error) are on
    ``/v1/admin/hardware``.
    """
    try:
        async with session_scope() as s:
            await s.execute(text("SELECT 1"))
    except Exception as e:
        # An open route: the driver's text can name the database's host,
        # port and user, so it goes to the log only (R7-ROUTE-11).
        log.warning("health: database unreachable: %s", e)
        raise HTTPException(status_code=503, detail="db unreachable") from e
    if not HANDLERS:
        raise HTTPException(status_code=503, detail="no handlers registered")
    doc: dict[str, Any] = {
        "status": "ok",
        # A fixed word, not the household's name for its assistant: this
        # answer is open. Satellites only need it to be there
        # (satellite/discovery.py).
        "bot_name": "Domovoi",
        "use_stubs": "true" if settings.use_stubs else "false",
        "stt": stt_status()["state"],
        # Whether a speech worker is stuck (domovoi/turn_watchdog.py), and
        # nothing about when anybody spoke: this answer is open.
        "speech": turn_watchdog.open_speech_health(),
    }
    # Who hears the turns, only when a speech service on the host is
    # configured (the Mac): Health says "on this Mac's graphics chip" or why
    # not. Absent everywhere else, so their answer is what it was.
    from domovoi.clients.whisper import engine_status

    _engine = engine_status()
    if _engine is not None:
        # Never when the latest turn was heard (``last_at``): this answer is
        # open, and that says whether anybody is home.
        doc["stt_engine"] = {k: _engine.get(k) for k in (
            # Not who heard the latest turn, or why: that moves only when
            # someone speaks (the signed-in house check has it).
            "active", "host_state", "local_standby", "use_host",
            "shares_gpu")}
    if PAIRING_PROOF_VERSION:
        # 1.4.0: this server can PROVE an approval to a room device — the
        # exchange in satellite/pairing_proof.py. A device that asks every
        # server it finds for approval asks only those that say so.
        doc["pairing_proof"] = PAIRING_PROOF_VERSION
    global _UNBOUND_CHALLENGE_SEEN
    if challenge is not None and len(challenge) > server_identity.CHALLENGE_MAX_LEN:
        raise HTTPException(status_code=400, detail="challenge is too long")
    # Only URL-safe characters are ever signed: a nonce or an address with
    # a newline in it would let an unbound signature double as a bound
    # one (see server_identity._CHALLENGE_RE).
    if challenge is not None and not server_identity.valid_challenge(challenge):
        raise HTTPException(status_code=400, detail="challenge has characters that cannot be signed")
    if addr is not None and not server_identity.valid_addr(addr):
        raise HTTPException(status_code=400, detail="addr is not a host:port")
    try:
        identity = server_identity.load_or_create()
        if not challenge:
            doc["identity"] = identity.public_document()
        elif addr is None and server_identity.asks_for_pairing_proof(challenge):
            # Every device that asks this form also names the address it
            # dialed: an unbound answer to it is only ever useful to
            # something in between, so it is not signed.
            block = identity.public_document()
            block["challenge"] = challenge
            doc["identity"] = block
        elif addr is None:
            if not _UNBOUND_CHALLENGE_SEEN:
                _UNBOUND_CHALLENGE_SEEN = True
                log.info(
                    "a satellite asked for the identity proof without naming "
                    "the address it dialed: it is running code from before "
                    "the address binding and takes the new code on its next "
                    "upgrade (this is logged once per start)"
                )
            doc["identity"] = identity.health_answer(challenge)
        elif server_identity.dialed_address_is_ours(addr, listen_ports=_arrival_ports(request)):
            signed_proof = None
            if server_identity.asks_for_pairing_proof(challenge):
                signed_proof = int(PAIRING_PROOF_VERSION or 0)
                doc["pairing_proof"] = signed_proof
            doc["identity"] = identity.health_answer(
                challenge, addr=addr, pairing_proof=signed_proof,
            )
            if signed_proof is None:
                # A room device checking the server it is pinned to before
                # it connects. One that never connects afterwards was set
                # up for a different server (S3-4): said in Settings → Rooms.
                source = _room_device_source(request)
                if source is not None:
                    join_problems.identity_checked(source)
        else:
            # Nothing is logged or shown on Rooms for a caller from outside
            # the home: they would choose what it says.
            if request is None or not _from_outside(request):
                # One fixed line, however many addresses are asked for: the
                # asker hasn't shown who they are.
                log.warning(
                    "refused to sign an identity proof for an address that is not "
                    "this server's. Only if someone set a satellite up with it (a "
                    "name, a NAT or a port-forward that reaches this server) does it "
                    "belong in TRUSTED_HOSTS; otherwise something between a satellite "
                    "and this server may be relaying its questions, and it must not "
                    "be listed. Settings, Rooms has more."
                )
                log.info("the address asked for: %s", shown(addr))
                # And where an admin looks: Settings → Rooms says it too.
                join_problems.addr_refused(address(addr))
            block: dict[str, Any] = identity.public_document()
            block["challenge"] = challenge
            block["addr_refused"] = addr
            doc["identity"] = block
    except OSError as e:      # pragma: no cover — read-only config dir
        log.warning("could not load the server identity: %s", e)
    except crypto_backend.CryptoUnavailable as e:
        # Liveness still answers; the identity is missing, which every
        # satellite refuses, and the boot log said why at ERROR.
        log.error("no server identity: %s", e)
    return doc


@app.get("/v1/time")
async def server_time() -> dict[str, Any]:
    """This host's clock and time zone, for the satellites to copy.

    A Pi has no battery clock and Pi OS boots in Europe/London; NTP fixes
    the clock only when the house has internet and nothing fixes the zone.
    Every satellite calls this on connect (and stage 2 of a prepared card
    calls it before anything else) and applies ``tz`` + ``epoch`` through
    its root helper. Open like /v1/health: a device asks before it is
    paired, and there is nothing here worth protecting.
    """
    from domovoi.host_time import server_time_document

    return server_time_document()


@app.get("/v1/music/cover/{track_id}")
async def music_cover(track_id: int, request: Request) -> Any:
    """A library track's cover art, for a room's screen (the room display,
    domovoi/room_display.py: its ``now_playing.art``).

    Open, as the dashboard's ``/api/music/library/{id}/cover`` is: an image
    request carries no credential, and a room phone holds only its room
    key, which no HTTP route takes. It IS that route: the same bytes, the
    same content type sniffed from the picture's first bytes, the same
    strong ``ETag`` / ``Cache-Control`` and ``304``. A library track only:
    the id is looked up in ``library_tracks`` and its file is
    containment-checked inside MUSIC_DIR (an integer id, so no path from
    the caller ever reaches the disk). ``404`` for an unknown id, a track
    with no cover, or a server without the web package."""
    if not 1 <= track_id <= 2**31 - 1:
        raise HTTPException(status_code=404, detail=f"track {track_id} not found")
    try:
        from web.backend.api.music import track_cover
    except Exception as e:  # noqa: BLE001 — a core installed without web/
        log.debug("cover route: the web package is not importable: %s", e)
        raise HTTPException(status_code=404, detail="no cover art") from None
    return await track_cover(track_id, request, size=None)


@app.get("/v1/room-media/{token}")
async def room_media_thumb(token: str) -> Any:
    """A photo or video result's thumbnail for a room's screen (1.5.0,
    domovoi/room_media.py: the ``room_display`` frame's ``media.items[].thumb``).

    Open, as ``/v1/music/cover`` is: a room phone holds only its room key,
    which no HTTP route takes, so the token IS the credential. It is random,
    names one item of results shown in one room, lives in this process only
    and works for 10 minutes. The bytes are the dashboard's own thumbnail
    (a photo) or poster frame (a video). ``404`` for anything else."""
    from domovoi import room_media

    return await room_media.serve(token)


@app.get(
    "/v1/admin/room-media/{room_id}",
    dependencies=[Depends(require_device_read), Depends(room_ids.require_room_id_path)],
)
async def admin_room_media(room_id: str) -> dict[str, Any]:
    """Photo and video results on a room's screen now (1.5.0,
    domovoi/room_media.py :func:`web_media`): ``{"media": null | {id, said,
    count, more, expires_in_ms, items}}`` for the dashboard's
    ``GET /api/satellites/{room}/media`` (the video satellite's kiosk).

    Device read tier: what was said, captions, dates and file paths. The
    open snapshot carries only ``{room: results id}``."""
    from domovoi import room_media

    return {"media": room_media.web_media(room_id)}


@app.get(
    "/v1/stats/latency",
    # Device READ tier (2026-10-08, REV-11): counts per room and window say
    # whether somebody just spoke in a room.
    dependencies=[Depends(require_device_read)],
)
async def stats_latency(
    since: datetime | None = Query(
        None,
        description=(
            "ISO 8601 start of the window (no offset = UTC). Default: the "
            "last 7 days."
        ),
    ),
    room: str | None = Query(None, max_length=MAX_ROOM_ID_CHARS),
) -> dict[str, Any]:
    """Where recent voice turns spent their time, per stage — numbers only.

    Per-stage ``{count, p50, p95, max}`` in milliseconds over the most
    recent 1000 timed turns at or after ``since`` (optionally one room):
    capture length, speech-to-text, voice identification, routing, the
    first reply audio, and the total from end of speech to that audio.
    Plus how the turns routed (``paths``), the Whisper settings those
    turns ran on (``whisper_seen``), and what is transcribing now
    (``whisper``). See domovoi/turn_timings.py.

    It reads ``intents_log.timings`` (V015), which holds no text and no
    identity, and returns counts and milliseconds — no transcript, no
    person, no session. It takes a paired device all the same (the
    household token, an admin session or the dashboard cookie, with the
    pre-setup grace): a turn count for one room over the last 30 seconds
    says whether somebody just spoke there, and who is in which room is a
    household read since 2026-10-08. docs/SECURITY_PRIVACY.md says so.

    ``503`` when the database is unreachable or V015 hasn't been applied.
    """
    from domovoi.clients.whisper import whisper_runtime
    from domovoi.turn_timings import has_timings_column, latency_summary

    try:
        async with session_scope() as s:
            if not await has_timings_column(s):
                raise HTTPException(
                    status_code=503,
                    detail=(
                        "intents_log.timings is missing: run the database "
                        "migrations (V015); turns are timed from a minute "
                        "after that, no restart needed"
                    ),
                )
            doc = await latency_summary(s, since=since, room=room)
    except HTTPException:
        raise
    except Exception as e:
        log.warning("latency summary: database unreachable: %s", e)
        raise HTTPException(status_code=503, detail="db unreachable") from e
    doc["whisper"] = whisper_runtime()
    return doc


@app.get("/v1/handlers", response_model=list[HandlerInfo])
async def handlers() -> list[HandlerInfo]:
    """The live handler registry: core handlers and enabled plugins', in
    dispatch order. ``example_phrases`` is each handler's own list
    (``Handler.example_phrases``, kept out of the tool description the
    routing model reads), else the "Example: '...'" clause of a plugin's
    tool description (domovoi.handlers.base.example_phrases_of)."""
    from domovoi.handlers.base import example_phrases_of

    return [
        HandlerInfo(
            name=h.name,
            requires_network=h.requires_network,
            tool_schema=h.tool_schema,
            fast_path_count=len(h.fast_paths),
            priority_band=h.priority_band,
            origin=h.plugin_slug or "core",
            display={
                "label": h.display.label,
                "tone": h.display.tone,
                "icon": h.display.icon,
            },
            example_phrases=example_phrases_of(h),
            chat_exposed=bool(getattr(h, "chat_exposed", False)),
        )
        for h in HANDLERS
    ]


@app.get("/v1/connectivity", response_model=ConnectivityState)
async def connectivity() -> ConnectivityState:
    """The probe's view, plus the household's internet answer (``policy``)
    and why ``online`` says what it says (``reason``: connected / offline /
    turned_off — the last when the answer is ``never`` and the probe
    doesn't dial). The gate applies the moment the answer changes; the
    probe's own state catches up on its re-check."""
    from domovoi import egress

    probe: ConnectivityProbe = app.state.probe
    turned_off = egress.internet_turned_off()
    if turned_off:
        reason = "turned_off"
    elif getattr(probe, "reason", None) in ("connected", "offline"):
        reason = probe.reason
    else:
        reason = "connected" if probe.online else "offline"
    return ConnectivityState(
        online=bool(probe.online) and not turned_off,
        last_checked_at=probe.last_checked_at,
        last_online_at=probe.last_online_at,
        target=probe.target,
        policy=egress.policy(),
        reason=reason,
    )


# ─── Sound sync (satellites pull rendered clips instead of rsync) ────────
# The satellites mirror the rendered greeting / canned audio under
# satellite/sounds/ by hashing against this manifest and downloading only
# what changed — so editing greetings (web UI) + a core re-render
# is all it takes; no manual rsync of sounds/.


async def _resolve_voice_root(voice: str | None) -> Path:
    """Map a requested voice name (or None → the registry default) to its
    rendered-clip subtree under sounds/voices/<slug>/. Falls back to the
    bare sounds dir if no voice is registered yet (pre-seed)."""
    name = voice
    if not name:
        try:
            async with session_scope() as s:
                default = await VoicesRepository(s).get_default()
            name = default["name"] if default else None
        except Exception:
            name = None
    return voice_dir(name) if name else SOUNDS_DIR


@app.get("/v1/sounds/manifest")
async def sounds_manifest(voice: str | None = None) -> dict[str, str]:
    """`{relative_path: sha256}` for every rendered MP3 in a voice's subtree
    (recursive: network_issues.mp3 + sample.mp3 + greetings/*.mp3). `voice`
    defaults to the registry default. Empty before the first render. Keys
    are relative to the voice subtree, so a satellite's cache is voice-
    agnostic at canonical paths (greetings/…, network_issues.mp3)."""
    root = await _resolve_voice_root(voice)
    # Off the event loop (incident 2026-12-02): every satellite asks for
    # this on every reconnect, and reading each clip on the loop while the
    # disk was saturated froze the core long enough to drop every room.
    return await asyncio.to_thread(_sounds_manifest_sync, root)


def _sounds_manifest_sync(root: Path) -> dict[str, str]:
    manifest: dict[str, str] = {}
    if root.is_dir():
        for p in sorted(root.rglob("*.mp3")):
            rel = p.relative_to(root).as_posix()
            manifest[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return manifest


async def _signed_envelope(channel: str, manifest: Any, *, serial_key: str | None = None) -> dict[str, Any]:
    """``identity.signed_manifest`` in a worker thread: loading the key and
    the serial store's read (and write, when a list changed) are file I/O,
    and the satellites ask for these envelopes on every reconnect, all at
    once after a core hiccup (incident 2026-12-02: a loop frozen on a file
    call under disk pressure dropped every room)."""

    def sign() -> dict[str, Any]:
        identity = server_identity.load_or_create()
        return identity.signed_manifest(channel, manifest, serial_key=serial_key)

    return await asyncio.to_thread(sign)


@app.get("/v1/sounds/manifest.sig")
async def sounds_manifest_signed(voice: str | None = None) -> dict[str, Any]:
    """The same clip list inside an envelope this server signed — the
    shape the code and payload channels already have. Nothing here is
    executed, but these are the clips the room SAYS: a pinned satellite
    asks for this and refuses a list its own server did not sign, so a host
    on the path cannot decide what a greeting sounds like. Declared before
    the ``{path:path}`` catch-all so the literal wins; the unsigned
    ``manifest`` keeps serving older satellites.

    Each voice's list keeps its own serial (V-st-01): ``?voice=`` is the
    caller's choice, and while every voice shared one serial, alternating
    two of them minted a new one per request and ran it ahead of the clock.
    The key is the default voice (no ``?voice=``), the voice's directory for
    a voice with rendered clips, or one shared entry for any name without
    them — so an unknown name cannot grow the store either."""
    manifest = await sounds_manifest(voice)
    if not voice:
        voice_key = ""
    else:
        root = await _resolve_voice_root(voice)
        voice_key = root.name if await asyncio.to_thread(root.is_dir) else "?"
    return await _signed_envelope(
        server_identity.SOUNDS_CHANNEL, manifest,
        serial_key=server_identity.sounds_serial_key(voice_key),
    )


def _file_under(root: Path, path: str) -> Path | None:
    """``root / path`` with links followed, when that stays strictly inside
    ``root`` (already resolved); None otherwise. The request's ``path`` is
    checked as text first, so nothing outside ``root`` is looked up on disk:
    an absolute path, a drive, a backslash, a NUL or a ``..`` part is
    refused before any file is touched. Shared by the file channels below
    (sounds, satellite code, wake models). Each route repeats the realpath
    and prefix check where it opens the file, and touches only the path
    that check passed."""
    if not path or "\x00" in path or "\\" in path or ":" in path:
        return None
    if path.startswith("/") or ".." in path.split("/"):
        return None
    base = os.path.realpath(root)
    full = os.path.realpath(os.path.join(base, path))
    if not full.startswith(base + os.sep):
        return None
    return Path(full)


@app.get("/v1/sounds/{path:path}")
async def sounds_file(path: str, voice: str | None = None) -> FileResponse:
    """Serve a rendered clip from a voice's subtree. Guarded to MP3s
    strictly inside that subtree (no path-traversal, no .voice sidecars)."""
    root = (await _resolve_voice_root(voice)).resolve()
    base = os.path.realpath(root)
    checked = _file_under(root, path)
    full = os.path.realpath(checked) if checked is not None else ""
    if not full.startswith(base + os.sep):
        raise HTTPException(status_code=404, detail="not found")
    target = Path(full)
    if target.suffix != ".mp3" or not target.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(target, media_type="audio/mpeg")


# ─── Satellite code channel (in-field upgrades) ──────────────────────────
# A second file channel, parallel to /v1/sounds but for the satellite's own
# source tree (satellite/). A connected Pi, told to upgrade, mirrors this
# manifest the same way it mirrors the sounds manifest: hash-compare, download
# only changed files, verify each body's sha256 against the manifest, then
# self-restart. Integrity is the per-file sha256 here — NOT the git SHA, which
# is only a version label (the working tree is routinely dirty, so its bytes
# don't match any commit).
#
# The bundled satellite/sounds/*.mp3 are intentionally NOT carried here (they
# have their own /v1/sounds channel) — a documented v1 limitation. The
# allowlist below also keeps caches (__pycache__/*.pyc), editor backups
# (*.bak), and any .env secret from ever leaving the host.
SATELLITE_CODE_DIR = Path(settings.repo_dir) / "satellite"
# Kept in sync with satellite_media/payload.py::_CODE_EXT_ALLOW — see the
# note there on why ".example" matters. ".ps1" (2026-10-13) carries the
# Windows satellite's installer in the bundle a Windows laptop downloads;
# inert on a Pi, and a satellite's own code sync does not take it.
_SAT_CODE_EXT_ALLOW = frozenset(
    {".py", ".toml", ".txt", ".md", ".service", ".sh", ".ps1", ".json", ".example"}
)


def _is_allowed_satellite_code(p: Path) -> bool:
    """Whether ``p`` may be served over the satellite-code channel: an
    allowlisted extension, no ``__pycache__`` segment anywhere in its path,
    not an editor backup (.bak) or compiled bytecode (.pyc), and not a .env
    secret (basename ``.env`` or any ``.env*``)."""
    if p.suffix not in _SAT_CODE_EXT_ALLOW:
        return False
    if "__pycache__" in p.parts:
        return False
    name = p.name
    if not name or name.endswith((".bak", ".pyc")):
        return False
    if name.startswith(".env"):
        return False
    return True


@app.get("/v1/satellite-code/manifest")
async def satellite_code_manifest() -> dict[str, str]:
    """`{relative_path: sha256}` for every allowlisted file under satellite/.
    Keys are POSIX-relative to satellite/ so the Pi can mirror them straight
    into its own checkout. Empty if the tree is missing (non-clone deploy).
    423 while the container guard's freeze is on (docs/CONTAINER_GUARD.md)."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    # Off the event loop: it hashes the whole satellite tree, on every
    # satellite's reconnect (see `_sounds_manifest_sync`).
    return await asyncio.to_thread(_satellite_code_manifest_sync)


def _satellite_code_manifest_sync() -> dict[str, str]:
    manifest: dict[str, str] = {}
    if SATELLITE_CODE_DIR.is_dir():
        for p in SATELLITE_CODE_DIR.rglob("*"):
            # Skip symlinks: read_bytes() would follow one out of the tree and
            # leak an out-of-satellite/ file's sha256 (and the Pi would then
            # fetch it). The file endpoint's resolve()+relative_to guard blocks
            # serving such a target, but the manifest must not list it either.
            # There are no legitimate symlinks in satellite/.
            if p.is_symlink() or not p.is_file() or not _is_allowed_satellite_code(p):
                continue
            rel = p.relative_to(SATELLITE_CODE_DIR).as_posix()
            manifest[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return manifest


@app.get("/v1/satellite-code/manifest.sig")
async def satellite_code_manifest_signed() -> dict[str, Any]:
    """The same file list, inside an envelope this server signed.

    A satellite that was prepared with this server's fingerprint asks for
    this instead of the plain manifest, and refuses the upgrade if the
    signature does not check out — so a host that merely answers on 6370
    cannot hand a Pi a file list of its own choosing. The manifest travels
    INSIDE the envelope, so there is no window in which the list could
    change between being signed and being used.

    Declared before the ``{path:path}`` catch-all so the literal wins.
    ``/v1/satellite-code/manifest`` keeps serving the unsigned shape for
    devices prepared before identities existed.
    """
    manifest = await satellite_code_manifest()
    return await _signed_envelope(server_identity.CODE_CHANNEL, manifest)


@app.get("/v1/satellite-code/bundle.tar.gz")
async def satellite_code_bundle() -> FastAPIResponse:
    """The satellite tree as one deterministic ``.tar.gz`` — what a spare
    computer's install command downloads (Settings → Rooms → Add a
    spare device). The same files as the manifest above, under
    ``satellite/``. The command runs it only after matching its SHA-256
    against the digest the dashboard quoted
    (``/v1/satellite-code/bundle.sha256``), so this is safe to serve as
    openly as the rest of the channel. 423 while the container guard's
    freeze is on. Declared before the catch-all so the literal wins."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    from domovoi import satellite_bundle

    bundle = await asyncio.to_thread(
        satellite_bundle.current, SATELLITE_CODE_DIR, _is_allowed_satellite_code
    )
    return FastAPIResponse(
        content=bundle.data,
        media_type="application/gzip",
        headers={
            "Content-Disposition": 'attachment; filename="domovoi-satellite.tar.gz"',
            "X-Content-SHA256": bundle.sha256,
            "Cache-Control": "no-store",
        },
    )


@app.get("/v1/satellite-code/bundle.sha256")
async def satellite_code_bundle_digest() -> dict[str, Any]:
    """The bundle's SHA-256 and size: what the dashboard writes into the
    install command it shows. Public, like the bundle itself."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    from domovoi import satellite_bundle

    bundle = await asyncio.to_thread(
        satellite_bundle.current, SATELLITE_CODE_DIR, _is_allowed_satellite_code
    )
    return {
        "sha256": bundle.sha256,
        "size": len(bundle.data),
        "files": bundle.files,
        "path": "/v1/satellite-code/bundle.tar.gz",
    }


@app.get("/v1/satellite-code/{path:path}")
async def satellite_code_file(path: str) -> FileResponse:
    """Serve one allowlisted file from satellite/. Guarded against
    path-traversal and the denylist (no __pycache__, .bak, .pyc, .env). The
    path is confined to satellite/ before the file is looked at
    (:func:`_file_under`), as in sounds_file. 423 while the container
    guard's freeze is on."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    root = SATELLITE_CODE_DIR.resolve()
    base = os.path.realpath(root)
    checked = _file_under(root, path)
    full = os.path.realpath(checked) if checked is not None else ""
    if not full.startswith(base + os.sep):
        raise HTTPException(status_code=404, detail="not found")
    target = Path(full)
    if not _is_allowed_satellite_code(target) or not target.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(target, media_type="application/octet-stream")


# ─── The Windows satellite's runtime (spare devices, 2026-10-13) ──────────
# The embeddable Python and the win_amd64 wheels a Windows laptop's install
# command needs, pinned file by file in satellite/windows-runtime.json and
# fetched into this server's cache only when an admin asks
# (domovoi/satellite_windows.py). Served openly on the LAN, like the code
# bundle: public files the installer checks byte for byte against the lock
# it got from the bundle whose digest the dashboard quoted.


def _windows_lock() -> dict[str, Any]:
    from domovoi import satellite_windows

    try:
        return satellite_windows.load_lock(SATELLITE_CODE_DIR / satellite_windows.LOCK_NAME)
    except satellite_windows.LockError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@app.get("/v1/satellite-windows/files/{name}")
async def satellite_windows_file(name: str) -> FileResponse:
    """One file of the Windows runtime, if the lock lists it and the cached
    bytes are the pinned ones; 404 otherwise (the installer then fetches
    the same pinned file upstream). 423 while the container guard's freeze
    is on."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    from domovoi import satellite_windows

    lock = _windows_lock()
    path = await asyncio.to_thread(satellite_windows.cached_file, lock, name)
    if path is None:
        raise HTTPException(status_code=404, detail="not cached on this server")
    return FileResponse(path, media_type="application/octet-stream")


@app.get("/v1/admin/satellite-windows", dependencies=[Depends(require_admin_read)])
async def admin_satellite_windows() -> dict[str, Any]:
    """Whether this server holds every Windows runtime file, and the fetch's state."""
    from domovoi import kit_rooms, satellite_windows

    st = await asyncio.to_thread(satellite_windows.status, _windows_lock())
    st["kit_note"] = kit_rooms.note("the Windows room's Python and packages", ready=st.get("ready", False))
    return st


@app.post("/v1/admin/satellite-windows/fetch", dependencies=[Depends(require_admin_mutation)])
async def admin_satellite_windows_fetch() -> dict[str, Any]:
    """Start fetching the Windows runtime (python.org and PyPI, ~95 MB,
    every file held to its pin). Answers at once; poll the status."""
    from domovoi import satellite_windows

    lock = _windows_lock()
    started = satellite_windows.start_fetch(lock)
    return {"started": started, **(await asyncio.to_thread(satellite_windows.status, lock))}


# ─── The Windows satellite Setup and its setup codes (2026-10-21) ─────────
# DomovoiSatelliteSetup.exe (windows/installer/DomovoiSatelliteSetup.iss) is
# the double-click front end of install-windows.ps1. The dashboard's "make
# the code" asks for a setup code naming the room's enrolment payload; the
# Setup trades it here for that payload and the bundle's digest, exactly
# what the PowerShell command quotes (domovoi/satellite_setup.py: a code is
# not a credential, and it expires). The Setup file itself comes from the
# project's GitHub release, on an admin's word, and is handed out here.


class _SetupCodeBody(BaseModel):
    payload: str = Field(..., min_length=1, max_length=1024)


def _setup_code_answer(made: dict[str, Any]) -> dict[str, Any]:
    from domovoi import satellite_setup

    code = made["code"]
    return {
        "code": code,
        "code_display": satellite_setup.display_code(code),
        "expires_at": made["expires_at"],
        "server": satellite_setup.server_text(made["core"]),
        "file_name": satellite_setup.download_name(code, made["core"]),
        "download_path": satellite_setup.DOWNLOAD_PATH + code,
        "short_path": satellite_setup.SHORT_PATH + satellite_setup.display_code(code),
    }


@app.post("/v1/admin/satellite-setup/codes", dependencies=[Depends(require_admin_mutation)])
async def admin_satellite_setup_code(body: _SetupCodeBody) -> dict[str, Any]:
    """A setup code for one room's enrolment payload, live for 24 hours (the
    same code again while it lives). 422 for a payload the devices would
    refuse."""
    from domovoi import satellite_setup

    try:
        made = satellite_setup.make_code(body.payload)
    except satellite_setup.SetupCodeError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    return _setup_code_answer(made)


@app.get("/v1/satellite-setup/codes/{code}")
async def satellite_setup_code(code: str, challenge: str | None = None) -> dict[str, Any]:
    """What the Setup gets for a live code: the room's enrolment payload
    and the satellite bundle's SHA-256, as the PowerShell command carries
    them, plus the parts it shows (room, fingerprint). With ``challenge``
    (16 random bytes in hex, the Setup's), signed by this server's
    identity key (``public_key``, ``signature``: domovoi/satellite_setup.py
    setup_message), which is what the Setup holds the answer to. Public on
    the LAN like the bundle: nothing in it is a secret. 404 for an unknown
    or expired code, 422 for a malformed challenge; 423 while the container
    guard's freeze is on."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    from domovoi import satellite_bundle, satellite_setup
    from satellite import enrolment

    if challenge is not None and not satellite_setup.valid_challenge(challenge):
        raise HTTPException(status_code=422, detail="the challenge must be 32 lower-case hex digits")
    payload = satellite_setup.lookup(code)
    if payload is None:
        raise HTTPException(status_code=404, detail="that setup code is not known here: it has expired "
                            "(after 24 hours, or when the server restarted) or was mistyped")
    parsed = enrolment.parse(payload)
    bundle = await asyncio.to_thread(
        satellite_bundle.current, SATELLITE_CODE_DIR, _is_allowed_satellite_code
    )
    answer = {
        "format": 1,
        "code": satellite_setup.normalize_code(code),
        "payload": payload,
        "core": parsed.core,
        "room": parsed.room,
        "room_id": parsed.room_id,
        "fingerprint": parsed.fp,
        "bundle_sha256": bundle.sha256,
        "bundle_size": len(bundle.data),
        "bundle_path": "/v1/satellite-code/bundle.tar.gz",
        "expires_at": satellite_setup.expires_at(code),
    }
    if challenge is not None:
        identity = server_identity.load_or_create()
        message = satellite_setup.setup_message(challenge, answer["code"], payload, bundle.sha256)
        answer.update(challenge=challenge, algorithm=server_identity.ALGORITHM,
                      public_key=identity.public_key_b64,
                      signature=server_identity.b64(identity.sign(message)))
    return answer


async def _satellite_setup_download(code: str) -> FileResponse:
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    from domovoi import satellite_setup
    from satellite import enrolment

    payload = satellite_setup.lookup(code)
    if payload is None:
        return FastAPIResponse(
            status_code=404, media_type="text/plain; charset=utf-8",
            content="This Domovoi setup link has expired (codes last 24 hours) or was mistyped.\n"
                    "Make a new code on the dashboard: Settings > Rooms > add a spare device.\n")
    path = await asyncio.to_thread(satellite_setup.cached_file)
    if path is None:
        return FastAPIResponse(
            status_code=404, media_type="text/plain; charset=utf-8",
            content="This Domovoi server doesn't hold the Windows Setup yet.\n"
                    "On the dashboard, Settings > Rooms > add a spare device: press\n"
                    "\"get the Windows Setup\", then open this link again.\n")
    name = satellite_setup.download_name(satellite_setup.normalize_code(code), enrolment.parse(payload).core)
    return FileResponse(path, media_type="application/vnd.microsoft.portable-executable", filename=name,
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@app.get("/v1/satellite-setup/download/{code}")
async def satellite_setup_download(code: str) -> FileResponse:
    """The Windows satellite Setup, named so it carries this code and the
    server (``DomovoiSatelliteSetup_<code>_<host>_<port>.exe``): the Setup
    reads them back and nobody types them. 404 with a plain sentence for an
    expired code or a server that doesn't hold the Setup yet."""
    return await _satellite_setup_download(code)


@app.get("/win/{code}", include_in_schema=False)
async def satellite_setup_short(code: str) -> FileResponse:
    """The same download, at an address short enough to type into the
    laptop's browser (``http://192.168.1.20:6370/win/K7M4-QX2P``)."""
    return await _satellite_setup_download(code)


@app.get("/v1/admin/satellite-setup", dependencies=[Depends(require_admin_read)])
async def admin_satellite_setup() -> dict[str, Any]:
    """Whether this server holds the Windows satellite Setup, from which
    release, and the fetch's state."""
    from domovoi import satellite_setup

    return await asyncio.to_thread(satellite_setup.status)


@app.post("/v1/admin/satellite-setup/fetch", dependencies=[Depends(require_admin_mutation)])
async def admin_satellite_setup_fetch() -> dict[str, Any]:
    """Start fetching the Setup from the project's GitHub release (held to
    that release's SHA256SUMS). Answers at once; poll the status. Refused
    under internet access "never" (the job says so)."""
    await container_freeze.require_unfrozen("satellite_channel")
    from domovoi import satellite_setup

    started = satellite_setup.start_fetch()
    return {"started": started, **(await asyncio.to_thread(satellite_setup.status))}


# ─── The Android app, from this server (spare devices, 2026-10-15) ────────
# A phone scans the dashboard's QR code and lands on GET /join here: a small
# page (domovoi/join_page/) that offers the Domovoi app from this server's
# cache and opens it as the room. The APKs are the ones android/release.json
# pins (version, SHA-256, size, the release key's certificate), fetched from
# the project's GitHub release on an admin's word or uploaded by one, and
# served only while each passes domovoi/android_app.py check_apk — its own
# v2/v3 signature verified, by the pinned key. Public on the LAN like the
# satellite code: a phone that is not in the household yet downloads them.

JOIN_PAGE_DIR = Path(__file__).resolve().parent / "join_page"
_JOIN_ASSETS = {"join.js": "text/javascript; charset=utf-8", "join.css": "text/css; charset=utf-8"}
# The page's own headers (the core stamps none of its own): only this
# server's script and style, no frames, no referrer, revalidated.
_JOIN_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}


def _android_manifest() -> dict[str, Any]:
    from domovoi import android_app

    try:
        return android_app.load_manifest()
    except android_app.ManifestError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@app.get("/join", include_in_schema=False)
async def join_page() -> FileResponse:
    """The page a phone's camera opens from the spare-device QR code (the
    room code rides in its #fragment, never sent here), and the "get the
    Domovoi app" page for household phones. Public, static."""
    return FileResponse(JOIN_PAGE_DIR / "join.html", media_type="text/html; charset=utf-8",
                        headers=_JOIN_HEADERS)


@app.get("/join/{asset}", include_in_schema=False)
async def join_page_asset(asset: str) -> FileResponse:
    if asset not in _JOIN_ASSETS:
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(JOIN_PAGE_DIR / asset, media_type=_JOIN_ASSETS[asset], headers=_JOIN_HEADERS)


@app.get("/v1/android-app")
async def android_app_public() -> dict[str, Any]:
    """The app release this server hands out (``release`` null before the
    first one) and, per ABI, whether it holds a checked copy. Public: the
    join page reads it on a phone that has not joined the household."""
    from domovoi import android_app

    return await asyncio.to_thread(android_app.public_status, _android_manifest())


@app.get("/v1/android-app/files/{name}")
async def android_app_file(name: str) -> FileResponse:
    """One release APK, if the manifest names it and the cached copy passes
    every check (size, SHA-256, its signature by the pinned release key,
    its ABI); 404 otherwise. 423 while the container guard's freeze is on."""
    await container_freeze.require_unfrozen("android_app", public=True)
    from domovoi import android_app

    manifest = _android_manifest()
    path = await asyncio.to_thread(android_app.cached_file, manifest, name)
    if path is None:
        raise HTTPException(status_code=404, detail="not on this server")
    return FileResponse(path, media_type="application/vnd.android.package-archive", filename=name,
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})


@app.get("/v1/admin/android-app", dependencies=[Depends(require_admin_read)])
async def admin_android_app() -> dict[str, Any]:
    """The public view plus what is missing, the sizes, the fetch's state,
    and whether internet access is off (then only an upload can fill it)."""
    from domovoi import android_app

    return await asyncio.to_thread(android_app.status, _android_manifest())


@app.post("/v1/admin/android-app/fetch", dependencies=[Depends(require_admin_mutation)])
async def admin_android_app_fetch() -> dict[str, Any]:
    """Start fetching the release's APKs from the project's GitHub release
    (each held to the manifest and its signature). Answers at once; poll
    the status. 409 before the first release; refused under internet
    access "never" (the job says so)."""
    await container_freeze.require_unfrozen("android_app")
    from domovoi import android_app

    manifest = _android_manifest()
    if not manifest.get("release"):
        raise HTTPException(status_code=409, detail="there is no app release yet")
    started = android_app.start_fetch(manifest)
    return {"started": started, **(await asyncio.to_thread(android_app.status, manifest))}


@app.post("/v1/admin/android-app/upload", dependencies=[Depends(require_admin_mutation)])
async def admin_android_app_upload(request: Request) -> dict[str, Any]:
    """An admin hands the server one of the release's APKs (no internet
    here, or a slow line), as multipart field ``file``: kept only if it is
    exactly one the manifest names (size and SHA-256) and its signature is
    the release key's. 422 with the reason otherwise; 413 when it is bigger
    than any of them.

    The body is parsed HERE, after the admin gate and the freeze: a
    ``File()`` parameter would have FastAPI read (and spool to disk) the
    whole upload before the gate ran, for anyone (security review
    2026-10-15)."""
    await container_freeze.require_unfrozen("android_app")
    from domovoi import android_app

    manifest = _android_manifest()
    if not manifest.get("release"):
        raise HTTPException(status_code=409, detail="there is no app release yet")
    if not (request.headers.get("content-type") or "").lower().startswith("multipart/form-data"):
        raise HTTPException(status_code=415, detail="send the APK as a multipart upload (field 'file')")
    from domovoi.transport_guard import read_multipart

    form = await read_multipart(request, max_files=1, max_fields=4)
    file = form.get("file")
    if file is None or isinstance(file, str):
        raise HTTPException(status_code=422, detail="the upload carries no file (field 'file')")
    limit = max(e["size"] for e in manifest["release"]["apks"])
    target = android_app.upload_target(manifest)
    written = 0
    try:
        with open(target, "wb") as out:
            while True:
                chunk = await file.read(1 << 20)
                if not chunk:
                    break
                written += len(chunk)
                if written > limit:
                    raise HTTPException(
                        status_code=413,
                        detail=f"this file is bigger than any app file of Domovoi "
                               f"{manifest['release']['version_name']}",
                    )
                out.write(chunk)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    finally:
        await form.close()
    try:
        entry = await asyncio.to_thread(android_app.accept_upload, manifest, target)
    except android_app.ApkRefused as e:
        raise HTTPException(status_code=422, detail={"reason": e.reason, "message": str(e)}) from None
    return {"accepted": entry["file"], "abi": entry["abi"],
            **(await asyncio.to_thread(android_app.status, manifest))}


# ─── The Linux satellite's own Python (spare devices, 2026-10-15) ─────────
# The relocatable CPython a Linux laptop's install command uses when the
# computer's own python3 won't do (too old, missing, not Debian-family),
# pinned per machine in satellite/locks/linux-python.txt and fetched into
# this server's cache only when an admin asks (domovoi/satellite_linux.py).
# Served openly on the LAN, like the Windows runtime: public files the
# installer checks byte for byte against the lock in the bundle whose
# digest the dashboard quoted.


def _linux_lock() -> dict[str, Any]:
    from domovoi import satellite_linux

    try:
        return satellite_linux.load_lock(SATELLITE_CODE_DIR / satellite_linux.LOCK_REL)
    except satellite_linux.LockError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@app.get("/v1/satellite-linux/files/{name}")
async def satellite_linux_file(name: str) -> FileResponse:
    """The pinned Python for a Linux laptop, if the lock lists it and the
    cached bytes are the pinned ones; 404 otherwise (the installer then
    fetches the same pinned file upstream). 423 while the container guard's
    freeze is on."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    from domovoi import satellite_linux

    lock = _linux_lock()
    path = await asyncio.to_thread(satellite_linux.cached_file, lock, name)
    if path is None:
        raise HTTPException(status_code=404, detail="not cached on this server")
    return FileResponse(path, media_type="application/octet-stream")


@app.get("/v1/satellite-linux/wheels/{lock}/")
async def satellite_linux_wheel_index(lock: str) -> FastAPIResponse:
    """A Linux room's Python packages from this server (offline kit, P6):
    pip's ``--find-links`` page for ``satellite/locks/<lock>.txt``, only
    when this server holds a wheel the lock allows for every package; 404
    otherwise (install-pc.sh then uses PyPI). Open on the LAN like the
    Python itself: public files pip checks against the lock's hashes."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    from domovoi import satellite_linux

    parsed = satellite_linux.pc_lock(SATELLITE_CODE_DIR / "locks", lock)
    page = None if parsed is None else await asyncio.to_thread(satellite_linux.wheel_index, parsed)
    if page is None:
        raise HTTPException(status_code=404, detail="this server holds no packages for that lock")
    return FastAPIResponse(content=page, media_type="text/html")


@app.get("/v1/satellite-linux/wheels/{lock}/{name}")
async def satellite_linux_wheel(lock: str, name: str) -> FileResponse:
    """One wheel of that page: only a file the lock allows for its package."""
    await container_freeze.require_unfrozen("satellite_channel", public=True)
    from domovoi import satellite_linux

    parsed = satellite_linux.pc_lock(SATELLITE_CODE_DIR / "locks", lock)
    path = None if parsed is None else await asyncio.to_thread(satellite_linux.cached_wheel, parsed, name)
    if path is None:
        raise HTTPException(status_code=404, detail="not cached on this server")
    return FileResponse(path, media_type="application/octet-stream")


@app.get("/v1/admin/satellite-linux", dependencies=[Depends(require_admin_read)])
async def admin_satellite_linux() -> dict[str, Any]:
    """Whether this server holds the Linux satellite's Python (and, from an
    offline kit, its packages for each lock), and the fetch's state."""
    from domovoi import kit_rooms, satellite_linux

    st = await asyncio.to_thread(satellite_linux.status, _linux_lock())
    st["wheels"] = await asyncio.to_thread(satellite_linux.wheels_status, SATELLITE_CODE_DIR / "locks")
    st["kit_note"] = kit_rooms.note("a Linux room's Python", ready=st.get("ready", False))
    return st


@app.post("/v1/admin/satellite-linux/fetch", dependencies=[Depends(require_admin_mutation)])
async def admin_satellite_linux_fetch() -> dict[str, Any]:
    """Start fetching the Linux satellite's Python (GitHub, ~65 MB for both
    machines, every file held to its pin). Answers at once; poll the status."""
    from domovoi import satellite_linux

    lock = _linux_lock()
    started = satellite_linux.start_fetch(lock)
    return {"started": started, **(await asyncio.to_thread(satellite_linux.status, lock))}


# ─── Old computers: the room stick (2026-10-16) ───────────────────────────
# Settings → Rooms → add a spare device → Old computer (USB stick). An
# admin's "Prepare the stick" downloads Debian's netinst the first time
# (pinned in domovoi/usb_stick/debian-image.json) and re-packs it with the
# room's code, the satellite bundle and our installer answers
# (domovoi/usb_stick/). The finished image, its Raspberry Pi Imager list and
# manifest are served without a login at /v1/usb-stick/<id>/… (a random id
# per stick): Imager and a browser download can't send one, and nothing on a
# stick is a secret (Debian's public image, the public satellite code, the
# server's address and public fingerprint; the computer still waits for its
# approval code).


def _usb_stick_pin() -> dict[str, Any]:
    from domovoi.usb_stick import image as stick_image

    try:
        return stick_image.load_pin()
    except stick_image.PinError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


def _usb_stick_options():
    """What the installer is told beyond the room: this server's time zone,
    Wi-Fi on or off (USB_STICK_WIFI), the QEMU kit's markers (test seam)."""
    import os

    from domovoi.host_time import local_timezone_name
    from domovoi.usb_stick import image as stick_image

    tz = local_timezone_name() or "Etc/UTC"
    options = stick_image.Options(timezone=tz, wifi=bool(settings.usb_stick_wifi),
                                  debug=os.environ.get("DOMOVOI_USB_STICK_DEBUG") == "1")
    try:
        options.check()
    except stick_image.StickError:
        options = stick_image.Options(wifi=options.wifi, debug=options.debug)
    return options


async def _usb_stick_clips() -> dict[str, bytes]:
    """The spoken-code clips ("Your setup code is", the digits) in the
    household's voice, rendered as for a Pi card; none when they can't be
    (the stick then shows the code without saying it)."""
    from domovoi import canned_sounds
    from domovoi.usb_stick import image as stick_image

    try:
        await asyncio.wait_for(canned_sounds.render_setup_clips(), timeout=90)
    except Exception as e:  # noqa: BLE001 — a quiet stick, not a failed one
        log.warning("USB stick: setup clips not rendered: %s", e)
    out: dict[str, bytes] = {}
    for name in stick_image.CLIP_NAMES:
        try:
            out[name] = (canned_sounds._SETUP_DIR / name).read_bytes()
        except OSError:
            pass
    return out


@app.get("/v1/admin/usb-stick", dependencies=[Depends(require_admin_read)])
async def admin_usb_stick() -> dict[str, Any]:
    """Debian's image (cached or not), whether a stick can be prepared now
    (``refusal``: busy, no xorriso, internet never without the image, short
    of disk), the job and the finished sticks."""
    from domovoi.usb_stick import jobs as stick_jobs

    return await asyncio.to_thread(stick_jobs.status, _usb_stick_pin())


class _UsbStickBuildBody(BaseModel):
    payload: str = Field(..., min_length=1, max_length=1024)


@app.post("/v1/admin/usb-stick/build", dependencies=[Depends(require_admin_mutation)])
async def admin_usb_stick_build(body: _UsbStickBuildBody) -> dict[str, Any]:
    """Start preparing a stick for the room code in ``payload`` (the
    dashboard's spare-device code). The code must carry this server's own
    fingerprint: a stick only ever enrols a room with the server that made
    it. 409 with ``{reason, message}`` when it can't start (the card says
    why); 422 for a code it can't carry. Answers at once; poll the status."""
    await container_freeze.require_unfrozen("satellite_media")
    from domovoi import satellite_bundle
    from domovoi.usb_stick import image as stick_image
    from domovoi.usb_stick import jobs as stick_jobs

    pin = _usb_stick_pin()
    try:
        enrol = stick_image.parse_room(body.payload)
    except stick_image.StickError as e:
        raise HTTPException(status_code=422, detail={"reason": e.reason, "message": str(e)}) from None
    own = server_identity.load_or_create().fingerprint
    if enrol.fp != own:
        raise HTTPException(status_code=422, detail={
            "reason": "not_this_server",
            "message": "that room code is for another Domovoi server; make it on this one"})
    why = await asyncio.to_thread(stick_jobs.refusal, pin)
    if why is not None:
        raise HTTPException(status_code=409, detail=why)
    clips = await _usb_stick_clips()

    def bundle() -> bytes:
        return satellite_bundle.current(SATELLITE_CODE_DIR, _is_allowed_satellite_code).data

    started, why = await asyncio.to_thread(
        stick_jobs.start, pin, body.payload, bundle, _usb_stick_options(), clips)
    if not started:
        raise HTTPException(status_code=409, detail=why)
    return {"started": True, **(await asyncio.to_thread(stick_jobs.status, pin))}


@app.delete("/v1/admin/usb-stick/builds/{build_id}", dependencies=[Depends(require_admin_mutation)])
async def admin_usb_stick_delete(build_id: str) -> dict[str, Any]:
    """Remove a finished stick's image from this server (about 800 MB)."""
    from domovoi.usb_stick import jobs as stick_jobs

    if not await asyncio.to_thread(stick_jobs.delete_build, build_id):
        raise HTTPException(status_code=404, detail="no such stick")
    return await asyncio.to_thread(stick_jobs.status, _usb_stick_pin())


def _usb_stick_build_or_404(build_id: str) -> dict[str, Any]:
    from domovoi.usb_stick import jobs as stick_jobs

    doc = stick_jobs.build_info(build_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="not found")
    return doc


@app.get("/v1/usb-stick/{build_id}/domovoi-room-stick.img")
async def usb_stick_image(build_id: str) -> FileResponse:
    """One stick's image, for the browser's download and Raspberry Pi
    Imager. Public by its random id (see above). 423 while the container
    guard's freeze is on."""
    await container_freeze.require_unfrozen("satellite_media", public=True)
    from domovoi.usb_stick import image as stick_image
    from domovoi.usb_stick import jobs as stick_jobs

    path = await asyncio.to_thread(stick_jobs.image_file, build_id)
    if path is None:
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path, media_type="application/octet-stream", filename=stick_image.IMAGE_NAME,
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


@app.get("/v1/usb-stick/{build_id}/os-list.json")
async def usb_stick_os_list(build_id: str) -> dict[str, Any]:
    """Raspberry Pi Imager's list for one stick (its custom repository):
    one device, one image, its size and SHA-256."""
    await container_freeze.require_unfrozen("satellite_media", public=True)
    from domovoi.usb_stick import jobs as stick_jobs

    return stick_jobs.os_list(await asyncio.to_thread(_usb_stick_build_or_404, build_id))


@app.get("/v1/usb-stick/{build_id}/domovoi-room-stick.rpi-imager-manifest")
async def usb_stick_manifest(build_id: str) -> FastAPIResponse:
    """The same list as a file Raspberry Pi Imager opens on a double-click."""
    await container_freeze.require_unfrozen("satellite_media", public=True)
    from domovoi.usb_stick import jobs as stick_jobs

    doc = stick_jobs.os_list(await asyncio.to_thread(_usb_stick_build_or_404, build_id))
    return FastAPIResponse(
        content=json.dumps(doc, indent=2).encode("utf-8"),
        media_type="application/vnd.raspberrypi.imager-manifest+json",
        headers={"Content-Disposition": f'attachment; filename="{stick_jobs.MANIFEST}"',
                 "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
    )


# ─── The offline kit (release 1.5.0) ──────────────────────────────────────
# Settings → System → Offline kit (admins): the server makes a FAT32 image
# of everything an install would download (domovoi/kit_builder/, format in
# domovoi/offline_kit/), and serves it with a Raspberry Pi Imager list at
# /v1/offline-kit/<id>/… without a login, like the room stick: Imager and a
# browser download can't send one, and a plain kit holds a public release
# and public models (no household data, design section 7). A kit with
# household items ticked (the house's own models, trained wake words) is
# served only to the admin's Bearer, or to a single-use download ticket the
# Bearer mints (5 minutes, one kit), so the card's download goes straight to
# disk through the dashboard (web/backend/api/offline_kit.py).


class _OfflineKitBody(BaseModel):
    targets: list[str] = Field(default_factory=lambda: ["pc-x86_64"], max_length=4)
    includes: list[str] = Field(default_factory=lambda: ["ai", "vision", "rooms"], max_length=8)
    household: list[str] = Field(default_factory=list, max_length=64)
    stick_gb: int | None = None
    force: bool = False
    core: str | None = Field(default=None, max_length=256)


def _kit_core(core: str | None) -> str:
    """The server's address as phones and Imager reach it (the dashboard
    sends it), checked to be a plain http(s) origin."""
    import re as _re

    if core and _re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]{1,200}", core.rstrip("/")):
        return core.rstrip("/")
    return ""


@app.get("/v1/admin/offline-kit", dependencies=[Depends(require_admin_read)])
async def admin_offline_kit(
    targets: str | None = Query(default=None, max_length=200),
    includes: str | None = Query(default=None, max_length=200),
    household: str | None = Query(default=None, max_length=4000),
    stick_gb: int | None = Query(default=None),
) -> dict[str, Any]:
    """The card for the boxes ticked (comma-separated ``targets``,
    ``includes``, ``household`` ids; the defaults: PC ticked, Mac not, AI,
    pictures and rooms ticked, no household items): the release, the
    sizes, the fit check for ``stick_gb``, the first refusal, the
    behind-the-latest warning, the job and the finished kit. Reads only."""
    from domovoi.kit_builder import service

    body: dict[str, Any] = {"stick_gb": stick_gb}
    for key, raw in (("targets", targets), ("includes", includes), ("household", household)):
        if raw is not None:
            body[key] = [x for x in raw.split(",") if x]
    return await asyncio.to_thread(service.status, body)


@app.post("/v1/admin/offline-kit/build", dependencies=[Depends(require_admin_mutation)])
async def admin_offline_kit_build(body: _OfflineKitBody) -> dict[str, Any]:
    """Start making the kit in the background. 409 ``{reason, message}``
    when it can't (the card says why; ``behind`` needs ``force``). Answers
    at once; poll the status."""
    await container_freeze.require_unfrozen("offline_kit")
    from domovoi.kit_builder import service

    started, view = await asyncio.to_thread(service.start, body.model_dump(), _kit_core(body.core))
    if not started:
        raise HTTPException(status_code=409, detail=view.get("refusal") or {"reason": "failed",
                                                                            "message": "not started"})
    return {"started": True, **view}


@app.post("/v1/admin/offline-kit/cancel", dependencies=[Depends(require_admin_mutation)])
async def admin_offline_kit_cancel() -> dict[str, Any]:
    """Stop the kit being made; nothing it made is kept."""
    from domovoi.kit_builder import jobs as kit_jobs

    return {"cancelling": await asyncio.to_thread(kit_jobs.cancel), "job": kit_jobs.job_state()}


@app.delete("/v1/admin/offline-kit/builds/{build_id}", dependencies=[Depends(require_admin_mutation)])
async def admin_offline_kit_delete(build_id: str) -> dict[str, Any]:
    """Remove a finished kit image from this server (it frees its size)."""
    from domovoi.kit_builder import jobs as kit_jobs
    from domovoi.kit_builder import service

    if not await asyncio.to_thread(kit_jobs.delete_build, build_id):
        raise HTTPException(status_code=404, detail="no such kit")
    return await asyncio.to_thread(service.status, None)


@app.post("/v1/admin/offline-kit/builds/{build_id}/ticket", dependencies=[Depends(require_admin_mutation)])
async def admin_offline_kit_ticket(build_id: str) -> dict[str, Any]:
    """A single-use download ticket for this kit's image (5 minutes):
    ``GET /v1/offline-kit/{build_id}/<image>?ticket=…`` then needs no
    Bearer, so a browser can download it straight to disk."""
    from domovoi.kit_builder import jobs as kit_jobs

    doc = await asyncio.to_thread(_offline_kit_or_404, build_id)
    ticket, expires = kit_jobs.mint_ticket(build_id)
    return {"ticket": ticket, "expires": expires, "image_name": kit_jobs.image_name(doc["domovoi_version"])}


def _offline_kit_or_404(build_id: str) -> dict[str, Any]:
    from domovoi.kit_builder import jobs as kit_jobs

    doc = kit_jobs.build_info(build_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="not found")
    return doc


@app.get("/v1/offline-kit/{build_id}/{name}")
async def offline_kit_file(
    build_id: str, name: str, request: Request,
    ticket: str | None = Query(default=None, max_length=128),
) -> FastAPIResponse:
    """One kit's image, its Imager list (``os-list.json``) or its Imager
    manifest. Public by its random id (see above), but a kit carrying
    household items needs the admin's Bearer, or for the image a live
    ``ticket`` minted for this kit (used up here); 401 without. 423 while
    the container guard's freeze is on."""
    await container_freeze.require_unfrozen("offline_kit", public=True)
    from domovoi.kit_builder import jobs as kit_jobs

    doc = await asyncio.to_thread(_offline_kit_or_404, build_id)
    allowed = not kit_jobs.needs_admin(doc) or (
        name == kit_jobs.image_name(doc["domovoi_version"]) and kit_jobs.use_ticket(ticket, build_id)
    ) or await check_admin_request(request) in ("ok", "pre-setup")
    if not allowed:
        raise HTTPException(status_code=401, detail=(
            "This kit carries items this house added, so it downloads only with the admin "
            "sign-in, from the Offline kit card."))
    if name == kit_jobs.OS_LIST:
        return JSONResponse(kit_jobs.os_list(doc), headers={"Cache-Control": "no-store"})
    if name == kit_jobs.MANIFEST:
        return FastAPIResponse(
            content=json.dumps(kit_jobs.os_list(doc), indent=2).encode("utf-8"),
            media_type="application/vnd.raspberrypi.imager-manifest+json",
            headers={"Content-Disposition": f'attachment; filename="{kit_jobs.MANIFEST}"',
                     "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})
    if name == kit_jobs.image_name(doc["domovoi_version"]):
        path = await asyncio.to_thread(kit_jobs.image_file, build_id)
        if path is None:
            raise HTTPException(status_code=404, detail="not found")
        return FileResponse(path, media_type="application/octet-stream", filename=name,
                            headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="not found")


# ─── Updating from a newer offline kit (release 1.5.0, P5) ────────────────
# About & updates → Update from an offline kit (admins): the dashboard sends
# the newer kit's kit.json, then each file the server lacks in resumable
# chunks, then asks to apply: the release signature, the bundle's commit and
# the checkout move here, then the update unit runs with the uploaded folder
# as its offline source (domovoi/kit_update.py; scripts/linux/apply-update.sh).
# Nothing reaches the internet, so it works under INTERNET_ACCESS=never.


def _kit_refusal(e: Any) -> HTTPException:
    return HTTPException(status_code=e.status, detail=e.detail())


@app.get("/v1/admin/offline-kit/update", dependencies=[Depends(require_admin_read)])
async def admin_offline_kit_update_status() -> dict[str, Any]:
    """The update from a kit: what was sent, its state, the last error."""
    from domovoi import kit_update

    return await asyncio.to_thread(kit_update.status)


# The update from a kit ends in the root update unit, like version/pull and
# version/restart, so its four routes take their tier: security, 501 before
# setup or after --reset-admin (review round 7, R7-ROUTE-6).
@app.post("/v1/admin/offline-kit/update", dependencies=[Depends(require_admin_security)])
async def admin_offline_kit_update_begin(request: Request) -> dict[str, Any]:
    """The body is the newer kit's kit.json, as on the stick. 409/422
    ``{reason, message}`` when the kit can't update this server (older or
    the same release, another machine, no room on the disk, ...); else the
    files to send, with what the server already holds of each."""
    from domovoi import kit_update

    raw = await request.body()
    try:
        return await asyncio.to_thread(kit_update.begin, raw)
    except kit_update.Refusal as e:
        raise _kit_refusal(e) from None


@app.put("/v1/admin/offline-kit/update/{sid}/file", dependencies=[Depends(require_admin_security)])
async def admin_offline_kit_update_file(
    sid: str, request: Request,
    path: str = Query(..., max_length=1024),
    offset: int = Query(..., ge=0),
) -> dict[str, Any]:
    """One chunk (the raw body, at most 16 MiB) of one kit file at
    ``offset``. 409 ``offset`` with ``received`` when the server holds
    another amount (send from there); 422 ``pin`` when the finished file
    isn't the one kit.json names (it is thrown away)."""
    from domovoi import kit_update

    body = await request.body()
    try:
        return await asyncio.to_thread(kit_update.receive, sid, path, offset, body)
    except kit_update.Refusal as e:
        raise _kit_refusal(e) from None


@app.post("/v1/admin/offline-kit/update/{sid}/apply", dependencies=[Depends(require_admin_security)])
async def admin_offline_kit_update_apply(sid: str) -> dict[str, Any]:
    """Every file is here: check the release, move the checkout to the
    kit's release and start the update unit with the kit as its source."""
    await container_freeze.require_unfrozen("offline_kit")
    from domovoi import kit_update, off_switches, self_restart

    # No satellite is being upgraded, or starts to, while the files move.
    try:
        async with _update_all().house_moving():
            # Before the checkout moves: the restart after it would be refused.
            async with app.state.config_apply_lock:
                if off_switches.held_all() and not off_switches.save_held(settings):
                    raise HTTPException(status_code=409, detail=(
                        f"Not saved yet: {off_switches.labels(off_switches.held_all())}. "
                        "Free up disk space, then update."))
            try:
                view = await asyncio.to_thread(kit_update.prepare_apply, sid)
            except kit_update.Refusal as e:
                raise _kit_refusal(e) from None
            restart = await self_restart.restart()
            if not restart.get("ok"):
                await asyncio.to_thread(kit_update.restart_failed, sid, str(restart.get("error") or "not started"))
            return {**view, "restart": restart}
    except satellite_update_all.Refused as e:
        raise HTTPException(status_code=409, detail={"reason": "busy", "message": str(e)}) from e


@app.delete("/v1/admin/offline-kit/update", dependencies=[Depends(require_admin_security)])
async def admin_offline_kit_update_cancel() -> dict[str, Any]:
    """Stop the update from a kit and remove what was uploaded."""
    from domovoi import kit_update

    try:
        return await asyncio.to_thread(kit_update.cancel)
    except kit_update.Refusal as e:
        raise _kit_refusal(e) from None


# ─── Satellite plugin-payload channel ──────────────────────────────────────
# A fourth file channel, parallel to /v1/sounds, /v1/satellite-code, and
# /v1/wake-models — but for ENABLED plugins' [satellite] payloads (files a
# plugin wants mirrored onto every satellite; see
# domovoi/satellite_payload.py). Computed live per request so enabling/
# disabling a plugin adds/removes its subtree with no restart; the device's
# conservative prune then converges. Guarding is root-confinement +
# no-symlinks + per-plugin size cap — deliberately NOT an extension
# allowlist (payloads carry binaries like .dtbo overlays and ELF tools).


@app.get("/v1/satellite-plugins/manifest")
async def satellite_plugins_manifest() -> dict[str, Any]:
    """``{"files": {"<slug>/<rel>": sha256}, "meta": {slug: {version,
    apt_packages, pip_requirements, pip_lockfile, post_install}}}`` for
    every enabled plugin declaring a [satellite] payload. Under
    ``INTERNET_ACCESS=never`` each slug also carries ``"offline": true``:
    the satellite installs its apt packages from local caches only.
    423 while the container guard's freeze is on (docs/CONTAINER_GUARD.md)."""
    from domovoi.satellite_payload import build_channel_manifest

    await container_freeze.require_unfrozen("satellite_channel", public=True)

    return await build_channel_manifest()


@app.get("/v1/satellite-plugins/manifest.sig")
async def satellite_plugins_manifest_signed() -> dict[str, Any]:
    """The payload channel's file list inside a signed envelope — the same
    shape and the same promise as the code channel's ``manifest.sig``.
    Payload files are the ones whose ``post_install`` runs as root on the
    device, so this is the channel where authenticity matters most. The
    unsigned ``manifest`` endpoint is unchanged."""
    manifest = await satellite_plugins_manifest()
    return await _signed_envelope(server_identity.PLUGIN_CHANNEL, manifest)


@app.get("/v1/satellite-plugins/{path:path}")
async def satellite_plugins_file(path: str) -> FileResponse:
    """Serve one payload file by its ``<slug>/<rel>`` channel path. Only
    enabled plugins' current payload sets resolve (the exact enumeration
    the manifest uses), so traversal/symlink escapes have no side door.
    423 while the container guard's freeze is on."""
    from domovoi.satellite_payload import resolve_channel_file

    await container_freeze.require_unfrozen("satellite_channel", public=True)

    target = await resolve_channel_file(path)
    if target is None or not target.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(target, media_type="application/octet-stream")


# ─── Wake-models channel (custom wake words, Feature 5) ───────────────────
# A third file channel, parallel to /v1/sounds and /v1/satellite-code, but for
# trained openWakeWord models. A connected Pi, told (via set_wake_word /
# wake_models_changed) to pick up a new model, mirrors this manifest the same
# way it mirrors the sounds manifest: hash-compare, download only changed
# files, verify each body's sha256 against the manifest. A custom model is a
# single <slug>.onnx; openWakeWord may also emit an <slug>.onnx.json companion,
# so both extensions are allowlisted. Rooted at settings.wake_models_dir (a
# server-private runtime artifact dir, like sounds_dir).
_WAKE_MODEL_EXT_ALLOW = frozenset({".onnx", ".json"})


@app.get("/v1/wake-models/manifest")
async def wake_models_manifest() -> dict[str, str]:
    """`{relative_path: sha256}` for every served wake-model file. Keys are
    POSIX-relative to wake_models_dir so the Pi can mirror them straight into
    its own ~/.domovoi/wake_models/ cache. Empty before the first model is
    trained."""
    # Off the event loop (see `_sounds_manifest_sync`).
    return await asyncio.to_thread(_wake_models_manifest_sync)


def _wake_models_manifest_sync() -> dict[str, str]:
    root = Path(settings.wake_models_dir)
    manifest: dict[str, str] = {}
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            # Skip symlinks (read_bytes() would follow one out of the tree and
            # leak an out-of-dir file's sha256) and anything not an allowlisted
            # model file — mirrors the satellite-code manifest guard.
            if p.is_symlink() or not p.is_file() or p.suffix not in _WAKE_MODEL_EXT_ALLOW:
                continue
            rel = p.relative_to(root).as_posix()
            manifest[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return manifest


@app.get("/v1/wake-models/manifest.sig")
async def wake_models_manifest_signed() -> dict[str, Any]:
    """The wake-model list inside a signed envelope. The model is what the
    room LISTENS for — a swapped one is a deaf room, or one that wakes on
    a stranger's phrase — and an ONNX body is parsed in the client, so a
    pinned satellite takes only a list its own server signed. Declared
    before the ``{path:path}`` catch-all; the unsigned ``manifest`` keeps
    serving older satellites."""
    manifest = await wake_models_manifest()
    return await _signed_envelope(server_identity.WAKE_MODELS_CHANNEL, manifest)


@app.get("/v1/wake-models/{path:path}")
async def wake_models_file(path: str, request: Request) -> FileResponse:
    """Serve one wake-model file (.onnx / .onnx.json). Guarded against
    path-traversal and locked to the allowlisted extensions; the path is
    confined to the models folder before the file is looked at
    (:func:`_file_under`), as in sounds_file / satellite_code_file. A model
    trained here (shaped by the household's recordings) goes only to a
    room's address, a household device or an admin: 403 otherwise (CORE-43,
    :mod:`domovoi.wake_model_access`)."""
    from domovoi import wake_model_access

    root = Path(settings.wake_models_dir).resolve()
    base = os.path.realpath(root)
    checked = _file_under(root, path)
    full = os.path.realpath(checked) if checked is not None else ""
    if not full.startswith(base + os.sep):
        raise HTTPException(status_code=404, detail="not found")
    target = Path(full)
    if target.suffix not in _WAKE_MODEL_EXT_ALLOW or not target.is_file():
        raise HTTPException(status_code=404, detail="not found")
    rel = target.relative_to(base).as_posix()
    if not await wake_model_access.may_download(request, rel):
        raise HTTPException(
            status_code=403,
            detail="this wake model was trained on this household's voices: "
                   "only its rooms, household devices and an admin may download it",
        )
    return FileResponse(target, media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store"})


# A fifth file channel, for spare-device satellites (an Android phone in room
# mode): the openWakeWord base models the satellite media cache holds, each
# matching its pin (domovoi/wake_base_models.py). Signed only — nothing older
# than the signature reads it — and only verified, pinned .onnx files are
# listed or served.
@app.get("/v1/wake-base/manifest.sig")
async def wake_base_manifest_signed() -> dict[str, Any]:
    """``{name: sha256}`` of the served base models, in a signed envelope."""
    from domovoi import wake_base_models

    manifest = await asyncio.to_thread(wake_base_models.served_models)
    return await _signed_envelope(wake_base_models.WAKE_BASE_CHANNEL, manifest)


@app.get("/v1/wake-base/{name}")
async def wake_base_file(name: str) -> FileResponse:
    """One base model, by the name the manifest lists; 404 otherwise."""
    from domovoi import wake_base_models

    target = await asyncio.to_thread(wake_base_models.model_path, name)
    if target is None:
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(target, media_type="application/octet-stream")


# ─── Admin endpoints (used by the web management UI) ─────────────────────
# Surface the core's *running-process* state to the web backend
# (which lives in a different process and can't reach `app.state`
# directly) and expose a small set of write operations the UI surfaces
# as buttons. Same trust boundary as the rest of the core —
# LAN-only, unauthenticated. Adding auth here without doing the same
# for the voice surface would be theater.
#
# Voice-equivalent calls (admin/music/play, admin/announce) re-enter
# the regular routing pipeline so they show up in `intents_log` /
# `conversation_log` exactly like a spoken turn would, and so smart-
# skip / pending-confirmation / online gating all behave identically.


class _AdminAnnounceBody(BaseModel):
    room_id: str | None = None
    message: str = Field(..., min_length=1, max_length=500)


class _AdminPlayBody(BaseModel):
    room_id: str
    query: str = Field(..., min_length=1, max_length=500)


def _room_media_snapshot() -> dict[str, Any]:
    from domovoi import room_media

    return room_media.snapshot()


def _listen_signs() -> dict[str, str]:
    from domovoi.kids_listen import listen_sign

    # The device a listen-in would open (a muted speaker's stand-in).
    return {room: listen_sign(mic_state.target_for(app, room)) for room in app.state.active_sessions}


@app.get("/v1/admin/snapshot", dependencies=[Depends(require_device_read)])
async def admin_snapshot() -> dict[str, Any]:
    """Process-state snapshot for the web UI's poll loop.

    `active_rooms` is the set of currently-connected satellite
    `room_id`s; `wifi_status` is the latest self-report from each
    Pi's WiFiWatcher; `resumable_music` is the per-room "stream the
    Pi was playing before the last non-music turn interrupted it."

    Device-read (security review round 7, R7-ROUTE-1): the answer is a
    live occupancy feed (the Wi-Fi name, which rooms are in a call,
    what plays where, when a screen is on, open support sessions), the
    same class of data the dashboard's ``/api/satellites`` keeps behind
    the household credential. Its one caller is the web process's poll
    loop, which presents the household token
    (``domovoi_client.service_auth_headers``). Nothing stays open: the
    installer and the hosts read ``/v1/alive`` and ``/v1/health``.
    """
    import time

    from domovoi import off_switches
    from domovoi.models import PHONE_ROOM_PREFIX
    from domovoi.workers.lyrics_index import lyrics_index_status
    # active_dropins is keyed by room_id in both directions; emit one row
    # per call (the initiator side) so the web UI can list live drop-ins
    # and offer a Hang-up button.
    # A phone leg is named "phone", never by the device id the app uses to
    # recognise itself (kept from when this route was open).
    def _leg(name: Any) -> Any:
        if isinstance(name, str) and name.startswith(PHONE_ROOM_PREFIX) and (
            name not in app.state.active_sessions
        ):
            return "phone"
        return name

    active_dropins = [
        {
            "initiator": _leg(room),
            "target": _leg(v["peer"]),
            "started_at": v.get("started_at"),
        }
        for room, v in app.state.active_dropins.items()
        if isinstance(v, dict) and v.get("initiator")
    ]
    from domovoi import calls
    from domovoi.workers.library_alias_fetch import alias_fetch_status
    from domovoi.lyrics.status import lyrics_status

    return {
        "active_rooms": list(app.state.active_sessions.keys()),
        # Every connected satellite by its own id (1.5.0): a room may hold
        # several, and the room drawer picks one of them for its
        # per-device checks. A device from before 1.5.0 has its room's id.
        "active_satellites": sorted(getattr(app.state, "active_satellites", None) or {}),
        "resumable_music": dict(app.state.resumable_music),
        "wifi_status": dict(app.state.wifi_status),
        # A DIGEST of the health state per room — when the latest sample
        # and the last outage report arrived, never their content. The
        # samples (SSID, gateway, uptime, whether a turn
        # is open) and the outage reports are device-read and are served by
        # GET /v1/admin/satellite/{room}/health. The `satellites.health`
        # realtime channel diffs this digest, so it still fires once a
        # minute per satellite and the page refetches the room's /health.
        "satellite_health": satellite_health.snapshot_digest(
            getattr(app.state, "satellite_health", {}) or {},
            getattr(app.state, "satellite_last_outage", {}) or {},
        ),
        # Generic per-room now-playing stamps (design §4.7): source slug +
        # opaque data, mirrored for the dashboard's attribution pill.
        # Deliberately never carries elapsed_sec (dossier §7 inv. 8).
        "now_playing": NOW_PLAYING.snapshot(),
        "active_dropins": active_dropins,
        # Rooms ringing a person now (1.6.0 calls): not a call yet, but the
        # room can hang up. Room ids only, never who is being rung.
        "ringing_rooms": calls.registry(app).rooms_ringing(),
        # Lyric search's line index (status only, never a lyric).
        "lyrics_index": lyrics_index_status(),
        # Per-room AEC capability (from the hello frame) so the web UI can
        # offer drop-in only between full-duplex (XVF3800) satellites.
        # Kept per satellite; a ROOM's entry here is its speaker's, the one a
        # call into the room opens (a room's readers ask by room id).
        "satellite_full_duplex": {
            **app.state.satellite_full_duplex,
            **{room: dropin_common.room_cancels_echo(app.state, room)
               for room in app.state.active_sessions},
        },
        # Per-room satellite type ("voice" | "video") from the hello frame, so
        # the web UI can gate type-specific controls for ONLINE satellites
        # (offline ones resolve from the `satellites` table instead).
        "satellite_sat_type": dict(app.state.satellite_sat_type),
        # Per-room voice-input state (false = mic-less build) so the web UI
        # can label mic-disabled satellites and hide mic-dependent actions.
        "satellite_mic_enabled": dict(app.state.satellite_mic_enabled),
        # Spare-device satellites (S0): what each connected device declared
        # in its hello's `supports`, and the board it named. Only rooms whose
        # hello carried them are listed — a Pi sends neither, so it is absent
        # here and the dashboard draws it exactly as before.
        "satellite_supports": {
            room: declared
            for room, sess in app.state.active_sessions.items()
            if (declared := satellite_abilities.session_abilities(sess).declared_list()) is not None
        },
        # The same, by SATELLITE id (1.5.0): a room may hold several, and
        # each one's controls follow its own list, not its room speaker's.
        # Every connected satellite is listed, null when its hello carried
        # no `supports` (a Pi), so a reader can tell "this device declared
        # nothing" from "not connected". The per-room map above stays for
        # older readers. A separate key, not merged into the room map: a
        # device from before 1.5.0 has its room's id, and in a shared room
        # that id need not be the room's speaker.
        "satellite_supports_by_satellite": {
            sid: satellite_abilities.session_abilities(sess).declared_list()
            for sid, sess in (getattr(app.state, "active_satellites", None) or {}).items()
        },
        # Connected satellites that declared `diagnostics` (1.5.0), by
        # SATELLITE id: each device of a shared room is checked on its own
        # (the drawer's device picker). A device from before 1.5.0 has its
        # room's id, so an older reader looking a room up still finds it.
        "satellite_diagnostics": sorted(
            sid for sid, sess in (getattr(app.state, "active_satellites", None) or {}).items()
            if satellite_abilities.session_abilities(sess).allows("diagnostics")
        ),
        # Rooms whose connected device declared `support_shell` (1.5.0),
        # and the support sessions open now (the banner every dashboard
        # shows; domovoi/support_sessions.py). Ids and times only.
        # Keyed by satellite id (a device connects by its own id since the
        # rooms work); the room's speaker by room id too, for older readers.
        "satellite_support_shell": sorted(
            {sid for sid, sess in (getattr(app.state, "active_satellites", None) or {}).items()
             if satellite_abilities.session_abilities(sess).allows("support_shell")}
            | {room for room, sess in app.state.active_sessions.items()
               if satellite_abilities.session_abilities(sess).allows("support_shell")}
        ),
        # Connected satellites presenting a support key other than the one
        # pinned at their approval: the room drawer says to re-pair them
        # (support sessions only; voice use is unaffected).
        "satellite_support_key_changed": _support_key_changed(),
        "support_sessions": _support_active(),
        "satellite_board": {
            room: board
            for room, sess in app.state.active_sessions.items()
            if (board := getattr(sess, "board", None))
        },
        # The board each connected satellite named, by SATELLITE id (null:
        # it named none), beside the per-room map above (the room's
        # speaker, for older readers); see satellite_supports_by_satellite.
        "satellite_board_by_satellite": {
            sid: getattr(sess, "board", None)
            for sid, sess in (getattr(app.state, "active_satellites", None) or {}).items()
        },
        # Stored settings a connected satellite could not use and replaced
        # with its profile's default (from its hello); absent when none.
        "satellite_settings_ignored": {
            room: notes
            for room, sess in app.state.active_sessions.items()
            if (notes := getattr(sess, "settings_ignored", None))
        },
        # Per-room screen/kiosk state ({on, kiosk_alive, brightness,
        # idle_mode}) video satellites report via display_status — drives
        # the dashboard's Display block and dead-kiosk warning.
        "satellite_display": dict(app.state.satellite_display),
        # Which rooms show photo and video results now (1.5.0,
        # domovoi/room_media.py): {room: results id} only. This route is
        # open; the results themselves are device-read
        # (GET /v1/admin/room-media/{room_id}).
        "room_media": _room_media_snapshot(),
        # Connected satellites that declared mic_dsp (an XVF3800 with
        # xvf_host), by SATELLITE id (1.5.0): each one in a shared room gets
        # its own Microphone DSP block, not just the room's speaker. Every
        # device from before 1.5.0 has its room's id, so older readers that
        # look a room up here still find it. The preset state itself is read
        # on the admin tier (GET /v1/admin/satellite/{satellite}/mic_dsp),
        # not here.
        "satellite_mic_dsp": sorted(
            sid for sid, sess in (getattr(app.state, "active_satellites", None) or {}).items()
            if "mic_dsp" in satellite_abilities.session_abilities(sess).names
        ),
        # How each connected room device shows a kids' room listen-in
        # (1.6.0, domovoi/kids_listen.py listen_sign): "light", "screen",
        # "tray" or "none", by room (the device a listen-in reaches). Read
        # by the kids' room card, which says plainly what the room will see.
        "satellite_listen_sign": _listen_signs(),
        # Per-room active TTS voice (what each Pi reported via voice_status),
        # so the web UI can show which voice a device is actually speaking in.
        # None for a room means it's on the registry default.
        "satellite_voice": dict(app.state.satellite_voice),
        # Per-room master output volume (0-100) each Pi reported via
        # volume_status, so the dashboard's overview tab can show + drive it.
        # Absent for a room means the Pi hasn't reported one yet (or its board
        # has no output mixer control configured).
        "satellite_volume": dict(app.state.satellite_volume),
        # Per-room code version (the synced_sha each Pi reported in its hello
        # frame) so the dashboard can flag satellites behind the core.
        # None for a room means it has never synced its code.
        "satellite_synced_sha": dict(app.state.satellite_synced_sha),
        # Per-room wake word (the slug each satellite named in its hello,
        # last known), so the manual names the words the rooms answer to.
        "satellite_wake_word": dict(getattr(app.state, "satellite_wake_word", None) or {}),
        # Several words per room (1.4.0): each room's words as its hello
        # named them (main word first), and how many its device can run
        # (null: it didn't say, so it runs one).
        "satellite_wake_words": dict(getattr(app.state, "satellite_wake_words", None) or {}),
        "satellite_wake_max": dict(getattr(app.state, "satellite_wake_max", None) or {}),
        # Per-room satellite upgrades under way or just finished
        # (domovoi/satellite_upgrades.py: running | done | rolled_back |
        # no_news), so every dashboard and the app lock a room's Upgrade
        # button while it runs, a page reload included.
        "satellite_upgrades": satellite_upgrades.view(
            getattr(app.state, "satellite_upgrades", {}), time.time()
        ),
        # The core's own version label (short HEAD SHA, +"-dirty" when
        # the working tree is dirty). "unknown" if git isn't available.
        # Cached: the dashboard polls this endpoint every 1.5 s and the
        # tree only moves on a pull, which drops the cache.
        "domovoi_version": await git_version.cached_current_sha(),
        # The LIVE value of the one household setting the dashboard's Home
        # page reads (who sees its problem rows). A config save mutates this
        # process's settings only; the web process reads the value here, on
        # its 1.5 s poll, so the change reaches every open page without a
        # restart. Carries nothing else from the config.
        "home_problems_visibility": settings.home_problems_visibility,
        # "Memory use" (smart / always_ready / lowest), for the web's own
        # model calls (the text chat, a plugin's): its settings copy goes
        # stale on a save. The choice only, never the learned hours.
        "memory_use": settings.memory_use,
        # Whether a guest (no household credential) may use a playing
        # room's queue and transport (domovoi/guest_queue.py). Live here for the same
        # reason: the web hop refuses a guest itself while it is off, and
        # its own settings copy goes stale the moment Settings saves it.
        "guest_queue_editing": bool(settings.guest_queue_editing),
        # A sentence while a setting runs on a remembered or careful value
        # (domovoi/remembered_settings.py), for Health.
        "settings_problem": remembered_settings.problem(config_env_writer._ENV_FILE),
        # Whether rooms waiting for adoption are listed (the web lists them).
        "satellite_adoption_enabled": bool(settings.satellite_adoption_enabled),
        # Off switches live but not saved to .env (domovoi/off_switches.py):
        # the web process holds the same values.
        "held_off": off_switches.held_all(),
        "held_version": off_switches.version(),
        # How long after the admin password was entered a reloaded
        # dashboard tab may take its sign-in back (POST /api/auth/resume on
        # the web, owner decision 2026-10-14). Live here for the same
        # reason: the web decides every resume, and its own settings copy
        # goes stale the moment Settings saves this.
        "admin_reload_window_min": int(settings.admin_reload_window_min),
        # "Keep voice history" (30 / 90 / 365 / forever), for People →
        # Voice history on the web: its own copy goes stale on a save.
        "voice_history_keep": settings.voice_history_keep,
        # "Keep listening history" (365 / 90 / off), for the web's
        # POST /api/music/listens and Settings → Privacy → Listening history.
        "music_listens_keep": settings.music_listens_keep,
        # The opt-in MusicBrainz alias fetch's live state (off / offline /
        # running / done ...), for the dashboard's "Also-called names" card.
        "music_alias_fetch": alias_fetch_status(),
        # Up next P7: the ListenBrainz switches and the fetch's state
        # (Settings → Music mix reads the switches from here).
        "listenbrainz_fetch": _listenbrainz_status(),
        # Lyrics: the local scan and the LRCLIB fetch (status only, never a lyric).
        "lyrics": lyrics_status(),
        # The settings the web's chat reads its house facts from
        # (domovoi/house_facts.py): its own copy goes stale on a save.
        "house_facts": _house_facts_settings(),
    }


@app.post(
    "/v1/admin/announce",
    # Device tier: this speaks on every satellite in the house.
    dependencies=[Depends(require_device)],
)
async def admin_announce(body: _AdminAnnounceBody, request: Request = None) -> dict[str, Any]:  # type: ignore[assignment]
    """Speak `message` on one or all connected satellites.

    Paced for a household caller (round 7 R7-CHAT-6): the dashboard's
    per-room and announce-all routes come here, and share typed chat's and
    the chat mic's limit (``phone_voice.announce_pace_allowed``: per
    device, then house-wide). 429 with a plain sentence when over it. An
    admin's sign-in, and server code calling this directly, are not paced.

    `room_id=None` broadcasts to every active session. Reuses
    `StreamSession.announce` — the same path IntercomHandler uses for
    voice-driven intercom — so a Pi mid-response gets skipped (its
    in-flight TTS would clip the announcement) and resumable music is
    auto-restored after the announcement plays. A room whose speaker is on
    a call hears it afterwards: it is in ``announced_to`` and ``after_call``,
    and ``held`` maps it to a ref the caller reads at
    ``GET /v1/admin/announce/held`` to learn whether it was said.

    503 when no satellites are connected at all; 404 when a specific
    `room_id` isn't in the active session map.
    """
    sessions: dict[str, Any] = app.state.active_sessions
    if not sessions:
        raise HTTPException(status_code=503, detail="no rooms connected")
    if body.room_id is None:
        targets = list(sessions.values())
    else:
        target = sessions.get(body.room_id)
        if target is None:
            raise HTTPException(
                status_code=404,
                detail=f"room {body.room_id!r} not connected",
            )
        targets = [target]
    if request is not None and not await admin_auth_mod.request_is_proven_admin(request):
        from domovoi import phone_voice

        if not phone_voice.announce_pace_allowed(await phone_voice.announce_source(request)):
            raise HTTPException(status_code=429, detail=phone_voice.CHAT_ANNOUNCE_PACE_TEXT)

    # announce() leaves out the wake words as last read: read them now, a
    # word may have changed since anyone spoke.
    from domovoi.friend_houses.messages import wake_phrases

    await wake_phrases()
    announced: list[str] = []
    after_call: list[str] = []
    refs: dict[str, str] = {}
    for sess in targets:
        try:
            origin = held_announcements.Origin("dashboard")
            held = await sess.announce(body.message, kind="user", origin=origin)
            announced.append(sess.room_id)
            if held is True:
                after_call.append(sess.room_id)
                if origin.records:
                    refs[sess.room_id] = origin.records[0].ref
        except Exception as e:
            log.warning("admin announce to room=%s failed: %s", sess.room_id, e)
    # `after_call`: rooms on a call, which hear it once the call is over.
    return {"announced_to": announced, "after_call": after_call, "held": refs}


@app.get("/v1/admin/announce/held", dependencies=[Depends(require_device)])
async def admin_announce_held(
    ref: list[str] = Query(default=[], max_length=held_announcements.STATUS_MAX_REFS),
) -> dict[str, Any]:
    """What became of announcements that waited for a call: the refs
    ``POST /v1/admin/announce`` gave in ``held``. Never the words."""
    return {"announcements": await held_announcements.status(ref)}


class _AdminDropInStartBody(BaseModel):
    initiator_room: str
    target_room: str


class _AdminDropInEndBody(BaseModel):
    room_id: str


async def _muted_refusal(room_id: str, *, asking: bool = False) -> JSONResponse:
    """A drop-in refused for a muted microphone: the code, and the words.
    ``asking``: the muted room is the one the call was to start from, so it
    is named ("that room" would read as the one called)."""
    words = mic_state.refusal(app, room_id) or mic_state.ONE
    if asking:
        from domovoi import calls_store

        words = mic_state.in_room(words, await calls_store.room_label_now(room_id))
    return JSONResponse(status_code=409, content={"detail": mic_state.CODE, "message": words})


@app.post(
    "/v1/admin/dropin/start",
    # Admin tier: this opens a live two-way microphone bridge between two
    # rooms from an HTTP call, with no one in either room asked first.
    # That is a physical-effect action on the household, so it takes an
    # admin Bearer rather than the household device token. The SECURITY
    # tier's Bearer gate (CORE-14): no pre-setup grace, 501 until an admin
    # exists, so a fresh box or one just put through --reset-admin is not
    # a live microphone for the whole LAN.
    dependencies=[Depends(require_admin_security)],
)
async def admin_dropin_start(body: _AdminDropInStartBody) -> dict[str, Any]:
    """Open a live two-way drop-in between two connected satellite rooms
    (Feature 4). Web-initiated equivalent of the voice "drop in on X" path —
    the web process can't touch ``active_sessions``, so it fans out here and
    reuses ``StreamSession._begin_dropin``.

    400 when the two rooms are the same; 404 when a room isn't connected;
    409 when drop-in is disabled, a room lacks AEC, or a room is already in
    a call.

    ``dropin_accept_mode`` decides what an HTTP start does: ``auto`` (the
    default) opens the bridge immediately — a dashboard click is its own
    consent — while ``ring`` prompts the target room and returns
    ``{"status": "ringing"}`` with NO bridge, so the call only becomes
    live when someone in that room says yes to their own satellite.
    """
    from domovoi import dropin_common
    from domovoi.dropin_common import OK, dropin_feasibility

    # Taken before anything is awaited: a hang-up in either room from here
    # until the pairing (which reads the database more than once) opens
    # nothing.
    mark = dropin_common.hang_up_counts(app, body.initiator_room, body.target_room)

    def still_wanted() -> bool:
        return not dropin_common.hung_up_since(app, mark)

    if not getattr(settings, "dropin_enabled", True):
        raise HTTPException(status_code=409, detail="drop-in is disabled")

    code = dropin_feasibility(app, body.initiator_room, body.target_room)
    if code == OK:
        # A kids' room (1.6.0) is reached only by a listen-in from a
        # parent's or an admin's phone (/v1/kids-listen), never a call.
        # Either side: a call started from here opens BOTH rooms'
        # microphones, and nobody in the "initiator" room asked for it.
        from domovoi import kids_room

        for room in (body.target_room, body.initiator_room):
            if await kids_room.is_kids_room(room):
                code = "kids_room"
                break
    if code != OK:
        status = {
            "same_room": 400,
            "initiator_offline": 404,
            "target_offline": 404,
        }.get(code, 409)
        if code in (mic_state.CODE, "initiator_muted"):
            asking = code == "initiator_muted"
            return await _muted_refusal(
                body.initiator_room if asking else body.target_room, asking=asking)
        raise HTTPException(status_code=status, detail=code)

    initiator = mic_state.target_for(app, body.initiator_room)
    target = mic_state.target_for(app, body.target_room)
    if initiator is None or target is None:  # raced since feasibility check
        raise HTTPException(status_code=404, detail="room not connected")

    from domovoi import calls_store

    # The rooms checked above are the ones that are opened: a satellite
    # moved while the database was read is refused.
    checked = ((initiator, body.initiator_room), (target, body.target_room))
    # Ring mode rings; so does a target room whose "Ask first for calls
    # from away and in quiet hours" is on, in its quiet hours (1.6.0).
    ring = (getattr(settings, "dropin_accept_mode", "auto") == "ring"
            or await calls_store.asks_first_now(body.target_room))
    if any(sess.room_id != room for sess, room in checked):
        raise HTTPException(status_code=404, detail="room not connected")
    if ring:
        if not still_wanted():
            raise HTTPException(status_code=409, detail="couldn't open drop-in")
        await initiator._prompt_target_for_dropin(target)
        return {
            "status": "ringing",
            "initiator": body.initiator_room,
            "target": body.target_room,
        }

    refusal = await initiator._begin_dropin(target, rooms=checked, still_wanted=still_wanted)
    if refusal == mic_state.CODE:
        asking = mic_state.is_muted(initiator)
        return await _muted_refusal(
            body.initiator_room if asking else body.target_room, asking=asking)
    if refusal is not None:
        raise HTTPException(status_code=409, detail=refusal)
    # _begin_dropin refuses under the lock (already paired) or tears down if
    # an open-mic frame fails to send — confirm the pairing actually stuck.
    if initiator.dropin_peer is not target:
        raise HTTPException(status_code=409, detail="couldn't open drop-in")
    return {
        "status": "active",
        "initiator": body.initiator_room,
        "target": body.target_room,
    }


@app.post(
    "/v1/admin/dropin/end",
    # Device tier, like the start above.
    dependencies=[Depends(require_device)],
)
async def admin_dropin_end(body: _AdminDropInEndBody, request: Request) -> dict[str, Any]:
    """Hang up whatever drop-in ``room_id`` is in (Feature 4), and stop what
    it is still ringing (another room, or a person's phones). 404 when the
    room is in no call and rings nothing. A kids' room listen-in (1.6.0) ends only for
    someone who may listen to that room, or an admin (403 with the kids'
    room code), and the listen log names who ended it (R8-KIDS-2)."""
    # A ring this room started stops too.
    from domovoi.models import is_phone_room

    asked: list[str] = []
    if not is_phone_room(body.room_id):
        # A call still being opened has nothing to cancel yet.
        dropin_common.note_hang_up(app, body.room_id)
        asked = dropin_common.cancel_asks(
            app, body.room_id, float(getattr(settings, "dropin_ring_timeout_sec", 30.0) or 30.0)
            + dropin_common.DROPIN_ASK_PROMPT_ALLOWANCE_SEC)
    sess = dropin_common.call_holder(app, body.room_id)
    if sess is None and not is_phone_room(body.room_id):
        # A room ringing a person: stop ringing everywhere. No turn follows
        # a dashboard click, so the music set aside for the ring comes back
        # here.
        from domovoi import calls

        stopped = calls.registry(app).cancel_room(body.room_id)
        if stopped is not None:
            speaker = app.state.active_sessions.get(body.room_id)
            restore = getattr(speaker, "_restore_music_for", None)
            if restore is not None:
                await restore(speaker)
            return {"ended": True, "peer": f"person-{stopped.person_id}"}
    if sess is None and asked:
        return {"ended": True, "peer": asked[0]}
    if sess is None:
        raise HTTPException(status_code=404, detail="room not in a call")
    # Whichever leg is the listener: the room asked for may be the phone's.
    listen = next((leg for leg in (sess, sess.dropin_peer) if getattr(leg, "kids_listen", False) is True), None)
    if listen is not None:
        from domovoi import kids_room
        from domovoi.db.session import session_scope

        async with session_scope() as s:
            who = await kids_room.listener_from(request, s)
            code = None
            if not who.admin:
                _, code = await kids_room.authorize(s, listen.room.room_id, who)
        if code is not None:
            raise HTTPException(status_code=403, detail=code)
        listen.end_reason = kids_room.ended_by_reason(who)
    peer_room = sess.dropin_peer.room_id
    await sess._end_dropin(ended_by=body.room_id, status="ended")
    return {"ended": True, "peer": peer_room}


def _live_device(any_id: str) -> Any | None:
    """The live session of a satellite by its id, else the speaker of the
    room by that id (1.5.0, domovoi/room_devices.py). The device routes
    take a satellite id; every device from before 1.5.0 has its room's.

    An id that names a KNOWN satellite answers for that device only: when
    it isn't connected the answer is None (the routes say "not connected"),
    never another device of its room. Restarting or upgrading "the Kitchen
    Pi" must not restart the Kitchen phone because the Pi is off (a device
    from before 1.5.0 has its room's id, and it may have moved, or share the
    room with others). Only an id that is no known satellite, a room id from
    an older caller, still reaches the room's speaker."""
    from domovoi import room_devices

    reg = room_devices.registry(app)
    live = reg.satellites.get(any_id)
    if live is not None:
        return live
    speaker = reg.sessions.get(any_id)
    # The room's speaker IS this device (one from before 1.5.0 connects by
    # its room's id): that is still the device asked for.
    if speaker is not None and getattr(speaker, "satellite_id", any_id) == any_id:
        return speaker
    if reg.is_known_satellite(any_id):
        return None
    return speaker


def _live_devices() -> list[Any]:
    """Every live satellite session once (a fan-out to devices, not rooms)."""
    from domovoi import room_devices

    reg = room_devices.registry(app)
    seen: dict[int, Any] = {}
    for sess in [*reg.satellites.values(), *reg.sessions.values()]:
        seen.setdefault(id(sess), sess)
    return list(seen.values())


def _support_key_changed() -> list[str]:
    """Connected satellites (and their rooms' speakers, by room id) whose
    support key is not the pinned one (domovoi/support_sessions.py
    ``note_key_changed``)."""
    def changed(sess: Any) -> bool:
        return getattr(sess, "support_key_changed", False) is True

    return sorted(
        {sid for sid, sess in (getattr(app.state, "active_satellites", None) or {}).items()
         if changed(sess)}
        | {room for room, sess in (getattr(app.state, "active_sessions", None) or {}).items()
           if changed(sess)}
    )


def _support_active() -> list[dict[str, Any]]:
    from domovoi import support_sessions

    return support_sessions.get_manager(app).active()


def _require_declared(target: Any, ability: str, what: str) -> None:
    """409 when the connected device's hello declared `supports` without
    ``ability`` (domovoi/satellite_abilities.py): the action is a frame it
    never said it handles. A Pi (no list) always passes."""
    if not satellite_abilities.session_abilities(target).allows(ability):
        raise HTTPException(
            status_code=409,
            detail=satellite_abilities.unsupported_detail(
                getattr(target, "room_id", "?"), getattr(target, "board", None),
                what, ability,
            ),
        )


class _AdminSatelliteRestartBody(BaseModel):
    room_id: str


@app.post(
    "/v1/admin/satellite/restart",
    # Admin tier: bouncing a Pi's service is a host action, and a
    # repeated one is a restart loop. Bearer-only; pre-setup grace.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_satellite_restart(body: _AdminSatelliteRestartBody) -> dict[str, Any]:
    """Ask a connected satellite to restart its own service. Used after a
    config edit that needs a fresh satellite process (Phase B) and as a
    manual 'restart this Pi' action. The Pi drains TTS playback then runs a
    sudo'ed systemctl restart (see satellite/PROVISIONING.md self-restart
    sudoers). 503 when nothing is connected, 404 when this room isn't."""
    import time

    from domovoi.db.repositories import IntentLogRepository

    sessions: dict[str, Any] = app.state.active_sessions
    if not sessions:
        raise HTTPException(status_code=503, detail="no rooms connected")
    target = _live_device(body.room_id)
    if target is None:
        raise HTTPException(
            status_code=404, detail=f"room {body.room_id!r} not connected"
        )
    _require_declared(target, "restart", "a restart")

    started = time.monotonic()
    try:
        await target.request_restart()
    except Exception as e:
        log.warning("admin restart to room=%s failed: %s", body.room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e

    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=body.room_id,
            transcript="[ui] restart satellite",
            matched_handler="satellite",
            matched_path=None,
            online=True,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    return {"requested": True, "room_id": body.room_id}


class _AdminSetVolumeBody(BaseModel):
    room_id: str
    level: int = Field(..., ge=0, le=100)


@app.post(
    "/v1/admin/satellite/set-volume",
    # Device tier: everyday room control, like play/pause.
    dependencies=[Depends(require_device)],
)
async def admin_satellite_set_volume(body: _AdminSetVolumeBody) -> dict[str, Any]:
    """Set a connected satellite's master output volume (0-100). Drives the
    Pi's hardware mixer, which scales BOTH TTS playback and music — the same
    single master volume MusicHandler's spoken "turn it up" nudges. 503 when
    nothing is connected, 404 when this specific room isn't."""
    import time

    from domovoi.db.repositories import IntentLogRepository

    sessions: dict[str, Any] = app.state.active_sessions
    if not sessions:
        raise HTTPException(status_code=503, detail="no rooms connected")
    target = _live_device(body.room_id)
    if target is None:
        raise HTTPException(
            status_code=404, detail=f"room {body.room_id!r} not connected"
        )

    started = time.monotonic()
    try:
        await target.set_output_volume(body.level)
    except Exception as e:
        log.warning("admin set-volume for room=%s failed: %s", body.room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e

    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=body.room_id,
            transcript=f"[ui] set volume {body.level}",
            matched_handler="satellite",
            matched_path=None,
            online=True,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    return {"room_id": body.room_id, "level": body.level}


class _AdminSatelliteDisplayBody(BaseModel):
    room_id: str
    action: Literal["on", "off", "restart_kiosk"]


@app.post(
    "/v1/admin/satellite/display",
    # Admin tier: drives the panel and restarts the kiosk browser —
    # the same class of host action as the service restart above.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_satellite_display(body: _AdminSatelliteDisplayBody) -> dict[str, Any]:
    """Drive a video satellite's screen: switch the panel on/off or restart
    the kiosk browser service. 503 when nothing is connected, 404 when this
    room isn't, 409 when the connected room isn't a video satellite (the
    frame would be meaningless — voice builds run no kiosk)."""
    import time

    from domovoi.db.repositories import IntentLogRepository

    sessions: dict[str, Any] = app.state.active_sessions
    if not sessions:
        raise HTTPException(status_code=503, detail="no rooms connected")
    target = _live_device(body.room_id)
    if target is None:
        raise HTTPException(
            status_code=404, detail=f"room {body.room_id!r} not connected"
        )
    sat_type = app.state.satellite_sat_type.get(body.room_id, "voice")
    if sat_type != "video":
        raise HTTPException(
            status_code=409,
            detail=f"room {body.room_id!r} has no screen (it isn't a video room)",
        )
    _require_declared(target, "display", "screen control")

    started = time.monotonic()
    try:
        await target.set_display(body.action)
    except Exception as e:
        log.warning("admin display for room=%s failed: %s", body.room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e

    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=body.room_id,
            transcript=f"[ui] display {body.action}",
            matched_handler="satellite",
            matched_path=None,
            online=True,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    return {"room_id": body.room_id, "action": body.action}


# ─── Domovoi version / update endpoints ─────────────────────────────
# Surface the running domovoi's git version and let the dashboard check
# for / pull updates. The SHA is a label only — integrity of satellite-code
# downloads is the per-file manifest sha256, not this commit (see the
# satellite-code channel above and domovoi/git_version.py).


@app.get(
    "/v1/admin/version",
    # CORE-21: the device tier's READ half. Beside the running commit it
    # carries the update unit's last run (its error text and step log),
    # whether this host can restart itself, and the rolled-back SHA: what
    # an operator needs, not something to answer every LAN host. The
    # dashboard sends the household token (the web hop forwards it with
    # the cookie), and the update installer reads the token file as the
    # service user.
    dependencies=[Depends(require_device_read)],
)
async def admin_version(request: Request = None) -> dict[str, Any]:  # type: ignore[assignment]
    """What this process is RUNNING, and what's checked out on disk.

    ``sha``/``running_sha`` is captured at boot, so it reflects the code
    actually loaded. ``checkout_sha`` is read live from the working tree.
    After a pull without a restart the two differ and ``restart_required``
    is true — the panel must not claim a pulled fix is live when the old
    modules are still serving requests.

    A plugin upgrade staged for restart (``installer.confirm_upgrade``)
    makes ``restart_required`` true as well, and is listed in
    ``plugins_pending_restart``; ``code_restart_required`` keeps the
    pulled-code half on its own so the panel can say which it is.
    """
    from domovoi.plugins_runtime.loader import LOADER

    from domovoi import loop_watchdog

    state = await git_version.version_state()
    pending = LOADER.pending_restarts()
    state["code_restart_required"] = state["restart_required"]
    state["plugins_pending_restart"] = pending
    state["restart_required"] = state["restart_required"] or bool(pending)
    # The last time the loop watchdog ended a frozen core on this box
    # ({at, reason, pid, log}), or None: the Version card says when and
    # why, and where the stacks are (domovoi/loop_watchdog.py).
    stall = await asyncio.to_thread(loop_watchdog.last_stall)
    if stall and stall.get("log"):
        # The note on disk holds the full path, the service account's home
        # folder included: the answer carries the file's name alone.
        # (PureWindowsPath splits on both kinds of slash.)
        stall["log"] = PureWindowsPath(str(stall["log"])).name
    state["last_watchdog_restart"] = stall
    # Which library signs and checks signatures ({backend, cryptography,
    # openssl, signing}; domovoi/crypto_backend.py): "pure" with signing
    # false is an install missing its cryptography package.
    state["crypto"] = crypto_backend.info()
    # The locked-down document worker (domovoi/doc_sandbox): a sentence while
    # it keeps failing jobs, else null.
    state["document_worker_trouble"] = doc_sandbox.trouble()
    # A Windows install's other half (domovoi/windows_side.py): the Windows
    # side's version as DomovoiHost reported it, the release this code
    # includes, whether the Windows step is needed, the dashboard's request,
    # the tray's last outcome and whether a tray is there. {"present":
    # false} on a Linux-only install.
    try:
        state["windows_side"] = await windows_side.card_state()
    except Exception as e:  # noqa: BLE001 — the version card must still render
        log.warning("windows side unreadable: %s", e)
        state["windows_side"] = {"present": False}
    # Update notices (1.5.0, domovoi/update_notice.py): the automatic check,
    # the latest signed release and its highlights, how this code relates
    # to it, and the notice Home shows. No fetch here.
    try:
        state["updates"] = await update_notice.updates_state()
    except Exception as e:  # noqa: BLE001 — the version card must still render
        log.warning("update notice state unreadable: %s", e)
        state["updates"] = None
    # "Database schema: V086" (1.5.0, owner 2026-11-25): for an admin only
    # (a live sign-in, or the dashboard cookie that renders), never for a
    # member's device; absent when flyway_schema_history can't be read.
    if await _admin_reads(request):
        from domovoi import schema_version

        found = schema_version.label(await schema_version.read())
        if found is not None:
            state["schema_version"] = found
    return state


async def _admin_reads(request: Request) -> bool:
    """An admin's read: a live Bearer, or the admin cookie (renders only).
    Not "no admin set up yet". False when the check can't run."""
    if request is None:  # a direct call from code (no HTTP request): never an admin read
        return False
    try:
        return await admin_auth_mod.check_admin_request(request) in ("ok", "cookie-only")
    except Exception:  # noqa: BLE001 — can't tell: not an admin
        return False


@app.post(
    "/v1/admin/version/check",
    # Device tier: read-shaped, but it still runs git fetch against
    # the upstream on demand.
    dependencies=[Depends(require_device)],
)
async def admin_version_check() -> dict[str, Any]:
    """Fetch the upstream and report how far behind/ahead HEAD is. Best-effort
    — offline / no tracking branch comes back with upstream=False and an error
    string rather than a 500. Read-only: never mutates the tree.

    Since 1.5.0 it is the update notice's check too
    (``update_notice.run_check``): after the fetch, the latest release's
    signed manifest, and the answer carries ``updates`` (as the version
    read does), freshly computed. A press during the automatic check waits
    for it and answers its result."""
    return await update_notice.run_check("manual")


@app.get(
    "/v1/updates/notice",
    # The device tier's read half: every paired phone and browser, and an
    # admin (the dashboard cookie after a reload too), never an unpaired
    # guest: an open read would tell any device on the network that this
    # house runs an older release (owner decision 2026-11-25).
    dependencies=[Depends(require_device_read)],
)
async def updates_notice() -> dict[str, Any]:
    """Home's "Domovoi 1.5.0 is available": ``{available, version,
    highlights, found_by, found_at, updating}``, or ``{available: false,
    updating: false}``. Only a signed release makes one; hidden under the
    internet answer No. No SHA, no channel, no error text."""
    return await update_notice.notice()


@app.get(
    "/v1/house-check",
    # The device tier's read half, like the update notice it includes: a
    # paired phone or browser, or an admin; never an unpaired guest.
    dependencies=[Depends(require_device_read)],
)
async def house_check_read(request: Request) -> dict[str, Any]:
    """The house check, "is my house OK?" (1.6.0, domovoi/house_check.py): ``{ok, summary,
    problems, notes, checks, admin, checked_at}`` from what the house
    already knows. An admin's answer (a live sign-in, the dashboard cookie,
    or the pre-setup grace) adds the numbers and reasons Health keeps for
    an admin; everyone else gets the plain words."""
    from domovoi import house_check

    try:
        admin = await check_admin_request(request) in ("ok", "cookie-only", "pre-setup")
    except Exception:  # noqa: BLE001 — can't tell: the household's answer
        admin = False
    return await house_check.gather(request.app, admin=admin)


@app.post(
    "/v1/admin/version/pull",
    # Security tier: this changes the code on disk that the core and
    # /v1/satellite-code serve from, and moves an unclaimed install off the
    # commit it was pinned to (delta review N5, 2026-10-16). Bearer-only,
    # and 501 until an admin password exists: no pre-setup grace.
    dependencies=[Depends(require_admin_security)],
)
async def admin_version_pull() -> dict[str, Any]:
    """`git pull --ff-only` — a deliberate, separate action (never invoked by
    the check). A dirty or diverged tree returns pulled=False plus the git
    stderr; we never force. The core process is NOT restarted here.

    423 while the container guard has an open tamper incident (the freeze,
    docs/CONTAINER_GUARD.md)."""
    await container_freeze.require_unfrozen("update_pull")
    try:
        async with _update_all().house_moving():
            return await git_version.pull()
    except satellite_update_all.Refused as e:
        return git_version._not_pulled(str(e))


class _ChannelBody(BaseModel):
    channel: str = Field(..., max_length=40)


@app.post(
    "/v1/admin/version/channel",
    # Security tier: it changes which branch every later pull, and so the
    # update unit's root run, follows. Bearer-only; 501 until an admin
    # password exists.
    dependencies=[Depends(require_admin_security)],
)
async def admin_version_channel(body: _ChannelBody) -> dict[str, Any]:
    """Follow the ``stable`` or the ``main`` channel from now on
    (``git_version.switch_channel``): the local branch of that name is made
    at HEAD, tracking ``origin/<channel>``. HEAD never moves; the next check
    says what is new there, and the pull stays its own action. Answers
    ``{ok, changed, channel, error}``; a refusal (unknown channel, internet
    turned off, an update under way, root's DOMOVOI_UPSTREAM_BRANCH pinning
    other branches, no such branch, code off that branch's line) is
    ``ok: false`` with the reason, nothing changed.

    423 while the container guard has an open tamper incident, like the
    pull (docs/CONTAINER_GUARD.md)."""
    await container_freeze.require_unfrozen("update_pull")
    try:
        async with _update_all().house_moving():
            return await git_version.switch_channel(body.channel)
    except satellite_update_all.Refused as e:
        return git_version._channel_answer(False, str(e))


@app.post(
    "/v1/admin/version/dev-notice/dismiss",
    # An admin's: it only stops a notice coming back, but the notice is
    # about the house's update channel, which is an admin's to change.
    dependencies=[Depends(require_admin_security)],
)
async def admin_version_dev_notice_dismiss() -> dict[str, Any]:
    """The one-time "Your house follows development updates, which aren't
    signed" notice (git_version.dev_channel_migration) has been read: it
    doesn't come back. Changes nothing else. Answers ``{ok: true}``."""
    return await git_version.dev_notice_dismiss()


class _PutBackBody(BaseModel):
    # Both commits the Version card showed (files_not_installed): the
    # put-back goes ahead only while they are still what it would do.
    checkout_sha: str = Field(..., min_length=40, max_length=64)
    installed_sha: str = Field(..., min_length=40, max_length=64)


@app.post(
    "/v1/admin/version/put-back",
    # Security tier, like the pull: it moves the code on disk that this
    # process and /v1/satellite-code serve from. Bearer-only; 501 until an
    # admin password exists.
    dependencies=[Depends(require_admin_security)],
)
async def admin_version_put_back(body: _PutBackBody) -> dict[str, Any]:
    """After a refused update left the program files at a commit the
    update unit never installed (``files_not_installed`` in
    ``GET /v1/admin/version``), put them back to the one it last applied
    (``git_version.put_back_files``: ``git reset --keep``, as the service
    user). Only on this request, never by itself. Answers ``{ok, changed,
    sha, version, message, error, restart_needed}``; refused with ``ok:
    false`` and the reason, nothing changed, when the files no longer match
    what the card showed, while a restart or update is under way, or while
    tracked files have local changes. Restarts nothing.

    Not held by the container guard's freeze: it moves the files back to
    the version the update unit installed, never to new code."""
    try:
        async with _update_all().house_moving():
            return await git_version.put_back_files(body.checkout_sha, body.installed_sha)
    except satellite_update_all.Refused as e:
        return {"ok": False, "changed": False, "sha": None, "version": None,
                "message": str(e), "error": str(e), "restart_needed": False}


@app.post("/v1/admin/held-off/dismiss", dependencies=[Depends(require_admin_security)])
async def admin_held_off_dismiss() -> dict[str, Any]:
    """Put away the house check's line about settings that were switched off,
    could not be saved before a restart, and are on again."""
    from domovoi import off_switches

    gone, left = off_switches.dismiss_lost(settings)
    return {"dismissed": gone, "left": left}


class _RestartBody(BaseModel):
    # Yes to restarting with switched-off settings not saved yet.
    restart_anyway: bool = False


@app.post(
    "/v1/admin/version/restart",
    # Security tier: this bounces the host's services. Same gate as the
    # satellite code push, for the same reason — it changes what runs.
    # Fails closed (501) until an admin password exists.
    dependencies=[Depends(require_admin_security)],
)
async def admin_version_restart(body: _RestartBody | None = None) -> dict[str, Any]:
    """Bounce domovoi-core + domovoi-web so pulled code actually loads.

    Returns immediately; the restart fires a beat later so this response
    reaches the client before systemd kills the process. A host without the
    sudoers grant gets ``ok: false`` and the reason — never a prompt, never a
    half-restart.

    While the container guard has an open tamper incident, a restart that
    would LOAD something new — pulled code, a staged plugin upgrade — is
    the update's apply step and answers 423 (docs/CONTAINER_GUARD.md); a
    plain restart with nothing new to load still goes ahead.

    While a switched-off setting isn't saved to ``.env``
    (``domovoi/off_switches.py``) it answers ``ok: false`` naming them, with
    ``needs_confirm`` when ``restart_anyway: true`` may override it.

    ``ok: false`` too while a room satellite is mid-upgrade: with the server
    away it would roll itself back."""
    if await container_freeze.is_frozen() and await _restart_would_apply():
        await container_freeze.require_unfrozen("update_apply")
    try:
        async with _update_all().house_moving():
            return await self_restart.restart(restart_anyway=bool(body and body.restart_anyway))
    except satellite_update_all.Refused as e:
        return {"ok": False, "mode": self_restart.restart_mode(), "units": [], "delay_sec": None,
                "error": str(e), "in_progress": False}


@app.post("/v1/admin/ai-engine/update", dependencies=[Depends(require_admin_security)])
async def admin_ai_engine_update() -> dict[str, Any]:
    """An admin's "Update" on the Models page's AI engine card: start
    ``domovoi-ollama-upgrade.service`` (``domovoi/ollama_engine.py``). The
    request carries nothing; what gets installed is what this server's
    release checked. ``{ok, error, in_progress}``: refused while one runs,
    during a Domovoi update or restart, and when there is nothing for this
    server to install."""
    from domovoi import ollama_engine
    from domovoi.clients import ollama as ollama_client

    last = await asyncio.to_thread(git_version.read_last_update)
    updating = await asyncio.to_thread(self_restart.underway, last)
    version = await ollama_client.server_version()
    return await ollama_engine.start(version.get("version"), updating)


async def _restart_would_apply() -> bool:
    """Whether a restart now would load code that isn't running yet: a pull
    since boot, or a plugin upgrade staged for the restart."""
    from domovoi.plugins_runtime.loader import LOADER

    if LOADER.pending_restarts():
        return True
    running = git_version.boot_sha()
    checkout = await git_version.current_sha()
    if "unknown" in (running, checkout):
        # Can't tell: treat it as an apply (the freeze errs toward paused).
        return True
    return running.removesuffix("-dirty") != checkout.removesuffix("-dirty")


# ─── The Windows update (domovoi/windows_side.py) ─────────────────────────
# One "Update Domovoi" across a Windows install's two halves: the admin asks
# for the Windows step here, and the tray on the PC (no credential: the
# shared-PC boundary, docs/WINDOWS_HOST.md) reads the state and reports its
# outcome over loopback only (domovoi/local_peer.py).

_NOT_LOCAL = {"detail": "this is answered only to the Domovoi tray on the server's own PC", "reason": "not_local"}


@app.get("/v1/windows/update")
async def windows_update_state(request: Request, tray: str | None = None, seen: str | None = None) -> JSONResponse:
    """The tray's poll: the Windows side DomovoiHost reported, the release
    this code includes (``target``), whether a Windows step is needed and
    why not, the internet answer, whether an update is under way, and the
    admin's request (``{id, on_this_pc, at}``) when there is one. Answered
    to a loopback peer that sent no forwarding header only (403
    ``not_local``); ``tray`` (its version) records that a tray is there;
    ``seen`` (a request id) that it noticed that request and is reminding
    someone at the PC (``request.seen_at``, words for the card only)."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL, status_code=403, headers={"Cache-Control": "no-store"})
    # A file write, so off the loop: two of the three event-loop freezes
    # the loop watchdog caught on a house (2026-11-30) were this write,
    # stuck while the disk was saturated.
    await asyncio.to_thread(windows_side.note_tray, tray)
    if seen:
        await asyncio.to_thread(windows_side.note_seen, seen[:64])
    return JSONResponse(await windows_side.tray_state(), headers={"Cache-Control": "no-store"})


class _TrayClaimBody(BaseModel):
    request_id: str = Field(..., max_length=64)


@app.post("/v1/windows/update/claim")
async def windows_update_claim(body: _TrayClaimBody, request: Request) -> JSONResponse:
    """One tray takes the admin's request before it starts anything: the
    first caller gets ``{ok, claim}`` (a token its result must carry), any
    other ``409 {reason: "claimed"}``, so two signed-in accounts' trays
    never both download and prompt. ``404 {reason: "gone"}`` when the
    request is no longer there. Loopback only, like the poll."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL, status_code=403, headers={"Cache-Control": "no-store"})
    token = await asyncio.to_thread(windows_side.claim_request, body.request_id)
    if token is None:
        req = await asyncio.to_thread(windows_side.read_request)
        gone = req is None or req["id"] != body.request_id
        return JSONResponse({"detail": "that request is gone" if gone else "another tray took this request",
                             "reason": "gone" if gone else "claimed"},
                            status_code=404 if gone else 409, headers={"Cache-Control": "no-store"})
    return JSONResponse({"ok": True, "claim": token}, headers={"Cache-Control": "no-store"})


class _TrayResultBody(BaseModel):
    request_id: str | None = Field(default=None, max_length=64)
    claim: str | None = Field(default=None, max_length=64)
    outcome: str = Field(..., max_length=40)
    detail: str | None = Field(default=None, max_length=1000)
    log: str | None = Field(default=None, max_length=300)
    version: str | None = Field(default=None, max_length=64)
    # What ran (windows_side.RESULT_KINDS): a tray that doesn't say has it
    # worked out from its outcome.
    kind: str | None = Field(default=None, max_length=16)
    # The menu run's Windows part came after its Linux part (words only).
    after_linux: bool = False


@app.post("/v1/windows/update/result")
async def windows_update_result(body: _TrayResultBody, request: Request) -> JSONResponse:
    """The tray's outcome of a Windows step (``ok``, ``declined``,
    ``bad_signature``, ``repair_failed`` with its log, ...): kept for the
    Version card, and the request it answers is done. Loopback only, like
    the poll; only known outcomes and plain text are kept."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL, status_code=403, headers={"Cache-Control": "no-store"})
    state = await windows_side.tray_state()
    target = (state.get("target") or {}).get("tag")
    try:
        doc = await asyncio.to_thread(windows_side.record_result, body.model_dump(), target)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    log.info("windows update: the tray reports %s", doc["outcome"])
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


# The Mac's twin of the three routes above (mac-installer PLAN 4.12): the
# Domovoi app on a Mac install polls, claims and reports here, over Lima's
# loopback forward (a LAN client arrives through pf with its own address,
# never as loopback). Same rule, same files; they answer only on a Mac.

_NOT_LOCAL_MAC = {"detail": "this is answered only to the Domovoi app on the server's own Mac", "reason": "not_local"}
_NO_MAC_SIDE = {"detail": "this server isn't a Mac install", "reason": "no_mac_side"}


@app.get("/v1/mac/update")
async def mac_update_state(request: Request, app_version: str | None = Query(default=None, alias="app")) -> JSONResponse:
    """The Mac app's poll: as ``GET /v1/windows/update``, with the side under
    ``"mac"`` (null, ``why_not: no_mac_side`` and no request on a server
    that isn't a Mac install). ``app`` (its version) records that the app
    is there, for the card's "sign in on the Mac to finish"."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL_MAC, status_code=403, headers={"Cache-Control": "no-store"})
    state = await windows_side.agent_state("mac")
    # Only the app says who it is: the helper's own wait on the update unit
    # (HelperUpdate.swift) polls without ``app`` and is no app.
    if state["mac"] is not None and app_version is not None:
        await asyncio.to_thread(windows_side.note_tray, app_version)
    return JSONResponse(state, headers={"Cache-Control": "no-store"})


@app.post("/v1/mac/update/claim")
async def mac_update_claim(body: _TrayClaimBody, request: Request) -> JSONResponse:
    """One Mac app (of the accounts signed in on the Mac) takes the admin's
    request: as ``/v1/windows/update/claim``. 409 ``no_mac_side`` on a
    server that isn't a Mac install."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL_MAC, status_code=403, headers={"Cache-Control": "no-store"})
    if (await windows_side.agent_state("mac"))["mac"] is None:
        return JSONResponse(_NO_MAC_SIDE, status_code=409, headers={"Cache-Control": "no-store"})
    return await windows_update_claim(body, request)


@app.post("/v1/mac/update/result")
async def mac_update_result(body: _TrayResultBody, request: Request) -> JSONResponse:
    """The Mac app's outcome of a Mac step (the tray's words; the log a path
    in Domovoi's own folders on the Mac). 409 ``no_mac_side`` on a server
    that isn't a Mac install."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL_MAC, status_code=403, headers={"Cache-Control": "no-store"})
    state = await windows_side.agent_state("mac")
    if state["mac"] is None:
        return JSONResponse(_NO_MAC_SIDE, status_code=409, headers={"Cache-Control": "no-store"})
    target = (state.get("target") or {}).get("tag")
    try:
        doc = await asyncio.to_thread(windows_side.record_result, body.model_dump(), target, "mac")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    log.info("mac update: the Mac app reports %s", doc["outcome"])
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


# The AI engine's update on a Mac (domovoi/ai_engine_host.py; docs/LINUX_HOST.md,
# "The AI engine on a Mac host"): the Mac's background helper polls, claims and reports
# here, loopback only, like its update routes.


@app.get("/v1/mac/ai-engine")
async def mac_ai_engine_state(request: Request) -> JSONResponse:
    """``{schema, request: {id, at} | null, busy}``: an admin's waiting
    request to update the AI engine on this Mac, and whether Domovoi itself
    is updating (wait then). Loopback only; 409 on a server that isn't a Mac
    install."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL_MAC, status_code=403, headers={"Cache-Control": "no-store"})
    from domovoi import ai_engine_host

    if (await windows_side.agent_state("mac"))["mac"] is None:
        return JSONResponse(_NO_MAC_SIDE, status_code=409, headers={"Cache-Control": "no-store"})
    last = await asyncio.to_thread(git_version.read_last_update)
    busy = await asyncio.to_thread(self_restart.underway, last) or await asyncio.to_thread(windows_side.step_running)
    pending = await asyncio.to_thread(ai_engine_host.pending_request)
    return JSONResponse({"schema": 1, "request": pending, "busy": busy}, headers={"Cache-Control": "no-store"})


@app.post("/v1/mac/ai-engine/claim")
async def mac_ai_engine_claim(body: _TrayClaimBody, request: Request) -> JSONResponse:
    """The first Mac helper to ask takes the request: ``{ok, claim}``; else 409."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL_MAC, status_code=403, headers={"Cache-Control": "no-store"})
    from domovoi import ai_engine_host

    if (await windows_side.agent_state("mac"))["mac"] is None:
        return JSONResponse(_NO_MAC_SIDE, status_code=409, headers={"Cache-Control": "no-store"})
    token = await asyncio.to_thread(ai_engine_host.claim, body.request_id)
    if token is None:
        return JSONResponse({"detail": "that request is gone or taken", "reason": "claimed"},
                            status_code=409, headers={"Cache-Control": "no-store"})
    return JSONResponse({"ok": True, "claim": token}, headers={"Cache-Control": "no-store"})


class _AiEngineReportBody(BaseModel):
    request_id: str = Field(..., max_length=64)
    claim: str = Field(..., max_length=64)
    phase: str | None = Field(default=None, max_length=32)
    outcome: str | None = Field(default=None, max_length=16)
    reason: str | None = Field(default=None, max_length=300)


@app.post("/v1/mac/ai-engine/report")
async def mac_ai_engine_report(body: _AiEngineReportBody, request: Request) -> JSONResponse:
    """A step (``phase``) or the result (``outcome``: ``ok`` or ``failed``
    with ``reason``) from the app that claimed the request. Loopback only."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL_MAC, status_code=403, headers={"Cache-Control": "no-store"})
    from domovoi import ai_engine_host

    if (await windows_side.agent_state("mac"))["mac"] is None:
        return JSONResponse(_NO_MAC_SIDE, status_code=409, headers={"Cache-Control": "no-store"})
    ok = await asyncio.to_thread(ai_engine_host.report, body.request_id, body.claim, phase=body.phase,
                                 outcome=body.outcome, reason=body.reason)
    if not ok:
        raise HTTPException(status_code=403, detail="only the app that claimed this request may report on it")
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


# ─── Media the host changed (domovoi/host_media.py) ──────────────────────
# A VM's media folders are a share from its host, and the host's own file
# changes raise no inotify event in here: the host side's watcher (FSEvents
# on a Mac) says which paths changed. Loopback only, like the tray's routes:
# the host's helper reaches it through the VM's loopback forward.

_NOT_LOCAL_HOST = {"detail": "this is answered only to Domovoi's own helper on the server's host", "reason": "not_local"}


class _HostMediaBody(BaseModel):
    paths: list[str] = Field(..., max_length=256)


@app.post("/v1/host/media-changed")
async def host_media_changed(body: _HostMediaBody, request: Request) -> JSONResponse:
    """The host's media watcher: these paths (as this machine names them,
    under the library folders) changed. The audio files that exist are
    indexed and every room's player reads their folders, in the background
    (``domovoi/host_media.py``); a library folder itself asks for that
    whole library. ``202 {queued, refused, libraries}``. Loopback peer with
    no forwarding header only (403 ``not_local``)."""
    from domovoi import host_media

    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL_HOST, status_code=403, headers={"Cache-Control": "no-store"})
    try:
        out = await host_media.accept_off_loop(body.paths)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return JSONResponse(out, status_code=202, headers={"Cache-Control": "no-store"})


class _WindowsRequestBody(BaseModel):
    on_this_pc: bool = False
    after_linux: bool = False


@app.post(
    "/v1/admin/windows/request",
    # Security tier, like the pull and the restart: it starts an update of
    # the PC's own programs. Bearer-only; 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def admin_windows_request(body: _WindowsRequestBody) -> dict[str, Any]:
    """Ask the tray on the PC for the Windows step. ``on_this_pc`` (the
    web says so, from the browser's own address): the tray starts it at
    once, and Windows asks for an administrator's permission there; else it
    shows a notification. 409 with the reason when no step is needed (a
    Linux-only install, internet access turned off, nothing newer, no signed
    Setup for that release); 423 while the container guard holds updates.
    ``after_linux``: this press updated the Linux side first (the card words
    a declined prompt by it). A press while a request waits joins it
    (``joined: true``, the same request): never a second run.
    ``{ok, request, joined, tray}``: ``tray.running`` false means no tray has
    polled for two minutes (remembered across core restarts), so nobody is
    signed in on the PC.

    On a Mac install whose Mac side has the updater it is the same request,
    for the Domovoi app on the Mac (``on_this_pc``: a browser on that Mac;
    macOS asks for an administrator's password there); a Mac side from
    before the updater is refused, ``mac_by_hand``, in words."""
    await container_freeze.require_unfrozen("update_apply")
    st = await windows_side.card_state()
    if not st.get("present") or not st.get("step_needed"):
        if st.get("kind") == "mac":
            why = st.get("why_not") or "mac_by_hand"
            raise HTTPException(status_code=409, detail=_MAC_WHY_NOT.get(why, "there is nothing to update on the Mac"))
        why = st.get("why_not") or "no_windows_side"
        raise HTTPException(status_code=409, detail=_WINDOWS_WHY_NOT.get(why, "there is nothing to update on the PC"))
    try:        # Setup restarts the house: never under a satellite mid-upgrade.
        async with _update_all().house_moving():
            req, joined = await asyncio.to_thread(
                windows_side.make_request, body.on_this_pc, body.after_linux)
    except satellite_update_all.Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"ok": True, "request": req, "joined": joined, "tray": windows_side.tray_seen()}


_WINDOWS_WHY_NOT = {
    "no_windows_side": "this server isn't a Windows install",
    "internet_off": "internet access is turned off, and the Windows side updates from Domovoi's releases on the internet",
    "no_release": "the code this server runs includes no release yet",
    "up_to_date": "the Windows side is up to date",
    "unsigned_release": "that release has no signed Windows Setup",
    "mac_by_hand": "this server runs on a Mac: its Mac side updates only when a release includes DomovoiSetup-mac.pkg, opened on the Mac",
}
_MAC_WHY_NOT = {
    "internet_off": "internet access is turned off, and the Mac side updates from Domovoi's releases on the internet",
    "no_release": "the code this server runs includes no release yet",
    "up_to_date": "the Mac side is up to date",
    "unsigned_release": "that release has no signed Mac package",
    "mac_by_hand": _WINDOWS_WHY_NOT["mac_by_hand"],
}


@app.post(
    "/v1/admin/windows/request/cancel",
    dependencies=[Depends(require_admin_security)],
)
async def admin_windows_request_cancel() -> dict[str, Any]:
    """Withdraw the request (a tray that already started the step carries
    on; Windows' own prompt is the last word there)."""
    await asyncio.to_thread(windows_side.clear_request)
    return {"ok": True}


# ─── Container guard (docs/CONTAINER_GUARD.md) ────────────────────────────
# The guard runs in this process (its worker, domovoi/workers/
# container_guard.py) and is the only writer of container_incidents; the
# web reads them straight from Postgres and proxies these admin actions.


class _ClearIncidentBody(BaseModel):
    note: str | None = Field(default=None, max_length=500)


def _incident_actor(request: Request) -> str:
    """Who acknowledged or cleared an incident, as recorded: the admin tier
    has one password, so the record is the tier and where it came from."""
    return f"admin via {admin_auth_mod.request_source(request)}"


async def _guard_incidents() -> tuple[list[dict[str, Any]], bool]:
    """``(open + recent incidents, readable)``. Unreadable (V024 not yet
    applied, the database away) reads as none."""
    from domovoi.container_guard import store as cg_store

    try:
        async with session_scope() as s:
            return await cg_store.recent_incidents(s), True
    except Exception as e:  # noqa: BLE001
        log.warning("container guard: incidents unreadable: %s", e)
        return [], False


@app.get(
    "/v1/admin/containers",
    # Admin READ: image references, digests, mounts and exit codes are an
    # operator's business; the household tier reads the plain-words list
    # from the web (/api/containers/incidents).
    dependencies=[Depends(require_admin_read)],
)
async def admin_containers() -> dict[str, Any]:
    """The guard's last check — what it expects, what Docker showed, what
    it holds and why, what it couldn't place — plus the open and recent
    incidents in full and whether the freeze is on."""
    from domovoi.container_guard import engine as cg_engine
    from domovoi.container_guard import views as cg_views

    from domovoi import mpd_provisioner

    rows, readable = await _guard_incidents()
    why = mpd_provisioner.rebuild_unavailable()
    return {
        "guard": cg_engine.get_guard().status,
        "incidents_readable": readable,
        "freeze_operations": sorted(container_freeze.OPERATIONS),
        # Whether Settings → Health offers "rebuild the music player
        # image" (POST /v1/admin/containers/mpd-image/rebuild), and why not.
        "mpd_rebuild": {"available": why is None, "why": why},
        **cg_views.household_payload(rows, admin=True),
    }


@app.post(
    "/v1/admin/containers/mpd-image/rebuild",
    # Security tier, like the clear: it makes the guard trust a new music
    # player image (the baseline), so no pre-setup grace.
    dependencies=[Depends(require_admin_security)],
)
async def admin_containers_mpd_rebuild() -> dict[str, Any]:
    """Rebuild the music player image now, exactly as the core builds it
    when it is missing, make it the image the guard expects, and move every
    room's player onto it (recreated with its data volume, as an update
    does). 409 while one is running or an update or restart is under way;
    503 when it can't run here (internet access turned off, no image
    configured) or the build failed. A tamper incident stays open until the
    admin clears it."""
    from domovoi import mpd_provisioner

    log.warning("container guard: the admin asked for a music player image rebuild")
    try:
        result = await mpd_provisioner.rebuild_image()
    except mpd_provisioner.RebuildBusy as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except Exception as e:  # noqa: BLE001 — docker, the build, the egress gate
        log.warning("music player image rebuild failed: %s", e)
        raise HTTPException(status_code=503, detail=str(e)[:500]) from e
    from domovoi.container_guard import engine as cg_engine

    return {**result, "guard": await cg_engine.get_guard().check(force=True)}


@app.post(
    "/v1/admin/containers/check",
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_containers_check() -> dict[str, Any]:
    """Run a check now instead of waiting for the next one (the debounce
    still applies: one check never opens an incident on its own)."""
    from domovoi.container_guard import engine as cg_engine

    return {"guard": await cg_engine.get_guard().check(force=True)}


@app.post(
    "/v1/admin/containers/incidents/{incident_id}/acknowledge",
    # The brief's tier for both actions: admin, Bearer-only.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_container_incident_acknowledge(incident_id: int, request: Request) -> dict[str, Any]:
    """Acknowledge an open FAILURE: the banner hides it until something new
    happens (another incident, or this one turning into a different
    problem). It still resolves by itself when the container recovers.
    409 for a tamper incident (clear it after review) or a resolved one."""
    from domovoi.container_guard import store as cg_store
    from domovoi.container_guard import views as cg_views

    actor = _incident_actor(request)
    try:
        async with session_scope() as s:
            row = await cg_store.acknowledge(s, incident_id, actor)
    except cg_store.IncidentError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    log.warning("container guard: incident #%s acknowledged by %s", incident_id, actor)
    return {"incident": cg_views.incident_view(row, admin=True)}


@app.post(
    "/v1/admin/containers/incidents/{incident_id}/clear",
    # Security tier (delta review N5, 2026-10-16): clearing the last open
    # tamper incident lifts the freeze, a security decision, so no
    # pre-setup grace (501 until an admin password exists).
    dependencies=[Depends(require_admin_security)],
)
async def admin_container_incident_clear(
    incident_id: int, request: Request, body: _ClearIncidentBody | None = None,
) -> dict[str, Any]:
    """Clear an open TAMPER incident after review, with an optional note.
    Recorded (who, when, the note). When every open tamper incident is
    cleared the freeze lifts. If the condition is still there it stays
    accepted (it doesn't reopen); anything different opens a new incident.
    Clearing the music player TAG's own incident ("The music player image
    was replaced outside Domovoi") while the tag still names that image
    keeps it: it becomes the image the guard expects (``kept_image``), so
    the next room set up from it isn't reported. A room's incident covers
    only that container. 409 for a failure (it resolves by itself) or one
    already cleared."""
    from domovoi.container_guard import engine as cg_engine
    from domovoi.container_guard import store as cg_store
    from domovoi.container_guard import views as cg_views

    actor = _incident_actor(request)
    kept: str | None = None
    try:
        async with session_scope() as s:
            row = await cg_store.clear(s, incident_id, actor, body.note if body else None)
            if row.get("container") is None and str(row.get("incident_key") or "").startswith(
                "tamper:mpd-image:"
            ):
                tag_id = await cg_engine.get_guard().docker.tag_image_id(settings.mpd_image_tag)
                kept = await cg_engine.adopt_cleared_tag(s, row, tag_id)
    except cg_store.IncidentError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    container_freeze.forget()
    log.warning("container guard: tamper incident #%s cleared by %s", incident_id, actor)
    return {
        "incident": cg_views.incident_view(row, admin=True),
        "frozen": await container_freeze.is_frozen(),
        "kept_image": kept,
    }


class _AdminSatelliteUpgradeBody(BaseModel):
    room_id: str


@app.post(
    "/v1/admin/satellite/upgrade",
    # §7.3 gated list: satellite code push is security-tier (it makes a
    # Pi execute freshly-synced code). Bearer-only; 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def admin_satellite_upgrade(
    body: _AdminSatelliteUpgradeBody,
) -> dict[str, Any]:
    # Also checked in the shared function; here so the route says it is one
    # the container guard holds.
    await container_freeze.require_unfrozen("satellite_upgrade")
    return await _request_satellite_upgrade(body.room_id)


async def _request_satellite_upgrade(room_id: str, expect: str | None = None) -> dict[str, Any]:
    """The one way a satellite is upgraded: the single-room button above and
    "upgrade all satellites" (domovoi/satellite_update_all.py) both come
    through here, so neither has a check the other lacks.

    Ask a connected satellite to sync its code from the Domovoi server and
    self-restart. The Pi tarballs its satellite/ tree, mirrors the
    /v1/satellite-code manifest (verifying each file's sha256), records the
    new synced SHA, then restarts — rolling back from the tarball if it
    doesn't reconnect within the deadline. 503 when nothing is connected,
    404 when this room isn't. 423 while the container guard has an open
    tamper incident (docs/CONTAINER_GUARD.md): the upgrade also pushes the
    plugin payloads that run as root on the Pi.

    One at a time per room (domovoi/satellite_upgrades.py): from the request
    until the satellite says hello again the room is upgrading — the
    snapshot says so, and every Upgrade button locks on it — and a second
    request meanwhile is 409, since a second ``upgrade`` frame mid-sync
    would start a second sync and backup over the first."""
    import time

    from domovoi.db.repositories import IntentLogRepository

    await container_freeze.require_unfrozen("satellite_upgrade")
    sessions: dict[str, Any] = app.state.active_sessions
    if not sessions:
        raise HTTPException(status_code=503, detail="no rooms connected")
    target = _live_device(room_id)
    if target is None:
        raise HTTPException(
            status_code=404, detail=f"room {room_id!r} not connected"
        )
    _require_declared(target, "code_sync", "a code sync")

    # One room's own button: held like a run while the house is changing (a
    # run makes these checks itself).
    looked = time.monotonic()
    if expect is None:
        why = await _update_all().single_refusal()
        if why is not None:
            raise HTTPException(status_code=409, detail=why)

    expected_sha = await git_version.current_sha()
    # "Upgrade all" names the version it is for: a pull since then (from
    # anywhere) means this would send code the house isn't running.
    if expect is not None and expected_sha != expect:
        raise HTTPException(status_code=409, detail="the house is being updated")
    # A pull that ran while the holds were looked at.
    boot = git_version.boot_sha()
    if (expect is None and "unknown" not in (boot, expected_sha)
            and boot.removesuffix("-dirty") != expected_sha.removesuffix("-dirty")):
        raise HTTPException(status_code=409, detail="finish updating the house first (restart it), "
                                                    "then upgrade the satellites")
    # No await between the check and the record: two presses can't both pass.
    upgrades: dict[str, Any] | None = getattr(app.state, "satellite_upgrades", None)
    if upgrades is None:
        upgrades = app.state.satellite_upgrades = {}
    now = time.time()
    # Looked at again with no await before the record.
    if expect is None and _update_all().moving_now(looked):
        raise HTTPException(status_code=409, detail="the house is being updated right now; "
                                                    "try again in a few minutes")
    under_way = satellite_upgrades.running(upgrades, room_id, now)
    if under_way is not None:
        asked = int(now - under_way["started_at"])
        left = max(0, int(under_way["deadline"] - now))
        raise HTTPException(
            status_code=409,
            detail=(
                f"{room_id} is already upgrading (asked {asked} s ago); "
                f"it is done when the room device is back on the new code, "
                f"or in {left} s if it never says"
            ),
        )
    reconnect = settings.satellite_upgrade_reconnect_timeout_sec
    record = satellite_upgrades.start(
        upgrades, room_id,
        expected_sha=expected_sha,
        from_sha=(getattr(app.state, "satellite_synced_sha", None) or {}).get(room_id),
        now=now,
        window=satellite_upgrades.window_sec(reconnect),
    )
    started = time.monotonic()
    try:
        await target.request_upgrade(
            expected_sha=expected_sha,
            reconnect_timeout=reconnect,
        )
    except Exception as e:
        # Nothing went out: nothing is under way.
        satellite_upgrades.forget(upgrades, room_id, record)
        log.warning("admin upgrade to room=%s failed: %s", room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e

    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=room_id,
            transcript="[ui] upgrade satellite",
            matched_handler="satellite",
            matched_path=None,
            online=True,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    return {
        "requested": True,
        "room_id": room_id,
        "expected_sha": expected_sha,
        # The record the snapshot carries from now on (its started_at is
        # what a page that pressed compares later answers with).
        "upgrade": satellite_upgrades.view(upgrades, time.time()).get(room_id),
    }


# ─── Upgrade all satellites (domovoi/satellite_update_all.py) ─────────────


def _update_all() -> satellite_update_all.UpdateAll:
    manager = getattr(app.state, "satellite_update_all", None)
    if manager is None:
        manager = app.state.satellite_update_all = satellite_update_all.UpdateAll(
            app, upgrade=_request_satellite_upgrade, live=_live_device)
    return manager


class _AfterUpdateBody(BaseModel):
    enabled: bool


@app.get("/v1/admin/satellites/update-all", dependencies=[Depends(require_device_read)])
async def admin_satellites_update_all_status() -> dict[str, Any]:
    """Which satellites are behind the house, whether an "after the update"
    choice is waiting, and the current or last run."""
    return await _update_all().status()


@app.post(
    "/v1/admin/satellites/update-all",
    # The single-room upgrade's tier: it makes Pis run new code.
    dependencies=[Depends(require_admin_security)],
)
async def admin_satellites_update_all() -> dict[str, Any]:
    """Upgrade every connected satellite that is behind the house, one at a
    time. 409 while a run goes, while the house isn't settled on what it
    downloaded, or with nothing behind; 423 under the container guard."""
    await container_freeze.require_unfrozen("satellite_upgrade")
    try:
        run = await _update_all().start()
    except satellite_update_all.Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"ok": True, "run": run}


@app.post(
    "/v1/admin/satellites/update-all/stop",
    # The start's tier. Not held by the container guard: it only does less.
    dependencies=[Depends(require_admin_security)],
)
async def admin_satellites_update_all_stop() -> dict[str, Any]:
    """Stop the run before its next satellite; the one being upgraded
    finishes. 409 with no run going."""
    try:
        run = await _update_all().request_stop()
    except satellite_update_all.Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"ok": True, "run": run}


@app.post(
    "/v1/admin/satellites/update-all/after-update",
    dependencies=[Depends(require_admin_security)],
)
async def admin_satellites_after_update(body: _AfterUpdateBody) -> dict[str, Any]:
    """Remember (or withdraw) "upgrade the satellites once the house has
    updated", for the update that is downloaded and waiting to restart."""
    if body.enabled:
        await container_freeze.require_unfrozen("satellite_upgrade")
    try:
        pending = await _update_all().remember(body.enabled)
    except satellite_update_all.Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"ok": True, "pending": pending}


# ─── Custom wake-word admin endpoints (Feature 5) ────────────────────────
# Reach a connected Pi to record positive training clips, stop recording, or
# push a trained model. These are registry/management actions (like the Voices
# surface), so — unlike the announce/restart/upgrade satellite channels — they
# write NO intents_log row. The web backend (a separate process) fans out here
# because it can't touch app.state.active_sessions directly. 404 when the room
# isn't connected; 502 on a send failure to the Pi.


# Held while a Record is checked and armed: one take at a time per word (and
# per room), even when two rooms press Record together.
_WAKE_RECORD_LOCK = asyncio.Lock()


class _AdminWakeRecordStartBody(BaseModel):
    room_id: str
    wake_word_id: int


class _AdminWakeRecordStopBody(BaseModel):
    room_id: str
    # The word whose take to stop. When given, every room recording THAT word
    # is stopped, whichever room the dashboard's picker happens to show (after
    # a reload the picker falls back to the first room, so a stop sent only to
    # `room_id` missed the room actually recording: 2026-11-10).
    wake_word_id: int | None = None


async def _wake_default_boot() -> None:
    from domovoi import wake_default

    try:
        await asyncio.to_thread(wake_default.remove_unverified_published)
        async with session_scope() as s:
            slug = await wake_default.household_default(s)
        if slug in wake_default.PUBLISHED and not wake_default.published_ready(slug):
            ok, msg = await wake_default.ensure_published(slug, force=True)
            log.info("wake default: %s", msg)
            if ok:
                # Read when the word has arrived, not when the task began.
                sessions = getattr(app.state, "active_sessions", None)
                await wake_default.give_pending(sessions if sessions is not None else {})
    except Exception as e:  # noqa: BLE001 - never stops the core starting
        log.warning("wake default: start-up check failed: %s", e)


class _AdminWakePushBody(BaseModel):
    room_id: str
    wake_word_id: int


class _AdminWakeScoreBody(BaseModel):
    wake_word_id: int


class _AdminChatToolBody(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


# ─── Friend Houses (domovoi/friend_houses/) ───────────────────────────────
# "Serverless messaging and friend system between households". Every route
# is admin security tier, GETs included: friend files are bearer secrets,
# and who this house's friends are is the household's business
# (threat-model finding 10). FriendingError / BadFriendFile messages are
# written for the person at the dashboard.

_FH_READ = [Depends(require_admin_security_read)]
_FH_WRITE = [Depends(require_admin_security)]
# What everyone in the household may do with existing friends (owner
# decision 17, for the apps, which carry only the household token; widened
# 2026-11-23 to the dashboard's Friend Houses page): read the house inbox
# and send, see the friends, and see, take, decline and stop sharing
# lists with existing friends. Starting a share stays admin. Header credentials
# only (the household token or an admin Bearer): no cookie, no query token,
# since these carry message text. Trust and household settings stay above.
# No pre-setup grace: after --reset-admin the friends and messages are still
# there, so the routes answer 501 until an admin exists again.
_FH_HOUSEHOLD = [Depends(admin_auth_mod.require_device_after_setup)]


def _fh_error(e: Exception) -> HTTPException:
    from domovoi.friend_houses import friending

    if isinstance(e, (friending.FriendsFull, friending.ConfirmManyFriends)):
        return HTTPException(status_code=409, detail=str(e))
    return HTTPException(status_code=400, detail=str(e))


class _FhSettingsBody(BaseModel):
    house_name: str | None = None
    invite_days: int | None = None
    max_friends: int | None = None
    # The admin said yes to the more-than-one-address warning, and, above
    # the old limit of 150, to the second one too.
    confirm_many_friends: bool = False
    accept_untested_friends: bool = False


class _FhInviteBody(BaseModel):
    days: int | None = None
    label: str | None = None


class _FhFileBody(BaseModel):
    # Plain str, and the app's 422 handler drops ``input``: a validation
    # error must never echo a friend file back.
    file: str
    name: str | None = None


class _FhNameBody(BaseModel):
    name: str


@app.get("/v1/admin/friend-houses", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_status() -> dict[str, Any]:
    """Friend Houses at a glance: whether its private connection runs, why
    not, this house's public fingerprint and name, the default friend-file
    length and the limits. No keys, no addresses."""
    from domovoi.friend_houses import friending
    from domovoi.friend_houses import service as friend_houses_service

    out = friend_houses_service.status()
    from domovoi.friend_houses import messages

    out["house_name"] = await friending.house_name()
    out["unread"] = await messages.unread_total()
    # Photos between friend houses (1.6.0): offers waiting here and arrivals
    # nobody has looked at, beside the messages' count.
    from domovoi.friend_houses import shares as fh_shares

    out["shares_unread"] = await fh_shares.unread()
    out["invite_days"] = await friending.invite_days_default()
    out["changes"] = await friending.recent_changes()  # new friends, shared lists (R6 FH-8)
    out["notices"] = await friending.notices()  # e.g. a friend file closed after failed tries
    out["notice"] = out["notices"][0] if out["notices"] else None  # the newest (the apps)
    out["limits"] = {"min_days": friending.MIN_DAYS, "max_days": friending.MAX_DAYS,
                     "max_open_files": friending.MAX_OPEN_INVITES,
                     **await friending.max_friends_view()}
    return out


@app.delete("/v1/admin/friend-houses/notice", dependencies=_FH_WRITE)
async def admin_friend_houses_dismiss_notice() -> dict[str, Any]:
    """Dismiss the Friend Houses page's notice (making a friend file clears
    it too)."""
    from domovoi.friend_houses import friending

    await friending.dismiss_notice()
    return {"dismissed": True}


@app.put("/v1/admin/friend-houses/settings", dependencies=_FH_WRITE)
async def admin_friend_houses_settings(body: _FhSettingsBody) -> dict[str, Any]:
    from domovoi.friend_houses import friending

    try:
        await friending.update_settings(
            max_friends=body.max_friends, confirmed=body.confirm_many_friends,
            untested_ok=body.accept_untested_friends,
            house_name=body.house_name, invite_days=body.invite_days)
    except friending.FriendingError as e:
        raise _fh_error(e) from e
    return {"house_name": await friending.house_name(),
            "invite_days": await friending.invite_days_default(),
            "max_friends": (await friending.max_friends_view())["max_friends"]}


@app.get("/v1/admin/friend-houses/invites", dependencies=_FH_READ)
async def admin_friend_houses_invites() -> dict[str, Any]:
    from domovoi.friend_houses import friending

    return {"invites": await friending.list_invites()}


@app.post("/v1/admin/friend-houses/invites", dependencies=_FH_WRITE)
async def admin_friend_houses_make_invite(body: _FhInviteBody) -> dict[str, Any]:
    """Make a friend file. ``file`` is null while the pairing address is
    still being set up (the first time, the Tor image is built): fetch it
    again from ``GET .../invites/{id}``."""
    from domovoi.friend_houses import friending

    try:
        return await friending.make_invite(days=body.days, label=body.label, created_by="admin")
    except friending.FriendingError as e:
        raise _fh_error(e) from e


@app.get("/v1/admin/friend-houses/invites/{invite_id}", dependencies=_FH_READ)
async def admin_friend_houses_invite(invite_id: str) -> dict[str, Any]:
    from domovoi.friend_houses import friending

    try:
        return await friending.invite_with_file(invite_id)
    except friending.FriendingError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@app.delete("/v1/admin/friend-houses/invites/{invite_id}", dependencies=_FH_WRITE)
async def admin_friend_houses_cancel_invite(invite_id: str) -> dict[str, Any]:
    from domovoi.friend_houses import friending

    if not await friending.cancel_invite(invite_id):
        raise HTTPException(status_code=404,
                            detail="That friend file is already used, cancelled or expired.")
    return {"cancelled": True}


@app.post("/v1/admin/friend-houses/preview", dependencies=_FH_WRITE)
async def admin_friend_houses_preview(body: _FhFileBody) -> dict[str, Any]:
    """What a friend file says. Nothing is sent (POST, so the file never
    sits in a URL or an access log)."""
    from domovoi.friend_houses import friend_file, friending

    try:
        return await friending.preview(body.file)
    except (friending.FriendingError, friend_file.BadFriendFile) as e:
        raise _fh_error(e) from e


@app.post("/v1/admin/friend-houses/requests", dependencies=_FH_WRITE)
async def admin_friend_houses_send_request(body: _FhFileBody) -> dict[str, Any]:
    from domovoi.friend_houses import friend_file, friending

    try:
        return await friending.send_request(body.file, local_name=body.name or "", by="admin")
    except (friending.FriendingError, friend_file.BadFriendFile) as e:
        raise _fh_error(e) from e


@app.get("/v1/admin/friend-houses/requests", dependencies=_FH_READ)
async def admin_friend_houses_requests() -> dict[str, Any]:
    from domovoi.friend_houses import friending

    return {"requests": await friending.list_requests()}


@app.post("/v1/admin/friend-houses/requests/{request_id}/accept", dependencies=_FH_WRITE)
async def admin_friend_houses_accept(request_id: str, body: _FhNameBody) -> dict[str, Any]:
    from domovoi.friend_houses import friending

    try:
        return await friending.accept(request_id, local_name=body.name, by="admin")
    except friending.FriendingError as e:
        raise _fh_error(e) from e


@app.post("/v1/admin/friend-houses/requests/{request_id}/decline", dependencies=_FH_WRITE)
async def admin_friend_houses_decline(request_id: str) -> dict[str, Any]:
    from domovoi.friend_houses import friending

    try:
        declined = await friending.decline(request_id)
    except friending.FriendingError as e:
        raise _fh_error(e) from e
    if not declined:
        raise HTTPException(status_code=404, detail="That request isn't waiting any more.")
    return {"declined": True}


@app.delete("/v1/admin/friend-houses/requests/{request_id}", dependencies=_FH_WRITE)
async def admin_friend_houses_withdraw(request_id: str) -> dict[str, Any]:
    """Take back a request this house sent, before the other house accepts."""
    from domovoi.friend_houses import friending

    if not await friending.withdraw(request_id):
        raise HTTPException(status_code=404, detail="That request can't be taken back any more.")
    return {"withdrawn": True}


@app.get("/v1/admin/friend-houses/friends", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_friends() -> dict[str, Any]:
    """The friends, and ``quiet_hours``: null, or which connected rooms are
    in quiet hours now (``rooms``: all | some), ``until`` ("HH:MM", the
    house's clock) and ``read_later`` (true: a message that comes meanwhile
    is said in each of those rooms when its quiet hours end, if still unread)."""
    from domovoi.friend_houses import friending, messages

    return {"friends": await friending.list_friends(),
            "quiet_hours": await messages.quiet_hours_now(),
            **await friending.friend_limits()}


@app.get("/v1/admin/friend-houses/shards", dependencies=_FH_READ)
async def admin_friend_houses_shards() -> dict[str, Any]:
    """This house's hidden addresses and how full each is (an admin's detail
    under "Advanced" on the page). Admin only: the friends list is read by
    the whole household and never carries these. Each: ``shard``, ``onion``
    (null while that address isn't running), ``friends`` and ``size``."""
    from domovoi.friend_houses import friending

    return {"shards": await friending.shards_view()}


class _FhCloseBody(BaseModel):
    close: bool


@app.put("/v1/admin/friend-houses/friends/{friend_id}/close", dependencies=_FH_WRITE)
async def admin_friend_houses_close(friend_id: str, body: _FhCloseBody) -> dict[str, Any]:
    """Make a friend a close friend (watched for "online", told "I'm back")
    or not. At most 8 are close."""
    from domovoi.friend_houses import friending, limits

    done = await friending.set_close(friend_id, body.close)
    if done == "unknown":
        raise HTTPException(status_code=404, detail="No such friend house.")
    if done == "full":
        raise HTTPException(status_code=409, detail=limits.CLOSE_FULL_WORDS)
    return {"ok": True, "close": body.close}


@app.post("/v1/admin/friend-houses/friends/{friend_id}/check", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_check(friend_id: str, request: Request) -> dict[str, Any]:
    """Is this friend's house on right now? One connect and ping, at most
    once per friend per 10 minutes (inside that, the answer is what is
    already known and ``checked`` is false)."""
    from domovoi.friend_houses import presence

    # Each device gets its own share of the house-wide budget (R8-SHARDMOVE-6).
    out = await presence.check_one(friend_id, caller=admin_auth_mod.request_source(request))
    if out is None:
        raise HTTPException(status_code=404, detail="No such friend house.")
    return out


@app.post("/v1/admin/friend-houses/close-note/dismiss", dependencies=_FH_WRITE)
async def admin_friend_houses_dismiss_close_note() -> dict[str, Any]:
    from domovoi.friend_houses import friending

    await friending.dismiss_close_note()
    return {"ok": True}


@app.post("/v1/admin/friend-houses/friends/{friend_id}/allow-classical", dependencies=_FH_WRITE)
async def admin_friend_houses_allow_classical(friend_id: str) -> dict[str, Any]:
    """"Allow without future-proof protection" for one friend whose house
    went back to an older Domovoi (design note PQ-HYBRID 5.4): DFH1 calls
    with it work for at most 7 days, or until its next DFH2 handshake.
    Logged; the friend's card says so while it lasts. Never clears the
    friend's pinned ML-DSA commitment or statement version. 400 for a
    friend whose security key changed (no override there)."""
    from domovoi.friend_houses import hybrid

    try:
        return await hybrid.allow_classical(friend_id, by="admin")
    except hybrid.AllowanceError as e:
        raise _fh_error(e) from e


@app.delete("/v1/admin/friend-houses/friends/{friend_id}/allow-classical", dependencies=_FH_WRITE)
async def admin_friend_houses_end_classical(friend_id: str) -> dict[str, Any]:
    """End an allowance early (logged)."""
    from domovoi.friend_houses import hybrid

    if not await hybrid.end_classical(friend_id, by="admin"):
        raise HTTPException(status_code=404, detail="No allowance for that friend house.")
    return {"ended": True}


@app.get("/v1/admin/friend-houses/friends/{friend_id}/protection-log", dependencies=_FH_READ)
async def admin_friend_houses_protection_log(friend_id: str) -> dict[str, Any]:
    """Who allowed this friend without future-proof protection, when, and
    when it ended (newest first)."""
    from domovoi.db.session import session_scope
    from domovoi.friend_houses import hybrid, store

    async with session_scope() as s:
        row = await store.friend(s, friend_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such friend house.")
    return {"log": await hybrid.log_for(row.house_key)}


@app.post("/v1/admin/friend-houses/protection/new-key", dependencies=_FH_WRITE)
async def admin_friend_houses_new_pq_key() -> dict[str, Any]:
    """"Make a new key" after this house's future-proof (ML-DSA) key went
    missing (PQ-HYBRID 3): friends that saw the old key must friend this
    house again. 409 when no key is missing."""
    from domovoi.friend_houses import hybrid
    from domovoi.friend_houses import service as friend_houses_service

    if hybrid.house_state().get("problem") != "key_missing":
        raise HTTPException(status_code=409, detail="This house's key isn't missing.")
    if not await hybrid.make_new_key():
        raise HTTPException(status_code=409, detail="Friend Houses isn't set up on this house.")
    friend_houses_service.listener_files_soon(onion=True)
    return {"made": True}


@app.post("/v1/admin/friend-houses/friends/{friend_id}/verified", dependencies=_FH_WRITE)
async def admin_friend_houses_verified(friend_id: str) -> dict[str, Any]:
    """Someone compared the 4-digit codes and they matched."""
    from domovoi.friend_houses import friending

    if not await friending.mark_verified(friend_id):
        raise HTTPException(status_code=404, detail="No such friend house.")
    return {"verified": True}


@app.patch("/v1/admin/friend-houses/friends/{friend_id}", dependencies=_FH_WRITE)
async def admin_friend_houses_rename(friend_id: str, body: _FhNameBody) -> dict[str, Any]:
    from domovoi.friend_houses import friending

    try:
        renamed = await friending.rename(friend_id, body.name)
    except friending.FriendingError as e:
        raise _fh_error(e) from e
    if not renamed:
        raise HTTPException(status_code=404, detail="No such friend house.")
    return {"renamed": True}


@app.delete("/v1/admin/friend-houses/friends/{friend_id}", dependencies=_FH_WRITE)
async def admin_friend_houses_unfriend(friend_id: str) -> dict[str, Any]:
    from domovoi.friend_houses import friending

    try:
        removed = await friending.unfriend(friend_id)
    except friending.FriendingError as e:
        raise _fh_error(e) from e
    if not removed:
        raise HTTPException(status_code=404, detail="No such friend house.")
    return {"removed": True}


# ─── Apps with friends (SDK 1.19, plugin mail): the security tier ─────────
# "Apps with this friend" (design FRIEND-HOUSES-PLUGINS §6.11): an admin's
# toggle per friend, then each plugin holding the permission allowed or not.
# Reads and writes alike wear the security tier, here and at the dashboard.


class _FhAppsBody(BaseModel):
    on: bool
    apps: list[str] | None = None


class _FhAppBody(BaseModel):
    allowed: bool


@app.get("/v1/admin/friend-houses/apps/notices", dependencies=_FH_READ)
async def admin_friend_houses_app_notices() -> dict[str, Any]:
    """Every notice about apps with friends, for the Friend Houses page and
    Home: paused (friend, app) pairs with their cause, apps waiting for an
    admin to allow them with a friend, an app failing with several friends,
    and a Docker problem. Logged, never spoken."""
    from domovoi.friend_houses import plugin_mail

    return {"notices": await plugin_mail.notices()}


@app.get("/v1/admin/friend-houses/friends/{friend_id}/apps", dependencies=_FH_READ)
async def admin_friend_houses_apps(friend_id: str) -> dict[str, Any]:
    """The toggle, each plugin with the permission (allowed, whether both
    houses have it, paused and why), and the notices for this friend."""
    from domovoi.friend_houses import plugin_mail

    view = await plugin_mail.apps_view(friend_id)
    if view is None:
        raise HTTPException(status_code=404, detail="No such friend house.")
    return view


@app.put("/v1/admin/friend-houses/friends/{friend_id}/apps", dependencies=_FH_WRITE)
async def admin_friend_houses_set_apps(friend_id: str, body: _FhAppsBody) -> dict[str, Any]:
    """Turn "Apps with this friend" on (with the plugins the admin ticked;
    the friend's house will see which of them this house has) or off (its
    queued and stored app mail is deleted)."""
    from domovoi.friend_houses import plugin_mail

    view = await plugin_mail.set_apps(friend_id, body.on, body.apps, by="admin")
    if view is None:
        raise HTTPException(status_code=404, detail="No such friend house.")
    return view


@app.put("/v1/admin/friend-houses/friends/{friend_id}/apps/{slug}", dependencies=_FH_WRITE)
async def admin_friend_houses_set_app(friend_id: str, slug: str, body: _FhAppBody) -> dict[str, Any]:
    """Allow (or confirm, after a new install) or revoke one plugin with one friend."""
    from domovoi.friend_houses import plugin_mail

    try:
        view = await plugin_mail.set_pair(friend_id, slug, body.allowed, by="admin")
    except ValueError as e:
        raise _fh_error(e) from e
    if view is None:
        raise HTTPException(status_code=404, detail="No such friend house or app.")
    return view


@app.post("/v1/admin/friend-houses/friends/{friend_id}/apps/{slug}/resume", dependencies=_FH_WRITE)
async def admin_friend_houses_resume_app(friend_id: str, slug: str) -> dict[str, Any]:
    """Resume mail from this friend to this plugin after a pause."""
    from domovoi.friend_houses import plugin_mail

    view = await plugin_mail.resume(friend_id, slug) if len(slug) <= 32 else None
    if view is None:
        raise HTTPException(status_code=404, detail="No such friend house or app.")
    return view


class _FhMessageBody(BaseModel):
    friend_id: str
    text: str


class _FhAlertBody(BaseModel):
    alert: str


def _fh_house(house: str) -> bytes:
    try:
        raw = bytes.fromhex(house)
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise HTTPException(status_code=404, detail="No such conversation.")
    return raw


@app.get("/v1/admin/friend-houses/conversations", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_conversations() -> dict[str, Any]:
    """The house inbox: every friend (or former friend) with messages, its
    unread count and how many of ours weren't delivered."""
    from domovoi.friend_houses import messages

    return {"conversations": await messages.conversations(),
            "unread": await messages.unread_total()}


@app.get("/v1/admin/friend-houses/unread", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_unread() -> dict[str, Any]:
    """How many messages in the house inbox are unread, and nothing else:
    for Home's "needs attention" (no names, no text)."""
    from domovoi.friend_houses import messages
    from domovoi.friend_houses import shares as fh_shares

    return {"unread": await messages.unread_total(), "shares": (await fh_shares.unread())["total"]}


@app.get("/v1/admin/friend-houses/conversations/{house}", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_conversation(house: str, before: int | None = None,
                                           limit: int = 50) -> dict[str, Any]:
    from domovoi.friend_houses import messages

    return {"messages": await messages.conversation(_fh_house(house), before=before, limit=limit)}


@app.post("/v1/admin/friend-houses/conversations/{house}/read", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_mark_read(house: str) -> dict[str, Any]:
    from domovoi.friend_houses import messages

    return {"marked": await messages.mark_read(_fh_house(house))}


@app.get("/v1/admin/friend-houses/conversations/{house}/export", dependencies=_FH_READ)
async def admin_friend_houses_export(house: str) -> dict[str, Any]:
    """Every message with one house, each with its signed envelope (proof of
    what was said; checkable against the sender's public house key)."""
    from domovoi.friend_houses import messages

    return await messages.export(_fh_house(house))


@app.delete("/v1/admin/friend-houses/conversations/{house}", dependencies=_FH_WRITE)
async def admin_friend_houses_delete_conversation(house: str) -> dict[str, Any]:
    from domovoi.friend_houses import messages

    return {"deleted": await messages.delete_conversation(_fh_house(house))}


@app.post("/v1/admin/friend-houses/messages", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_send(body: _FhMessageBody) -> dict[str, Any]:
    from domovoi.friend_houses import messages

    try:
        return await messages.send(body.friend_id, body.text)
    except messages.MessageError as e:
        raise _fh_error(e) from e


@app.put("/v1/admin/friend-houses/friends/{friend_id}/alert", dependencies=_FH_WRITE)
async def admin_friend_houses_alert(friend_id: str, body: _FhAlertBody) -> dict[str, Any]:
    """What a new message from this friend does: ``inbox`` (the default),
    ``sender`` (the rooms hear who it's from) or ``read`` (and the message)."""
    from domovoi.friend_houses import messages

    try:
        if not await messages.set_alert(friend_id, body.alert):
            raise HTTPException(status_code=404, detail="No such friend house.")
    except messages.MessageError as e:
        raise _fh_error(e) from e
    return {"alert": body.alert}


class _FhShareBody(BaseModel):
    list_id: int
    friend_id: str


class _FhAcceptListBody(BaseModel):
    name: str | None = None


@app.get("/v1/admin/friend-houses/shared-lists", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_shared_lists() -> dict[str, Any]:
    """Lists shared with friend houses: ours they have, theirs we have, and
    theirs waiting here (``state`` invited)."""
    from domovoi.friend_houses import shared_lists

    return {"shared_lists": await shared_lists.overview()}


@app.post("/v1/admin/friend-houses/shared-lists", dependencies=_FH_WRITE)
async def admin_friend_houses_share_list(body: _FhShareBody) -> dict[str, Any]:
    from domovoi.friend_houses import shared_lists

    try:
        return await shared_lists.share(body.list_id, body.friend_id)
    except shared_lists.SharedListError as e:
        raise _fh_error(e) from e


@app.post("/v1/admin/friend-houses/shared-lists/{space}/accept", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_accept_list(space: str, body: _FhAcceptListBody) -> dict[str, Any]:
    from domovoi.friend_houses import shared_lists

    try:
        return await shared_lists.accept(space, name=body.name)
    except shared_lists.SharedListError as e:
        raise _fh_error(e) from e


@app.post("/v1/admin/friend-houses/shared-lists/{space}/decline", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_decline_list(space: str) -> dict[str, Any]:
    from domovoi.friend_houses import shared_lists

    if not await shared_lists.decline(space):
        raise HTTPException(status_code=404, detail="That shared list isn't waiting any more.")
    return {"declined": True}


@app.delete("/v1/admin/friend-houses/shared-lists/{space}", dependencies=_FH_HOUSEHOLD)
async def admin_friend_houses_leave_list(space: str) -> dict[str, Any]:
    """Stop sharing. Both houses keep their copy as an ordinary list."""
    from domovoi.friend_houses import shared_lists

    if not await shared_lists.leave(space):
        raise HTTPException(status_code=404, detail="No such shared list.")
    return {"stopped": True}


class _FhBlockBody(BaseModel):
    keep_messages: bool = True
    new_address: bool = True
    # The house's key (hex), so a block still lands when its row just went.
    house: str | None = None


@app.post("/v1/admin/friend-houses/friends/{friend_id}/block", dependencies=_FH_WRITE)
async def admin_friend_houses_block(friend_id: str, body: _FhBlockBody) -> dict[str, Any]:
    """Block a friend house: it is removed and refused for good, and (by
    default) this house moves to a new address its remaining friends are
    told about. The conversation is kept unless ``keep_messages`` is false."""
    from domovoi.friend_houses import blocking

    try:
        house = bytes.fromhex(body.house) if body.house else None
    except ValueError:
        house = None
    try:
        return await blocking.block(friend_id, keep_messages=body.keep_messages,
                                    new_address=body.new_address, house=house)
    except blocking.BlockError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@app.get("/v1/admin/friend-houses/blocked", dependencies=_FH_READ)
async def admin_friend_houses_blocked() -> dict[str, Any]:
    from domovoi.friend_houses import blocking

    return {"blocked": await blocking.blocked()}


@app.delete("/v1/admin/friend-houses/blocked/{house}", dependencies=_FH_WRITE)
async def admin_friend_houses_unblock(house: str) -> dict[str, Any]:
    """Unblock a house. It isn't a friend again: it can ask with a new
    friend file, and an admin can accept."""
    from domovoi.friend_houses import blocking

    if not await blocking.unblock(house):
        raise HTTPException(status_code=404, detail="That house isn't blocked.")
    return {"unblocked": True}


@app.get(
    "/v1/admin/device-token",
    # Security-tier READ: the household token is a credential. Bearer-only
    # (the dashboard cookie reaches every port of the host); 501 before setup.
    dependencies=[Depends(require_admin_security_read)],
)
async def admin_get_device_token() -> dict[str, Any]:
    """The household device token (device tier, ``X-Device-Token``) for
    the dashboard's settings page and for enrolling a new phone. Minted
    at first boot; this read never mints a second one."""
    async with session_scope() as s:
        token = await admin_auth_mod.ensure_device_token_row(s)
    return {"token": token, "header": admin_auth_mod.DEVICE_TOKEN_HEADER}


class _AdminDeviceTokenBody(BaseModel):
    # A PLAIN str, deliberately: a pydantic constraint (min_length, a
    # pattern) reports the rejected value back as `input` in FastAPI's 422
    # body, and a near-miss household token must never travel back out.
    # Every check lives in admin_auth.validate_custom_device_token, which
    # raises a message written for the person at the dialog.
    token: str


@app.post(
    "/v1/admin/device-token",
    # Same tier as rotate: setting a token IS a rotation. Bearer-only,
    # 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def admin_set_device_token(body: _AdminDeviceTokenBody) -> dict[str, Any]:
    """Replace the household device token with one an admin chose.

    At least 12 characters of printable ASCII, stored verbatim (outer
    whitespace trimmed and nothing else). Every other phone and browser in
    the household must be given the new one, exactly as after a rotate, and
    ``~/.domovoi/device-token.txt`` is rewritten."""
    try:
        async with session_scope() as s:
            token = await admin_auth_mod.set_device_token(s, body.token)
    except admin_auth_mod.DeviceTokenRejected as e:
        # The message, never the value.
        raise HTTPException(status_code=400, detail=str(e))
    admin_auth_mod.write_device_token_file(token)
    from domovoi import calendar_feeds

    await calendar_feeds.after_device_token_change(session_scope)
    # A new household token cuts off chat from away (domovoi/away/store.py).
    from domovoi.friend_houses import service as _fh_service

    _fh_service.schedule_reconcile()
    log.info("device token set by an admin")
    return {"token": token, "header": admin_auth_mod.DEVICE_TOKEN_HEADER, "rotated": True}


@app.post(
    "/v1/admin/device-token/rotate",
    # Security tier: every household client has to be re-enrolled after
    # this. Bearer-only, 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def admin_rotate_device_token() -> dict[str, Any]:
    """Replace the household device token. The previous token is refused
    from this moment on and ``~/.domovoi/device-token.txt`` is rewritten
    with the new one."""
    async with session_scope() as s:
        token = await admin_auth_mod.rotate_device_token(s)
    admin_auth_mod.write_device_token_file(token)
    from domovoi import calendar_feeds

    await calendar_feeds.after_device_token_change(session_scope)
    # A new household token cuts off chat from away (domovoi/away/store.py).
    from domovoi.friend_houses import service as _fh_service

    _fh_service.schedule_reconcile()
    log.info("device token rotated by an admin")
    return {"token": token, "header": admin_auth_mod.DEVICE_TOKEN_HEADER, "rotated": True}


@app.post(
    "/v1/admin/chat-tool",
    # Callback tier: the caller must present this boot's chat-callback
    # secret, which only the proxy-tool source this core generated
    # carries. Letta's sandbox holds no admin session, so neither the
    # admin nor the device tier fits.
    dependencies=[Depends(require_chat_callback)],
)
async def admin_chat_tool(body: _AdminChatToolBody) -> dict[str, str]:
    """Execute a chat-mode tool call on behalf of the Letta agent (#8).

    Letta tools run in Letta's OWN container sandbox and can't reach this
    domovoi's handlers/DB/MPD directly, so the generated proxy tool POSTs
    ``{tool, args}`` here instead. ``dispatch_tool`` gates to ``chat_exposed``
    handlers and degrades to a short apology on error, so this never 500s the
    agent's tool round-trip.

    The request must carry ``X-Chat-Callback`` with this boot's secret
    (``admin_auth.chat_callback_secret``); the generated tool source is
    written with it. A core restart mints a new one, so the tools have to
    be regenerated — ``POST /v1/admin/chat/resync`` does that.
    """
    from domovoi.letta_tools import dispatch_tool

    # The tool works for the chat-mode turn that called it back: its model
    # calls don't wait for voice (that turn), voice_first.py.
    with voice_activity.exempt():
        text = await dispatch_tool(body.tool, body.args or {}, app=app)
    return {"text": text}


@app.post(
    "/v1/admin/chat/resync",
    # §7.3 gated list: the Letta resync trigger regenerates + uploads
    # proxy-tool source to the chat agent — admin-tier, Bearer-only.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_chat_resync() -> dict[str, Any]:
    """Rebuild the chat tool surface and re-attach it to every agent
    (design §4.4). The install/enable/disable pipeline runs this
    automatically; this endpoint is the manual trigger for the settings
    page's "resync chat tools" button."""
    from domovoi.plugins_runtime.letta_resync import resync_tools

    try:
        return await resync_tools()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"resync failed: {e}") from e


@app.post(
    "/v1/admin/wake/record/start",
    # Security tier: opens the room's mic for a long capture run that adds
    # clips to the word, so no pre-setup grace (501 until an admin exists,
    # as for a drop-in). The dashboard hop wears the same gate.
    dependencies=[Depends(require_admin_security)],
)
async def admin_wake_record_start(
    body: _AdminWakeRecordStartBody,
) -> dict[str, Any]:
    """Tell a connected satellite to record positive clips for ``wake_word_id``.
    The Pi suspends its normal wake loop and captures ``wake_word_clip_seconds``
    of audio per clip, framed so the server saves each one to the training set
    and bumps the clip count. A take APPENDS: the word's earlier clips, from
    any room, stay, and a trained ('ready') word keeps its model in use while
    it gathers more. 404 when the room isn't connected or the wake word
    doesn't exist; 409 while the word trains, while it is already recording
    (in this room or another), or while this room records another word; 502
    on a send failure."""
    from domovoi.db.repositories import WakeWordsRepository

    target = _live_device(body.room_id)
    if target is None:
        raise HTTPException(
            status_code=404, detail=f"room {body.room_id!r} not connected"
        )
    # Before anything is touched: a device that never declared clip
    # recording would record nothing.
    _require_declared(target, "wake_clips", "wake-word clip recording")
    # A mic-disabled satellite (mic-less video build) has no capture stack —
    # it would just ignore the recording frames. Refuse up front.
    if app.state.satellite_mic_enabled.get(body.room_id) is False:
        raise HTTPException(
            status_code=400,
            detail=f"room {body.room_id!r} has voice input disabled (no microphone)",
        )
    # The open mic is single-tenant: a room mid drop-in can't also record (the
    # Pi's mic thread runs one sub-mode at a time), and the Pi would silently
    # defer the recording until the call ends. Refuse up front.
    if body.room_id in (app.state.active_dropins or {}):
        raise HTTPException(
            status_code=409, detail=f"room {body.room_id!r} is in a drop-in call"
        )
    from datetime import timezone as _tz

    from domovoi import wake_clip_quality as _wq

    # One take at a time per word, and per room: the check and the arming
    # happen under one lock so two rooms pressing Record together can't
    # both pass the check.
    async with _WAKE_RECORD_LOCK:
        async with session_scope() as s:
            repo = WakeWordsRepository(s)
            row = await repo.get(body.wake_word_id)
            if row is None:
                raise HTTPException(
                    status_code=404, detail=f"wake word {body.wake_word_id} not found"
                )
            label = f"“{row['name']}”"
            # Training stages and reads this word's clips: no new ones now.
            if row["status"] == "training":
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{label} is training. Record more clips when it "
                        "finishes, or stop the training first."
                    ),
                )
            # A word added from a file is used as it is: no clips, no
            # training over it.
            from domovoi import wake_model_card as _wmc

            if _wmc.imported(row["slug"]) is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{label} was added from a file, so it takes no recordings. "
                        "Create a new wake word to record your own."
                    ),
                )
            # A synthetic-voices-only word never trains on recordings, so
            # nobody's voice is captured for it.
            if row.get("synthetic_only"):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{label} trains on synthetic voices only, so it takes no "
                        "recordings. Record clips on a wake word that uses them."
                    ),
                )
            for other_room, sess in list(app.state.active_sessions.items()):
                rec = getattr(sess, "wake_recording", None)
                if rec is not None and rec.wake_word_id == body.wake_word_id:
                    where = "this room" if other_room == body.room_id else other_room
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"{label} is already recording in {where}. "
                            f"Stop that take first."
                        ),
                    )
            busy = getattr(target, "wake_recording", None)
            if busy is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{body.room_id} is already recording another wake word "
                        f"({busy.slug}). Stop that take first."
                    ),
                )
            # Takes APPEND (owner, 2026-11): the clips already recorded, from
            # any room and any earlier take, stay; this take's clips are
            # numbered after them (StreamSession._save_wake_clip). The count
            # starts from the files on disk so the two stay in step.
            clip_dir = Path(settings.wake_clips_dir) / row["slug"]
            on_disk = len(await asyncio.to_thread(_wq.iter_raw_clips, clip_dir))
            if await repo.prepare_for_recording(body.wake_word_id, on_disk) is None:
                raise HTTPException(
                    status_code=409,
                    detail=f"{label} is training. Record more clips when it finishes.",
                )
            await s.execute(
                text("SELECT pg_notify('wake_words_changed', :p)"),
                {"p": str(body.wake_word_id)},
            )

        # How many clips this take captures before the Pi self-terminates. An
        # explicit wake_word_record_target_clips wins (set it if you want a
        # specific auto-stop point); otherwise the take runs until the user
        # clicks Stop, with a giant safety cap so a forgotten/abandoned session
        # can't record forever. 30-ish was too small — a hard mic like the
        # XVF3800 wants hundreds of real clips.
        target_count = settings.wake_word_record_target_clips or 15000
        try:
            await target.start_wake_recording(
                wake_word_id=body.wake_word_id,
                slug=row["slug"],
                clip_seconds=settings.wake_word_clip_seconds,
                target_count=target_count,
                take_started_at=datetime.now(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
        except Exception as e:
            log.warning("admin wake record start to room=%s failed: %s", body.room_id, e)
            raise HTTPException(
                status_code=502, detail=f"couldn't reach the room device: {e}"
            ) from e
    return {
        "recording": True,
        "room_id": body.room_id,
        "wake_word_id": body.wake_word_id,
        "target_count": target_count,
    }


@app.post(
    "/v1/admin/wake/record/stop",
    # Admin tier, paired with record/start above.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_wake_record_stop(
    body: _AdminWakeRecordStopBody,
) -> dict[str, Any]:
    """Stop an in-progress wake-word recording on ``room_id`` and let the Pi
    resume its normal wake loop. 404 when the room isn't connected; 502 on a
    send failure."""
    targets: dict[str, Any] = {}
    if body.wake_word_id is not None:
        for rid, sess in list(app.state.active_sessions.items()):
            rec = getattr(sess, "wake_recording", None)
            if rec is not None and rec.wake_word_id == body.wake_word_id:
                targets[rid] = sess
    if not targets:
        target = _live_device(body.room_id)
        if target is None:
            raise HTTPException(
                status_code=404, detail=f"room {body.room_id!r} not connected"
            )
        targets[body.room_id] = target
    for rid, target in targets.items():
        try:
            await target.stop_wake_recording()
        except Exception as e:
            log.warning("admin wake record stop to room=%s failed: %s", rid, e)
            raise HTTPException(
                status_code=502, detail=f"couldn't reach the room device: {e}"
            ) from e
    stopped = sorted(targets)
    return {"recording": False, "room_id": stopped[0], "rooms": stopped}


@app.post(
    "/v1/admin/wake/push",
    # Admin tier: the Pi syncs a model and self-restarts to load it.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_wake_push(body: _AdminWakePushBody) -> dict[str, Any]:
    """Push a trained wake model to a connected satellite. The wake word must
    be ``ready`` with a ``model_ref`` (a trained ``<slug>.onnx`` exists). The
    Pi writes the slug to its wake sidecar, syncs the model from
    /v1/wake-models, then self-restarts to load it. 404 when the room isn't
    connected or the wake word doesn't exist; 409 when it isn't trained yet;
    502 on a send failure."""
    from domovoi.db.repositories import WakeWordsRepository

    target = _live_device(body.room_id)
    if target is None:
        raise HTTPException(
            status_code=404, detail=f"room {body.room_id!r} not connected"
        )
    _require_declared(target, "wake_models", "a wake-word model")
    async with session_scope() as s:
        row = await WakeWordsRepository(s).get(body.wake_word_id)
    if row is None:
        raise HTTPException(
            status_code=404, detail=f"wake word {body.wake_word_id} not found"
        )
    if row["status"] != "ready" or not row["model_ref"]:
        raise HTTPException(
            status_code=409,
            detail=f"wake word {body.wake_word_id} is not trained (status={row['status']!r})",
        )

    # The word becomes the room's main word; extra words an admin added
    # stay after it (1.4.0, domovoi/wake_default.py).
    from domovoi import wake_default

    slugs, words = await _room_words_with_main(body.room_id, row["slug"])
    try:
        # set_wake_word already triggers a model sync + restart on the Pi;
        # sending wake_models_changed too would just race a second concurrent
        # sync against the restart, so we don't. Carry the per-word threshold:
        # the satellite writes it into its [wake] threshold, the room's Wake
        # sensitivity setting, so its Settings tab shows the value in use.
        await target.request_set_wake_word(
            slug=row["slug"], threshold=row.get("threshold"), words=words
        )
    except Exception as e:
        log.warning("admin wake push to room=%s failed: %s", body.room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e
    # The room's own choice now: the household default never applies to it.
    async with session_scope() as s:
        await wake_default.mark_chosen(s, body.room_id, row["slug"], slugs)
    return {
        "pushed": True,
        "room_id": body.room_id,
        "wake_word_id": body.wake_word_id,
        "slug": row["slug"],
    }


# ─── The household's default wake word (domovoi/wake_default.py) ──────────

class _AdminWakeDefaultBody(BaseModel):
    slug: str


class _AdminWakeUseBody(BaseModel):
    room_id: str
    slug: str


def _wake_room_words() -> dict[str, str]:
    return dict(getattr(app.state, "satellite_wake_word", None) or {})


def _wake_room_lists() -> dict[str, list[str]]:
    return dict(getattr(app.state, "satellite_wake_words", None) or {})


async def _room_words_with_main(room_id: str, slug: str) -> tuple[list[str], list[dict] | None]:
    """A room's words after ``slug`` is pushed the old way (one word): it
    becomes the main word, the extras stay. ``(slugs, words)``: ``words``
    is the push's list with thresholds, None when the room has one word
    (or an extra can't be given now: then only the main word goes)."""
    from domovoi import wake_default

    async with session_scope() as s:
        row = await wake_default.room_state(s, room_id)
        slugs = wake_default.with_main_word((row or {}).get("slugs"), slug)
        if len(slugs) == 1:
            return slugs, None
        try:
            return slugs, await wake_default.word_payload(s, slugs)
        except ValueError as e:
            log.info("wake push to %s: only the main word goes (%s)", room_id, e)
            return [slug], None


class _AdminWakeRoomBody(BaseModel):
    room_id: str = Field(..., max_length=64)
    # CORE-47: bounded here, before anything walks the list (the dashboard's
    # own body says the same, wake_words.py). wake_default.MAX_ROOM_WORDS.
    slugs: list[str] = Field(..., min_length=1, max_length=5)


@app.put("/v1/admin/wake/room", dependencies=[Depends(require_admin_mutation)])
async def admin_wake_room(body: _AdminWakeRoomBody) -> dict[str, Any]:
    """Set a connected room's wake words (1.4.0): 1 to 5, main word first,
    each a built-in, published or trained word that is here. The room's
    device is sent no more than it said it can run: 409 when the list is
    longer (the dashboard doesn't offer it). The device keeps the list,
    syncs the models and restarts to load them. The room's own choice from
    then on. 404 when the room isn't connected; 409 when a word can't be
    given; 502 on a send failure."""
    from domovoi import wake_default

    try:
        slugs = wake_default.check_word_list(body.slugs)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    target = _live_device(body.room_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"room {body.room_id!r} not connected")
    _require_declared(target, "wake_models", "a wake-word model")
    declared = getattr(target, "wake_max", None)
    limit = wake_default.device_limit(declared)
    if len(slugs) > limit:
        raise HTTPException(status_code=409, detail=(
            f"{body.room_id}'s device can run {limit} wake word{'s' if limit != 1 else ''}"
            + ("" if declared else ": its software is older than several words per room, "
               "and upgrading it lets it run more")))
    for slug in slugs:
        if slug in wake_default.PUBLISHED and not wake_default.published_ready(slug):
            await wake_default.ensure_published(slug, force=True)
    try:
        async with session_scope() as s:
            words = await wake_default.word_payload(s, slugs)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    try:
        await target.request_set_wake_word(
            slug=slugs[0], threshold=words[0]["threshold"],
            words=words if len(words) > 1 else None)
    except Exception as e:
        log.warning("admin wake room words to room=%s failed: %s", body.room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e
    async with session_scope() as s:
        await wake_default.mark_chosen(s, body.room_id, slugs[0], slugs)
    log.info("wake words: room %s now wakes on %s", body.room_id, ", ".join(slugs))
    return {"pushed": True, "room_id": body.room_id, "slugs": slugs, "limit": limit}


@app.get("/v1/admin/wake/default", dependencies=[Depends(require_admin_read)])
async def admin_wake_default_status() -> dict[str, Any]:
    """The word new rooms are given, the words it can be, rooms waiting for
    it, and a sentence when rooms can't be given it (or can't wake at all)."""
    from domovoi import wake_default

    async with session_scope() as s:
        return await wake_default.status(s, _wake_room_words())


@app.put("/v1/admin/wake/default", dependencies=[Depends(require_admin_mutation)])
async def admin_wake_default_set(body: _AdminWakeDefaultBody) -> dict[str, Any]:
    """Set the word NEW rooms are given. Rooms that already have a word keep
    it; rooms still waiting for the old default are given the new one."""
    from domovoi import wake_default

    try:
        async with session_scope() as s:
            word = await wake_default.set_household_default(s, body.slug.strip())
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if word["kind"] == "published" and not word["available"]:
        await wake_default.ensure_published(word["slug"], force=True)
    await wake_default.give_pending(app.state.active_sessions)
    async with session_scope() as s:
        return await wake_default.status(s, _wake_room_words())


@app.post("/v1/admin/wake/default/download", dependencies=[Depends(require_admin_mutation)])
async def admin_wake_default_download() -> dict[str, Any]:
    """Download the household's published wake word now (refused under
    internet access "never", with the reason), then give it to the rooms
    waiting for it."""
    from domovoi import wake_default

    async with session_scope() as s:
        slug = await wake_default.household_default(s)
    if slug not in wake_default.PUBLISHED:
        raise HTTPException(status_code=409, detail="the household word isn't one to download")
    ok, msg = await wake_default.ensure_published(slug, force=True)
    if ok:
        await wake_default.give_pending(app.state.active_sessions)
    async with session_scope() as s:
        out = await wake_default.status(s, _wake_room_words())
    out["download"] = {"ok": ok, "message": msg}
    return out


@app.post("/v1/admin/wake/use", dependencies=[Depends(require_admin_mutation)])
async def admin_wake_use(body: _AdminWakeUseBody) -> dict[str, Any]:
    """Give a connected room a built-in or published word ("Hey Jarvis",
    "Domovoi"); a trained word goes through /v1/admin/wake/push. The room's
    own choice from then on."""
    from domovoi import wake_default

    slug = body.slug.strip()
    if slug not in wake_default.BUILTIN_WORDS and slug not in wake_default.PUBLISHED:
        raise HTTPException(status_code=404, detail=f"no built-in or published word {slug!r}")
    target = _live_device(body.room_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"room {body.room_id!r} not connected")
    _require_declared(target, "wake_models", "a wake-word model")
    async with session_scope() as s:
        word = await wake_default.describe(s, slug)
    if not word["available"] and word["kind"] == "published":
        ok, _ = await wake_default.ensure_published(slug, force=True)
        word["available"] = ok
    if not word["available"]:
        raise HTTPException(status_code=409, detail=f"{word['name']}: {word['reason']}")
    slugs, words = await _room_words_with_main(body.room_id, slug)
    try:
        await target.request_set_wake_word(slug=slug, threshold=None, words=words)
    except Exception as e:
        log.warning("admin wake use to room=%s failed: %s", body.room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e
    async with session_scope() as s:
        await wake_default.mark_chosen(s, body.room_id, slug, slugs)
    return {"pushed": True, "room_id": body.room_id, "slug": slug}


# ─── The wake-word test (domovoi/wake_test.py) ───────────────────────────


async def _wake_test_row(wake_word_id: int) -> dict:
    from domovoi.db.repositories import WakeWordsRepository

    async with session_scope() as s:
        row = await WakeWordsRepository(s).get(wake_word_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"wake word {wake_word_id} not found")
    return row


def _a_room_can_record() -> bool:
    """A connected device records wake-word clips right now."""
    mics = getattr(app.state, "satellite_mic_enabled", None) or {}
    return any(
        satellite_abilities.session_abilities(sess).allows("wake_clips")
        and mics.get(getattr(sess, "room_id", None)) is not False
        for sess in _live_devices())


async def _wake_test_facts(row: dict) -> dict[str, Any]:
    """What decides which of the page's test states a word is in."""
    from domovoi import egress, wake_clip_quality, wake_model_card, wake_test, wake_trainer_setup
    from domovoi.workers import wake_word_trainer as wwt

    # Before the record is read: a test that ends in between then reads as
    # still going, never as one that didn't finish.
    pending = wwt.test_pending(int(row["id"]))

    def read() -> dict[str, Any]:
        slug = row["slug"]
        report, run_state = wake_model_card.read_test(slug)
        added = wake_model_card.imported(slug)
        unreadable = False
        if added is not None:
            # A word from a file has only what its card claims.
            report, unreadable = wake_test.parse_card(added["card"], added["model_sha256"])
        cmd = (settings.wake_word_train_command or "").strip()
        trainer_on = wake_trainer_setup.enabled()
        # A hand-written command trains, but only the repo's wrapper tests.
        own_command = bool(cmd) and wake_trainer_setup.wrapper_stop_argv(cmd) is None
        image = wake_trainer_setup.image_test_state() if trainer_on else None
        selected = 0
        if report is not None and not row.get("synthetic_only"):
            clips = Path(settings.wake_clips_dir) / slug
            if clips.is_dir():
                selected = wake_clip_quality.selected_count(clips)
        return {
            "report": report,
            "run_state": run_state,
            "has_model": wake_model_card.model_sha256(slug) is not None,
            "imported": added is not None,
            "unreadable": unreadable,
            "supported": wake_trainer_setup.unsupported_reason() is None and not own_command,
            "trainer_on": trainer_on,
            "image": image,
            "updating": image not in (None, "yes")
            and wake_trainer_setup.background_rebuild_running(),
            "selected": selected,
            "speech_state": wake_model_card.read_test_speech(slug),
            "data_refreshed": report is not None
            and wake_trainer_setup.data_fetched_since(report["tested_at"]),
            # A trainer that already records what it holds back, and still
            # held no voices back, would do the same again.
            "retrain_holds_out": image == "yes" and not wake_model_card.trained_with_split(slug),
        }

    facts = await asyncio.to_thread(read)
    facts["refusals"] = []
    if facts["report"] is None and not facts["trainer_on"] and facts["supported"]:
        facts["refusals"] = list((await wake_trainer_setup.requirements()).get("refusals") or [])
    facts["setting_up"] = wake_trainer_setup.job_running()
    facts["internet_off"] = egress.internet_turned_off()
    facts["pending"] = pending
    facts["status"] = row["status"]
    return facts


async def _wake_test_view(row: dict, sensitivity: float | None = None,
                          all_voices: bool = False) -> dict[str, Any]:
    import importlib.util

    from domovoi import wake_test

    facts = await _wake_test_facts(row)
    view = wake_test.page_view(
        **facts,
        threshold=float(row["threshold"]),
        sensitivity=sensitivity,
        synthetic_only=bool(row.get("synthetic_only")),
        # "Train again" is greyed under internet "No".
        can_train=facts["supported"] and facts["trainer_on"] and not facts["internet_off"],
        can_record=_a_room_can_record(),
        min_clips=int(settings.wake_word_min_clips),
        # "Score clips" needs the recordings and openWakeWord on this server.
        has_score=not row.get("synthetic_only") and int(row.get("clip_count") or 0) > 0
        and importlib.util.find_spec("openwakeword") is not None,
    )
    if view["result"] is not None:
        from domovoi import wake_model_card

        said = None if facts["imported"] else await asyncio.to_thread(
            wake_model_card.spoken_as, row["slug"])
        if said and said["phrase"] != row["phrase"]:
            view["result"]["notes"].append(wake_test.spelling_note(said))
        if all_voices:
            samples = await asyncio.to_thread(wake_model_card.read_test_samples, row["slug"])
            view["all_voices"] = wake_test.voices_view(
                facts["report"], samples, float(row["threshold"]))
    return view


@app.get("/v1/admin/wake/test/{wake_word_id}", dependencies=[Depends(require_admin_read)])
async def admin_wake_test(
    wake_word_id: int, sensitivity: float | None = Query(None, ge=0.0, le=1.0),
    all_voices: bool = Query(False),
) -> dict[str, Any]:
    """A word's test: the state, the words that go with it, and the figures
    at its wake sensitivity (and at ``sensitivity``, when asked)."""
    return await _wake_test_view(await _wake_test_row(wake_word_id), sensitivity, all_voices)


@app.post("/v1/admin/wake/test/{wake_word_id}", dependencies=[Depends(require_admin_mutation)])
async def admin_wake_test_start(wake_word_id: int) -> dict[str, Any]:
    """"Test this word": queue it for the trainer worker. 404 no such word,
    409 when it can't be tested here and now."""
    from domovoi import wake_model_card, wake_test
    from domovoi.workers import wake_word_trainer as wwt

    row = await _wake_test_row(wake_word_id)
    facts = await _wake_test_facts(row)
    if facts["pending"]:
        return await _wake_test_view(row)
    if row["status"] != "ready":
        why = "This word isn't ready yet."
    elif facts["imported"]:
        why = "A word added from a file can't be tested here."
    elif not facts["supported"]:
        why = "This server can't test wake words."
    else:
        why = wake_test.why_not_testable(**{k: facts[k] for k in (
            "trainer_on", "refusals", "setting_up", "updating", "image", "internet_off",
            "has_model")})
    if why:
        raise HTTPException(status_code=409, detail=why)
    digest = await asyncio.to_thread(wake_model_card.model_sha256, row["slug"])
    if digest is None:
        raise HTTPException(status_code=409, detail=wake_test.NO_MODEL)
    # Kept, so a restart before it ran reads "didn't finish".
    await asyncio.to_thread(wake_model_card.record_test_run, row["slug"], "waiting", digest)
    wwt.request_test(wake_word_id)
    async with session_scope() as s:
        await s.execute(text("SELECT pg_notify('wake_words_changed', :p)"),
                        {"p": str(wake_word_id)})
    return await _wake_test_view(row)


@app.post("/v1/admin/wake/test/{wake_word_id}/stop",
          dependencies=[Depends(require_admin_mutation)])
async def admin_wake_test_stop(wake_word_id: int) -> dict[str, Any]:
    """Stop a word's test, running or waiting. The word isn't touched."""
    from domovoi import wake_model_card
    from domovoi.workers import wake_word_trainer as wwt

    row = await _wake_test_row(wake_word_id)
    waiting = wwt.test_pending(wake_word_id) == "waiting"
    if not wwt.request_stop_test(wake_word_id):
        raise HTTPException(status_code=409, detail="This word isn't being tested.")
    if waiting:
        digest = await asyncio.to_thread(wake_model_card.model_sha256, row["slug"])
        if digest is not None:
            await asyncio.to_thread(wake_model_card.record_test_run, row["slug"], "stopped",
                                    digest)
        async with session_scope() as s:
            await s.execute(text("SELECT pg_notify('wake_words_changed', :p)"),
                            {"p": str(wake_word_id)})
    return await _wake_test_view(row)


# ─── "Tune Domovoi to your household" (domovoi/wake_tuning.py) ───────────
# A household copy of the published Domovoi word, trained with the house's
# own recordings, used only in this house. Same tier as the trainer's own
# create/train routes (admin mutation; reading it is an admin read).


@app.get("/v1/admin/wake/tuning", dependencies=[Depends(require_admin_read)])
async def admin_wake_tuning_status() -> dict[str, Any]:
    """Whether the household can tune Domovoi, its copy's state, and which
    rooms wake on the standard word and on the copy."""
    from domovoi import wake_tuning

    async with session_scope() as s:
        return await wake_tuning.status(s, _wake_room_words(), _wake_room_lists())


@app.post("/v1/admin/wake/tuning", dependencies=[Depends(require_admin_mutation)])
async def admin_wake_tuning_start() -> dict[str, Any]:
    """Start tuning: the copy's word is made (ready for clips: record
    everyone saying "Domovoi", then Train). Rooms keep the standard word
    until the copy is trained. 409 with the reason when it can't start."""
    from domovoi import wake_tuning

    async with session_scope() as s:
        st = await wake_tuning.status(s, _wake_room_words(), _wake_room_lists())
        if not st["can_start"] and st["wake_word_id"] is None:
            raise HTTPException(status_code=409, detail=st["reason"])
        try:
            await wake_tuning.start(s, st["base"])
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        await s.execute(text("SELECT pg_notify('wake_words_changed', 'tuning')"))
    moved = await wake_tuning.apply(app.state.active_sessions, _wake_room_words(), _wake_room_lists())
    async with session_scope() as s:
        out = await wake_tuning.status(s, _wake_room_words(), _wake_room_lists())
    out["moved"] = moved
    return out


async def _wake_tuning_use(use: bool) -> dict[str, Any]:
    from domovoi import wake_tuning

    async with session_scope() as s:
        if await wake_tuning.set_use(s, use) is None:
            raise HTTPException(status_code=409,
                                detail="Domovoi hasn't been tuned to this household")
        await s.execute(text("SELECT pg_notify('wake_words_changed', 'tuning')"))
    moved = await wake_tuning.apply(app.state.active_sessions, _wake_room_words(), _wake_room_lists())
    async with session_scope() as s:
        out = await wake_tuning.status(s, _wake_room_words(), _wake_room_lists())
    out["moved"] = moved
    return out


@app.post("/v1/admin/wake/tuning/undo", dependencies=[Depends(require_admin_mutation)])
async def admin_wake_tuning_undo() -> dict[str, Any]:
    """"Go back to the standard Domovoi word": every room on the copy is
    given the published word again (an offline room on its next hello), and
    the household default goes back with them. The copy and its clips stay."""
    return await _wake_tuning_use(False)


@app.post("/v1/admin/wake/tuning/use", dependencies=[Depends(require_admin_mutation)])
async def admin_wake_tuning_use() -> dict[str, Any]:
    """Use the tuned copy again (after an undo): rooms on the standard word
    move to it, once it is trained."""
    return await _wake_tuning_use(True)


@app.post(
    "/v1/admin/wake/score",
    # Admin tier: reads the recorded clips and rewrites their
    # sidecars. Same tier as the rest of the wake surface.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_wake_score(body: _AdminWakeScoreBody) -> dict[str, Any]:
    """Offline-score a wake word's recorded clips against its trained model —
    the decisive real-vs-harness check. Feeds each clip (raw AND auto-trimmed)
    through openWakeWord as a stream of 1280-sample frames and takes the
    max-over-clip, plus a silence baseline. Runs on the core (it owns
    openWakeWord + the model files), off the event loop. The per-clip raw score
    is persisted into the clip's sidecar so the dashboard can show it.

    404 when the wake word doesn't exist, 409 when it has no trained model yet,
    501 when openWakeWord isn't installed (onnx inference is available on
    Windows, but the package is an optional extra)."""
    from pathlib import Path as _Path

    from domovoi import wake_clip_quality as _wq
    from domovoi import wake_eval as _we
    from domovoi.db.repositories import WakeWordsRepository

    async with session_scope() as s:
        row = await WakeWordsRepository(s).get(body.wake_word_id)
    if row is None:
        raise HTTPException(
            status_code=404, detail=f"wake word {body.wake_word_id} not found"
        )
    if row["status"] != "ready" or not row["model_ref"]:
        raise HTTPException(
            status_code=409,
            detail=(
                f"wake word {body.wake_word_id} has no trained model yet "
                f"(status={row['status']!r})"
            ),
        )

    slug = row["slug"]
    # A model from a file is never loaded into the core's own process, and
    # there are no clips to score it on.
    from domovoi import wake_model_card as _wmc

    if _wmc.imported(slug) is not None:
        raise HTTPException(
            status_code=409,
            detail=f"“{row['name']}” was added from a file, so it has no clips to score.",
        )
    threshold = float(row.get("threshold") or _we.DEFAULT_THRESHOLD)
    slug_dir = _Path(settings.wake_clips_dir) / slug

    def _run() -> dict[str, Any]:
        model = _we.load_model(slug, model_ref=row.get("model_ref"))
        clip_scores = _we.score_dir(model, slug_dir)
        for c in clip_scores:
            try:
                _wq.set_score(slug_dir / c["name"], c["raw_score"])
            except Exception:
                pass  # a sidecar hiccup mustn't drop the score result
        silence = _we.silence_score(model)
        summary = _we.summarize(clip_scores, threshold=threshold, silence=silence)
        # Kept for the model card (Download), tied to this model file.
        try:
            from domovoi import wake_model_card

            wake_model_card.record_score(slug, summary)
        except Exception:  # noqa: BLE001 - the card is best effort
            log.warning("admin wake score: could not keep the score for slug=%s", slug)
        return {
            "available": True,
            "slug": slug,
            "threshold": threshold,
            "clips": clip_scores,
            "summary": summary,
        }

    try:
        return await asyncio.to_thread(_run)
    except _we.WakeEvalUnavailable as e:
        raise HTTPException(status_code=501, detail=str(e)) from e


@app.get(
    "/v1/admin/wake/export/{wake_word_id}",
    # An admin READ, so the dashboard's Download works from the cookie as
    # well as the Bearer. The model itself is served to satellites without
    # auth; the card adds what the household trained it on (counts only).
    dependencies=[Depends(require_admin_read)],
)
async def admin_wake_export(wake_word_id: int) -> FastAPIResponse:
    """One trained wake word, packed to share: a zip of ``<slug>.onnx``
    (and ``.onnx.json`` when there is one), ``SHA256SUMS``, ``MODEL_CARD.md``
    and ``LICENSE-NOTICE.md`` (domovoi/wake_model_card.py). 404 when the
    word doesn't exist, 409 when it isn't ready or its model file is gone."""
    from domovoi import wake_model_card
    from domovoi.db.repositories import WakeWordsRepository

    async with session_scope() as s:
        row = await WakeWordsRepository(s).get(wake_word_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"wake word {wake_word_id} not found")
    if row["status"] != "ready" or not row["model_ref"]:
        raise HTTPException(
            status_code=409,
            detail=f"“{row['name']}” has no trained model to download (status {row['status']})",
        )
    try:
        data = await asyncio.to_thread(wake_model_card.build_bundle, row)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(
            status_code=409,
            detail=f"“{row['name']}”'s model file is missing on the server: train it again",
        ) from e
    name = wake_model_card.bundle_name(row["slug"])
    return FastAPIResponse(
        content=data, media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"',
                 "Cache-Control": "no-store"},
    )


# ─── "Add a wake word from a file" (domovoi/wake_import.py) ───────────────
# The body is the zip itself, so nothing reads it before the gate has run.
# Security tier: the file is a model every room loads.


async def _read_wake_zip(request: Request):
    """The posted zip, checked and run once, or the refusal's sentence."""
    from domovoi import wake_import

    data = await request.body()

    def _check():
        bundle = wake_import.read_bundle(data)
        wake_import.probe_model(bundle.model)
        return bundle

    try:
        return await asyncio.to_thread(_check)
    except wake_import.Refused as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


async def _wake_name_problem(repo, name: str, slug: str) -> str | None:
    """Why a word added from a file can't take this name, in one sentence."""
    from domovoi import wake_default, wake_model_card

    if wake_default.is_reserved_slug(slug):
        return (f"“{name}” is already in the list of wake words rooms can use; pick it there, "
                "or pick another name.")
    if await repo.get_by_slug(slug) or await repo.get_by_name(name):
        return f"You already have a wake word called “{name}”; pick another name."
    folder = wake_model_card.models_dir()
    if any((folder / f"{slug}{end}").exists() for end in (".onnx", ".onnx.json", ".import")):
        return f"A model file called “{slug}” is already on this server; pick another name."
    return None


@app.post("/v1/admin/wake/import/check", dependencies=[Depends(require_admin_security)])
async def admin_wake_import_check(request: Request) -> dict[str, Any]:
    """Look inside a wake word zip without adding it. The body is the zip
    Download makes. Returns the model card and licence notice (plain text),
    a suggested name, phrase and wake sensitivity, the model's size and
    SHA-256, and ``name_problem`` when the suggested name can't be used.
    ``422`` with one sentence for a file that isn't a plain wake word, ``413``
    for one too big."""
    from domovoi import wake_import
    from domovoi.db.repositories import WakeWordsRepository
    from domovoi.wake_default import household_slug

    bundle = await _read_wake_zip(request)
    from domovoi import wake_test

    _report, unreadable = await asyncio.to_thread(
        wake_test.parse_card, bundle.card, bundle.sha256)
    phrase = wake_import.suggested_phrase(bundle)
    name = (phrase or bundle.stem.replace("_", " "))[:80].strip().title()
    async with session_scope() as s:
        problem = await _wake_name_problem(WakeWordsRepository(s), name, household_slug(name))
    return {
        "name": name,
        "phrase": phrase,
        "threshold": wake_import.suggested_threshold(bundle),
        "card": bundle.card,
        "notice": bundle.notice,
        "size": len(bundle.model),
        "sha256": bundle.sha256,
        "name_problem": problem,
        # The word is added all the same; only its figures are dropped.
        "test_problem": wake_test.UNREADABLE if unreadable else None,
    }


@app.post(
    "/v1/admin/wake/import",
    status_code=201,
    dependencies=[Depends(require_admin_security)],
)
async def admin_wake_import(
    request: Request,
    name: str = Query(..., max_length=80),
    phrase: str = Query(..., max_length=120),
    threshold: float = Query(0.7, ge=0.3, le=0.95),
) -> dict[str, Any]:
    """Add a wake word from a Download zip (the body), under ``name``. It is
    checked again, then stored with the trained words as ``ready``, so rooms
    take it over the signed wake-model channel like any other. ``409`` for a
    name that is taken or reserved, ``422`` / ``413`` as for ``…/check``."""
    from sqlalchemy.exc import IntegrityError

    import re

    from domovoi import wake_model_card
    from domovoi.db.repositories import WakeWordsRepository
    from domovoi.wake_default import household_slug

    name, phrase = name.strip(), phrase.strip()
    if not name or not name.isprintable():
        raise HTTPException(status_code=422, detail="Give the wake word a name.")
    if len(phrase) > MAX_WAKE_PHRASE_CHARS or not re.match(WAKE_PHRASE_PATTERN, phrase):
        raise HTTPException(
            status_code=422,
            detail="Write what people say using letters, numbers, spaces and , . ' - only.",
        )
    bundle = await _read_wake_zip(request)
    slug = household_slug(name)
    mdir = wake_model_card.models_dir()
    files = [(mdir / f"{slug}.onnx", bundle.model)]
    if bundle.config is not None:
        files.append((mdir / f"{slug}.onnx.json", bundle.config))
    placed: list[Path] = []
    taken = HTTPException(
        status_code=409, detail=f"You already have a wake word called “{name}”; pick another name.",
    )
    try:
        async with session_scope() as s:
            repo = WakeWordsRepository(s)
            problem = await _wake_name_problem(repo, name, slug)
            if problem:
                raise HTTPException(status_code=409, detail=problem)
            new_id = await repo.create(name=name, slug=slug, phrase=phrase, threshold=threshold)
            await repo.mark_ready(new_id, slug)
            mdir.mkdir(parents=True, exist_ok=True)
            for path, blob in files:
                part = path.with_name(path.name + ".part")
                placed.append(part)
                part.write_bytes(blob)
            wake_model_card.write_import(
                slug, model_sha256=bundle.sha256, card=bundle.card, notice=bundle.notice)
            placed.append(mdir / f"{slug}.import")
            # The companion first: the model's presence is what counts.
            for path, _ in reversed(files):
                path.with_name(path.name + ".part").replace(path)
                placed.append(path)
            await s.execute(text("SELECT pg_notify('wake_words_changed', 'import')"))
    except IntegrityError as e:
        _unlink_all(placed)
        raise taken from e
    except OSError as e:
        _unlink_all(placed)
        log.warning("wake import: could not save %s: %s", slug, e.strerror or type(e).__name__)
        raise HTTPException(
            status_code=500, detail="The server couldn't save the model; check its disk space.",
        ) from e
    except BaseException:
        _unlink_all(placed)
        raise
    log.info("wake word added from a file: slug=%s sha256=%s", slug, bundle.sha256)
    return {"id": new_id, "slug": slug, "name": name}


def _unlink_all(paths: list[Path]) -> None:
    for p in paths:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


# ─── Wake-word training: Settings → Wake words → "Turn on" ────────────────


@app.get(
    "/v1/admin/wake/trainer",
    # An admin READ: the dashboard cookie may render it. It names the
    # server's free disk, memory and GPUs, nothing more.
    dependencies=[Depends(require_admin_read)],
)
async def admin_wake_trainer_status() -> dict[str, Any]:
    """Whether wake-word training is on, the setup job's progress or the
    error it stopped on, and what training needs against what this server
    has (disk, download, memory, Docker, GPU or CPU and the minutes per
    word), with the reasons it would refuse (domovoi/wake_trainer_setup.py)."""
    from domovoi import wake_trainer_setup

    return await wake_trainer_setup.status()


class _AdminWakeTrainerEnableBody(BaseModel):
    # A CPU-only server (or one whose GPU Docker can't reach) trains for
    # over an hour a word and slows the voice pipeline meanwhile: the admin
    # says yes to that separately.
    cpu_ok: bool = False
    # The Windows install can't see C:'s free space: the admin confirms it.
    disk_ok: bool = False


@app.post(
    "/v1/admin/wake/trainer/enable",
    # Security tier, like a config write: it builds and runs a Docker image
    # as the service user and writes WAKE_WORD_TRAIN_COMMAND into .env.
    # Bearer-only, 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def admin_wake_trainer_enable(body: _AdminWakeTrainerEnableBody) -> dict[str, Any]:
    """Turn wake-word training on: build the trainer image, check the GPU,
    download the training data, then switch the two settings on and start
    the worker, as one background job; returns at once with the status
    (the page polls ``GET /v1/admin/wake/trainer``). 409 with the reason
    when it can't start (internet turned off, too little disk or memory, no
    Docker, a CPU-only server without ``cpu_ok``, a job or a training
    already running)."""
    from domovoi import wake_trainer_setup

    try:
        return await wake_trainer_setup.start(cpu_ok=body.cpu_ok, disk_ok=body.disk_ok)
    except wake_trainer_setup.Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@app.get(
    "/v1/admin/wake/trainer/footprint",
    dependencies=[Depends(require_admin_read)],
)
async def admin_wake_trainer_footprint() -> dict[str, Any]:
    """What "Turn off and free the space" would remove, as Docker sizes it:
    the trainer image and the cache volume (bytes; null where Docker can't
    say)."""
    from domovoi import wake_trainer_setup

    return await asyncio.to_thread(wake_trainer_setup.footprint)


@app.post(
    "/v1/admin/wake/trainer/disable",
    # Security tier, like turning it on: it changes two settings and
    # removes Docker images and volumes.
    dependencies=[Depends(require_admin_security)],
)
async def admin_wake_trainer_disable() -> dict[str, Any]:
    """Turn wake-word training off and free the space: the two settings
    off, the trainer image, its build cache and the cache volume (training
    data, every word's training files) removed. Trained models and recorded
    clips stay; queued words go back to "recording". 409 while a setup job
    or a training runs."""
    from domovoi import wake_trainer_setup

    try:
        out = await wake_trainer_setup.turn_off()
        from domovoi import off_switches

        await off_switches.save_db()
        if out.get("not_saved"):
            out["not_saved"] = off_switches.words("wake_word_trainer_enabled", False)
        off_switches.schedule_retry(app.state.config_apply_lock, settings)
        return out
    except wake_trainer_setup.Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


class _AdminWakeWordIdBody(BaseModel):
    wake_word_id: int = Field(..., ge=1)


@app.post(
    "/v1/admin/wake/train/stop",
    # Admin tier, like recording and pushing.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_wake_train_stop(body: _AdminWakeWordIdBody) -> dict[str, Any]:
    """Stop a word's training: the running one (its container goes, and
    the copies of the recordings with it) or a queued one. Either way the
    word goes back to "recording" with its clips, not queued again. 404 no
    such word, 409 when it isn't training."""
    from domovoi.db.repositories import WakeWordsRepository
    from domovoi.workers import wake_word_trainer as wwt

    async with session_scope() as s:
        row = await WakeWordsRepository(s).get(body.wake_word_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"wake word {body.wake_word_id} not found")
    if row["status"] != "training":
        raise HTTPException(status_code=409,
                            detail=f"wake word {body.wake_word_id} is not training")
    if wwt.request_stop(body.wake_word_id):
        return {"stopping": True, "wake_word_id": body.wake_word_id}
    async with session_scope() as s:
        stopped = await WakeWordsRepository(s).mark_stopped(body.wake_word_id)
        await s.execute(text("SELECT pg_notify('wake_words_changed', :p)"),
                        {"p": str(body.wake_word_id)})
    return {"stopping": False, "stopped": stopped, "wake_word_id": body.wake_word_id}


class _AdminWakePreviewBody(BaseModel):
    # Bounded like a wake word's phrase (CORE-10): it becomes an argument
    # of the trainer wrapper and an environment value of its container.
    phrase: str = Field(..., min_length=1, max_length=MAX_WAKE_PHRASE_CHARS,
                        pattern=WAKE_PHRASE_PATTERN)


@app.get(
    "/v1/admin/wake/preview",
    # An admin READ: the phrase being previewed and the clip names.
    dependencies=[Depends(require_admin_read)],
)
async def admin_wake_preview_status() -> dict[str, Any]:
    """"Hear the training voices": the current or last preview (state
    running / done / failed, its phrase, elapsed seconds, the last line the
    trainer printed, the clip file names), and whether previews can run
    here at all with the reason when not (domovoi/wake_preview.py)."""
    from domovoi import wake_preview

    return await wake_preview.status()


@app.post(
    "/v1/admin/wake/preview",
    # Admin tier, like Train: it runs the trainer image (on the CPU, no
    # network, no recordings mounted).
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_wake_preview_start(body: _AdminWakePreviewBody) -> dict[str, Any]:
    """Speak ``phrase`` with the wake-word trainer's own synthetic voices
    (a few clips, different speakers), in the background; the page polls
    the GET. 409 with the reason when it can't: training not turned on,
    the command isn't the repo's trainer, a setup job or another preview
    running."""
    from domovoi import wake_preview

    try:
        return await wake_preview.start(body.phrase.strip())
    except wake_preview.Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


class _AdminWakeForgetBody(BaseModel):
    slug: str = Field(..., min_length=1, max_length=80, pattern=r"^[a-z0-9_]+$")


@app.post(
    "/v1/admin/wake/forget",
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_wake_forget(body: _AdminWakeForgetBody) -> dict[str, Any]:
    """A deleted wake word's training files (synthetic clips, features, any
    copies of its recordings) leave the trainer's cache volume; a training
    of it is stopped first. The dashboard calls this after a delete; the
    worker's first sweep after a start removes whatever a missed call
    left. Runs in the background. The model card's record goes at once."""
    from domovoi import wake_model_card
    from domovoi.workers import wake_word_trainer as wwt

    # The model card's record of its training and score (slug-guarded).
    wake_model_card.forget(body.slug)
    task = asyncio.get_running_loop().create_task(
        asyncio.to_thread(wwt.forget_word, body.slug),
        name=f"wake-forget-{body.slug}",
    )
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)
    return {"scheduled": True, "slug": body.slug}


_BACKGROUND_TASKS: set = set()


@app.get(
    "/v1/admin/satellite/{room_id}/config",
    # Device READ tier (2026-10-08, REV-11), like the dashboard's proxy:
    # a 200 or 404 says whether the room's satellite is connected, and the
    # body is the hardware it reported (mic, Wi-Fi, audio devices).
    dependencies=[Depends(require_device_read), Depends(room_ids.require_room_id_path)],
)
async def admin_get_satellite_config(room_id: str) -> dict[str, Any]:
    """Editable satellite config (the schema joined with the values the Pi
    reported via config_status) for the per-satellite Settings tab. 404 when
    the room isn't connected — you can't edit an offline Pi.

    ``supported`` per field: whether this satellite's code has the setting.
    A satellite reports every setting it has (null when unset), so a key
    missing from a report it did send is one it predates — the dashboard
    shows it as needing an upgrade instead of offering an edit the Pi would
    write to config.toml, restart for, and then ignore. null until the
    satellite has reported."""
    from domovoi.config_schema import widget_payload
    from domovoi.satellite_config_schema import EDITABLE_FIELDS

    target = _live_device(room_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"room {room_id!r} not connected")
    # A device that declared `supports` (S0) is shown only the settings it
    # can take: none without "config", and no section whose own ability it
    # left out (LEDs, mic gain, Wi-Fi, display, sounds). A Pi gets them all.
    abilities = satellite_abilities.session_abilities(target)
    _require_declared(target, "config", "remote settings")
    reported: dict[str, Any] = app.state.satellite_config.get(room_id) or {}
    fields = [
        {
            "name": spec.name, "label": spec.label, "group": spec.group,
            "section": spec.section, "tier": spec.tier, "type": spec.type,
            "min": spec.min, "max": spec.max, "choices": spec.choices,
            "choice_labels": spec.choice_labels,
            "unit": spec.unit, "help": spec.help,
            # step (arrow keys), widget/slider_labels: config_schema.widget_payload.
            **widget_payload(spec),
            "value": reported.get(spec.name),
            "supported": (spec.name in reported) if reported else None,
        }
        for spec in EDITABLE_FIELDS
        if abilities.allows_config_key(spec.name)
    ]
    return {"room_id": room_id, "reported": bool(reported), "fields": fields}


class _AdminMicDspBody(BaseModel):
    # A preset NAME; checked against domovoi/mic_dsp.PRESETS below (and
    # again on the satellite). Never parameters.
    preset: str = Field(..., min_length=1, max_length=32)


class _AdminMicDspMarkBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)


def _mic_dsp_target(room_id: str) -> Any:
    target = _live_device(room_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"room {room_id!r} not connected")
    # Declared only: an older satellite, a 2-Mic HAT or a spare computer
    # never gets the control (its hello didn't name mic_dsp).
    if "mic_dsp" not in satellite_abilities.session_abilities(target).names:
        raise HTTPException(
            status_code=409,
            detail=satellite_abilities.unsupported_detail(
                room_id, getattr(target, "board", None), "mic DSP presets", "mic_dsp"),
        )
    return target


@app.get(
    "/v1/admin/satellite/{room_id}/mic_dsp",
    # Admin tier, like the rest of the room's settings.
    dependencies=[Depends(require_admin_read), Depends(room_ids.require_room_id_path)],
)
async def admin_get_satellite_mic_dsp(room_id: str) -> dict[str, Any]:
    """The room's XVF3800 DSP preset as its satellite last reported it
    (``state`` null until it has), and the presets it may be set to. 404
    offline, 409 a satellite that didn't declare mic_dsp."""
    from domovoi import mic_dsp

    _mic_dsp_target(room_id)
    state = (getattr(app.state, "satellite_mic_dsp", {}) or {}).get(room_id)
    return {
        "room_id": room_id,
        "presets": [{"name": n, "label": mic_dsp.PRESET_LABELS[n]} for n in mic_dsp.PRESETS],
        "state": state,
    }


@app.post(
    "/v1/admin/satellite/{room_id}/mic_dsp",
    # Admin tier: it changes how the room's microphone hears the house.
    dependencies=[Depends(require_admin_mutation), Depends(room_ids.require_room_id_path)],
)
async def admin_set_satellite_mic_dsp(room_id: str, body: _AdminMicDspBody) -> dict[str, Any]:
    """Send a DSP preset NAME to an XVF3800 satellite (set_mic_dsp). The
    satellite applies it from its fixed table at runtime (never to the
    chip's flash) and reports the read-back via mic_dsp_state; read it with
    the GET. 422 an unknown preset (nothing sent), 404 offline, 409 a
    satellite without mic_dsp, 502 a dead socket."""
    from domovoi import mic_dsp

    if body.preset not in mic_dsp.PRESETS:
        raise HTTPException(status_code=422, detail=f"unknown preset; one of {', '.join(mic_dsp.PRESETS)}")
    target = _mic_dsp_target(room_id)
    try:
        await target.send_mic_dsp(body.preset)
    except Exception as e:
        log.warning("admin set_mic_dsp room=%s failed: %s", room_id, e)
        raise HTTPException(status_code=502, detail=f"couldn't reach the room device: {e}") from e
    log.info("mic_dsp room=%s preset=%s sent", room_id, body.preset)
    return {"room_id": room_id, "preset": body.preset, "sent": True}


@app.post(
    "/v1/admin/satellite/{room_id}/mic_dsp/mark",
    # Admin tier: it writes into the satellite's and the server's logs.
    dependencies=[Depends(require_admin_mutation), Depends(room_ids.require_room_id_path)],
)
async def admin_mark_satellite_mic_dsp(room_id: str, body: _AdminMicDspMarkBody) -> dict[str, Any]:
    """Stamp a test marker ("block 2, 1m") into this server's log and the
    satellite's, each with a timestamp. Plain text: control characters
    escaped, at most 120 characters. 422 when nothing is left of it."""
    from datetime import datetime, timezone

    from domovoi import mic_dsp

    text_ = mic_dsp.clean_mark(body.text)
    if not text_:
        raise HTTPException(status_code=422, detail="the marker is empty")
    target = _mic_dsp_target(room_id)
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    log.info("mic_dsp mark room=%s at=%s text=%s", room_id, at, text_)
    try:
        await target.send_mic_dsp_mark(text_)
    except Exception as e:
        log.warning("admin mic_dsp_mark room=%s failed: %s", room_id, e)
        raise HTTPException(status_code=502, detail=f"couldn't reach the room device: {e}") from e
    return {"room_id": room_id, "text": text_, "at": at}


class _AdminSatelliteVoiceBody(BaseModel):
    # A registered voice's name; null: the server's own voice (only for a
    # room whose device keeps no voice of its own).
    voice: str | None = Field(default=None, min_length=1, max_length=80)


@app.post(
    "/v1/admin/satellite/{room_id}/voice",
    # Admin tier, as the room's other settings (/config): it changes what
    # a room sounds like for the whole household.
    dependencies=[Depends(require_admin_mutation), Depends(room_ids.require_room_id_path)],
)
async def admin_set_satellite_voice(
    room_id: str, body: _AdminSatelliteVoiceBody
) -> dict[str, Any]:
    """The room drawer's voice picker: what "switch to <name>'s voice"
    said in the room does (domovoi/room_voice.py). A Pi is sent the
    change and confirms it aloud in the new voice; a phone in room mode
    has it kept on the server. {room_id, voice, kept_on, said}; 404 an
    unknown voice or room, 409 a voice that isn't downloaded, a busy room
    or an offline Pi, 400 "the server's voice" for a Pi."""
    from domovoi import room_voice

    try:
        return await room_voice.apply(app, room_id, body.voice)
    except room_voice.VoiceChangeRefused as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


class _AdminSatelliteConfigBody(BaseModel):
    # CORE-7: a config push is a handful of keys, not a payload. The
    # bound is on the NUMBER of keys (pydantic's max_length for a dict);
    # the transport cap on the whole body is in domovoi/transport_guard.py.
    changes: dict[str, Any] = Field(..., max_length=MAX_CONFIG_CHANGES)


@app.post(
    "/v1/admin/satellite/{room_id}/config",
    # Security tier: this rewrites the Pi's config.toml and restarts it to
    # apply — it decides whether and how much that room's microphone
    # hears, so like the wake-word take it waits for an admin (501 before
    # setup and after --reset-admin).
    dependencies=[Depends(require_admin_security), Depends(room_ids.require_room_id_path)],
)
async def admin_update_satellite_config(
    room_id: str, body: _AdminSatelliteConfigBody
) -> dict[str, Any]:
    """Validate satellite config edits and push them to the Pi, which
    rewrites its config.toml (preserving comments), validates + backs it up,
    and restarts to apply. 404 when the room isn't connected; rejects
    unknown / out-of-range fields and only sends the valid ones."""
    import time

    from domovoi.db.repositories import IntentLogRepository
    from domovoi.satellite_config_schema import (
        FIELD_BY_NAME,
        coerce_and_validate,
        spec_for_board,
    )

    target = _live_device(room_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"room {room_id!r} not connected")
    _require_declared(target, "config", "remote settings")
    abilities = satellite_abilities.session_abilities(target)
    # A setting missing from the satellite's own report is one its code
    # predates (see admin_get_satellite_config): an older Pi would write it
    # to config.toml and restart, then ignore it.
    reported: dict[str, Any] = app.state.satellite_config.get(room_id) or {}

    accepted: dict[str, Any] = {}
    rejected: dict[str, str] = {}
    for name, raw in (body.changes or {}).items():
        spec = FIELD_BY_NAME.get(name)
        if spec is None:
            rejected[name] = "not an editable setting"
            continue
        if not abilities.allows_config_key(name):
            section = name.split(".", 1)[0]
            ability = satellite_abilities.CONFIG_SECTION_ABILITY.get(section, "config")
            rejected[name] = f"this device doesn't have this setting (it didn't declare {ability!r})"
            continue
        if reported and name not in reported:
            rejected[name] = "this room device doesn't have this setting yet — upgrade it first"
            continue
        try:
            # By the satellite's own rule for its board: a Windows PC's
            # device names are Windows ones, not ALSA ones.
            accepted[name] = coerce_and_validate(spec_for_board(spec, getattr(target, "board", None)), raw)
        except ValueError as e:
            rejected[name] = str(e)

    if not accepted:
        return {"sent": [], "rejected": rejected, "restarting": False}

    started = time.monotonic()
    try:
        await target.send_config(accepted)
    except Exception as e:
        log.warning("admin set_config room=%s failed: %s", room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e

    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=room_id,
            transcript=f"[ui] update satellite config {','.join(sorted(accepted))}",
            matched_handler="satellite",
            matched_path=None,
            online=True,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
    return {"sent": sorted(accepted), "rejected": rejected, "restarting": True}


# Mirrors satellite/log_buffer.DEFAULT_MAX_BYTES. Deliberately NOT imported
# from there: the core serves the satellite package as data
# (SATELLITE_CODE_DIR) and has never imported it as a module. A satellite
# running a bigger ring just returns less than it holds, which is harmless.
SATELLITE_LOG_MAX_BYTES = 10 * 1024 * 1024


@app.get(
    "/v1/admin/satellite/{room_id}/logs",
    # ADD-1 — admin-tier READ: a satellite logs every transcript it hears,
    # so this returns room conversation, not just diagnostics. The
    # dashboard hop has always been gated; this is the same gate on the
    # route that actually holds the data. Bearer or the dashboard cookie.
    dependencies=[Depends(require_admin_read), Depends(room_ids.require_room_id_path)],
)
async def admin_get_satellite_logs(
    room_id: str,
    max_bytes: int = Query(
        default=SATELLITE_LOG_MAX_BYTES, ge=1024, le=SATELLITE_LOG_MAX_BYTES
    ),
) -> dict[str, Any]:
    """A satellite's logs: the tail of its in-RAM ring, pulled over its
    live WS, AND the tail of the log the core retains for it on disk
    (``log_push``, 2026-10-09), with the last outage report.

    Backward compatible: ``text``/``bytes``/``truncated``/... are the
    live ring exactly as before. New: ``live`` (the same ring, or null
    for an offline room), ``retained`` (the on-disk tail, up to
    ``max_bytes``) and ``last_outage``. A room that is NOT connected no
    longer answers 404 when something is retained for it — an offline
    satellite's retained log is the whole point — but still does when the
    core holds nothing at all for it. The distinct 503/504 exist so the
    dashboard can say which of "it left" and "it stopped answering"
    happened — they need different next steps.
    """
    retained_log = getattr(app.state, "satellite_retained_log", None)
    retained: dict[str, Any] | None = None
    if retained_log is not None:
        info = retained_log.info(room_id)
        if info.get("bytes") or info.get("rotated_bytes"):
            tail = retained_log.tail(room_id, max_bytes)
            retained = {
                "text": tail,
                "bytes": len(tail.encode("utf-8", errors="replace")),
                "file_bytes": info["bytes"],
                "rotated_bytes": info["rotated_bytes"],
                "max_bytes": info["max_bytes"],
                "updated_at": info["updated_at"],
                "truncated": info["bytes"] > len(tail.encode("utf-8", errors="replace")),
            }
    last_outage = (getattr(app.state, "satellite_last_outage", {}) or {}).get(room_id)
    if last_outage is None:
        try:
            async with session_scope() as s:
                last_outage = await SatelliteOutageRepository(s).latest(room_id)
        except Exception as e:  # noqa: BLE001 — V022 missing or DB down
            log.debug("last outage for %s unavailable: %s", room_id, e)

    target = _live_device(room_id)
    # A connected device whose hello declared `supports` without "logs"
    # (S0) has no ring to pull: it is answered like an offline room, with
    # what the core retains, and `live_supported: false` says why.
    live_supported = (
        target is None or satellite_abilities.session_abilities(target).allows("logs")
    )
    if target is None or not live_supported:
        if target is None and retained is None and last_outage is None:
            raise HTTPException(status_code=404, detail=f"room {room_id!r} not connected")
        offline_body: dict[str, Any] = {
            "room_id": room_id,
            "connected": target is not None,
            "text": "",
            "bytes": 0,
            "requested_max_bytes": max_bytes,
            "buffered_bytes": None,
            "buffer_max_bytes": None,
            "dropped_lines": None,
            "truncated": False,
            "chunks": None,
            "live": None,
            "retained": retained,
            "last_outage": last_outage,
        }
        if not live_supported:
            offline_body["live_supported"] = False
        return offline_body
    try:
        result = await target.request_logs(max_bytes=max_bytes)
    except TimeoutError:
        raise HTTPException(
            status_code=504,
            detail="the room device stopped answering mid-log-transfer",
        ) from None
    except ConnectionError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except Exception as e:
        log.warning("admin get logs room=%s failed: %s", room_id, e)
        raise HTTPException(
            status_code=502, detail=f"couldn't reach the room device: {e}"
        ) from e

    body: str = result["text"]
    stats: dict[str, Any] = result.get("stats") or {}
    held = stats.get("bytes")
    returned = len(body.encode("utf-8", errors="replace"))
    live = {
        "text": body,
        "bytes": returned,
        "buffered_bytes": held,
        "buffer_max_bytes": stats.get("max_bytes"),
        "dropped_lines": stats.get("dropped_lines"),
        "truncated": bool(held is not None and held > returned),
        "chunks": result.get("chunks"),
    }
    return {
        "room_id": room_id,
        "connected": True,
        "text": body,
        "bytes": returned,
        "requested_max_bytes": max_bytes,
        # What the Pi is holding vs what we asked for, so the UI can say
        # "showing 1.0 MB of 8.3 MB buffered" instead of implying the tail
        # is the whole story.
        "buffered_bytes": held,
        "buffer_max_bytes": stats.get("max_bytes"),
        "dropped_lines": stats.get("dropped_lines"),
        "truncated": bool(held is not None and held > returned),
        "chunks": result.get("chunks"),
        "live": live,
        "retained": retained,
        "last_outage": last_outage,
    }


# Read-only diagnostics (owner decision 2026-11-22): one named probe or all
# of them, from the allowlist in domovoi/satellite_diagnostics.py. Admin
# tier: the recent-logs probe carries the satellite's log lines, which
# hold what the room heard.
DIAG_LIMITER = satellite_diagnostics.RateLimiter()


def _diag_target(room_id: str, runs: int) -> Any:
    # A satellite by its own id first, else the speaker of the room by
    # that id (an older dashboard addresses the room).
    target = _live_device(room_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"room {room_id!r} not connected")
    _require_declared(target, "diagnostics", "diagnostics")
    wait = DIAG_LIMITER.take(room_id, runs)
    if wait:
        raise HTTPException(
            status_code=429,
            detail=f"too many diagnostics runs for {room_id}; try again in {int(wait) + 1} s",
            headers={"Retry-After": str(int(wait) + 1)},
        )
    return target


async def _run_diag(target: Any, probe: str) -> dict[str, Any]:
    try:
        return await target.request_diagnostic(probe)
    except (TimeoutError, asyncio.TimeoutError):
        return satellite_diagnostics.failed_result(probe, "the satellite didn't answer in time")
    except ConnectionError:
        return satellite_diagnostics.failed_result(probe, "the satellite disconnected")


@app.post(
    "/v1/admin/satellite/{room_id}/diagnostics",
    dependencies=[Depends(require_admin_mutation), Depends(room_ids.require_room_id_path)],
)
async def admin_run_satellite_diagnostics(room_id: str) -> dict[str, Any]:
    """Run every probe on a connected satellite that declared
    ``diagnostics``. 404 offline, 409 not declared, 429 over the
    per-satellite rate limit. A probe that gets no answer is in the list
    with ``ok: false``. ``room_id`` is a satellite id (1.5.0), or a room
    id for the room's speaker."""
    target = _live_device(room_id)
    probes = satellite_diagnostics.probes_for(satellite_abilities.session_abilities(target))
    target = _diag_target(room_id, len(probes))
    results = await asyncio.gather(*(_run_diag(target, p) for p in probes))
    return {"room_id": room_id, "probes": probes, "results": list(results)}


@app.post(
    "/v1/admin/satellite/{room_id}/diagnostics/{probe}",
    dependencies=[Depends(require_admin_mutation), Depends(room_ids.require_room_id_path)],
)
async def admin_run_satellite_diagnostic(room_id: str, probe: str) -> dict[str, Any]:
    """Run one probe by name. 404 for a name not in the allowlist (nothing
    is sent), otherwise as the run-all route."""
    if probe not in satellite_diagnostics.PROBES:
        raise HTTPException(status_code=404, detail="unknown probe")
    target = _diag_target(room_id, 1)
    needed = satellite_diagnostics.PROBE_ABILITY.get(probe)
    if needed:
        _require_declared(target, needed, f"the {probe} probe")
    result = await _run_diag(target, probe)
    probes = satellite_diagnostics.probes_for(satellite_abilities.session_abilities(target))
    return {"room_id": room_id, "probes": probes, "results": [result]}


@app.get(
    "/v1/admin/satellite/{room_id}/health",
    # Device READ tier (the READ half of the device tier, like the room's
    # reported config under REV-11): memory, CPU, temperature, link and
    # reachability numbers, never speech. A paired device or a signed-in
    # dashboard reads it; nothing less.
    dependencies=[Depends(require_device_read), Depends(room_ids.require_room_id_path)],
)
async def admin_get_satellite_health(room_id: str) -> dict[str, Any]:
    """The room's latest health sample, its last outage report and a 24 h
    history summary (domovoi/satellite_health.py). The latest sample and
    the outage come from memory when the core has them (they survive the
    room disconnecting), else from V022; ``history`` is V022 only
    (``null`` without it). 200 for any room, with nulls when nothing is
    known — an operator asking about a room the core has never heard from
    is told that, not refused."""
    latest = (getattr(app.state, "satellite_health", {}) or {}).get(room_id)
    last_outage = (getattr(app.state, "satellite_last_outage", {}) or {}).get(room_id)
    history: dict[str, Any] | None = None
    outages: list[dict[str, Any]] = []
    try:
        async with session_scope() as s:
            repo = SatelliteHealthRepository(s)
            rows = await repo.history(room_id, satellite_health.HEALTH_KEEP_HOURS)
            history = satellite_health.summarize_history(rows)
            if latest is None:
                latest = await repo.latest(room_id)
            outage_repo = SatelliteOutageRepository(s)
            outages = await outage_repo.list(room_id, 5)
            if last_outage is None and outages:
                last_outage = outages[0]
    except Exception as e:  # noqa: BLE001 — V022 missing or DB down
        log.debug("satellite health history for %s unavailable: %s", room_id, e)
    return {
        "room_id": room_id,
        "connected": _live_device(room_id) is not None,
        "latest": latest,
        "last_outage": last_outage,
        "outages": outages,
        "history": history,
    }


@app.get(
    "/v1/admin/satellites/approvals",
    # CORE-3 — admin READ: this is the list of room names a household is
    # about to bind devices to, with how long each has been waiting. The
    # dashboard cookie renders it; nothing less does.
    dependencies=[Depends(require_admin_read)],
)
async def admin_satellite_approvals() -> list[dict[str, Any]]:
    """Satellites waiting for a human to approve them.

    Portal-onboarded devices land here instead of claiming their room on
    trust: the core was never a participant in their adoption, so there is
    no preseeded token to match. Neither the token hash nor the code is
    returned — the operator reads the six-digit code off the device and
    types it into :func:`admin_satellite_approve`, which is what ties the
    row on screen to the unit in the room."""
    async with session_scope() as s:
        return await SatelliteApprovalRepository(s).list_pending()


class _ApproveSatelliteBody(BaseModel):
    code: str = Field(default="", max_length=64)
    # 1.5.0, "Which room is it in?": an existing room's id, or a name for a
    # new room. Neither: the room the device asked for when that room
    # exists, else a room of its own named by its id (as before 1.5.0).
    room_id: str | None = Field(default=None, max_length=120)
    new_room_name: str | None = Field(default=None, max_length=120)


class _RoomChoiceRefused(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


async def _room_choice(
    s: Any, room_id: str | None, new_room_name: str | None
) -> tuple[str | None, bool]:
    """``(room id, created)`` for a room picker's answer: an existing room
    (404 when it isn't one), or a new room made from the name. ``(None,
    False)`` when neither was given."""
    from domovoi import room_devices
    from domovoi.db.repositories import RoomsRepository

    if room_id is not None and new_room_name is not None:
        raise _RoomChoiceRefused(422, "send room_id or new_room_name, not both")
    rooms = RoomsRepository(s)
    if room_id is not None:
        if not room_ids.is_room_id(room_id):
            raise _RoomChoiceRefused(422, "not a room id")
        if await rooms.get(room_id) is None:
            raise _RoomChoiceRefused(404, f"no room {room_id!r}")
        return room_id, False
    if new_room_name is not None:
        name = new_room_name.strip()
        if not name:
            raise _RoomChoiceRefused(422, "a new room needs a name")
        rid = await room_devices.new_room_id(s, name)
        await rooms.create(rid, name)
        return rid, True
    return None, False


class _ApprovalNotTaken(Exception):
    """Rolls the room choice back when the approval did not go through."""


# Five tries per room per five minutes. Six digits is a million
# possibilities; this turns "guess it" into years of trying while leaving
# an operator who fat-fingers the code room to try again within the same
# visit. In memory by design, like the login backoff: a restart clears it,
# and the endpoint is admin-gated either way.
APPROVAL_CODE_MAX_ATTEMPTS = 5
APPROVAL_CODE_WINDOW_SEC = 300.0
APPROVAL_CODE_LIMITER = SlidingWindowLimiter(
    max_per_window=APPROVAL_CODE_MAX_ATTEMPTS,
    window_sec=APPROVAL_CODE_WINDOW_SEC,
)


def approval_throttled_detail() -> str:
    """The 429 an operator reads when a room has spent its tries.

    A named function rather than an inline literal so a test can send
    the REAL sentence through the dashboard's rendering path and check
    that ALL of it arrives. The previous version of this text reached
    the operator cut at "…it is the code column of th": the front end
    clipped the refusal at 400 characters, this sentence grew past it,
    and the half that was lost was the half naming the third place the
    code can still be read. No test could see it, because the test fed
    the component a 68-character stand-in of its own.

    Never offer a power-cycle here (F-049). The code is pinned at BOTH
    ends on purpose: the upsert in ``SatelliteApprovalRepository.request``
    COALESCEs the code already on file, and the Pi replays its own from
    ``~/.domovoi/approval_code``. Restarting the satellite — or
    rejecting the row on the dashboard — therefore re-announces the SAME
    six digits. What recovers a missed code is one of the three routes
    named below.
    """
    return (
        "that room has had its "
        f"{APPROVAL_CODE_MAX_ATTEMPTS} tries for the moment — wait "
        f"up to {int(APPROVAL_CODE_WINDOW_SEC)} seconds and type the "
        "code again. Nothing is lost and nothing is banned: the "
        "room device is still waiting, and the count is kept in "
        "memory, so the limit clears itself with no action from "
        "anyone. The code does not change: the room device says it "
        "again on every retry, it is on the Pi in "
        "~/.domovoi/approval_code, and it is the code column of "
        "that room's satellite_approvals row"
    )


@app.post(
    "/v1/admin/satellites/approvals/{room_id}/approve",
    # Security tier: this is the decision that turns trust-on-first-use into
    # a decision someone actually made, and it binds a room to a device for
    # good. Bearer-only and 501 before first-run setup (REV-32): with strict
    # pairing the default, the pre-setup grace let any LAN host that parked
    # its own satellite on an unclaimed core approve it — the one pre-setup
    # write that minted a lasting trust relationship.
    dependencies=[Depends(require_admin_security), Depends(room_ids.require_room_id_path)],
)
async def admin_satellite_approve(
    room_id: str, body: _ApproveSatelliteBody
) -> dict[str, Any]:
    """Promote a pending satellite into a real pairing, if the code matches.

    The operator sends the code the device showed and said. The core
    compares it in constant time and counts the attempt:

    * 400 — no code sent, or not digits;
    * 422 — wrong code (the request stays parked for the real device);
    * 409 — nothing pending, or the pending row predates codes;
    * 429 — too many attempts for that room in the window.

    NONE of those is 401 or 403, and that is deliberate. The route is
    admin-gated, so an admin refusal here really does mean "sign in" —
    which is why the dashboard's generic auth retry turns a 401/403 on
    any mutation into the admin-password modal, and replays the request
    once a bearer exists (``web/static/data.js`` ``_isAuthStatus`` /
    ``_sendWithAuthRetry``). A mistyped digit is not a missing
    credential. While this answered 403, one wrong digit at a satellite
    threw the operator into the password prompt instead of telling him
    the code was wrong, and every retry cost a re-login against a budget
    of five (F-050). The refusals about what was SENT therefore stay off
    the two statuses that mean who the caller IS.
    """
    code = (body.code or "").strip()
    if not code or not code.isdigit():
        raise HTTPException(
            status_code=400,
            detail="send the numeric code the room device is showing",
        )
    if body.room_id is not None and body.new_room_name is not None:
        raise HTTPException(status_code=422, detail="send room_id or new_room_name, not both")
    if not APPROVAL_CODE_LIMITER.allow(f"approve:{room_id}"):
        log.warning("pairing: room=%s approval attempts throttled", room_id)
        # The sentence, and why it says what it says, live on
        # approval_throttled_detail() — one definition the dashboard's
        # tests can send through the real rendering path.
        raise HTTPException(status_code=429, detail=approval_throttled_detail())
    from domovoi import room_devices

    into: str | None = None
    try:
        async with session_scope() as s:
            try:
                into, _created = await _room_choice(s, body.room_id, body.new_room_name)
            except _RoomChoiceRefused as e:
                raise HTTPException(status_code=e.status, detail=e.detail) from None
            if into is None:
                pending = await SatelliteApprovalRepository(s).get(room_id)
                asked = (pending or {}).get("requested_room")
                if asked and await RoomsRepository(s).get(asked) is not None:
                    into = asked
            if into is not None:
                why = await room_devices.tokenless_refusal(
                    s, into, [room_id], paired={room_id})
                if why is not None:
                    raise HTTPException(status_code=409, detail=why)
            result = await SatelliteApprovalRepository(s).approve(room_id, code, into=into)
            if result not in ("approved", "entered"):
                # Nothing bound: a room made for it and the choice go too.
                raise _ApprovalNotTaken(result)
    except _ApprovalNotTaken as e:
        result = str(e)
    where = into
    if result == "approved":
        try:
            async with session_scope() as s:
                where = await SatellitesRepository(s).room_of(room_id) or into
        except Exception as e:  # noqa: BLE001 — the device's hello says it again
            log.debug("rooms: could not read %s's room after approval: %s", room_id, e)
        if where is not None:
            room_devices.registry(app).note(room_id, where)
    if result == "not_pending":
        raise HTTPException(status_code=409, detail="nothing pending for that room")
    if result == "no_code":
        raise HTTPException(
            status_code=409,
            detail=(
                "that request carries no code — power-cycle the room device "
                "so it asks again with one"
            ),
        )
    if result == "entered":
        # A device that proves approvals (1.4.0) never sent its code: the
        # core cannot say yet whether this one is right. The DEVICE checks
        # it on its next visit (every ten seconds while it waits), and the
        # room is bound only if it confirms. Not "approved", so the
        # dashboard does not say so before it is true.
        log.info(
            "pairing: room=%s code typed; waiting for the device to confirm it",
            room_id,
        )
        return {"approved": False, "waiting_for_device": True, "room_id": room_id,
                "satellite_id": room_id, "into_room_id": into}
    if result == "malformed":
        raise HTTPException(
            status_code=422,
            detail="an approval code is six digits — type the six the room device is saying",
        )
    if result != "approved":
        log.warning("pairing: room=%s approval code did not match", room_id)
        # 422, not 403: a wrong code is a wrong VALUE in the body, not a
        # missing credential. See this handler's docstring — the status is
        # what decides whether the dashboard asks for the admin password
        # or tells the operator to check the digits.
        raise HTTPException(
            status_code=422,
            detail=(
                "that code does not match — check the six digits the "
                "room device is showing and saying, and try again"
            ),
        )
    log.info("pairing: room=%s APPROVED by an operator (into %s)", room_id, where)
    return {"approved": True, "room_id": room_id, "satellite_id": room_id,
            "into_room_id": where}


@app.get(
    "/v1/admin/satellites/join-problems",
    # Admin READ, like the approvals list: the lines name rooms and the
    # addresses devices dialled.
    dependencies=[Depends(require_admin_read)],
)
async def admin_satellite_join_problems() -> dict[str, Any]:
    """Why room devices could not join lately, newest first — the reasons
    only the server knows (domovoi/join_problems.py): it would not sign its
    identity for the address a device dialled, the room is paired with a
    different device, too many requests from one address. At most five
    lines, each kept a day; a restart clears them."""
    from datetime import datetime, timezone

    return {
        "problems": [
            {
                "kind": p["kind"],
                "subject": p["subject"],
                "text": p["text"],
                "count": p["count"],
                "at": datetime.fromtimestamp(p["at"], timezone.utc).isoformat(),
            }
            for p in join_problems.recent()
        ]
    }


@app.post(
    "/v1/admin/satellites/approvals/{room_id}/reject",
    # Security tier like approve: the two decisions on a parked device take
    # the same credential, and neither has a pre-setup grace.
    dependencies=[Depends(require_admin_security), Depends(room_ids.require_room_id_path)],
)
async def admin_satellite_reject(room_id: str) -> dict[str, Any]:
    """Drop a pending request.

    The device keeps retrying — rejection is not a ban, and the UI must not
    imply otherwise. Powering the satellite off is what stops it."""
    async with session_scope() as s:
        ok = await SatelliteApprovalRepository(s).reject(room_id)
    return {"rejected": bool(ok), "room_id": room_id}


async def _close_room_session(room_id: str) -> bool:
    """Close the satellite's live socket, if one is open: a device whose
    pairing or record was just removed must not keep its room's audio and
    announcements until its socket happens to drop. ``room_id`` is the
    satellite id (the path segment of these routes since 1.5.0), so the
    device is looked up in ``active_satellites``, not the room's speaker
    slot. Its own teardown unregisters it; a device that is still wanted
    reconnects and is checked like any other."""
    sess = (getattr(app.state, "active_satellites", None) or {}).get(room_id)
    if sess is None:
        return False
    try:
        await sess.ws.close(code=1008)
    except Exception:  # noqa: BLE001 — already gone
        pass
    return True


@app.delete(
    "/v1/admin/satellites/{room_id}/pairing",
    # Resetting a pairing is a SECURITY op (it lets the next connection
    # re-pair as this room), so it's security-tier: Bearer-only and 501
    # before setup. The web backend forwards the caller's credentials;
    # both processes validate against the same admin_sessions table.
    dependencies=[Depends(require_admin_security)],
)
async def admin_reset_satellite_pairing(room_id: str) -> dict[str, Any]:
    """Delete a room's satellite pairing row (V002) so the NEXT `hello` for
    that room re-pairs trust-on-first-use. Needed after re-flashing a Pi or
    moving a room to a new device (the old device's token no longer matches).

    Works whether or not the room is currently connected; a live socket for
    the room is closed, so the device that held it reconnects and is checked
    against the reset pairing. Returns whether a row was actually removed
    (``reset``: false means the room had no pairing to clear)."""
    from domovoi.db.repositories import SatellitePairingRepository

    async with session_scope() as s:
        removed = await SatellitePairingRepository(s).reset_pairing(room_id)
    closed = await _close_room_session(room_id)
    log.info(
        "pairing: admin reset room=%s (row_existed=%s, closed_live=%s)",
        room_id, removed, closed,
    )
    # An unpaired satellite's support session ends with its pairing.
    from domovoi import support_sessions

    await support_sessions.get_manager(app).end_for_satellite(room_id, "unpaired")
    return {"room_id": room_id, "reset": removed}


# Room ids are used as WS paths, MPD container-name components, and config
# values — keep them boring (domovoi/room_ids.py). Mirrored client-side by
# the AdoptModal.
_ROOM_ID_RE = room_ids.ROOM_ID_RE


class _PreseedPairingBody(BaseModel):
    sat_type: str = "voice"
    room_label: str | None = Field(default=None, max_length=80)
    hardware: str | None = Field(default=None, max_length=200)
    board: str | None = Field(default=None, max_length=80)
    mac: str | None = Field(default=None, max_length=32)
    force: bool = False


@app.post(
    "/v1/admin/satellites/{room_id}/pairing/preseed",
    # Pre-seeding mints the room's WS-auth token — a SECURITY op like the
    # reset above: Bearer-only, 501 before setup, credentials forwarded by
    # the web.
    dependencies=[Depends(require_admin_security), Depends(room_ids.require_room_id_path)],
)
async def admin_preseed_satellite_pairing(
    room_id: str, body: _PreseedPairingBody
) -> dict[str, Any]:
    """USB-adoption pre-seed: generate this room's pairing token, store its
    sha256 (so the device's FIRST connect matches as an already-paired room
    — no trust-on-first-use race, works under strict pairing), and upsert
    the `satellites` inventory row (type/hardware/label metadata).

    The RAW token is returned exactly once, for the adoption flow to write
    into the device's provision file; it is never logged or stored. 409
    when the room is already paired unless ``force`` (the re-provision
    path — rotates the token, so the OLD device stops matching)."""
    from domovoi.db.repositories import SatellitePairingRepository, SatellitesRepository

    if not _ROOM_ID_RE.fullmatch(room_id):
        raise HTTPException(
            status_code=422,
            detail="room_id must match ^[a-z][a-z0-9_]{0,31}$",
        )
    if body.sat_type not in ("voice", "video"):
        raise HTTPException(
            status_code=422, detail=f"unknown sat_type {body.sat_type!r}"
        )
    token = secrets.token_hex(32)
    async with session_scope() as s:
        pairings = SatellitePairingRepository(s)
        existing = await pairings.get_pairing(room_id)
        if existing is not None and not body.force:
            raise HTTPException(
                status_code=409,
                detail=f"room {room_id!r} is already paired (use force to rotate)",
            )
        await pairings.pair(room_id, token_sha256(token))
        await SatellitesRepository(s).preseed_upsert(
            room_id,
            sat_type=body.sat_type,
            room_label=body.room_label,
            hardware=body.hardware,
            board=body.board,
            mac=body.mac.lower() if body.mac else None,
            adopted_via="usb",
        )
    log.info(
        "pairing: preseeded room=%s sat_type=%s (rotated=%s)",
        room_id, body.sat_type, existing is not None,
    )
    return {"room_id": room_id, "token": token, "rotated": existing is not None}


async def _forget_timer_scope(room_id: str) -> None:
    """Drop a retired room's "Only reminders for this device" row (V018's
    ``timer_own_only_rooms``). A database without V018 has nothing to
    forget; any other failure is logged, never fatal to the retirement."""
    try:
        async with session_scope() as s:
            await s.execute(
                text("DELETE FROM timer_own_only_rooms WHERE room_id = :r"),
                {"r": room_id},
            )
    except Exception as e:  # noqa: BLE001
        if type(getattr(e, "orig", None)).__name__ != "UndefinedTableError" and not (
            "timer_own_only_rooms" in str(e) and "does not exist" in str(e)
        ):
            log.warning("satellites: could not clear timer scope for %s: %s", room_id, e)


@app.delete(
    "/v1/admin/satellites/{room_id}",
    # Security tier: removing a satellite (and, with purge, its pairing and
    # MPD instance) frees the room for another device. 501 before setup.
    dependencies=[Depends(require_admin_security)],
)
async def admin_delete_satellite(
    room_id: str, request: Request, purge: bool = False
) -> dict[str, Any]:
    """Remove a satellite and release its room name.

    Two modes, because they carry different weight:

    * default — a never-connected room: the inventory row and its preseeded
      pairing. This is the adopt flow's rollback for a mid-adopt unplug, and
      it refuses (409) once the room has an ``mpd_rooms`` row, because that
      means a real satellite connected and built state here.
    * ``purge=true`` — retire a room that DID connect. Also drops the
      pairing, any pending approval, the ``mpd_rooms`` row and its MPD
      container, which is what actually frees the name for reuse. Without
      this a decommissioned satellite holds its room name forever: the
      adopt flow and the setup portal both reject a name that still has any
      of those rows, and nothing could remove them.

    A purge REFUSES a satellite that is currently connected (409). Retiring
    a room out from under a live device would leave it streaming into a room
    that no longer exists, and "it's offline" is the state an operator is
    actually reasoning about when they decide to remove one.

    History is kept in both modes. ``intents_log`` and ``conversation_log``
    are records of things that really happened, and a room name being
    reused later does not make them untrue; "Keep voice history" ages them
    out like any room's (domovoi/voice_history.py). The room's opt-in command
    recordings (V016) are not history and are deleted in both modes.
    """
    from domovoi.db.repositories import (
        SatelliteApprovalRepository,
        SatellitePairingRepository,
        SatellitesRepository,
    )

    async with session_scope() as s:
        provisioned = (
            await s.execute(
                text("SELECT 1 FROM mpd_rooms WHERE room_id = :r"),
                {"r": room_id},
            )
        ).first()
        if provisioned is not None and not purge:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"room {room_id!r} has connected and has an MPD instance — "
                    "retire it with purge=true to free the name"
                ),
            )
        if purge and room_id in getattr(request.app.state, "active_sessions", {}):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"room {room_id!r} is connected right now — take the "
                    "room device offline before retiring the room"
                ),
            )
    # The music player FIRST (DKR-4): it is removed only when it is provably
    # this house's own and Docker answers; otherwise the purge is refused
    # here, before any of the satellite's records change, so a refused
    # retirement leaves the room exactly as it was (and no mpd_rooms row
    # outlives a retired room).
    removed_mpd: dict[str, bool] = {}
    if purge and provisioned is not None:
        from domovoi import mpd_provisioner

        try:
            removed_mpd = await mpd_provisioner.remove_room(room_id)
        except mpd_provisioner.RetireRefused as e:
            raise HTTPException(status_code=409 if e.kind == "not_ours" else 503,
                                detail=str(e)) from None
    async with session_scope() as s:
        removed_meta = await SatellitesRepository(s).delete(room_id)
        removed_pairing = await SatellitePairingRepository(s).reset_pairing(room_id)
        removed_approval = False
        if purge:
            removed_approval = await SatelliteApprovalRepository(s).reject(room_id)

    await _close_room_session(room_id)
    if removed_meta:
        from domovoi import room_devices

        room_devices.registry(app).note(room_id, None)
    # A removed satellite's support session ends with it.
    from domovoi import support_sessions

    await support_sessions.get_manager(app).end_for_satellite(room_id, "removed")
    # Command recordings are not history: they exist to tune this room's
    # listening, and a room that is gone has nothing left to tune. Its
    # opt-in goes too, so a new satellite reusing the name starts off.
    from domovoi import command_captures

    removed_captures = await command_captures.forget_room(room_id)
    # Its "Only reminders for this device" goes too (V018), so a satellite
    # reusing the name starts with the default. Fired-timer history stays.
    await _forget_timer_scope(room_id)

    log.info(
        "satellites: admin delete room=%s purge=%s (meta=%s pairing=%s "
        "approval=%s mpd=%s captures=%d)",
        room_id, purge, removed_meta, removed_pairing, removed_approval,
        removed_mpd, removed_captures,
    )
    return {
        "room_id": room_id,
        "purged": purge,
        "deleted": bool(
            removed_meta or removed_pairing or removed_approval
            or removed_mpd.get("row")
        ),
    }


class _RoomLabelBody(BaseModel):
    room_label: str | None = Field(default=None, max_length=80)


@app.post(
    "/v1/admin/satellites/{room_id}/label",
    # Device tier: cosmetic grouping label.
    dependencies=[Depends(require_device), Depends(room_ids.require_room_id_path)],
)
async def admin_set_satellite_label(
    room_id: str, body: _RoomLabelBody
) -> dict[str, Any]:
    """Set (or clear, with null) a satellite's display room label — the
    grouping tag for several satellites sharing a physical room. Cosmetic
    metadata, daily-tier like volume/restart. 404 for a room the house
    does not have: a label never creates one (CORE-25)."""
    from domovoi.db.repositories import SatellitesRepository

    label = body.room_label.strip() if body.room_label else None
    async with session_scope() as s:
        found = await SatellitesRepository(s).set_room_label(room_id, label or None)
    if not found:
        raise HTTPException(status_code=404, detail=f"there is no room named {room_id!r}")
    return {"room_id": room_id, "room_label": label or None}


# ─── Rooms and their satellites (1.5.0) ─────────────────────────────────────
#
# A room is the place, a satellite a device in one room (V073,
# domovoi/room_devices.py). The read is the household's (the Rooms screens
# on the phones and the web); changing which device is in which room, and
# naming or removing rooms, is the admin's. Spec: docs/API_REFERENCE.md,
# "Rooms and satellites".


# The drawer's writes: the admin tier, and ids in the path that follow the
# one id rule (domovoi/room_ids.py), answered 422 before anything is read.
_ROOM_ADMIN = [Depends(require_admin_mutation), Depends(require_id_paths)]


class _RoomNameBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)


class _SatelliteNameBody(BaseModel):
    # null or blank clears the display name.
    name: str | None = Field(default=None, max_length=120)


class _MoveSatelliteBody(BaseModel):
    room_id: str | None = Field(default=None, max_length=120)
    new_room_name: str | None = Field(default=None, max_length=120)


class _MergeRoomsBody(BaseModel):
    rooms: list[str] = Field(..., min_length=1, max_length=50)


def _satellite_view(row: dict[str, Any], *, server_sha: str | None = None,
                    upgrades: dict[str, Any] | None = None,
                    sample_at: dict[str, Any] | None = None,
                    closes: dict[str, Any] | None = None) -> dict[str, Any]:
    from domovoi import link_history, room_devices, room_health

    reg = room_devices.registry(app)
    sid = row["satellite_id"]
    live = reg.satellites.get(sid)
    if live is None:
        speaker = reg.sessions.get(row["room_id"])
        live = speaker if getattr(speaker, "satellite_id", None) == sid else None
    cannot_claim = _cannot_claim(live, row["room_id"])
    synced = (getattr(app.state, "satellite_synced_sha", None) or {}).get(sid)
    # Last heard: the newest health sample (kept ones, and this process's
    # latest), else a hello after its pairing (room_health.last_heard).
    mem = (getattr(app.state, "satellite_health", None) or {}).get(sid)
    samples = [t for t in ((sample_at or {}).get(sid), _parse_iso(
        mem.get("received_at") if isinstance(mem, dict) else None)) if t is not None]
    last_seen = room_health.last_heard(
        sample_at=max(samples) if samples else None,
        hello_at=row.get("last_seen_at"), paired_at=row.get("paired_at"))
    # Ever connected: heard from, a version reported, connected now, or (a
    # device from before 1.5.0, whose id is its room's) its music player met it.
    ever_seen = (last_seen is not None or synced is not None or live is not None
                 or row.get("player_connected_at") is not None)
    # Health, defined once (domovoi/room_health.py): every reader shows
    # these fields and none works them out for itself.
    health = room_health.satellite_health(room_health.signals_for(
        app.state, satellite_id=sid, live=live, paired=bool(row.get("paired")),
        ever_seen=ever_seen, server_sha=server_sha, cannot_claim=cannot_claim,
        upgrades=upgrades or {},
    ))
    return {
        "satellite_id": sid,
        "name": row.get("name"),
        "sat_type": row.get("sat_type"),
        "board": row.get("board"),
        "paired": bool(row.get("paired")),
        "connected": live is not None,
        "speaks_for_room": live is not None and reg.sessions.get(row["room_id"]) is live,
        "output_latency_us": row.get("output_latency_us"),
        "calibrated_at": (row["calibrated_at"].isoformat()
                          if row.get("calibrated_at") is not None else None),
        # A live listener in a room that takes one turn per wake word, on
        # software that can't claim (an older phone app or image): it still
        # works, its duplicate turns are dropped, and the drawer nudges
        # "Update the app on this phone." (owner answer Q6).
        "needs_update": cannot_claim,
        # Which icon it gets (voice | phone | video; tablet reserved), the
        # code version it last synced (null: never reported), when it was
        # last heard from (its pairing's last accepted hello), and its health:
        # {state: ok|warn|down|off, reasons: [{code, label, severity}],
        # label, hears}. docs/API_REFERENCE.md, "Room and satellite health".
        "kind": room_health.satellite_kind(
            row.get("board"), row.get("sat_type"),
            getattr(live, "form_factor", None) if live is not None
            else (getattr(app.state, "satellite_form_factor", None) or {}).get(sid)),
        # What THIS device declared in its hello's `supports` (live only):
        # null when it is not connected or declared nothing (a Pi, which
        # does everything). Its controls follow this list, never its room
        # speaker's. A phone board with null offers no Restart or config.
        "supports": (satellite_abilities.session_abilities(live).declared_list()
                     if live is not None else None),
        "version": synced,
        "last_seen_at": last_seen.isoformat() if last_seen is not None else None,
        "health": health,
        # How a connected device gets the room's music, and when its voice
        # socket last closed (domovoi/link_history.py; the close is kept
        # over a restart).
        "music": link_history.music_path(app, live, sid, row["room_id"]),
        "last_close": link_history.last_close(app, sid) or (closes or {}).get(sid),
    }


def _parse_iso(value: Any) -> Any:
    from datetime import datetime, timezone

    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _cannot_claim(live: Any, room_id: str) -> bool:
    from domovoi import wake_claims

    if live is None or not getattr(live, "mic_enabled", True):
        return False
    abilities = getattr(live, "abilities", None)
    if abilities is None or abilities.allows(wake_claims.ABILITY):
        return False
    try:
        return wake_claims.arbiter(app).claim_flag(room_id)
    except Exception:  # noqa: BLE001
        return False


async def _health_sample_times() -> dict[str, Any]:
    """Each satellite's newest kept health sample time (V022), in its own
    session so a missing table can't spoil the rooms read. {} on failure."""
    try:
        async with session_scope() as s:
            rows = await s.execute(text(
                "SELECT satellite_id, max(received_at) FROM satellite_health GROUP BY satellite_id"))
            return {r[0]: r[1] for r in rows.all() if r[1] is not None}
    except Exception as e:  # noqa: BLE001
        log.debug("rooms: health sample times unavailable: %s", e)
        return {}


async def _rooms_payload(s: Any) -> dict[str, Any]:
    import time

    from domovoi import room_devices, room_health

    reg = room_devices.registry(app)
    repo = RoomsRepository(s)
    rooms = await repo.list()
    devices = (await s.execute(text(
        "SELECT s.satellite_id, s.room_id, s.name, s.sat_type, s.board, "
        "s.output_latency_us, s.calibrated_at, p.last_seen_at, p.paired_at, "
        "m.last_connected_at AS player_connected_at, "
        "(p.satellite_id IS NOT NULL) AS paired FROM satellites s "
        "LEFT JOIN satellite_pairings p USING (satellite_id) "
        "LEFT JOIN mpd_rooms m ON m.room_id = s.satellite_id ORDER BY s.satellite_id"
    ))).mappings().all()
    sample_at = await _health_sample_times()
    from domovoi import link_history

    closes = await link_history.stored_last_closes()
    # What "needs upgrade" compares against: the version the upgrade route
    # sends (cached; the snapshot reads the same), and the upgrade records.
    try:
        server_sha: str | None = await git_version.cached_current_sha()
    except Exception:  # noqa: BLE001 — no git: nobody is flagged behind
        server_sha = None
    upgrades = satellite_upgrades.view(getattr(app.state, "satellite_upgrades", {}) or {},
                                       time.time())
    by_room: dict[str, list[dict[str, Any]]] = {}
    for d in devices:
        reg.note(d["satellite_id"], d["room_id"])
        by_room.setdefault(d["room_id"], []).append(
            _satellite_view(dict(d), server_sha=server_sha, upgrades=upgrades,
                            sample_at=sample_at, closes=closes))
    out = []
    names: dict[str, list[dict[str, Any]]] = {}
    from domovoi.room_calibration import get_calibration

    cal = get_calibration(app)
    for r in rooms:
        sats = by_room.get(r["room_id"], [])
        out.append({
            "room_id": r["room_id"],
            "name": r["name"],
            "satellites": sats,
            "shared": len(sats) > 1,
            "linked_rooms": await repo.linked(r["room_id"]),
            # Speaker tuning: how many live speakers can take part, and
            # the last run's outcome (kept until the core restarts).
            "tunable_speakers": len(cal.participants(r["room_id"])),
            "calibration": cal.last.get(r["room_id"]),
            # The room's roll-up of its satellites' health:
            # {state: ok|warn|deaf|empty, label, hearing, total, problems}.
            "health": room_health.room_health([x["health"] for x in sats]),
        })
        names.setdefault(r["name"].strip().casefold(), []).append(r)
    # Rooms that share a name (label-grouped before 1.5.0): offered as a
    # merge, never merged on their own (owner answer Q11).
    offers = [{"name": rs[0]["name"], "rooms": [r["room_id"] for r in rs]}
              for rs in names.values() if len(rs) > 1]
    # Rooms whose satellites keep waking on the same "hey Domovoi": offered
    # as "can hear each other" until linked or dismissed (owner answer Q3).
    from domovoi import room_hear_suggestions

    try:
        suggest = await room_hear_suggestions.suggestions(s)
    except Exception as e:  # noqa: BLE001 — the list never fails on this
        log.warning("rooms: link suggestions unreadable: %s", e)
        suggest = []
    return {"rooms": out, "merge_offers": offers, "link_suggestions": suggest}


@app.get("/v1/admin/rooms", dependencies=[Depends(require_device_read)])
async def admin_list_rooms() -> dict[str, Any]:
    """Every room with its satellites, and the merges on offer."""
    async with session_scope() as s:
        return await _rooms_payload(s)


@app.get("/v1/admin/satellites/{satellite_id}/problems",
         dependencies=[Depends(require_admin_read), Depends(require_id_paths)])
async def admin_satellite_problems(satellite_id: str) -> dict[str, Any]:
    """What went wrong between this satellite and the house lately: the
    errors the house sent it and each time its voice socket closed
    (domovoi/link_history.py). Admin."""
    from domovoi import link_history

    # What is still queued shows on the next read: a flood of refusals
    # must not hold this one up.
    async with session_scope() as s:
        got = await link_history.history(s, satellite_id)
    got["unknown_attempts"] = link_history.unknown_attempts(app)
    return got


@app.post("/v1/admin/rooms", dependencies=[Depends(require_admin_mutation)])
async def admin_create_room(body: _RoomNameBody) -> dict[str, Any]:
    """Add an empty room ("Add a room"); its id comes from the name."""
    from domovoi import room_devices

    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="a room needs a name")
    async with session_scope() as s:
        rid = await room_devices.new_room_id(s, name)
        await RoomsRepository(s).create(rid, name)
    return {"room_id": rid, "name": name}


@app.patch("/v1/admin/rooms/{room_id}", dependencies=_ROOM_ADMIN)
async def admin_rename_room(room_id: str, body: _RoomNameBody) -> dict[str, Any]:
    """Rename a room. Its id never changes."""
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="a room needs a name")
    async with session_scope() as s:
        if not await RoomsRepository(s).rename(room_id, name):
            raise HTTPException(status_code=404, detail=f"no room {room_id!r}")
    return {"room_id": room_id, "name": name}


@app.delete("/v1/admin/rooms/{room_id}", dependencies=_ROOM_ADMIN)
async def admin_delete_room(room_id: str) -> dict[str, Any]:
    """Delete an EMPTY room (409 while it has satellites: move them
    first). Its history keeps the id.

    An older id from before the one id rule (domovoi/room_ids.py) passes
    the path check here only (so a room re-keyed from such a satellite can
    still be removed) and is refused 422 when it names no room."""
    async with session_scope() as s:
        repo = RoomsRepository(s)
        if not room_ids.is_room_id(room_id) and await repo.get(room_id) is None:
            raise HTTPException(status_code=422, detail="not a room id")
        result = await repo.delete(room_id)
    if result == "missing":
        raise HTTPException(status_code=404, detail=f"no room {room_id!r}")
    if result == "has_satellites":
        raise HTTPException(
            status_code=409, detail="the room still has satellites — move them first")
    # Its last known wake word and device facts go with it (TURN-23).
    from domovoi.streaming import forget_room_wake_state

    forget_room_wake_state(app, room_id, keep_word=False)
    return {"room_id": room_id, "deleted": True}


async def _after_moves(moves: list[tuple[str, str]]) -> list[str]:
    """Tell the registry (and through it room playout) and each moved live
    device; returns the ids that were live."""
    from domovoi import room_devices

    reg = room_devices.registry(app)
    live: list[str] = []
    for sid, room in moves:
        before = reg.satellites.get(sid)
        if before is not None and before.room_id != room:
            # No call opens on it while it moves (the end below awaits).
            before._moving = True
        if (before is not None and before.room_id != room
                and getattr(before, "dropin_peer", None) is not None):
            # A call the device is in ends before it moves, under its old
            # room's id: a call doesn't follow a device into another room
            # (a kids' room's rules are the room's), and active_dropins
            # keeps no stale row (R8M-ROOMS-2).
            try:
                await before._end_dropin(ended_by="system")
            except Exception as e:  # noqa: BLE001 — the move goes on
                log.warning("rooms: ending %s's call before its move failed: %s", sid, e)
        sess = reg.moved(sid, room)
        if before is not None:
            before._moving = False
        if sess is not None:
            live.append(sid)
            try:
                await sess.moved_to(room)
            except Exception as e:  # noqa: BLE001 — it reconnects into the new room
                log.warning("rooms: telling %s about its move failed: %s", sid, e)
    return live


@app.post("/v1/admin/rooms/{room_id}/merge", dependencies=_ROOM_ADMIN)
async def admin_merge_rooms(room_id: str, body: _MergeRoomsBody) -> dict[str, Any]:
    """Move every satellite of ``rooms`` into this room and delete those
    rooms. Only ever on an admin's request (the list offers merges). The
    moved devices drop their learned voice samples, like any move."""
    from domovoi import room_devices
    from domovoi.db.repositories import VoiceProfilesRepository

    others = [r for r in dict.fromkeys(body.rooms) if r != room_id]
    if not all(room_ids.is_room_id(r) for r in others):
        raise HTTPException(status_code=422, detail="not a room id")
    if not others:
        raise HTTPException(status_code=422, detail="name at least one other room")
    async with session_scope() as s:
        rooms = RoomsRepository(s)
        for r in (room_id, *others):
            if await rooms.get(r) is None:
                raise HTTPException(status_code=404, detail=f"no room {r!r}")
        joining = [
            d["satellite_id"] for r in others
            for d in await SatellitesRepository(s).in_room(r)
        ]
        why = await room_devices.tokenless_refusal(s, room_id, joining)
        if why is not None:
            raise HTTPException(status_code=409, detail=why)
        moved = await rooms.merge(room_id, others)
        dropped = 0
        for sid in moved:
            dropped += await VoiceProfilesRepository(s).drop_learned_by(sid)
            # Calibration belongs to the room around the device.
            await s.execute(text(
                "UPDATE satellites SET output_latency_us = NULL, calibrated_at = NULL "
                "WHERE satellite_id = :s"), {"s": sid})
    await _after_moves([(sid, room_id) for sid in moved])
    # The merged rooms are gone: so are their wake facts (TURN-23).
    from domovoi.streaming import forget_room_wake_state

    for r in others:
        forget_room_wake_state(app, r, keep_word=False)
    log.info("rooms: merged %s into %s (moved %s)", others, room_id, moved)
    return {"room_id": room_id, "merged": others, "moved_satellites": moved,
            "learned_samples_dropped": dropped}


class _LinkRoomBody(BaseModel):
    room_id: str = Field(..., min_length=1, max_length=120)


async def _after_link_change() -> None:
    """The wake groups changed: the arbiter reads the links again, and
    every live 1.5.0 device whose ``room.claim`` flag changed hears its
    ``room`` frame again."""
    from domovoi import room_devices, wake_claims

    claims = wake_claims.arbiter(app)
    try:
        await claims.refresh_links()
    except Exception as e:  # noqa: BLE001 — read again on the next hello
        log.warning("rooms: re-reading hear-links failed: %s", e)
        return
    for sess in list(room_devices.registry(app).satellites.values()):
        if not getattr(sess, "knows_rooms", False):
            continue
        told = getattr(sess, "_claim_flag_sent", None)
        if told is None or told == claims.claim_flag(sess.room_id):
            continue
        try:
            await sess._safe_send_text({"type": "room", "room": await sess._room_info()})
        except Exception as e:  # noqa: BLE001
            log.warning("rooms: telling %s its claim flag failed: %s", sess.satellite_id, e)


async def _two_rooms(s: Any, room_id: str, other: str) -> None:
    if other == room_id:
        raise HTTPException(status_code=422, detail="a room always hears itself")
    if not room_ids.is_room_id(other):
        raise HTTPException(status_code=422, detail="not a room id")
    rooms = RoomsRepository(s)
    for r in (room_id, other):
        if await rooms.get(r) is None:
            raise HTTPException(status_code=404, detail=f"no room {r!r}")


@app.post("/v1/admin/rooms/{room_id}/links", dependencies=_ROOM_ADMIN)
async def admin_link_rooms(room_id: str, body: _LinkRoomBody) -> dict[str, Any]:
    """"Rooms that can hear this one": mark two rooms as hearing each other.
    One "hey Domovoi" heard in both is then one turn (domovoi/wake_claims.py)."""
    from domovoi import room_hear_suggestions

    other = body.room_id
    async with session_scope() as s:
        await _two_rooms(s, room_id, other)
        added = await RoomsRepository(s).link(room_id, other)
        await room_hear_suggestions.forget(s, room_id, other)
        linked = await RoomsRepository(s).linked(room_id)
    await _after_link_change()
    log.info("rooms: %s and %s hear each other (%s)", room_id, other,
             "new" if added else "already")
    return {"room_id": room_id, "linked_rooms": linked, "added": added}


@app.delete("/v1/admin/rooms/{room_id}/links/{other_room_id}", dependencies=_ROOM_ADMIN)
async def admin_unlink_rooms(room_id: str, other_room_id: str) -> dict[str, Any]:
    """Two rooms no longer count as hearing each other."""
    async with session_scope() as s:
        await _two_rooms(s, room_id, other_room_id)
        removed = await RoomsRepository(s).unlink(room_id, other_room_id)
        linked = await RoomsRepository(s).linked(room_id)
    await _after_link_change()
    return {"room_id": room_id, "linked_rooms": linked, "removed": removed}


@app.post("/v1/admin/rooms/{room_id}/links/{other_room_id}/dismiss",
          dependencies=_ROOM_ADMIN)
async def admin_dismiss_link_suggestion(room_id: str, other_room_id: str) -> dict[str, Any]:
    """"Not now" on a link suggestion: that pair is never suggested again
    (linking it by hand still works)."""
    from domovoi import room_hear_suggestions

    async with session_scope() as s:
        await _two_rooms(s, room_id, other_room_id)
        await room_hear_suggestions.dismiss(s, room_id, other_room_id)
    return {"rooms": sorted((room_id, other_room_id)), "dismissed": True}


class _InviteBody(BaseModel):
    # The name a code made before used (asking again for the same code).
    name: str | None = Field(default=None, max_length=64)


@app.post("/v1/admin/rooms/{room_id}/invite", dependencies=_ROOM_ADMIN)
async def admin_invite_satellite(room_id: str, body: _InviteBody) -> dict[str, Any]:
    """"Add a satellite to the Kitchen": a unique device name for the
    enrolment payload's ``room=`` ("Kitchen 2") and the id a device makes
    of it, remembered so the approval card pre-selects this room even for
    a device that never reads ``in=`` (domovoi/room_invites.py)."""
    from domovoi import room_invites

    async with session_scope() as s:
        room = await RoomsRepository(s).get(room_id)
        if room is None:
            raise HTTPException(status_code=404, detail=f"no room {room_id!r}")
        made = await room_invites.invite(s, room_id, room["name"], name=body.name)
    return {"room_id": room_id, "room_name": room["name"], **made}


@app.post("/v1/admin/rooms/{room_id}/calibrate", dependencies=_ROOM_ADMIN)
async def admin_calibrate_room(room_id: str) -> dict[str, Any]:
    """"Tune the speakers": every speaker of the room plays a chirp in turn
    while the others listen, and each one's output latency is measured
    (domovoi/room_calibration.py). Takes a few seconds per speaker.
    ``409`` with a sentence when it cannot run (one speaker, the room
    playing, a run already going)."""
    from domovoi.room_calibration import CalibrationRefused, get_calibration

    async with session_scope() as s:
        room = await RoomsRepository(s).get(room_id)
        if room is None:
            raise HTTPException(status_code=404, detail=f"no room {room_id!r}")
        names = {d["satellite_id"]: d.get("name")
                 for d in await SatellitesRepository(s).in_room(room_id)}
    try:
        return await get_calibration(app).calibrate(room_id, names=names)
    except CalibrationRefused as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None


@app.post(
    "/v1/admin/satellites/{satellite_id}/room",
    dependencies=_ROOM_ADMIN,
)
async def admin_move_satellite(satellite_id: str, body: _MoveSatelliteBody) -> dict[str, Any]:
    """Move a satellite to another room (an existing one, or a new one by
    name). Its id never changes and its history stays where it happened;
    its learned voice samples are dropped (enrolled ones kept, owner
    answer Q7) and its speaker calibration cleared. A connected 1.5.0
    device gets a ``room`` frame; an older one is closed 1001 and comes
    back into the new room."""
    from domovoi import room_devices
    from domovoi.db.repositories import VoiceProfilesRepository

    if (body.room_id is None) == (body.new_room_name is None):
        raise HTTPException(status_code=422, detail="send room_id or new_room_name")
    if body.room_id is not None and not room_ids.is_room_id(body.room_id):
        raise HTTPException(status_code=422, detail="not a room id")
    async with session_scope() as s:
        sats = SatellitesRepository(s)
        before = await sats.room_of(satellite_id)
        if before is None:
            raise HTTPException(status_code=404, detail=f"no satellite {satellite_id!r}")
        try:
            target, _created = await _room_choice(s, body.room_id, body.new_room_name)
        except _RoomChoiceRefused as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from None
        if target is None or target == before:
            return {"satellite_id": satellite_id, "room_id": before,
                    "from_room_id": before, "moved": False,
                    "learned_samples_dropped": 0, "connected": False}
        why = await room_devices.tokenless_refusal(s, target, [satellite_id])
        if why is not None:
            raise HTTPException(status_code=409, detail=why)
        await sats.move(satellite_id, target)
        dropped = await VoiceProfilesRepository(s).drop_learned_by(satellite_id)
    live = await _after_moves([(satellite_id, target)])
    log.info("rooms: moved %s from %s to %s (%d learned samples dropped)",
             satellite_id, before, target, dropped)
    return {"satellite_id": satellite_id, "room_id": target, "from_room_id": before,
            "moved": True, "learned_samples_dropped": dropped, "connected": bool(live)}


@app.patch(
    "/v1/admin/satellites/{satellite_id}/name",
    dependencies=_ROOM_ADMIN,
)
async def admin_name_satellite(satellite_id: str, body: _SatelliteNameBody) -> dict[str, Any]:
    """Give a satellite a display name ("Kitchen phone"); null clears it."""
    name = (body.name or "").strip() or None
    async with session_scope() as s:
        if not await SatellitesRepository(s).set_name(satellite_id, name):
            raise HTTPException(status_code=404, detail=f"no satellite {satellite_id!r}")
    return {"satellite_id": satellite_id, "name": name}


#: The longest the boot's clip render may run before it is given up.
BOOT_SOUNDS_MAX_SEC = 600.0


async def _boot_sounds() -> None:
    """The boot's clip render (lifespan): never awaited by the boot itself,
    given up after BOOT_SOUNDS_MAX_SEC, and every failure only logged: no
    clip is better than no house."""
    try:
        await asyncio.wait_for(_run_sounds_regenerate(), timeout=BOOT_SOUNDS_MAX_SEC)
    except asyncio.TimeoutError:
        log.warning("canned sound regeneration ran past %.0fs at boot and was given up; "
                    "the satellites keep the clips they have", BOOT_SOUNDS_MAX_SEC)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — a clip is never worth the boot
        log.warning("canned sound regeneration raised: %s", e)


@disk_activity.noted("rendering the spoken clips")
async def _run_sounds_regenerate() -> None:
    """Render all registered voices' clips, refresh greeting phrases, and tell
    connected satellites to re-sync. Serialized by a lock so overlapping
    triggers (several voices added quickly) don't render concurrently — the
    second waits, then finds everything up to date and returns fast."""
    async with app.state.sounds_render_lock:
        log.info("sound clip regeneration: rendering all registered voices…")
        await regenerate_canned_sounds()
        # The greeting bank may have changed — refresh the cached phrases used
        # to strip a bled-in greeting from transcripts.
        app.state.greeting_phrases, app.state.greeting_clips = await load_greeting_bank()
        notified: list[str] = []
        for sess in _live_devices():
            try:
                await sess.notify_sounds_changed()
                notified.append(sess.room_id)
            except Exception as e:
                log.warning("sounds_changed notify to room=%s failed: %s", sess.room_id, e)
        log.info(
            "sound clip regeneration complete; notified %d satellite(s)", len(notified)
        )


@app.post(
    "/v1/admin/sounds/regenerate",
    # Admin tier: re-renders every voice's clips (dozens of TTS
    # calls) and pushes them to every satellite.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_sounds_regenerate() -> dict[str, Any]:
    """Kick off a re-render of the sound clips (greetings + per-voice clips)
    from the DB, then tell every connected satellite to re-sync. Called by the
    web Greetings/Voices pages after a change.

    Runs in the BACKGROUND and returns immediately: rendering a freshly-added
    voice is dozens of TTS calls and can take a minute, which would otherwise
    blow the caller's HTTP timeout and hide the work. Watch the core
    log for progress (one line per clip)."""
    app.state.sounds_render_task = asyncio.create_task(_run_sounds_regenerate())
    return {"started": True}


@app.post(
    "/v1/admin/sounds/setup-clips",
    # Admin tier, like the regenerate above; the media-prep job
    # forwards the operator's credentials when it calls this.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_render_setup_clips() -> dict[str, Any]:
    """Render the satellite's setup phrase set in the household's default
    voice. Synchronous, unlike the regenerate above.

    This exists because media prep runs in the WEB process, which may not
    import ``domovoi.clients.tts`` (design §5.1) - it tried, the import was
    refused, and every card shipped with no clips at all while the prepare
    job carried the reason in a warning nobody was looking at. The web asks
    over HTTP instead, which is how it reaches every other core capability.

    Synchronous because prepare has to COPY the result: sixteen short lines
    render in seconds, where the per-voice catalogue is dozens of calls and
    rightly runs in the background.
    """
    from domovoi.canned_sounds import render_setup_clips

    written, problems = await render_setup_clips()
    return {"written": written, "problems": problems}


class _VoiceSampleBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


@app.post(
    "/v1/admin/pronunciations/reload",
    # Admin tier: the web backend calls it after an owner edits the list,
    # with that owner's credentials.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_pronunciations_reload() -> dict[str, Any]:
    """Load the "say it like" list from the database into the converter
    (domovoi/voice_settings.py), then re-render, in the background, the
    clips whose words it changes. ``left_out``: entries it could not use."""
    from domovoi.voice_settings import apply_pronunciations

    errors = await apply_pronunciations()
    app.state.sounds_render_task = asyncio.create_task(_run_sounds_regenerate())
    return {"reloaded": True, "left_out": errors}


class _SayLikeBody(BaseModel):
    word: str = Field(..., min_length=1, max_length=48)
    say_like: str = Field(..., min_length=1, max_length=100)
    voice: str | None = Field(default=None, max_length=80)


@app.post(
    "/v1/admin/voice/say-like",
    # Device tier, like the voice sample: it synthesizes one word.
    dependencies=[Depends(require_device)],
)
async def admin_voice_say_like(body: _SayLikeBody) -> FastAPIResponse:
    """Say ``word`` the way ``say_like`` asks, without saving it: the play
    button beside a "say it like" entry. In ``voice`` (a shipped voice id)
    or the server's voice. 400 with the reason when the entry can't be used;
    the phonemes go back in ``X-Phonemes``."""
    from domovoi.clients.tts import PIPER_PINS, piper_voice_dialect
    from domovoi.phonemizer import PronunciationError, get_phonemizer

    ph = await asyncio.to_thread(get_phonemizer)
    try:
        entry = ph.resolve_pronunciation(body.word, body.say_like)
    except PronunciationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    text = body.word.strip() + "."
    if body.voice is not None and body.voice not in PIPER_PINS:
        raise HTTPException(status_code=400, detail=f"{body.voice!r} is not one of the voices")
    voice = body.voice
    if voice is None:
        from domovoi.voice_settings import server_voice

        async with session_scope() as s:
            voice = await server_voice(s)
    # In the voice's own phoneme set: the server's voice may be an
    # uploaded en-us one.
    phonemes = ph.phonemize(text, extra=[entry], dialect=piper_voice_dialect(voice))
    wav = await asyncio.to_thread(_say_phonemes_wav, phonemes, voice)
    if wav is None:
        raise HTTPException(status_code=502, detail=f"the voice {voice} could not speak")
    return FastAPIResponse(
        content=wav, media_type="audio/wav",
        headers={"X-Phonemes": quote(" | ".join(phonemes), safe="")},
    )


def _say_phonemes_wav(phonemes: list[str], voice: str) -> bytes | None:
    from domovoi.clients import tts

    try:
        v = tts._piper_voice(voice)
        pcm = v.synthesize_pcm(phonemes, settings.tts_speed)
    except Exception as e:  # noqa: BLE001 - a missing / broken voice is a 502
        log.warning("say-like preview in %s failed: %s", voice, e)
        return None
    return tts._pcm_to_wav_bytes(pcm, v.sample_rate) if pcm else None


@app.post(
    "/v1/admin/voices/sample",
    # Device tier: synthesizes one sample line.
    dependencies=[Depends(require_device)],
)
async def admin_voice_sample(body: _VoiceSampleBody) -> FastAPIResponse:
    """Synthesize a sample line (intro + random fun fact) in a registered
    voice and return it as WAV. Powers the web Voices page play button — the
    web backend proxies this since it has no TTS of its own. Live synthesis,
    so each call picks a fresh fact and needs no pre-rendered clip. 409 when
    the chain's fallback (another voice) would have answered: a sample
    plays the voice it names or nothing."""
    from domovoi.voice_sample import build_sample_text

    async with session_scope() as s:
        voice = await VoicesRepository(s).get_by_name(body.name)
    if voice is None:
        raise HTTPException(status_code=404, detail=f"no voice named {body.name!r}")

    text = build_sample_text(voice["name"])
    result = await get_tts_client().synthesize_detailed(
        text, engine=voice["engine"], voice=voice["model_ref"]
    )
    if result.engine != voice["engine"]:
        # Another rung answered (a voice that can't speak here, or one that
        # could not be fetched): that is not a sample of this voice. Say
        # why, in the owner's words, for the page's toast.
        mine = [f.split(": ", 1)[1] for f in result.failures if f.startswith(voice["engine"] + ": ")]
        why = mine[0] if mine else "another voice would answer instead"
        raise HTTPException(status_code=409, detail=f"{voice['name']} can't speak right now: {why}")
    wav = result.wav
    return FastAPIResponse(
        content=wav,
        media_type="audio/wav",
        headers={"X-Sample-Text": quote(text, safe="")},
    )


async def _admin_route_intent(
    transcript: str, room_id: str, *, request: Request | None = None,
) -> Response:
    """Re-enter the regular routing pipeline with a synthetic transcript.

    Goes through the same `intents_log` / `conversation_log` / handler
    dispatch as a voice turn — so a "play creep" admin call shows up
    in the audit trail just like the spoken version, and smart-skip
    / pending-confirmation / online gating all behave identically.

    ``Context.proven_admin`` (N1, owner D2): the dashboard's play box
    counts as a proven admin only when THIS request carries a live admin
    sign-in (``admin_auth.request_is_proven_admin``: a live Bearer). The
    routes here are device tier, and a transport control is open to a
    guest in a playing room, so the route reaching this is no proof by
    itself. Words only: the turn runs exactly as it would for a member.
    """
    probe: ConnectivityProbe = app.state.probe
    intent = Intent(transcript=transcript, room_id=room_id)
    ctx = Context(
        room_id=room_id,
        online=probe.online,
        bot_name=settings.bot_name,
        app=app,
        answerable=False,
        proven_admin=await admin_auth_mod.request_is_proven_admin(request),
    )
    async with session_scope() as s:
        return await route(intent, ctx, s)


def _admin_response_dict(response: Response) -> dict[str, Any]:
    return {
        "text": response.text,
        "matched_handler": response.matched_handler,
        "matched_path": response.matched_path,
        "music_action": response.music_action,
        "online": response.online,
    }


async def _admin_dispatch_music(
    response: Response, room_id: str, *, start_paused: bool = False,
) -> None:
    """Deliver the music_start / music_stop frame to the room's Pi — see
    ``domovoi.room_music.dispatch_music``, which voice turns that name
    another room ("play jazz in the garage") use too."""
    from domovoi.room_music import dispatch_music

    await dispatch_music(app, response, room_id, start_paused=start_paused)


@app.post(
    "/v1/admin/music/play",
    # Device tier: ordinary playback.
    dependencies=[Depends(require_device)],
)
async def admin_music_play(body: _AdminPlayBody, request: Request) -> dict[str, Any]:
    response = await _admin_route_intent(f"play {body.query}", body.room_id, request=request)
    await _admin_dispatch_music(response, body.room_id)
    return _admin_response_dict(response)


class _AdminPlayTrackBody(BaseModel):
    room_id: str
    track_id: int = Field(..., ge=1)
    # Up next (phase P4): the song starts the room's session — ``list``
    # mode when it was clicked in a list (``context``, the same shape as
    # /api/music/up-next), else ``library``. ``person_id`` is whose taste
    # the mix follows (the web hop works it out from the phone or browser
    # that asked; null = the household). ``up_next: false`` plays the song
    # alone, as before 2026-11-12.
    context: dict[str, Any] | None = None
    person_id: int | None = Field(default=None, ge=1)
    # None: the household's Music mix default (Settings → Music mix).
    autoplay: bool | None = None
    up_next: bool = True


@app.post(
    "/v1/admin/music/play-track",
    # Device tier: ordinary playback.
    dependencies=[Depends(require_device)],
)
async def admin_music_play_track(body: _AdminPlayTrackBody) -> dict[str, Any]:
    """Play a specific library_tracks row by id, bypassing the router.

    The dashboard's "Play in {room}" button on a library row already
    knows the exact track id; routing through ``/v1/admin/music/play``
    means a synthetic "play title artist" transcript runs through the
    full voice pipeline, writes to ``conversation_log`` as if the user
    had spoken, and — when the synthetic query doesn't tag-match well
    in MPD's tag DB — falls through to an external streaming provider.
    Neither of those is
    what the user asked for when they clicked a row in their own
    library.

    This endpoint:
      * looks up file metadata directly from ``library_tracks``,
      * hands the file to MPD the way ``MusicHandler._play_random`` does
        (``prepare_library_track``: the exact file first, then tag search
        → filename substring → basename), with NO external fallback,
      * answers a failure with one plain sentence in ``detail`` (no path,
        no ids) that the apps and the dashboard show as it is,
      * writes one ``intents_log`` row (``transcript='[ui] play
        library track #N'``, ``matched_handler='music'``,
        ``matched_path=NULL``) for audit, and
      * does NOT write to ``conversation_log`` — UI clicks aren't
        conversation.

    Music_start frame still goes to the Pi via the existing
    :py:func:`_admin_dispatch_music` helper so the satellite spawns
    its mpg123 just like every other admin music path.
    """
    import time

    from domovoi.clients.mpd import get_mpd_client_for, mpd_stream_url_for, prepare_library_track
    from domovoi.db.repositories import IntentLogRepository
    from domovoi.handlers.shared.play_history import record_media_play
    from domovoi.up_next import rooms as up_next_rooms
    from domovoi.up_next import service as up_next_service

    started = time.monotonic()

    context = None
    if body.up_next and body.context is not None:
        try:
            context = up_next_service.ContextIn(**body.context)
        except Exception as e:  # pydantic's ValidationError: a malformed list
            raise HTTPException(status_code=422, detail=f"context: {e}") from e

    async with session_scope() as s:
        row = await s.execute(
            text(
                """
                SELECT id, file_path, title, artist
                FROM library_tracks
                WHERE id = :id
                """
            ),
            {"id": body.track_id},
        )
        track = row.first()
        if track is not None and context is not None:
            # A list the house doesn't have is refused before the room is
            # touched (the play would otherwise start without its Up next).
            try:
                await up_next_service.build_seed(s, body.track_id, context)
            except up_next_service.SeedError as e:
                raise HTTPException(status_code=e.status, detail=e.detail) from e
    if track is None:
        raise HTTPException(
            status_code=404,
            detail="That song isn't in the library any more.",
        )
    title = track[2]
    artist = track[3]
    file_path = track[1]

    await _ensure_room_mpd(body.room_id)
    # (After the room check: an unknown room is refused as such.)
    # Its file deleted and the library not swept yet (S2-18): say so, rather
    # than let the player's database, which may still list it, try it.
    if file_path and not await asyncio.to_thread(_library_file_present, file_path):
        raise HTTPException(
            status_code=404,
            detail="That song's file isn't on this server any more.",
        )
    mpd = get_mpd_client_for(body.room_id)
    # The row's exact file first; the tag / filename / basename searches
    # only when the player refuses that path (prepare_library_track). The
    # DB's names may not be the file's own: metadata enrichment rewrites
    # titles and credits the file's tags never carried.
    song: dict[str, Any] | None = None
    try:
        song = await prepare_library_track(
            mpd, title=title, artist=artist, file_path=file_path,
        )
    except Exception as e:
        log.warning("admin play-track id=%s MPD raised: %s", body.track_id, e)
        where = await _room_spoken_name(body.room_id)
        raise HTTPException(
            status_code=502,
            detail=(
                f"The music player in {where} didn't answer. "
                "Try again in a minute."
            ),
        ) from e

    if not song:
        log.info(
            "admin play-track id=%s: the room's player has no file %r",
            body.track_id, file_path,
        )
        raise HTTPException(
            status_code=404,
            detail=await _track_not_found_detail(body.room_id, title, file_path),
        )

    latency_ms = int((time.monotonic() - started) * 1000)
    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=body.room_id,
            transcript=f"[ui] play library track #{body.track_id}",
            matched_handler="music",
            # matched_path=None: this didn't traverse the router. The
            # baseline CHECK on intents_log permits NULL, and the
            # `[ui]` transcript prefix makes the path obvious in
            # audits without burning a new enum value on a migration.
            matched_path=None,
            online=True,
            latency_ms=latency_ms,
        )
        # Play history for the "Recently played" tab (UI-initiated plays
        # bypass the router, so record explicitly here).
        await record_media_play(
            s,
            room_id=body.room_id,
            source="library",
            title=title,
            artist=artist,
            library_track_id=body.track_id,
        )

    # Up next: the room's session, with its first batch queued after the
    # song, before the room is told to play. Never fails the play.
    session_id = None
    if body.up_next:
        try:
            session_id = await up_next_rooms.start_from_request(
                body.room_id, track_id=body.track_id, context=context,
                person_id=body.person_id, autoplay=body.autoplay, client=mpd,
            )
        except Exception as e:  # noqa: BLE001 — the song plays without its Up next
            log.warning("up next: %s's session didn't start: %s", body.room_id, e)
    else:
        await up_next_rooms.end(body.room_id, "a song on its own")

    # Build a synthetic Response so _admin_dispatch_music can send
    # the music_start frame to the Pi. Reuses the same one-liner
    # every other admin music path uses.
    response = Response(
        text="ok",
        matched_handler="music",
        music_action="start",
        music_stream_url=mpd_stream_url_for(body.room_id),
    )
    await _admin_dispatch_music(response, body.room_id)

    return {
        "played": True,
        "track_id": body.track_id,
        "title": title,
        "artist": artist,
        "latency_ms": latency_ms,
        "up_next": {"session_id": session_id} if session_id else None,
    }


async def _room_spoken_name(room_id: str) -> str:
    """How a message names a room: "the garage", or its label from
    Settings → Rooms. Never fails: the id itself when the rooms can't be
    read."""
    from domovoi.handlers.shared.rooms import household_rooms, spoken_room

    try:
        async with session_scope() as s:
            for r in await household_rooms(s, app):
                if r.room_id == room_id:
                    return r.spoken
    except Exception as e:  # noqa: BLE001 — the message still goes out
        log.debug("room name for %s not read: %s", room_id, e)
    return spoken_room(room_id)


def _track_display_title(title: str | None, file_path: str | None) -> str:
    """The song's name for a message: its title, else its file's name
    without the extension or a bracketed video id. Never the path."""
    import re
    from pathlib import PurePath

    if title and title.strip():
        return " ".join(title.split())
    stem = PurePath(file_path or "").stem
    stem = " ".join(re.sub(r"\[[A-Za-z0-9_-]{11}\]", " ", stem).split())
    return stem or "that song"


async def _track_not_found_detail(room_id: str, title: str | None, file_path: str | None) -> str:
    """The 404 a play-in-a-room answers when the room's player has no file
    for the row: one plain sentence (the apps and the dashboard show it as
    it is), no path, no ids."""
    where = await _room_spoken_name(room_id)
    name = _track_display_title(title, file_path)
    return (
        f'The music player in {where} can\'t find "{name}" yet. '
        'Say "rescan my library", or try again in a minute.'
    )


def _library_file_present(file_path: str) -> bool:
    """Whether a library row's file is still there. True when the answer
    is unclear (the folder can't be read): only a file known to be gone
    stops a play."""
    import os
    from pathlib import Path

    try:
        p = Path(file_path)
        if p.exists():
            return True
        return not p.parent.exists() or not os.access(p.parent, os.R_OK)
    except OSError:
        return True


async def _ensure_room_mpd(room_id: str) -> None:
    """Make sure ``room_id``'s MPD container is up before we connect to it.

    The admin music endpoints (the dashboard's cast / play buttons) connect
    straight to the room's MPD control port. ``warm_known_rooms()`` restarts
    known rooms at boot and ``ensure_room()`` runs on satellite connect — but a
    container can still be DOWN at cast time: Docker wasn't ready when the
    core booted (the boot warm caught the error and moved on), or the
    room's satellite hasn't connected this session to trigger a connect-time
    ensure. ``get_mpd_client_for`` only reads the cached port map, so casting to
    a stopped container fails with a bare connection-refused (WinError 1225 →
    502). ``ensure_room`` is idempotent and fast when the container is already
    running, so calling it here makes a cast self-healing rather than dead.

    It never provisions a NEW room (CORE-13): a room is created by a
    satellite's accepted hello, never by a name in a URL. A room the house
    does not have — no ``mpd_rooms`` row, no pairing, no inventory row —
    answers 404 here, before a port is allocated or a container started.
    """
    if settings.use_stubs:
        return
    if not await _room_is_known(room_id):
        raise HTTPException(
            status_code=404,
            detail=(
                f"there is no room named {room_id!r} — a room appears once its "
                "device has connected (or been adopted)"
            ),
        )
    try:
        from domovoi.mpd_provisioner import ensure_room

        await ensure_room(room_id)
    except Exception as e:  # noqa: BLE001 — non-fatal; the play call surfaces 502
        log.warning("admin music: ensure_room(%s) failed: %s", room_id, e)


async def _room_is_known(room_id: str) -> bool:
    """A room this house already has (see ``_ensure_room_mpd``). The live
    port map answers for every room provisioned this boot without a query;
    anything else is looked up. A lookup that fails is a 503, never a
    silent yes."""
    from domovoi.clients import mpd as mpd_module
    from domovoi.db.repositories import SatellitesRepository

    if room_id in mpd_module._room_ports:
        return True
    try:
        async with session_scope() as s:
            return await SatellitesRepository(s).room_is_known(room_id)
    except Exception as e:  # noqa: BLE001 — fail closed, and say why
        log.warning("admin music: could not look up room %s: %s", room_id, e)
        raise HTTPException(
            status_code=503, detail="could not check that room right now"
        ) from e


class _AdminPlayTracksBody(BaseModel):
    room_id: str
    # Ordered list of library_tracks ids — the queue the browser player
    # built, handed off to a room. Capped so a runaway client can't ask MPD
    # to resolve an unbounded list in one request.
    track_ids: list[int] = Field(..., min_length=1, max_length=500)
    # Seconds into the FIRST track to start at: the client hands over a
    # song it is part-way through (the phone's or browser's current track
    # and position). Ignored when the first id is not in the library or MPD
    # could not find its file, since the position belongs to that song.
    start_sec: float = Field(0.0, ge=0, le=86400)
    # The listener had it PAUSED: the room takes the queue and waits there,
    # paused at ``start_sec``, until someone presses play (resume) — what a
    # Spotify Connect hand-off does. Before 2026-10-01 a cast from a paused
    # phone or browser started the room playing. Absent (an older client):
    # the room plays, as it always has.
    start_paused: bool = False
    # Up next (phase P4). ``up_next_session_id``: the phone's or browser's
    # session carries on in the room (its picks are in ``track_ids``; the
    # web hop checked the session is the caller's). Without one the room
    # arms a ``continue`` session for what was cast — the list named by
    # ``context``, else these songs ("this queue") — that adds similar
    # songs once the cast is nearly over. ``up_next: false``: neither.
    up_next_session_id: str | None = Field(default=None, max_length=64)
    context: dict[str, Any] | None = None
    person_id: int | None = Field(default=None, ge=1)
    # None: the household's Music mix default (Settings → Music mix).
    autoplay: bool | None = None
    up_next: bool = True


@app.post(
    "/v1/admin/music/play-tracks",
    # Device tier: ordinary playback.
    dependencies=[Depends(require_device)],
)
async def admin_music_play_tracks(body: _AdminPlayTracksBody) -> dict[str, Any]:
    """Load an arbitrary ordered list of library tracks into ``room_id``'s
    MPD queue and start playback — the browser music player's "cast this
    queue to a room" hand-off.

    Distinct from ``play-track`` (single row) and ``play-playlist`` (a DB
    playlist): here the browser owns the ordering, so we take the exact
    id list and preserve its order. Like the other UI-initiated admin
    music paths it writes ONE ``intents_log`` row (no ``conversation_log``
    — a cast isn't conversation) and records the first track as a play in
    the Recently-played tab. Subsequent in-queue advancement is MPD's own
    queue.

    The room starts on the first id, ``start_sec`` into it: a client hands
    over from where its listener is, so it sends its current track first
    (not the top of its queue) and its position with it.
    """
    import time

    from domovoi.clients.mpd import (
        MPDNotProvisioned,
        get_mpd_client_for,
        mpd_stream_url_for,
    )
    from domovoi.db.repositories import IntentLogRepository
    from domovoi.handlers.shared.play_history import record_media_play

    started = time.monotonic()

    # Load metadata for the requested ids, then re-order to match the
    # request (SELECT ... = ANY returns rows in an arbitrary order).
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, file_path, title, artist
                FROM library_tracks
                WHERE id = ANY(:ids)
                """
            ),
            {"ids": body.track_ids},
        )
        by_id = {int(r[0]): r for r in rows.all()}
    if not by_id:
        raise HTTPException(
            status_code=404,
            detail="none of the requested track_ids exist in library_tracks",
        )
    ordered = [by_id[tid] for tid in body.track_ids if tid in by_id]
    # The position is for the first REQUESTED track; when that one is gone
    # from the library the room starts the next one from its top.
    start_sec = body.start_sec if body.track_ids[0] in by_id else 0.0

    specs = [
        {
            "title": r[2] or "",
            "artist": r[3] or "",
            "file_path": r[1] or "",
        }
        for r in ordered
    ]

    await _ensure_room_mpd(body.room_id)
    # A cast that fails names the part that failed (``_MusicFailure``): the
    # room's music player on this server, or — no room has one because no
    # satellite has ever connected — the satellite. The room's satellite
    # being offline fails nothing here: the room's player takes the queue
    # and the satellite joins its stream when it connects.
    try:
        mpd = get_mpd_client_for(body.room_id)
    except MPDNotProvisioned as e:
        raise _MusicFailure(
            503,
            "no room has connected to the domovoi yet, so there's no speaker to play on",
            "satellite",
        ) from e
    try:
        queued = await mpd.prepare_tracks(specs, start_sec=start_sec)
    except Exception as e:
        log.warning("admin play-tracks MPD raised: %s", e)
        raise _music_player_down(body.room_id) from e

    if not queued:
        raise HTTPException(
            status_code=404,
            detail=(
                f"MPD couldn't find any of the {len(ordered)} requested "
                "tracks — try 'rescan my library'"
            ),
        )

    first = ordered[0]
    latency_ms = int((time.monotonic() - started) * 1000)
    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=body.room_id,
            transcript=f"[ui] cast {len(queued)} track(s) to queue",
            matched_handler="music",
            matched_path=None,
            online=True,
            latency_ms=latency_ms,
        )
        await record_media_play(
            s,
            room_id=body.room_id,
            source="library",
            title=first[2],
            artist=first[3],
            library_track_id=int(first[0]),
        )

    session_id = await _cast_up_next(body, mpd, int(first[0]))

    response = Response(
        text="ok",
        matched_handler="music",
        music_action="start",
        music_stream_url=mpd_stream_url_for(body.room_id),
    )
    await _admin_dispatch_music(response, body.room_id, start_paused=body.start_paused)

    return {
        "played": True,
        "queued": len(queued),
        "requested": len(body.track_ids),
        "latency_ms": latency_ms,
        "paused": body.start_paused,
        "up_next": {"session_id": session_id} if session_id else None,
    }


async def _cast_up_next(body: _AdminPlayTracksBody, mpd: Any, first_track_id: int) -> str | None:
    """A cast's Up next (play-tracks): the caster's own session moved to the
    room, else a ``continue`` session armed for what was cast. Never fails
    the cast."""
    from domovoi.up_next import rooms as up_next_rooms

    if not body.up_next:
        await up_next_rooms.end(body.room_id, "a cast without up next")
        return None
    if body.up_next_session_id:
        if await up_next_rooms.move_here(body.room_id, body.up_next_session_id, mpd):
            return body.up_next_session_id
    context = body.context or {
        "kind": "ids", "track_ids": list(body.track_ids), "name": "this queue",
    }
    try:
        return await up_next_rooms.start_from_request(
            body.room_id, track_id=first_track_id, context=context, person_id=body.person_id,
            autoplay=body.autoplay, client=mpd, whole_list=True,
        )
    except Exception as e:  # noqa: BLE001 — a list the house doesn't have: no Up next
        log.info("up next: the cast to %s armed nothing: %s", body.room_id, e)
        await up_next_rooms.end(body.room_id, "a cast")
        return None


# ─── Room queue editing (design: the dashboard/app queue surface) ─────────
#
# Every other admin music path REPLACES the room's queue; these edit it in
# place. MPD stays the single source of truth for what a room will play —
# these are just the operations the voice vocabulary never needed (append,
# reorder, drop one entry) exposed over HTTP.
#
# Entries are addressed by MPD **songid**, never by position: a songid is
# stable for the life of a queue entry, so "remove song 412" can't become
# "remove whatever is third now" if someone else reorders first.
#
# Provenance ("added by <device>") and the device blocklist live in the WEB
# process, which owns both tables and is the surface clients actually talk
# to. These endpoints are the mechanics; they don't know about devices.
#
# Guests (owner decisions 2026-10-10, domovoi/guest_queue.py): the read,
# add, remove and move take a caller with NO household credential too,
# while the room is playing and unless an admin banned it — decided here,
# at the moment of the request, because only this process sees MPD. Clear
# stays on the device tier. (The transport row below takes guests too.)


async def _ensure_room_mpd_unless_guest(request: Request, room_id: str) -> None:
    """``_ensure_room_mpd`` for a household caller; nothing for a guest.
    A guest got this far only because the room's player is running and
    playing (the gate looked), and nothing a guest does may provision or
    start a room's player — not even the self-healing restart."""
    if guest_activity(request) is None:
        await _ensure_room_mpd(room_id)


class _AdminQueueAddBody(BaseModel):
    # Same cap as play-tracks: a runaway client must not ask MPD to resolve
    # an unbounded list in one request.
    track_ids: list[int] = Field(..., min_length=1, max_length=500)
    # Where they go (Up next, phase P4): ``next`` right after the song
    # playing now; ``end`` (the default) after the last song somebody
    # asked for and before Up next's own picks — the end of the queue when
    # the room has no picks waiting.
    where: Literal["next", "end"] = "end"


class _AdminQueuePlayBody(BaseModel):
    song_id: int = Field(..., ge=0)


class _AdminQueueRemoveBody(BaseModel):
    song_ids: list[int] = Field(..., min_length=1, max_length=500)


class _AdminQueueMoveBody(BaseModel):
    song_id: int = Field(..., ge=0)
    to_position: int = Field(..., ge=0)


def _queue_entry_dict(entry: dict[str, Any]) -> dict[str, Any]:
    """One MPD queue entry in the shape the web layer serializes. MPD's tag
    capitalization varies by build, hence the paired lookups."""
    duration_raw = entry.get("duration") or entry.get("Time")
    try:
        duration_sec: int | None = int(float(duration_raw)) if duration_raw else None
    except (TypeError, ValueError):
        duration_sec = None
    return {
        "song_id": int(entry["id"]),
        "pos": int(entry.get("pos") or 0),
        # A relay entry's token never leaves the core (L23): the queue is
        # read by guests too.
        "file": redact_relay(str(entry.get("file", ""))),
        "title": entry.get("Title") or entry.get("title"),
        "artist": entry.get("Artist") or entry.get("artist"),
        "album": entry.get("Album") or entry.get("album"),
        "duration_sec": duration_sec,
    }


async def _current_song_id(mpd: Any) -> int | None:
    try:
        song = await mpd.current_song()
    except Exception as e:  # noqa: BLE001 — a missing currentsong isn't fatal
        log.debug("admin queue: current_song failed: %s", e)
        return None
    if not song:
        return None
    raw = song.get("id") or song.get("Id")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


async def _log_queue_edit(room_id: str, what: str) -> None:
    """One ``intents_log`` row per queue edit, like every other UI-initiated
    music path. No ``conversation_log`` row — a queue edit isn't conversation
    (same call play-tracks makes)."""
    from domovoi.db.repositories import IntentLogRepository

    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=room_id,
            transcript=f"[ui] {what}",
            matched_handler="music",
            matched_path=None,
            online=True,
            latency_ms=0,
        )


@app.get(
    "/v1/admin/music/queue/{room_id}",
    # CORE-13: the device tier's READ half, like the queue edits beside it
    # are on the device tier. It was the one music route with no gate, and
    # it starts a room's player first. The web hop forwards the caller's
    # token and cookie. A guest reads it only while the room is playing,
    # and then nothing is started (domovoi/guest_queue.py).
    dependencies=[Depends(require_device_read_or_active_room_guest), Depends(room_ids.require_room_id_path)],
)
async def admin_music_queue(room_id: str, request: Request) -> dict[str, Any]:
    """The room's live MPD queue, in order, plus which entry is playing.

    404 for a room the house does not have (``_ensure_room_mpd``): reading
    a queue never creates one. A guest asking after an idle or unknown
    room has already been refused (403) by the gate, which never says
    which of the two it was."""
    from domovoi.clients.mpd import get_mpd_client_for
    from domovoi.music_groups import describe as music_groups_describe

    await _ensure_room_mpd_unless_guest(request, room_id)
    mpd = get_mpd_client_for(room_id)
    try:
        entries = await mpd.queue_list()
    except Exception as e:
        log.warning("admin queue list MPD raised: %s", e)
        raise HTTPException(status_code=502, detail=f"MPD error: {e}") from e
    from domovoi.up_next import rooms as up_next_rooms

    items = [_queue_entry_dict(e) for e in entries]
    # Up next (P4): each entry's origin (``auto`` for a pick) and reason,
    # its library song, and the room's session. Never a person's name.
    guest = guest_activity(request) is not None
    view = await up_next_rooms.queue_view(room_id, items, with_why=not guest)
    return {
        "room_id": room_id,
        "items": items,
        "current_song_id": await _current_song_id(mpd),
        # Who this answer was given to: the web hop shows a guest's view
        # whenever the core says so (review finding 2) — it cannot tell
        # from what it forwarded alone.
        "guest": guest,
        # The shared queue this room hears (a group, domovoi/music_groups.py):
        # {id, name, host_room, rooms, group_id, everywhere}, or null. A
        # member's queue IS its host's.
        "group": music_groups_describe(room_id),
        **view,
    }


async def _insert_position(room_id: str, mpd: Any, where: str) -> int | None:
    """Where an add goes in the room's queue: ``next`` — right after the
    song playing now; ``end`` — before the first Up next pick waiting after
    it (so what somebody asked for always plays before the picks). None:
    append (nothing current, or no pick waiting)."""
    from domovoi.up_next import rooms as up_next_rooms

    entries = await mpd.queue_list()
    current = await _current_song_id(mpd)
    ids = [int(e["id"]) for e in entries if e.get("id") is not None]
    if current is None or current not in ids:
        return None
    cur = ids.index(current)
    if where == "next":
        return cur + 1
    items = [_queue_entry_dict(e) for e in entries if e.get("id") is not None]
    await up_next_rooms.queue_view(room_id, items)
    for n, it in enumerate(items):
        if n > cur and it.get("origin") == "auto":
            return n
    return None


@app.post(
    "/v1/admin/music/queue/{room_id}/add",
    # Device tier (ADD-3): the household device blocks are enforced
    # on the dashboard hop, so the core route needs a credential of
    # its own or a blocked device just calls :6370 instead. A guest
    # (no credential) adds only while the room is playing, throttled
    # per address (domovoi/guest_queue.py).
    dependencies=[Depends(require_device_or_active_room_guest), Depends(room_ids.require_room_id_path)],
)
async def admin_music_queue_add(
    room_id: str, body: _AdminQueueAddBody, request: Request
) -> dict[str, Any]:
    """APPEND library tracks to the room's queue without disturbing what's
    playing. If the room was idle with an empty queue, playback starts (and
    the satellite gets its music_start frame) — otherwise adding to a quiet
    room would look like nothing happened. Never for a guest: a guest only
    reaches a room that is playing, and if it stopped in the meantime the
    tracks are queued and the room stays as it is."""
    from domovoi.clients.mpd import get_mpd_client_for, mpd_stream_url_for
    from domovoi.handlers.shared.play_history import record_media_play

    guest = guest_activity(request) is not None
    if guest and len(body.track_ids) > GUEST_ADD_MAX_TRACKS:
        raise HTTPException(
            status_code=400,
            detail=f"a guest adds at most {GUEST_ADD_MAX_TRACKS} tracks at a time",
        )

    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, file_path, title, artist
                FROM library_tracks
                WHERE id = ANY(:ids)
                """
            ),
            {"ids": body.track_ids},
        )
        by_id = {int(r[0]): r for r in rows.all()}
    if not by_id:
        raise HTTPException(
            status_code=404,
            detail="none of the requested track_ids exist in library_tracks",
        )
    ordered = [by_id[tid] for tid in body.track_ids if tid in by_id]
    specs = [
        {"title": r[2] or "", "artist": r[3] or "", "file_path": r[1] or ""}
        for r in ordered
    ]

    await _ensure_room_mpd_unless_guest(request, room_id)
    mpd = get_mpd_client_for(room_id)
    try:
        queue_length = len(await mpd.queue_list())
        state_before = await mpd.state()
    except Exception as e:
        log.warning("admin queue add MPD raised: %s", e)
        raise HTTPException(status_code=502, detail=f"MPD error: {e}") from e
    was_empty = queue_length == 0
    if guest and queue_length + len(specs) > GUEST_QUEUE_MAX_ENTRIES:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{room_id}'s queue is full for a guest ({GUEST_QUEUE_MAX_ENTRIES} "
                "songs) — pair this phone to add more"
            ),
        )
    position: int | None = None
    if not was_empty:
        try:
            position = await _insert_position(room_id, mpd, body.where)
        except Exception as e:  # noqa: BLE001 — appended, as before P4
            log.debug("admin queue add: no insert position (%s); appending", e)
    try:
        if position is None:
            queued = await mpd.queue_add_tracks(specs)
        else:
            queued = await mpd.queue_add_tracks(specs, position=position)
    except Exception as e:
        log.warning("admin queue add MPD raised: %s", e)
        raise HTTPException(status_code=502, detail=f"MPD error: {e}") from e

    if not queued:
        raise HTTPException(
            status_code=404,
            detail=(
                f"MPD couldn't find any of the {len(ordered)} requested "
                "tracks — try 'rescan my library'"
            ),
        )

    started = False
    if was_empty and state_before == "stop" and not guest:
        try:
            # Paused on the first added track, as every start path leaves
            # MPD: the music_start below opens the stream and the satellite's
            # music_ready unpauses it. (This used to call `resume`, which is
            # `pause 0` — a no-op on a stopped MPD, so the room stayed silent
            # while the call reported started.)
            started = await mpd.start_paused()
        except Exception as e:  # noqa: BLE001 — the tracks ARE queued
            log.warning("admin queue add: start failed: %s", e)

    await _log_queue_edit(room_id, f"queue add {len(queued)} track(s)")
    if started:
        first = ordered[0]
        async with session_scope() as s:
            await record_media_play(
                s,
                room_id=room_id,
                source="library",
                title=first[2],
                artist=first[3],
                library_track_id=int(first[0]),
            )
        response = Response(
            text="ok",
            matched_handler="music",
            music_action="start",
            music_stream_url=mpd_stream_url_for(room_id),
        )
        await _admin_dispatch_music(response, room_id)

    return {
        "queued": [
            {"song_id": e["id"], "file": e.get("file", "")}
            for e in queued
            if e.get("id") is not None
        ],
        "requested": len(body.track_ids),
        "started": started,
        "position": position,
    }


@app.post(
    "/v1/admin/music/queue/{room_id}/play",
    # The queue's "play this one" (Up next P4): a jump, on the tier of the
    # skip it is a kind of — the device tier, and a guest while the room is
    # playing, unless an admin banned it (domovoi/guest_queue.py).
    dependencies=[Depends(require_device_or_active_room_guest), Depends(room_ids.require_room_id_path)],
)
async def admin_music_queue_play(
    room_id: str, body: _AdminQueuePlayBody, request: Request
) -> dict[str, Any]:
    """Play queue entry ``song_id`` now (MPD ``playid``): a real jump
    within the queue the room has, where a client used to re-cast the rest
    of its own copy (the browser) or move the entry up and skip (the app).
    The song that was playing ends as a skip (the listening history).

    A room that was stopped is left paused on the entry and told to play
    (the stream handshake resumes it) — a household caller's; a guest only
    reaches a playing room. 404 when the entry is gone (played off the
    queue, removed by someone else)."""
    from domovoi import music_listens
    from domovoi.clients.mpd import get_mpd_client_for, mpd_stream_url_for
    from domovoi.music_pause import note_paused_by_person

    guest = guest_activity(request) is not None
    await _ensure_room_mpd_unless_guest(request, room_id)
    mpd = get_mpd_client_for(room_id)
    try:
        state_before = await mpd.state()
    except Exception as e:
        log.warning("admin queue play MPD raised: %s", e)
        raise _music_player_down(room_id) from e
    if guest and state_before == "stop":
        # The gate saw the room playing; it stopped since. A guest never
        # starts a stopped room, and MPD's playid would.
        raise HTTPException(status_code=403, detail=admin_auth_mod.GUEST_ROOM_IDLE_DETAIL)
    try:
        current = await _current_song_id(mpd)
        start = state_before == "stop" and not guest
        if current is not None and current != body.song_id and state_before != "stop":
            music_listens.note_skip(room_id)
        played = await mpd.play_id(body.song_id, paused=start)
    except Exception as e:
        log.warning("admin queue play MPD raised: %s", e)
        raise _music_player_down(room_id) from e
    if not played:
        raise HTTPException(
            status_code=404,
            detail=(
                f"song {body.song_id} isn't in {room_id}'s queue "
                "(already played, or someone else removed it)"
            ),
        )
    # MPD plays the entry it moved to, paused or not: a person's pause no
    # longer describes the room.
    note_paused_by_person(app, room_id, False)
    await _log_queue_edit(room_id, f"queue play {body.song_id}")
    if start:
        await _admin_dispatch_music(
            Response(text="ok", matched_handler="music", music_action="start",
                     music_stream_url=mpd_stream_url_for(room_id)),
            room_id,
        )
    return {"played": True, "song_id": body.song_id, "started": start}


@app.post(
    "/v1/admin/music/queue/{room_id}/remove",
    # Device tier (ADD-3), like queue add — and a guest the same way.
    dependencies=[Depends(require_device_or_active_room_guest), Depends(room_ids.require_room_id_path)],
)
async def admin_music_queue_remove(
    room_id: str, body: _AdminQueueRemoveBody, request: Request
) -> dict[str, Any]:
    """Drop entries by songid. Ids MPD no longer has are reported as skipped
    rather than failing the request — two people pruning the same queue
    shouldn't hand either of them an error they can act on.

    A guest may not drop the entry that is playing now: MPD would move on
    to the next one — a skip by the back door, past the transport route's
    own gate (the guest has the skip button for that). The whole request
    is refused (403) rather than trimmed, so nothing a guest asked for
    happens behind their back."""
    from domovoi.clients.mpd import get_mpd_client_for

    activity = guest_activity(request)
    if activity is not None and len(body.song_ids) > GUEST_REMOVE_MAX_IDS:
        raise HTTPException(
            status_code=400,
            detail=f"a guest removes {GUEST_REMOVE_MAX_IDS} song at a time",
        )
    if (
        activity is not None
        and activity.song_id is not None
        and activity.song_id in set(body.song_ids)
    ):
        raise HTTPException(status_code=403, detail=GUEST_PLAYING_ENTRY_DETAIL)
    await _ensure_room_mpd_unless_guest(request, room_id)
    mpd = get_mpd_client_for(room_id)
    try:
        removed = await mpd.queue_remove(body.song_ids)
    except Exception as e:
        log.warning("admin queue remove MPD raised: %s", e)
        raise HTTPException(status_code=502, detail=f"MPD error: {e}") from e
    await _log_queue_edit(room_id, f"queue remove {len(removed)} track(s)")
    return {
        "removed": removed,
        "skipped": [sid for sid in body.song_ids if sid not in set(removed)],
    }


@app.post(
    "/v1/admin/music/queue/{room_id}/move",
    # Device tier (ADD-3), like queue add — and a guest the same way.
    dependencies=[Depends(require_device_or_active_room_guest), Depends(room_ids.require_room_id_path)],
)
async def admin_music_queue_move(
    room_id: str, body: _AdminQueueMoveBody, request: Request
) -> dict[str, Any]:
    """Reorder: move ``song_id`` to absolute position ``to_position``.
    Moving an entry never changes what is playing, so a guest may move
    any of them, the one playing now included."""
    from domovoi.clients.mpd import get_mpd_client_for

    await _ensure_room_mpd_unless_guest(request, room_id)
    mpd = get_mpd_client_for(room_id)
    try:
        moved = await mpd.queue_move(body.song_id, body.to_position)
    except Exception as e:
        log.warning("admin queue move MPD raised: %s", e)
        raise HTTPException(status_code=502, detail=f"MPD error: {e}") from e
    if not moved:
        raise HTTPException(
            status_code=404,
            detail=(
                f"song {body.song_id} isn't in {room_id}'s queue "
                "(already played, or someone else removed it)"
            ),
        )
    await _log_queue_edit(room_id, f"queue move {body.song_id}")
    return {"moved": True, "song_id": body.song_id, "to_position": body.to_position}


@app.post(
    "/v1/admin/music/queue/{room_id}/clear",
    # Device tier (ADD-3), like queue add. NOT a guest's: clearing stops
    # the room (domovoi/guest_queue.py).
    dependencies=[Depends(require_device), Depends(room_ids.require_room_id_path)],
)
async def admin_music_queue_clear(room_id: str) -> dict[str, Any]:
    """Empty the queue and stop the room. The satellite gets its music_stop
    frame so mpg123 exits instead of sitting on a silent stream."""
    from domovoi.clients.mpd import get_mpd_client_for

    await _ensure_room_mpd(room_id)
    mpd = get_mpd_client_for(room_id)
    try:
        await mpd.queue_clear()
    except Exception as e:
        log.warning("admin queue clear MPD raised: %s", e)
        raise HTTPException(status_code=502, detail=f"MPD error: {e}") from e
    await _log_queue_edit(room_id, "queue clear")
    from domovoi.up_next import rooms as up_next_rooms

    await up_next_rooms.end(room_id, "the queue was cleared")
    await _admin_dispatch_music(
        Response(text="ok", matched_handler="music", music_action="stop"), room_id
    )
    return {"cleared": True, "room_id": room_id}


@app.get(
    "/v1/admin/music/up-next/room/{room_id}",
    # Read like the room's queue: the device tier's read half, and a guest
    # while the room is playing (domovoi/guest_queue.py).
    dependencies=[Depends(require_device_read_or_active_room_guest), Depends(room_ids.require_room_id_path)],
)
async def admin_up_next_room(room_id: str, request: Request) -> dict[str, Any]:
    """``{session}``: the room's active Up next session (the ``Session``
    shape of /api/music/up-next), or null. A guest's answer leaves out whose
    taste it follows (``person``)."""
    from domovoi.up_next import rooms as up_next_rooms
    from domovoi.up_next import service as up_next_service
    from domovoi.up_next import store as up_next_store

    guest = guest_activity(request) is not None
    async with session_scope() as s:
        st = await up_next_store.active_for(s, up_next_rooms.target_for(room_id))
        if st is None:
            return {"session": None}
        return {"session": await up_next_service.session_json(s, st, with_person=not guest)}


class _AdminAddByQueryBody(BaseModel):
    room_id: str
    query: str = Field(..., min_length=1, max_length=500)
    artist: str | None = None
    attach_to_playlist_id: int | None = Field(None, ge=1)


@app.post(
    "/v1/admin/music/add-by-query",
    # Device tier: queues an acquisition the fulfiller will fetch.
    # (The by-URL sibling keeps its own outbound-fetch tier.)
    dependencies=[Depends(require_device)],
)
async def admin_music_add_by_query(body: _AdminAddByQueryBody) -> dict[str, Any]:
    """Queue a *generic* media acquisition by free-text query (design
    §4.8/§4.11). This endpoint exists even with no media provider
    installed — the row waits ``pending`` and the response carries the
    graceful-absence copy; installing a fulfiller later drains the
    backlog. Provider-specific search/play UI ships as plugin routers
    under ``/v1/plugins/<slug>/...``, never here.
    """
    from domovoi.db.repositories import IntentLogRepository

    async with session_scope() as s:
        result = await ACQUISITIONS.enqueue(
            s,
            kind="query",
            text=body.query,
            metadata={"title": body.query, "artist": body.artist},
            requested_by="web",
            attach_to_playlist_id=body.attach_to_playlist_id,
        )
        await IntentLogRepository(s).log(
            room_id=body.room_id,
            transcript=f"[ui] add by query: {body.query}",
            matched_handler="music", matched_path=None, online=True,
            latency_ms=None,
        )
    availability = ACQUISITIONS.availability()
    return {
        "queued": result.outcome == "enqueued",
        "outcome": result.outcome,
        "message": result.user_message,
        "already_in_library": result.outcome == "already_in_library",
        "already_downloading": result.outcome == "duplicate",
        "acquisition_id": (
            result.acquisition.id if result.acquisition else result.duplicate_of_id
        ),
        "fulfiller_available": availability.can_fulfill_query,
        "title": body.query,
    }


class _AdminAddByUrlBody(BaseModel):
    room_id: str
    url: str = Field(..., min_length=1, max_length=2000)
    title: str | None = Field(None, max_length=300)
    dedup_key: str | None = Field(None, max_length=200)
    attach_to_playlist_id: int | None = Field(None, ge=1)


@app.post("/v1/admin/music/add-by-url")
async def admin_music_add_by_url(
    body: _AdminAddByUrlBody, request: Request
) -> dict[str, Any]:
    """Queue a media acquisition for an EXACT external URL (design §4.8).

    Unlike add-by-query (which lets the fulfiller re-search and can
    resolve a *different* upload), this fetches the precise item the
    caller has a URL for — the Recently-played tab's "+ add to library"
    passes the original URL plus a provider-namespaced ``dedup_key`` so
    repeat clicks / in-flight rows don't queue duplicates. The fuzzy
    library-title layer is deliberately skipped: the caller picked this
    specific item, so a similar-but-different library track must not
    block it.

    SECURITY (§7.3 outbound-fetch tier): url-kind enqueues trigger
    provider code against caller-chosen URLs (SSRF + hostile-input-to-
    extractor surface), so this endpoint requires an admin session OR a
    URL a registered fulfiller's ``url_matcher`` allowlist recognizes,
    plus a per-source rate limit for the unauthenticated path.

    That decides WHO may ask. WHERE the URL may point is decided the way
    it is for every other URL the server will fetch (CORE-16), and an
    admin session passes neither of these:

    * under the "No internet" answer it is refused now (409, the
      internet-off refusal), rather than queued to start fetching the
      moment the answer changes;
    * ``net_safety.check_outbound_url`` in store mode (the fulfiller
      fetches later, so a name that does not resolve right now may still
      be saved): a non-http(s) scheme, ``localhost``, or a host that is or
      resolves to a loopback / private / link-local address is a 400.
    """
    from domovoi import egress, net_safety
    from domovoi.db.repositories import IntentLogRepository

    # Security review round 7 (R7-ROUTE-8): a caller with NO credential (a
    # guest) is held to what "add one link" means. Asked first, before the
    # per-source limiter is spent: a guest's request must say it came from
    # the dashboard or the app (X-Requested-With / X-Domovoi-Device-Id),
    # because a page on another site can make a member's browser send a
    # "simple" cross-site POST to this port with no preflight, exactly as
    # the guest queue routes were given after the 2026-10-11 review.
    guest = (
        await check_admin_request(request) != "ok"
        and await admin_auth_mod.check_device_request(request)
        not in ("ok", "admin", "pre-setup")
    )
    if guest:
        admin_auth_mod.assert_guest_same_site(request)

    decision = await check_outbound_fetch(
        request, body.url,
        url_allowed_by_fulfillers=ACQUISITIONS.url_allowed_by_fulfillers,
    )
    if not decision.allowed:
        raise HTTPException(status_code=decision.status, detail=decision.detail)
    if egress.internet_turned_off():
        raise egress.http_exception("add by URL")
    reason = await net_safety.acheck_outbound_url(body.url, require_resolution=False)
    if reason is not None:
        raise HTTPException(
            status_code=400, detail=f"refusing this URL — {reason}"
        )

    requested_by = "web"
    dedup_key = body.dedup_key
    attach_to_playlist_id = body.attach_to_playlist_id
    room_id = body.room_id
    log_line = f"[ui] add by url: {body.title or body.url}"
    if not decision.admin and guest:
        # A caller with no household credential is counted on its own, so
        # it cannot fill the household's share of waiting link adds, and
        # its dedup key is the link itself (a chosen key could claim
        # another add's place in the queue).
        requested_by = "web:guest"
        dedup_key = "url:" + hashlib.sha256(body.url.encode("utf-8")).hexdigest()
        # R7-ROUTE-8: adding to a playlist is a device-tier write
        # everywhere else, and a guest's words don't go into a room's
        # activity: a fixed line, under no room.
        attach_to_playlist_id = None
        room_id = ""
        log_line = "[ui] add by url (guest)"

    async with session_scope() as s:
        if not decision.admin:
            # Without an admin session this adds one song at a time, never
            # a backlog: past the cap of link adds waiting, it is refused
            # until some finish (each one also runs under the acquisition
            # budget, domovoi/acquisitions.py).
            waiting = (
                await s.execute(
                    text(
                        "SELECT COUNT(*) FROM media_acquisitions "
                        "WHERE kind = 'url' AND requested_by = :by "
                        "AND status IN ('pending', 'claimed')"
                    ),
                    {"by": requested_by},
                )
            ).scalar_one()
            if int(waiting) >= settings.acquisition_open_url_pending_cap:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Too many links are waiting to download. Try again "
                        "when some have finished."
                    ),
                )
        result = await ACQUISITIONS.enqueue(
            s,
            kind="url",
            text=body.url,
            metadata={"title": body.title} if body.title else {},
            requested_by=requested_by,
            dedup_key=dedup_key,
            attach_to_playlist_id=attach_to_playlist_id,
            skip_library_dedup=True,
        )
        await IntentLogRepository(s).log(
            room_id=room_id,
            transcript=log_line,
            matched_handler="music", matched_path=None, online=True,
            latency_ms=None,
        )
    availability = ACQUISITIONS.availability()
    return {
        "queued": result.outcome == "enqueued",
        "outcome": result.outcome,
        "message": result.user_message,
        "already_in_library": False,
        "already_downloading": result.outcome == "duplicate",
        "acquisition_id": (
            result.acquisition.id if result.acquisition else result.duplicate_of_id
        ),
        "fulfiller_available": availability.can_fulfill_url,
        "title": body.title,
    }


@app.get("/v1/acquisitions", dependencies=[Depends(require_device_read)])
async def list_acquisitions(
    request: Request, status: str | None = None, limit: int = 50
) -> dict[str, Any]:
    """Generic read view of the acquisition queue (design §4.8) — the
    web "Downloads"-style page renders this; provider plugins layer
    richer state on top from their own routers. A household read since
    security review round 7 (what the household asked to download, and
    when); a caller who is not admin reads each row through
    :func:`domovoi.acquisitions.redact_for_household`. The web process's
    availability hop presents the household token."""
    limit = max(1, min(int(limit), 200))
    where = "WHERE status = :status" if status else ""
    async with session_scope() as s:
        rows = (
            await s.execute(
                text(
                    f"""
                    SELECT id, kind, text, metadata, requested_by, origin_ref,
                           attach_to_playlist_id, status, claimed_by, attempts,
                           error, requested_at, completed_at
                    FROM media_acquisitions {where}
                    ORDER BY requested_at DESC
                    LIMIT :limit
                    """
                ),
                {"status": status, "limit": limit} if status else {"limit": limit},
            )
        ).all()
    availability = ACQUISITIONS.availability()
    admin = await admin_auth_mod.check_admin_request(request) in ("ok", "pre-setup", "cookie-only")
    shown = (lambda row: row) if admin else redact_for_household
    return {
        "acquisitions": [
            shown({
                "id": int(r.id), "kind": r.kind, "text": r.text,
                "metadata": dict(r.metadata or {}),
                "requested_by": r.requested_by, "origin_ref": r.origin_ref,
                "attach_to_playlist_id": r.attach_to_playlist_id,
                "status": r.status, "claimed_by": r.claimed_by,
                "attempts": int(r.attempts), "error": r.error,
                "requested_at": (
                    r.requested_at.isoformat() if r.requested_at else None
                ),
                "completed_at": (
                    r.completed_at.isoformat() if r.completed_at else None
                ),
            })
            for r in rows
        ],
        "fulfillers": availability.fulfillers,
        "can_fulfill_query": availability.can_fulfill_query,
        "can_fulfill_url": availability.can_fulfill_url,
    }


class _UrlAllowedBody(BaseModel):
    # 500 is the recently-played page's own cap (that route's `limit` is
    # `le=500`), so the one caller never has to ask twice.
    urls: list[str] = Field(default_factory=list, max_length=500)


@app.post(
    "/v1/acquisitions/url-allowed",
    dependencies=[Depends(require_device)],
)
async def acquisitions_url_allowed(body: _UrlAllowedBody) -> dict[str, Any]:
    """Which of these URLs a registered fulfiller's ``url_matcher``
    allowlist recognizes — the question add-by-url's §7.3 outbound-fetch
    gate asks of a caller that is NOT an admin session
    (``check_outbound_fetch``, admin_auth.py:1963-1995).

    This exists so a client can draw an honest "+ add to library" (D55,
    owner decision 2026-11-03: "no fulfiller means no button and no
    error"). ``can_fulfill_url`` from ``GET /v1/acquisitions`` is the
    registry-wide answer — something url-kind is installed — and that is
    too weak for a phone holding only a device token: that caller also
    needs THIS url to match, or its press returns a 403 it can do nothing
    about. The allowlist is each fulfiller's own callable, live registry
    state, so no other process can compute it; the web hop asks here and
    gates ``can_add`` on the answer (``web/backend/api/satellites.py``'s
    recently-played route).

    Batched: the caller has a page of rows, and one request per row would
    be a round trip each. Repeats collapse — the answer is keyed by url.

    SECURITY — the DEVICE tier, and a worker thread. What this route runs
    is third-party code: every url goes through each registered
    fulfiller's ``url_matcher``, a plugin callable the core does not
    control, cannot time out, and must not take on trust (a matcher that
    raises is already ``false``, logged by
    ``ACQUISITIONS.url_allowed_by_fulfillers`` — but one that is merely
    slow, a backtracking regex over a page of 500 urls, would hold the
    event loop and with it voice, satellites and timers). So:

    * ``require_device`` — the household token or an admin Bearer, which
      is what the one caller holds: the web process asks on its OWN
      behalf (``service_auth_headers``), because the answer is registry
      state, the same for every caller, and the per-caller half of
      add-by-url's gate (admin session or not) is decided at the web hop.
      An unauthenticated LAN client gets nothing from here. This is the
      one way it differs from its sibling ``GET /v1/acquisitions``, which
      names the installed ``fulfillers`` without running any of them;
    * the whole batch runs in a worker thread
      (``asyncio.to_thread``), so a pathological matcher costs one thread
      and not the loop.

    Still no side effects: no outbound fetch, no queue row, and it does
    NOT spend add-by-url's per-source rate limit, so asking cannot use up
    a caller's budget for pressing. A url nothing recognizes is simply
    ``false``.
    """
    def _answer() -> dict[str, bool]:
        return {u: ACQUISITIONS.url_allowed_by_fulfillers(u) for u in body.urls}

    return {"allowed": await asyncio.to_thread(_answer)}


# ─── Plugin runtime introspection (design §4.14, §12) ─────────────────────


@app.get("/v1/capabilities")
async def capabilities() -> dict[str, Any]:
    """Live capability registry: which capability slugs are provided and
    by whom (what the web "+add" affordance and Android gate on)."""
    return {
        "capabilities": {
            name: sorted(CAPABILITIES.providers_for(name))
            for name in CAPABILITIES.names()
        }
    }


@app.get("/v1/plugins")
async def list_plugins(request: Request) -> dict[str, Any]:
    """Plugin registry rows (open read; design §12). ``pending_restart`` is
    ``{slug, from_version, to_version, since, where}`` for an upgrade whose
    new code loads at the next restart, else null. ``worker_notes`` is what
    the plugin's running workers say about themselves (``[{worker, note}]``,
    e.g. the radio fingerprinter's pause), empty when they say nothing.

    Security review round 7 (R7-ROUTE-5): ``last_error`` (the core's
    exception text) and ``worker_notes`` go to an admin, or anyone before
    setup, only; anyone else reads :data:`PLUGIN_ERROR_OPEN` for a plugin
    that failed, and no notes."""
    from domovoi.plugins_runtime.loader import LOADER
    from domovoi.plugins_runtime.update_check import PLUGIN_ERROR_OPEN, plugin_details_visible
    from domovoi.plugins_runtime.workers import WORKERS

    details = await plugin_details_visible(request)

    async with session_scope() as s:
        rows = (
            await s.execute(
                text(
                    """
                    SELECT slug, name, version, publisher, enabled, bundled,
                           install_source, status, last_error, installed_at,
                           updated_at
                    FROM plugins ORDER BY slug
                    """
                )
            )
        ).all()
    return {
        "plugins": [
            {
                "slug": r.slug, "name": r.name, "version": r.version,
                "publisher": r.publisher, "enabled": bool(r.enabled),
                "bundled": bool(r.bundled), "install_source": r.install_source,
                "status": r.status,
                "last_error": (
                    r.last_error if details
                    else (PLUGIN_ERROR_OPEN if r.last_error else None)
                ),
                "installed_at": r.installed_at.isoformat() if r.installed_at else None,
                "updated_at": r.updated_at.isoformat() if r.updated_at else None,
                "pending_restart": LOADER.pending_restart.get(r.slug),
                "worker_notes": WORKERS.notes(r.slug) if details else [],
            }
            for r in rows
        ]
    }


@app.get("/v1/plugins/{slug}/status")
async def plugin_status(slug: str, request: Request) -> dict[str, Any]:
    """Per-plugin live status (design §4.14): registry row + handlers
    registered under the slug. Worker/startup-hook live state is
    scaffolded here and filled in by the worker-registry stage — the
    shape is stable API. Error text (``last_error``, each worker's
    ``last_error`` and ``note``, each hook's ``error``) only for an admin
    or before setup, as ``GET /v1/plugins`` (R7-ROUTE-5)."""
    from domovoi.plugins_runtime.update_check import PLUGIN_ERROR_OPEN, plugin_details_visible

    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    "SELECT slug, name, version, enabled, status, last_error "
                    "FROM plugins WHERE slug = :slug"
                ),
                {"slug": slug},
            )
        ).first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"plugin {slug!r} not found")
    plugin_handlers = [
        {
            "name": h.name,
            "band": h.priority_band,
            "fast_path_count": len(h.fast_paths),
            "registered": True,
        }
        for h in HANDLERS
        if h.plugin_slug == slug
    ]
    from domovoi.plugins_runtime.loader import LOADER
    from domovoi.plugins_runtime.workers import WORKERS

    live = WORKERS.status(slug)
    details = await plugin_details_visible(request)

    # R7-RUNTIME-5 (folded into R7-ROUTE-5): a worker's or hook's last
    # exception text can carry a request URL with a key in it, or a SQL
    # statement. An admin reads it cut to 500 characters; anyone else a
    # fixed "failed", and no worker note.
    def _hide(entry: dict[str, Any], error_key: str) -> dict[str, Any]:
        out = dict(entry)
        if out.get(error_key):
            out[error_key] = str(out[error_key])[:500] if details else PLUGIN_ERROR_OPEN
        if "note" in out and not details:
            out["note"] = None
        return out

    live = {
        "workers": [_hide(w, "last_error") for w in live["workers"]],
        "startup_hooks": [_hide(h, "error") for h in live["startup_hooks"]],
    }
    return {
        "slug": row.slug,
        "name": row.name,
        "version": row.version,
        "enabled": bool(row.enabled),
        "status": row.status,
        "last_error": (
            row.last_error if details
            else (PLUGIN_ERROR_OPEN if row.last_error else None)
        ),
        # An upgrade staged for restart: the row is the new version, the
        # handlers and workers below are empty until the restart loads it.
        "pending_restart": LOADER.pending_restart.get(row.slug),
        "handlers": plugin_handlers,
        # Live per-worker / per-startup-hook state from the declarative
        # worker registry (design §4.14 — stable API keys).
        "workers": live["workers"],
        "startup_hooks": live["startup_hooks"],
    }


@app.get(
    "/v1/admin/config",
    # §7.3: config READS are gated too (plugin config carries secrets).
    # GETs may render via the dashboard cookie; Bearer also accepted.
    # CORE-6: what the answer CONTAINS depends on which of the two the
    # caller presented — see below.
    dependencies=[Depends(require_admin_read)],
)
async def admin_get_config(
    request: Request,
    section: str | None = Query(
        default=None,
        description=(
            "Ask for one section only. 'advanced' is the infrastructure "
            "block (database URL, ports, paths) and needs an admin Bearer."
        ),
    ),
) -> dict[str, Any]:
    """Editable-config registry joined with the live settings values, for
    the web settings gear. The web backend passes this through rather than
    reading its own (separate-process, stale) settings copy.

    CORE-6 — two things depend on HOW the caller authenticated, because
    cookies are host-scoped rather than port-scoped and the pre-setup
    grace means "anyone on the LAN":

    * secret values (``config_schema.SECRET_SETTING_NAMES``: the database
      URL and the third-party keys) read back as a mask unless the caller
      presented an admin Bearer;
    * the ``advanced`` section — the infrastructure knobs — is included
      only for a Bearer (or a pre-setup install, which has no credential
      to present yet). ``?section=advanced`` from a cookie-only caller is
      a 401 rather than a silently empty list, so the dashboard can say
      "sign in to see these" instead of showing nothing.

    ``advanced_available`` tells the page which of those it got.

    A write-only secret (``config_schema.WRITE_ONLY_SETTING_NAMES``: the
    AcoustID key) is never read back at all: an admin — the Bearer or
    the dashboard cookie — gets the mask and ``is_set``, and any other
    caller (the pre-setup grace) doesn't get the row.
    """
    import os

    from domovoi import internet_profile
    from domovoi.config import PROFILE_FIELD_NAMES
    from domovoi.config_schema import EDITABLE_FIELDS, mask_secret, widget_payload

    wants = (section or "").strip().lower() or None
    if wants not in (None, "common", "advanced"):
        raise HTTPException(
            status_code=422, detail="section must be 'common' or 'advanced'"
        )

    auth = await check_admin_request(request)
    full_read = auth == "ok"            # a live admin Bearer
    admin_reader = auth in ("ok", "cookie-only")   # an admin, live or view-only
    advanced_ok = full_read or auth == "pre-setup"
    if wants == "advanced" and not advanced_ok:
        raise HTTPException(
            status_code=401,
            detail=(
                "the advanced section needs an admin session — sign in "
                "with Authorization: Bearer to read it"
            ),
        )

    # The internet answer: which rows follow it right now (in the profile,
    # the answer set, nobody pinned the key by hand) and which keys the
    # process environment pins (read-only in the dashboard).
    answered = bool(settings.internet_access)
    hand_set = internet_profile.hand_set_fields()
    environ_keys = {k.upper() for k in os.environ}
    fields = []
    for spec in EDITABLE_FIELDS:
        if wants is not None and spec.section != wants:
            continue
        if spec.section == "advanced" and not advanced_ok:
            continue
        if spec.write_only and not admin_reader:
            continue
        value = getattr(settings, spec.name, None)
        if spec.write_only:
            value = str(value or "").strip()
        masked = bool(spec.secret and (spec.write_only or not full_read))
        in_profile = spec.name in PROFILE_FIELD_NAMES
        fields.append(
            {
                "name": spec.name,
                "label": spec.label,
                "group": spec.group,
                "section": spec.section,
                "tier": spec.tier,
                "type": spec.type,
                "min": spec.min,
                "max": spec.max,
                "choices": spec.choices,
                "unit": spec.unit,
                "help": spec.help,
                # How far an arrow press moves a number (config_schema
                # effective_step), and a slider with words for its ends.
                **widget_payload(spec),
                "secret": spec.secret,
                # ``masked`` says the value in this row is the mask, not
                # the setting — the page renders it read-only rather than
                # letting someone save the mask back over the real value.
                "masked": masked,
                "value": mask_secret(value) if masked else value,
                # Write-only: the page offers "paste a new one" and "clear",
                # never the value; ``is_set`` is all it learns about it.
                "write_only": spec.write_only,
                "is_set": bool(value) if spec.write_only else None,
                "choice_labels": spec.choice_labels,
                # Greyed with "needs internet" under INTERNET_ACCESS=never.
                "needs_internet": spec.needs_internet,
                "needs_internet_choices": list(spec.needs_internet_choices),
                # Its default follows the internet answer (config.PROFILE_DEFAULTS)…
                "internet_profile": in_profile,
                # …and right now it does: answered, and not pinned by hand.
                "follows_internet": in_profile and answered and spec.name not in hand_set,
                "set_in_environment": spec.name.upper() in environ_keys,
            }
        )
    # One group per plugin (design §4.6): FieldSpec rows joined with the
    # plugin's live settings; kind="secret" values arrive pre-masked.
    from domovoi.plugins_runtime.config_bridge import PLUGIN_CONFIG

    plugin_fields: list[dict[str, Any]] = []
    if wants != "advanced":
        for _slug in PLUGIN_CONFIG.slugs():
            plugin_fields.extend(PLUGIN_CONFIG.dashboard_group(_slug))
    return {
        "fields": fields,
        "plugin_fields": plugin_fields,
        "advanced_available": advanced_ok,
    }


_WHISPER_PAIR = ("whisper_device", "whisper_compute_type")


def _guard_whisper_pair(
    persist: dict[str, Any],
    restart_required: list[str],
    rejected: dict[str, str],
) -> dict[str, str]:
    """Whisper's device and compute type are one decision: a GPU compute
    type (float16) can't run on cpu, and a core that boots on that pair
    has no configured speech recognition. Checked against the pair as the
    NEXT boot will read it — both fields are restart-tier, so the live
    singleton still holds the boot values after an earlier save.

    * The write names a compute type that doesn't fit: refuse it, and the
      device beside it in the same write, so the pair is never half-saved.
    * The write changes only the device and the compute type already
      saved can't run there: set the compute type to ``auto`` (it follows
      the device) and say so — picking cpu in the dashboard is exactly how
      float16 used to get stranded on a CPU.

    Mutates the three collections in place; returns ``{field: note}`` for
    what it adjusted."""
    from domovoi.clients.whisper import compute_pair_problem
    from domovoi.config_env_writer import next_boot_value

    if not any(name in persist for name in _WHISPER_PAIR):
        return {}

    def _pending(name: str) -> str:
        if name in persist:
            return str(persist[name])
        return str(next_boot_value(name, getattr(settings, name)))

    device = _pending("whisper_device")
    compute = _pending("whisper_compute_type")
    problem = compute_pair_problem(device, compute)
    if problem is None:
        return {}
    if "whisper_compute_type" in persist:
        for name in _WHISPER_PAIR:
            if name in persist:
                persist.pop(name)
                if name in restart_required:
                    restart_required.remove(name)
                rejected[name] = problem
        return {}
    persist["whisper_compute_type"] = "auto"
    if "whisper_compute_type" not in restart_required:
        restart_required.append("whisper_compute_type")
    return {
        "whisper_compute_type": (
            f"set to auto — the saved {compute} can't run on {device}; "
            "auto follows the device"
        )
    }


class _AdminConfigUpdateBody(BaseModel):
    # CORE-7: a config push is a handful of keys, not a payload. The
    # bound is on the NUMBER of keys (pydantic's max_length for a dict);
    # the transport cap on the whole body is in domovoi/transport_guard.py.
    changes: dict[str, Any] = Field(..., max_length=MAX_CONFIG_CHANGES)
    # When set, `changes` targets THIS plugin's settings model (§4.6):
    # values validate through the plugin model, persist to
    # ~/.domovoi/plugins/<slug>.env, and run registered reapply hooks.
    plugin: str | None = None
    # Settings whose default follows the internet answer and that someone
    # pinned by hand: "follow the answer again" comments their .env line
    # out (never deletes it) and re-derives them (Settings → Privacy → Internet).
    follow_internet: list[str] = Field(default_factory=list, max_length=16)
    # The admin agreed to a model that runs on the internet (the response
    # to a save without it says what they are agreeing to).
    confirm_internet_model: bool = False


async def _admin_session_name(request: Request | None) -> str:
    """The signed-in session's name, to say which admin agreed. A house has
    one admin password; the session's label is what tells them apart."""
    from domovoi import admin_auth

    token = admin_auth.bearer_token(request) if request is not None else None
    if not token:
        return ""
    try:
        async with session_scope() as s:
            label = (await s.execute(text("SELECT label FROM admin_sessions WHERE token_hash = :h"),
                                     {"h": admin_auth.token_sha256(token)})).scalar_one_or_none()
    except Exception as e:  # noqa: BLE001 — the agreement stands without a name
        log.warning("model agreement: couldn't read the session's name: %s", type(e).__name__)
        return ""
    return str(label or "")[:80]


async def _log_model_agreement(what: str, keys: list[str]) -> None:
    """A line in the house's history, beside the settings changes."""
    from domovoi.db.repositories import IntentLogRepository

    log.info("%s: %s", what, ", ".join(keys))
    try:
        async with session_scope() as s:
            await IntentLogRepository(s).log(
                room_id="", transcript=f"[ui] {what}: {', '.join(keys)}", matched_handler="config",
                matched_path=None, online=True, latency_ms=0,
            )
    except Exception as e:  # noqa: BLE001
        log.warning("model agreement: history line not written: %s", type(e).__name__)


async def _record_model_agreements(request: Request | None, remember: Any, *args: Any, **kwargs: Any) -> None:
    """Run ``remember`` with the admin's name and log what it added. Raises
    when the settings file can't be written."""
    before = await asyncio.to_thread(model_place.agreement_marks)
    who = await _admin_session_name(request)
    await asyncio.to_thread(partial(remember, *args, who=who, **kwargs))
    added = sorted({key for key, _ in await asyncio.to_thread(model_place.agreement_marks) - before})
    if added:
        await _log_model_agreement("agreed to a model on the internet", added)


def _env_write_refusal(e: BaseException) -> str:
    """What a config save answers when the .env write fails (security
    review round 7, R7-ROUTE-11, the #87 fix's siblings): the writer's own
    refusal of a value (a ValueError it words itself, naming the setting
    and the character) as it is; anything else, an OSError with the
    server's absolute path in it, as a fixed sentence (the log keeps the
    detail)."""
    if isinstance(e, config_env_writer.DamagedNotKept) or (
            isinstance(e, ValueError) and not isinstance(e, UnicodeError)):
        return str(e)
    return "couldn't save the settings"


@app.post(
    "/v1/admin/config",
    # §7.3: config writes are security-tier mutations — Bearer-only, and
    # 501 before setup (a write here can point the core at another
    # database or change what it runs).
    dependencies=[Depends(require_admin_security)],
)
async def admin_update_config(body: _AdminConfigUpdateBody, request: Request = None) -> dict[str, Any]:
    """Validate, persist, and (where the tier allows) live-apply config
    changes. ``.env`` is written first: only after that do 'hot'/'reapply'
    fields mutate the live settings singleton, and 'restart' fields are
    returned in restart_required. When ``.env`` can't be written nothing
    changes, and every unsaved field (and ``__persist__``) is rejected with
    the reason — except a change toward off, safer or quieter
    (``domovoi/off_switches.py``): that applies for this run, is listed in
    ``off_unsaved`` (and ``applied``, and ``rejected`` with words saying
    so), and is retried until it is saved. Unknown or out-of-range fields are rejected and nothing is
    applied for them. Serialized behind app.state.config_apply_lock.

    The internet answer (``internet_access``) is saved on its own, after
    the other changes: refused when the process environment pins
    INTERNET_ACCESS, or when ``.env`` can't be written (both processes
    read the answer from there); otherwise every setting
    that follows it is re-derived (``internet_profile.apply_answer``) and
    its reapply hooks run. ``follow_internet`` lets hand-set followers
    follow the answer again; the response lists them in ``followed``."""
    import time

    from domovoi import ai_features, ai_memory, egress, internet_profile, off_switches
    from domovoi import reapply as reapply_registry
    from domovoi.config_env_writer import write_env_values
    from domovoi.config_schema import FIELD_BY_NAME, coerce_and_validate
    from domovoi.db.repositories import IntentLogRepository

    # "Stop using this" on the Models page: an agreement taken back. Not a
    # setting, so it is taken out before the settings are read.
    withdrawn = body.changes.pop("model_agreement_withdraw", None)
    # A "yes" names the model@server its card showed. A page loaded before
    # that sends model names only (``model_agreement_give``): nothing is kept.
    old_yes = body.changes.pop("model_agreement_give", None)
    given = body.changes.pop("model_agreement_give_keys", None)
    confirmed_keys = body.changes.pop("model_agreement_keys", None)
    shown = tuple(str(k) for k in confirmed_keys) if isinstance(confirmed_keys, list) else ()
    if old_yes is not None:
        # An error, not a note in the answer: that page reads only errors.
        raise HTTPException(status_code=409, detail=model_place.AGREEMENT_CHANGED_LINE)
    if isinstance(withdrawn, str):
        try:
            gone = await asyncio.to_thread(model_place.withdraw, withdrawn)
        except (OSError, ValueError) as e:
            log.warning("model agreement not taken back, .env write failed: %s", type(e).__name__)
            raise HTTPException(status_code=500, detail=_env_write_refusal(e))
        if gone:
            await _log_model_agreement("stopped using a model on the internet", [withdrawn])
    started = time.monotonic()
    applied: list[str] = []
    restart_required: list[str] = []
    rejected: dict[str, str] = {}
    persist: dict[str, Any] = {}
    reapply_fields: list[str] = []

    if body.plugin:
        # Plugin-config write path (§4.6): the config bridge owns
        # validation, live apply, per-plugin .env persistence, and the
        # reapply-hook registry. Secrets never echo in errors.
        from domovoi.plugins_runtime.config_bridge import (
            PLUGIN_CONFIG,
            ConfigFieldRejected,
            ConfigNotSaved,
        )

        async with app.state.config_apply_lock:
            try:
                restart = PLUGIN_CONFIG.write_values(
                    body.plugin, body.changes or {}
                )
                return {
                    "applied": [
                        k for k in (body.changes or {}) if k not in restart
                    ],
                    "restart_required": restart,
                    "rejected": {},
                }
            except KeyError:
                raise HTTPException(
                    status_code=404,
                    detail=f"plugin {body.plugin!r} has no registered config",
                )
            except ConfigNotSaved as e:
                # The env file wasn't written, so nothing was applied.
                return {
                    "applied": [], "restart_required": [],
                    "rejected": {"__persist__": str(e)},
                }
            except ConfigFieldRejected as e:
                # Under the field's name, as a core setting's refusal is (the
                # dashboard keeps that edit and shows why); nothing applied.
                return {
                    "applied": [], "restart_required": [],
                    "rejected": {e.field: str(e)},
                }
            except ValueError as e:
                return {
                    "applied": [], "restart_required": [],
                    "rejected": {"__plugin__": str(e)},
                }

    internet_answer: str | None = None
    internet_saved = False
    followed: list[str] = []
    normalized: dict[str, str] = {}
    # Off, safer or quieter changes applied although .env couldn't take them.
    off_unsaved: list[str] = []

    def _seen_now(name: str) -> Any:
        """What the readers of ``name`` see now."""
        if name == "internet_access":
            return egress.policy() or settings.internet_access
        if name == "ai_features":
            return ai_features.enabled() and settings.ai_features
        return getattr(settings, name)

    async with app.state.config_apply_lock:
        for name, raw in (body.changes or {}).items():
            spec = FIELD_BY_NAME.get(name)
            if spec is None:
                rejected[name] = "not an editable setting"
                continue
            if name == "internet_access" and internet_profile.answer_locked():
                rejected[name] = internet_profile.ANSWER_LOCKED
                continue
            if name == "ai_features" and ai_features.locked():
                rejected[name] = ai_features.ANSWER_LOCKED
                continue
            try:
                coerced = coerce_and_validate(spec, raw)
            except ValueError as e:
                rejected[name] = str(e)
                continue
            if name == "ai_features" and coerced and ai_features.turned_off():
                # Turning AI on needs the memory for it (domovoi/ai_memory.py),
                # unless the same save points at models elsewhere.
                short = ai_memory.refusal(
                    str((body.changes or {}).get("ollama_url", settings.ollama_url)))
                if short:
                    rejected[name] = short
                    continue
            if name == "internet_access":
                # Saved on its own below, once the other changes are in
                # .env (so a follower pinned in this same write stays put).
                internet_answer = str(coerced)
                continue
            persist[name] = coerced
            if spec.tier == "restart":
                restart_required.append(name)

        # A model (or Ollama address) that would newly send words to the
        # internet is agreed to first, and never under internet No.
        kept_before = await asyncio.to_thread(model_place.agreement_marks)
        model_refused, model_confirm = await asyncio.to_thread(
            model_place.config_consent, dict(persist), body.confirm_internet_model,
            await _admin_session_name(request) if body.confirm_internet_model else "",
            shown,
        )
        added = sorted({key for key, _ in await asyncio.to_thread(model_place.agreement_marks) - kept_before})
        if added:
            await _log_model_agreement("agreed to a model on the internet", added)
        # The Models page's "send attachments there too": the agreement
        # alone, with nothing to change.
        if isinstance(given, list) and not egress.internet_turned_off():
            try:
                wanted = [str(k) for k in given]
                if set(wanted) - await asyncio.to_thread(model_place.answerable_keys):
                    rejected["model_agreement"] = model_place.AGREEMENT_CHANGED_LINE
                else:
                    await _record_model_agreements(request, model_place.remember_keys, wanted)
            except (OSError, ValueError) as e:
                log.warning("config save: model agreement not kept: %s", type(e).__name__)
                rejected["__persist__"] = _env_write_refusal(e)
        for name, why in model_refused.items():
            persist.pop(name, None)
            rejected[name] = why
            if name in restart_required:
                restart_required.remove(name)

        # Cross-field: a Whisper device + compute type that can't load.
        normalized.update(_guard_whisper_pair(persist, restart_required, rejected))

        # Persist every accepted change (incl. restart-tier) to .env FIRST
        # (atomic: temp file, fsync, rename): a value that isn't on disk is
        # never applied, as for plugin settings.
        not_saved: str | None = None
        if persist:
            try:
                # In a thread: the settings lock may wait on another process.
                await asyncio.to_thread(write_env_values, persist)
            except Exception as e:
                log.warning("config save: .env write failed: %s", e)
                not_saved = _env_write_refusal(e)
                # Under each field's name as well, so a page that asks about
                # its own field doesn't say "saved".
                rejected.update({name: not_saved for name in persist})
                rejected["__persist__"] = not_saved
                # An off switch still works: live for this run, held, retried.
                for name, value in persist.items():
                    spec = FIELD_BY_NAME[name]
                    if spec.tier == "restart" or not off_switches.is_off(
                        name, _seen_now(name), value
                    ):
                        continue
                    off_switches.hold(name, value)
                    setattr(settings, name, value)
                    applied.append(name)
                    off_unsaved.append(name)
                    rejected[name] = off_switches.words(name, value)
                    if spec.tier == "reapply":
                        reapply_fields.append(name)
                persist.clear()
                restart_required.clear()
                normalized.clear()
            else:
                off_switches.release(persist)
                # hot / reapply — now the live singleton.
                for name, value in persist.items():
                    spec = FIELD_BY_NAME[name]
                    if spec.tier == "restart":
                        continue
                    setattr(settings, name, value)
                    applied.append(name)
                    if spec.tier == "reapply":
                        reapply_fields.append(name)
                # A setting a follower's condition reads (the AcoustID key):
                # the follower itself (song recognition) is restart-tier,
                # so say so when its next boot just changed.
                for name in internet_profile.restart_followers_of(persist):
                    if name not in restart_required:
                        restart_required.append(name)

        # The internet answer. .env is where BOTH processes read it
        # (egress.policy), so an answer that can't be written there is not
        # an answer — except "never", held for both (off_switches). Not
        # written when the other changes weren't saved: a follower pinned
        # in this same write would follow the answer.
        if internet_answer is not None:
            old_answer = settings.internet_access
            failure = not_saved
            if failure is None:
                try:
                    await asyncio.to_thread(write_env_values, {"internet_access": internet_answer})
                except Exception as e:
                    log.warning("config save: internet answer not saved, .env write failed: %s", e)
                    failure = _env_write_refusal(e)
            off_now = failure is not None and off_switches.is_off(
                "internet_access", _seen_now("internet_access"), internet_answer
            )
            if failure is not None and not off_now:
                rejected["internet_access"] = failure
            else:
                if off_now:
                    off_switches.hold("internet_access", internet_answer)
                    off_unsaved.append("internet_access")
                    rejected["internet_access"] = off_switches.words("internet_access", internet_answer)
                else:
                    off_switches.release(["internet_access"])
                    internet_saved = True
                setattr(settings, "internet_access", internet_answer)
                applied.append("internet_access")
                reapply_fields.append("internet_access")
                outcome = internet_profile.apply_answer(old_answer, internet_answer)
                applied.extend(n for n in outcome.applied if n not in applied)
                # Unsaved: a restart reads the old answer, so nothing waits on
                # one; say what only a restart would have changed.
                if off_now and "internet_access" in outcome.notes:
                    normalized["internet_access"] = (
                        "the speech models keep their download checks until this is saved "
                        "and Domovoi restarts")
                if not off_now:
                    restart_required.extend(
                        n for n in outcome.restart_required if n not in restart_required
                    )
                    normalized.update(outcome.notes)

        # "Follow the internet answer again" for settings pinned by hand.
        if body.follow_internet and not_saved is not None:
            rejected.update({name: not_saved for name in body.follow_internet})
        elif body.follow_internet:
            try:
                followed, refused, follow_restart = internet_profile.follow_again(
                    list(body.follow_internet)
                )
            except Exception as e:
                log.warning("config save: follow-the-answer failed: %s", e)
                for name in body.follow_internet:
                    rejected[name] = _env_write_refusal(e)
            else:
                rejected.update(refused)
                restart_required.extend(n for n in follow_restart if n not in restart_required)

        # tier="reapply" — run the registered hooks (§4.6). The registry
        # dedupes shared callbacks (tts_engine + tts_speed reset the TTS
        # client once) and isolates hook failures from the write.
        if reapply_fields:
            ran = reapply_registry.run_for(reapply_fields)
            if ran:
                log.info("config save: reapply hooks ran: %s", ", ".join(ran))

        # The disk takes writes: save what was held before, too.
        if (persist or internet_saved) and off_switches.held_all() and not off_unsaved:
            off_switches.save_held(settings)
        await off_switches.save_db()
        # The database may have taken what the disk didn't: say how long now.
        for name in off_unsaved:
            rejected[name] = off_switches.words(name, off_switches.held(name))
        off_switches.schedule_retry(app.state.config_apply_lock, settings)

        logged = (set(persist) | set(followed) | set(off_unsaved)
                  | ({"internet_access"} if internet_saved else set()))
        if logged:
            latency_ms = int((time.monotonic() - started) * 1000)
            try:
                async with session_scope() as s:
                    await IntentLogRepository(s).log(
                        room_id="",
                        transcript=f"[ui] update config {','.join(sorted(logged))}",
                        matched_handler="config",
                        matched_path=None,
                        online=True,
                        latency_ms=latency_ms,
                    )
            except Exception as e:  # noqa: BLE001 - a full disk must not hide the answer
                log.warning("config save: history line not written: %s", e)

    return {
        "applied": applied,
        "restart_required": restart_required,
        "rejected": rejected,
        **({"confirm": model_confirm} if model_confirm else {}),
        # Accepted-but-adjusted fields and why (the Whisper compute type
        # following a device change; the internet answer's Hugging Face
        # note); {} when nothing was.
        "normalized": normalized,
        # Settings that follow the internet answer again (follow_internet).
        "followed": followed,
        # Turned off (or made safer) for this run, not saved yet.
        "off_unsaved": off_unsaved,
        "held_version": off_switches.version(),
    }


# The longest typed key "test the key" takes. Checked in the handler, not
# as a pydantic max_length: that 422 quotes the value back (its "input").
ACOUSTID_TEST_KEY_MAX = 256


class _AcoustidTestBody(BaseModel):
    # A key typed but not saved yet; absent or empty tests the saved one.
    key: str | None = None


@app.post(
    "/v1/admin/config/acoustid-test",
    # The security tier, like the config write beside it: it sends the
    # household's key (or one an admin pasted) out of the house.
    dependencies=[Depends(require_admin_security)],
)
async def admin_acoustid_test(body: _AcoustidTestBody | None = None) -> dict[str, Any]:
    """Settings → Advanced → "test the key": one AcoustID lookup with
    the key — the one in ``key``, else the saved ``ACOUSTID_API_KEY`` — of
    a fixed fingerprint (``library_enricher.check_acoustid_key``).

    ``{result, detail, fingerprints}``: ``result`` is ``works``,
    ``refused`` (AcoustID refused the key: a user key, a typo),
    ``unreachable`` (no answer about the key: the line, the service) or
    ``unavailable`` (pyacoustid isn't installed); ``fingerprints`` says
    whether this server can fingerprint songs at all (Chromaprint's
    ``fpcalc``), without which a working key still identifies nothing.
    Under ``INTERNET_ACCESS=never`` it is the 409 internet-off refusal and
    nothing is sent; with no key to test, 422. The key is never echoed,
    logged or stored here."""
    from domovoi import egress
    from domovoi.config_schema import FIELD_BY_NAME, coerce_and_validate
    from domovoi.workers import library_enricher

    if egress.internet_turned_off():
        raise egress.http_exception("the AcoustID key test")
    typed = (body.key if body is not None else None) or ""
    if len(typed) > ACOUSTID_TEST_KEY_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"that is longer than an AcoustID key ({ACOUSTID_TEST_KEY_MAX} characters at most)",
        )
    if typed.strip():
        try:
            key = str(coerce_and_validate(FIELD_BY_NAME["acoustid_api_key"], typed))
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    else:
        key = str(settings.acoustid_api_key or "").strip()
    if not key:
        raise HTTPException(
            status_code=422,
            detail="no AcoustID key to test: paste one, or save one first",
        )
    try:
        check = await library_enricher.check_acoustid_key(key)
    except egress.InternetTurnedOff:
        raise egress.http_exception("the AcoustID key test")
    return check.as_dict()


# ─── Voice history (People → Voice history) ───────────────────────────────


@app.post(
    "/v1/admin/voice-history/delete-all",
    # Security tier (review 2026-10-17, N-V1, like N5's version pull): an
    # admin Bearer, never the dashboard cookie, and 501 until setup — on an
    # unclaimed box nobody on the LAN can wipe the house's history. The web
    # hop (POST /api/voice-history/delete-all) wears the same gate.
    dependencies=[Depends(require_admin_security)],
)
async def admin_voice_history_delete_all() -> dict[str, Any]:
    """Delete all voice history (domovoi/voice_history.py): everything said
    to Domovoi until now and what it answered — every conversation_log and
    intents_log row, every room's short-term conversation, and the
    satellites' logs kept on this server. Written as a job first (V030
    ``voice_history_jobs``), then run in the background in batches, the way
    the daily cleanup runs; the answer is the job, at once. Pressing again
    while one is open answers that one. A restart in the middle finishes it
    at the next boot. One ``[ui]`` intents_log row records that it was
    asked for (no speech in it)."""
    from domovoi import voice_history
    from domovoi.db.repositories import IntentLogRepository

    job = await voice_history.request_delete_all()
    voice_history.schedule_pending_jobs()
    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id="",
            transcript="[ui] delete all voice history",
            matched_handler="voice_history",
            matched_path=None,
            online=True,
            latency_ms=0,
        )
    return {"job": job}


@app.post(
    "/v1/admin/voice-history/announce-forgets",
    # The People delete's own tier, forwarded by the web hop. It takes no
    # input and only tells plugins about deletions already committed.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_voice_history_announce_forgets() -> dict[str, Any]:
    """Tell plugins now about voice history deleted outside this process
    (SDK 1.18): the web's People -> delete person records the forget in
    its own transaction (``voice_history_forgets``, V079) and calls this
    after the commit. Emits ``core.voice_history_deleted`` once per
    recorded forget and drops it. Unreachable, the forget waits for the
    core's next start or its hourly voice-history tick. ``{announced}``:
    how many were emitted."""
    from domovoi import voice_history

    return {"announced": len(await voice_history.announce_forgets())}


# ─── Settings → Privacy → Internet ──────────────────────────────────────────────────


@app.get(
    "/v1/admin/internet",
    # A read, like the config read it sits beside: the dashboard cookie
    # renders it, a Bearer is accepted. Writes go through POST
    # /v1/admin/config (internet_access, follow_internet) — one write path.
    dependencies=[Depends(require_admin_read)],
)
async def admin_internet() -> dict[str, Any]:
    """The household's internet answer and what follows from it — the
    document behind Settings → Privacy → Internet: the answer and where it is set
    (locked when the process environment pins it), the three choices in
    the installer's words, the privacy note, connectivity (reason
    ``turned_off`` under ``never``), and every setting whose default
    follows the answer — its live value, what the next boot will use, who
    set it, and what a restart would change. Never carries a key."""
    from domovoi import internet_profile

    return internet_profile.status(settings, getattr(app.state, "probe", None))


@app.post(
    "/v1/admin/internet/search-helper",
    # An admin mutation (it starts or stops a container), not a config
    # write: nothing is saved.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_internet_search_helper() -> dict[str, Any]:
    """Settings → Privacy → Internet's "start it again": run the search helper's
    start/stop for the CURRENT answer in the background — the same thing
    saving the answer does (``domovoi/searxng_service.py``). For a first
    start that failed or timed out, or a helper somebody stopped by hand.
    Returns at once with the helper's state (``starting`` while docker
    works); the page polls ``GET /v1/admin/internet``. A no-op while the
    answer is unset or ``DOMOVOI_MANAGE_SEARXNG=0``."""
    from domovoi import egress, searxng_service

    scheduled = False
    if searxng_service.managed() and egress.policy() in egress.POLICIES:
        searxng_service.schedule_reconcile()
        scheduled = True
        # Let the task take the lock, so the state reads "starting".
        await asyncio.sleep(0)
    return {"scheduled": scheduled, "search_helper": searxng_service.status()}


class _SttEngineBody(BaseModel):
    use_host: bool


@app.post("/v1/admin/stt-engine", dependencies=[Depends(require_admin_mutation)])
async def admin_stt_engine(body: _SttEngineBody) -> dict[str, Any]:
    """The household's switch for the speech service on the host (Settings >
    Models, shown only on a Mac that has it; mac-installer PHASE8A-STT.md):
    ``use_host`` false makes this machine's own Whisper hear every turn.
    Saved to .env (``whisper_remote_enabled``) and applied at once. 409 when
    no service is configured: then there is nothing to switch, and the
    dashboard shows no switch."""
    from domovoi.clients.whisper import engine_status
    from domovoi.config_env_writer import write_env_values

    eng = engine_status()
    if eng is None or eng.get("host_state") == "refused":
        raise HTTPException(status_code=409, detail="this server has no speech service to switch")
    try:
        write_env_values({"whisper_remote_enabled": bool(body.use_host)})
    except Exception as e:  # noqa: BLE001 - said, not raised
        log.error("speech recognition: couldn't save whisper_remote_enabled to .env: %s", e)
        raise HTTPException(status_code=500, detail="Couldn't save the speech settings.") from e
    settings.whisper_remote_enabled = bool(body.use_host)
    log.info("speech recognition: the household %s the host's speech service",
             "turned on" if body.use_host else "turned off")
    return {"use_host": settings.whisper_remote_enabled, "engine": engine_status()}


@app.get(
    "/v1/admin/memory",
    # Admin READ, like the container guard's status beside it on Health:
    # which services, containers and programs run on the box (names only,
    # never a command line) is an operator's business.
    dependencies=[Depends(require_admin_read)],
)
async def admin_memory() -> dict[str, Any]:
    """Where the server's memory goes, for Settings → Health's memory row
    (domovoi/host_memory.py): /proc/meminfo's totals, then each Domovoi
    unit, each Docker container and the largest other processes. Every
    source has its own time limit; one that fails is listed in
    ``missing`` and the rest still answer. ``available: false`` on a host
    that isn't Linux."""
    from domovoi import host_memory

    return await host_memory.cached_snapshot()


@app.get(
    "/v1/admin/memory-use",
    # Admin READ: the learned talking hours say when people are home
    # (docs/SECURITY_PRIVACY.md), so no member, guest, shared screen,
    # plugin or phone sees them. The choice is saved through the config
    # write path (POST /v1/admin/config, admin security).
    dependencies=[Depends(require_admin_read)],
)
async def admin_memory_use() -> dict[str, Any]:
    """Settings -> System -> Health -> Memory use (domovoi/smart_memory.py):
    the choice, the learned talking hours (or "still learning"), what each
    voice model is kept for now, the smaller tool model Lowest memory can
    use (offered for download only after an admin says yes), the Windows
    ceiling Lowest memory offers, and "using X GB now, up to Y GB"."""
    from domovoi import host_limits, smart_memory

    out = smart_memory.status()
    out["numbers"] = await smart_memory.numbers()
    out["smaller_model"] = await smart_memory.smaller_model()
    try:
        limits = await asyncio.to_thread(host_limits.status)
    except Exception:  # noqa: BLE001 - no offer without the Windows report
        limits = None
    out["ceiling_offer"] = smart_memory.ceiling_offer(limits)
    return out


class HostLimitsBody(BaseModel):
    # None: automatic (the installer's value). Whole numbers only; the
    # bounds are this PC's, from DomovoiHost's report (domovoi/host_limits.py).
    memory_gb: int | None = None
    processors: int | None = None
    restart_now: bool = False


@app.get("/v1/admin/host-limits", dependencies=[Depends(require_admin_read)])
async def admin_host_limits() -> dict[str, Any]:
    """How much of the PC Domovoi may use (the Windows install): this PC's
    RAM and logical processors as DomovoiHost reports them, the bounds,
    the default, the household's choice, what the VM runs on now and
    whether a restart is still needed (domovoi/host_limits.py).
    ``available: false`` anywhere else."""
    from domovoi import host_limits

    return await asyncio.to_thread(host_limits.status)


@app.post("/v1/admin/host-limits", dependencies=[Depends(require_admin_mutation)])
async def admin_set_host_limits(body: HostLimitsBody) -> dict[str, Any]:
    """Ask DomovoiHost for a new ceiling: ``memory_gb`` and ``processors``
    (null: automatic) inside this PC's bounds, and with ``restart_now`` a
    restart of Domovoi's Linux system so it starts with them (a couple of
    minutes offline). Applies when the VM next starts; DomovoiHost reads
    the request within 30 s. 400 outside the bounds or off Windows; 409
    for ``restart_now`` while an update or Restart of Domovoi runs."""
    from domovoi import host_limits

    try:
        return await asyncio.to_thread(
            host_limits.save, body.memory_gb, body.processors, restart_now=body.restart_now
        )
    except host_limits.Busy as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except host_limits.Refused as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


# ─── The network name (domovoi/lan_name/) ────────────────────────────────


class LanNameBody(BaseModel):
    # Either or both: the name ("kitchen", "kitchen.local"; checked by
    # domovoi/lan_name/names.py) and the switch. Absent: unchanged.
    name: str | None = None
    enabled: bool | None = None


@app.get("/v1/lan-name", dependencies=[Depends(require_device_read)])
async def get_lan_name() -> dict[str, Any]:
    """The server's name on the home network (Settings → System → About &
    updates): ``{requested, claimed, fqdn, state, taken, error, enabled,
    host_kind, addresses, hint, help}``. ``state``: ``announced``,
    ``checking``, ``taken``, ``off``, ``no_lan``, ``failed`` or
    ``no_host`` (nothing on this machine announces one). ``fixed: true``
    on a Mac, whose helper announces ``domovoi.local`` itself: no change
    or on/off from here."""
    from domovoi.lan_name import service as lan_name

    return await asyncio.to_thread(lan_name.status)


@app.put("/v1/lan-name", status_code=202, dependencies=[Depends(require_admin_mutation)])
async def put_lan_name(body: LanNameBody) -> dict[str, Any]:
    """Change the name or turn it on or off: saved to ``.env``
    (``LAN_NAME``, ``LAN_NAME_ENABLED``), then checked on the network by
    whoever announces it. 202 with the state (``checking`` until the
    probe is done); 400 for a name that can't be one; 409 on a Mac, which
    announces ``domovoi.local`` itself (``fixed`` in the GET). A name the
    household typed that another device holds is never changed: the
    state says ``taken`` and the name held before stays."""
    from domovoi.lan_name import names as lan_names
    from domovoi.lan_name import service as lan_name

    async with app.state.config_apply_lock:
        try:
            return await asyncio.to_thread(lan_name.save, body.name, body.enabled)
        except lan_names.BadName as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except lan_name.FixedName as e:
            # A Mac announces domovoi.local itself (Settings shows no change).
            raise HTTPException(status_code=409, detail=str(e)) from e
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e


# ─── Media folders (domovoi/media_folders.py) ────────────────────────────


@app.get("/v1/admin/media-folders", dependencies=[Depends(require_admin_read)])
async def admin_media_folders() -> dict[str, Any]:
    """Where each media folder really is: the host kind (``linux``,
    ``windows``), each kind's Linux path and its location a person can
    open (the Windows folder on the Windows install), whether "open on the
    Domovoi PC" and "move" can work here and why not, and how the last
    move went."""
    from domovoi import media_folders

    return await asyncio.to_thread(media_folders.status)


class MediaOpenBody(BaseModel):
    kind: str = Field(..., max_length=32)


@app.post("/v1/admin/media-folders/open", dependencies=[Depends(require_admin_mutation)])
async def admin_media_folders_open(body: MediaOpenBody, request: Request) -> dict[str, Any]:
    """Ask the tray on the Domovoi PC to open a media KIND's folder in File
    Explorer there (never a path: the tray maps the kind to a folder from
    the Windows side's own list). 400 with the reason where it can't (a
    Linux server, an older Windows side, no tray running). 403 unless the
    caller is on this PC: the dashboard on this PC (it relays its caller
    as a loopback X-Forwarded-For), or a loopback caller directly
    (local_peer.relayed_from_this_pc): a window opens where nobody else
    is looking otherwise."""
    from domovoi import media_folders

    if not local_peer.relayed_from_this_pc(request):
        raise HTTPException(status_code=403, detail="only a browser on the Domovoi PC can open its folders")
    try:
        return await asyncio.to_thread(media_folders.request_open, body.kind)
    except media_folders.Refused as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


class MediaMoveBody(BaseModel):
    root: str = Field(..., max_length=260)


@app.post(
    "/v1/admin/media-folders/location",
    # Security tier: it changes which Windows folder Domovoi's account
    # reads and writes, and restarts Domovoi's Linux system.
    dependencies=[Depends(require_admin_security)],
)
async def admin_media_folders_move(body: MediaMoveBody) -> dict[str, Any]:
    """Move the media root to another folder on the host (the Windows
    install): DomovoiHost checks and makes the folder, points the mounts at
    it and restarts Domovoi's Linux system (a couple of minutes offline).
    Files stay where they are. 400 when refused, 409 while an update or
    Restart of Domovoi runs."""
    from domovoi import media_folders

    try:
        return await asyncio.to_thread(media_folders.request_change, body.root)
    except media_folders.Busy as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except media_folders.Refused as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@app.post("/v1/admin/media-folders/location/cancel", dependencies=[Depends(require_admin_security)])
async def admin_media_folders_move_cancel() -> dict[str, Any]:
    """Withdraw a move the host hasn't started on."""
    from domovoi import media_folders

    try:
        return await asyncio.to_thread(media_folders.cancel_change)
    except media_folders.Refused as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@app.get("/v1/windows/media/open")
async def windows_media_open_poll(request: Request) -> JSONResponse:
    """The tray's poll for "open on the Domovoi PC": ``{request: {id,
    kind, at} | null}``. Loopback only, like the update poll."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL, status_code=403, headers={"Cache-Control": "no-store"})
    from domovoi import media_folders

    req = await asyncio.to_thread(media_folders.pending_open)
    return JSONResponse({"request": req}, headers={"Cache-Control": "no-store"})


class _TrayOpenClaimBody(BaseModel):
    request_id: str = Field(..., max_length=64)


@app.post("/v1/windows/media/open/claim")
async def windows_media_open_claim(body: _TrayOpenClaimBody, request: Request) -> JSONResponse:
    """One tray takes an open request (``{ok, claim}``: a token its
    result must carry); another gets 409
    ``claimed``, a gone one 404. Loopback only."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL, status_code=403, headers={"Cache-Control": "no-store"})
    from domovoi import media_folders

    got, token = await asyncio.to_thread(media_folders.claim_open, body.request_id)
    if got != "ok":
        return JSONResponse({"detail": "that request is gone" if got == "gone" else "another tray took it",
                             "reason": got}, status_code=404 if got == "gone" else 409,
                            headers={"Cache-Control": "no-store"})
    return JSONResponse({"ok": True, "claim": token}, headers={"Cache-Control": "no-store"})


class _TrayOpenResultBody(BaseModel):
    request_id: str = Field(..., max_length=64)
    claim: str | None = Field(default=None, max_length=64)
    outcome: str = Field(..., max_length=20)
    detail: str | None = Field(default=None, max_length=1000)


@app.post("/v1/windows/media/open/result")
async def windows_media_open_result(body: _TrayOpenResultBody, request: Request) -> JSONResponse:
    """How the claimed open went (``opened``, ``missing``, ``refused``,
    ``failed``), for the page. Loopback only, and only for the request
    this tray claimed."""
    if not local_peer.from_this_pc(request):
        return JSONResponse(_NOT_LOCAL, status_code=403, headers={"Cache-Control": "no-store"})
    from domovoi import media_folders

    try:
        await asyncio.to_thread(media_folders.record_open_result, body.request_id, body.claim, body.outcome, body.detail)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


# ── Which model server answers (domovoi/llm_endpoint.py) ──────────────────
# Admin only, the write at the security tier: it decides where the
# household's words go and holds that server's API key, which no route
# returns.


class LlmEndpointBody(BaseModel):
    kind: str | None = None
    url: str | None = None
    #: None keeps the saved key (for the same server only); "" removes it.
    api_key: str | None = None
    model: str | None = None
    tool_model: str | None = None
    vision_model: str | None = None
    #: The warnings the admin agreed to ("leaves-house", "plain-http", ...).
    confirm: list[str] = Field(default_factory=list)


@app.get("/v1/admin/llm-endpoint", dependencies=[Depends(require_admin_security_read)])
async def get_llm_endpoint() -> dict[str, Any]:
    from domovoi import ai_features

    # ``internet_models``: the jobs whose model is on the internet now, so
    # the Models page says so however it got there. ``agreements``: what
    # admins have agreed to, to be read and taken back.
    return {**llm_endpoint.view(), "internet_models": await asyncio.to_thread(model_place.internet_models),
            "agreements": await asyncio.to_thread(model_place.agreement_rows),
            # What is wrong with the address in use, in plain words.
            "server_note": model_place.REDIRECT_LINE
            if not ai_features.turned_off() and model_place.redirected(model_place.server_url()) else None}


@app.post("/v1/admin/llm-endpoint/test", dependencies=[Depends(require_admin_security)])
async def test_llm_endpoint(body: LlmEndpointBody) -> dict[str, Any]:
    """List the models at an address, with the key it would be saved with.
    Sends nothing about the household."""
    from domovoi import ai_features

    if ai_features.turned_off():  # it would ask the server
        raise ai_features.http_exception("model server test")
    try:
        endpoint = await asyncio.to_thread(llm_endpoint.plan_test, body.model_dump())
    except llm_endpoint.Refused as e:
        if e.code == "plain-http":
            return {"ok": False, "models": [], "message": str(e), "confirm": [
                c for c in llm_endpoint.confirmations(
                    llm_endpoint.normalize_url(body.url or llm_endpoint.current().url),
                    llm_endpoint.INTERNET)
                if c["code"] == "plain-http"
            ]}
        return {"ok": False, "models": [], "message": str(e)}
    return await openai_compat.test_connection(endpoint)


@app.post("/v1/admin/llm-endpoint", dependencies=[Depends(require_admin_security)])
async def set_llm_endpoint(body: LlmEndpointBody, request: Request = None) -> dict[str, Any]:
    """Save the choice. Written to .env first (both processes read it from
    there), so an unsaved choice never takes effect."""
    from domovoi import reapply as reapply_registry
    from domovoi import config_env_writer
    from domovoi.config_env_writer import write_env_values

    async with app.state.config_apply_lock:
        try:
            changes, needed = await asyncio.to_thread(
                llm_endpoint.plan_save, body.model_dump(exclude_none=True)
            )
        except llm_endpoint.Refused as e:
            raise HTTPException(status_code=400, detail=str(e))
        if needed:
            return {**llm_endpoint.view(), "saved": False, "confirm": needed}
        # The settings and, with them, what the admin just confirmed: written
        # as one step, the agreement after the settings so it is kept as the
        # server now in use names its models.
        # Only for the keys the confirmed cards named.
        keys = llm_endpoint.agreeing_keys(changes)
        mark = llm_endpoint.confirm_mark(keys)
        agreed_keys = keys if any(c.endswith(f":{mark}") for c in body.confirm) else []
        who = await _admin_session_name(request) if agreed_keys else ""
        kept_before = model_place.agreement_marks()
        def _write() -> None:
            with config_env_writer.LOCK:
                write_env_values(changes)
                if agreed_keys:
                    model_place.remember_keys(agreed_keys, who=who)

        try:
            # In a thread: the settings lock may wait on another process.
            await asyncio.to_thread(_write)
        except Exception as e:  # noqa: BLE001
            log.warning("model server save: .env write failed: %s", type(e).__name__)
            raise HTTPException(status_code=500, detail=_env_write_refusal(e))
        added = sorted({key for key, _ in model_place.agreement_marks() - kept_before})
        if added:
            await _log_model_agreement("agreed to a model on the internet", added)
        for name, value in changes.items():
            setattr(settings, name, value)
        reset_ollama_client()
        get_ollama_client()
        reapply_registry.run_for(["ollama_model", "ollama_tool_model"])
    log.info("model server: now %s", llm_endpoint.view()["kind"])
    return {**llm_endpoint.view(), "saved": True, "confirm": []}


@app.get("/v1/admin/hardware", dependencies=[Depends(require_device_read)])
async def admin_hardware() -> dict[str, Any]:
    """Host hardware snapshot for the web Models page's fit badges.

    A household read (``require_device_read``): the household token, an
    admin Bearer or the dashboard cookie, and anyone before setup. Every
    caller is the dashboard (Models; Home and Health for an admin), which
    carries one of those; the speech-service reason in ``stt.engine`` names
    the service's address and why it didn't answer, which is the
    household's to read, not every device on the network's.

    GPUs come from the same ``nvidia-smi`` probe HomelabHandler uses
    (reused, not re-implemented); CPU / RAM / model-storage disk come from
    ``psutil``. Gathered HERE, on the core, because it owns the CUDA
    context — the separate web process proxies this rather than shelling out
    to nvidia-smi itself.

    Every field degrades individually: no GPUs (CPU-only host / nvidia-smi
    absent) → empty ``gpus``; psutil missing → null cpu/ram/disk. The page's
    fit math treats a missing GPU set as "no VRAM denominator" and labels its
    badges as estimates.

    ``stt`` is what speech recognition actually loaded at boot next to what
    was configured (``clients.whisper.stt_status``): the Models page shows
    a banner when it is running on the cpu fallback or not at all.

    ``vm_guard`` is null unless the box was provisioned with
    ``--vm-guard``; then ``{loaded, unit}``, and Health flags a fence that
    isn't loaded (``domovoi/vm_guard.py``).
    """
    from domovoi.handlers.homelab import other_gpu_note, other_gpu_vendors, recent_gpus

    gpus_raw = await recent_gpus()
    # A card nvidia-smi can't see (AMD, Intel): said, not silently "no GPU".
    other_gpu = "" if gpus_raw else other_gpu_note(await asyncio.to_thread(other_gpu_vendors))
    gpus = [
        {
            "name": g.name,
            "util_pct": g.util_pct,
            "mem_used_mb": g.mem_used_mb,
            "mem_total_mb": g.mem_total_mb,
            "mem_free_mb": max(0, g.mem_total_mb - g.mem_used_mb),
            "temp_c": g.temp_c,
        }
        for g in gpus_raw
    ]

    cpu: dict[str, Any] | None = None
    ram: dict[str, Any] | None = None
    disk: dict[str, Any] | None = None
    try:
        import psutil

        # cpu_percent(interval=None) is non-blocking (delta since last call);
        # a single reading right after import reads ~0, so take a short
        # sampled interval in a thread to avoid blocking the event loop.
        cpu_pct = await asyncio.to_thread(psutil.cpu_percent, 0.15)
        cpu = {
            "percent": round(float(cpu_pct), 1),
            "logical_cores": psutil.cpu_count(logical=True),
            "physical_cores": psutil.cpu_count(logical=False),
        }
        vm = psutil.virtual_memory()
        ram = {
            "used_mb": int(vm.used / (1024 * 1024)),
            "total_mb": int(vm.total / (1024 * 1024)),
            "percent": round(float(vm.percent), 1),
        }
        # Disk free where Ollama/HF models actually land. Ollama stores under
        # the user profile on Windows (~/.ollama); probe the drive that holds
        # the configured music/home root so the number reflects real headroom.
        probe_path = str(Path.home())
        du = await asyncio.to_thread(psutil.disk_usage, probe_path)
        disk = {
            "path": probe_path,
            "free_mb": int(du.free / (1024 * 1024)),
            "total_mb": int(du.total / (1024 * 1024)),
            "percent": round(float(du.percent), 1),
        }
    except Exception as e:  # psutil missing or a probe raised — degrade.
        log.warning("hardware probe (psutil) failed: %s", e)

    from domovoi import vm_guard

    # ``vm_guard``: null on every box that was not provisioned with
    # --vm-guard (Health shows nothing then); else whether its fence loaded.
    from domovoi.host_kind import host_kind

    # ``host_kind`` (domovoi/host_kind.py): on "mac" the page says the
    # readout is the Mac installer's VM, not the Mac (Train 1 finding 13).
    return {"gpus": gpus, "cpu": cpu, "ram": ram, "disk": disk, "stt": stt_status(),
            "vm_guard": await asyncio.to_thread(vm_guard.status), "host_kind": host_kind(),
            "other_gpu_note": other_gpu or None}


class _AdminPlayPlaylistBody(BaseModel):
    room_id: str
    playlist_id: int = Field(..., ge=0)  # 0 == virtual Favorites
    shuffle: bool = False
    # Up next (2026-11-12), as for play-tracks: whose taste the picks follow,
    # Autoplay, or ``up_next: false`` for the playlist alone.
    person_id: int | None = Field(default=None, ge=1)
    # None: the household's Music mix default (Settings → Music mix).
    autoplay: bool | None = None
    up_next: bool = True


@app.post(
    "/v1/admin/music/play-playlist",
    # Device tier: ordinary playback.
    dependencies=[Depends(require_device)],
)
async def admin_music_play_playlist(body: _AdminPlayPlaylistBody) -> dict[str, Any]:
    """Play a playlist (or the Favorites virtual playlist) in ``room_id``:
    the WHOLE playlist becomes the room's queue, in order or shuffled, and
    a ``continue`` Up next session is armed with the playlist as its source
    (domovoi/handlers/shared/room_playlist.py). The room's queue tools then
    work on it like on any queue; the queue is a copy, so editing it never
    changes the playlist. A long playlist starts after its first songs are
    in and the rest follow in the background (``loading``). Songs whose
    file the music player doesn't have are left out (``skipped``, counted
    so far).

    Writes one ``intents_log`` row (no ``conversation_log``) so UI
    clicks stay out of the satellites' conversation feed.
    """
    import time

    from domovoi.clients.mpd import get_mpd_client_for, mpd_stream_url_for
    from domovoi.db.repositories import IntentLogRepository
    from domovoi.handlers.shared import room_playlist
    from domovoi.handlers.shared.play_history import record_media_play

    started = time.monotonic()
    mode = "shuffle" if body.shuffle else "ordered"

    async with session_scope() as s:
        # 404 / 400 before the room is touched.
        try:
            name, rows = await room_playlist.playlist_rows(s, body.playlist_id)
        except room_playlist.PlaylistMissing:
            raise HTTPException(status_code=404, detail=f"playlist {body.playlist_id} not found") from None
    if not rows:
        raise HTTPException(status_code=400, detail=f"playlist {name!r} has no tracks")

    await _ensure_room_mpd(body.room_id)
    mpd = get_mpd_client_for(body.room_id)
    try:
        played = await room_playlist.play_in_room(
            body.room_id, mpd, playlist_id=body.playlist_id, shuffle=body.shuffle,
            person_id=body.person_id, autoplay=body.autoplay, up_next=body.up_next,
        )
    except room_playlist.PlaylistMissing:
        raise HTTPException(status_code=404, detail=f"playlist {body.playlist_id} not found") from None
    except room_playlist.PlaylistEmpty as e:
        raise HTTPException(status_code=400, detail=f"playlist {e.name!r} has no tracks") from None
    except room_playlist.NothingPlayable as e:
        raise HTTPException(
            status_code=404,
            detail=(f"MPD couldn't find any of the {e.total} songs in {e.name} "
                    "— try 'rescan my library'"),
        ) from None
    except Exception as e:
        log.warning("admin play-playlist id=%s MPD raised: %s", body.playlist_id, e)
        raise HTTPException(status_code=502, detail=f"MPD error: {e}") from e

    latency_ms = int((time.monotonic() - started) * 1000)
    first = played.first
    async with session_scope() as s:
        await IntentLogRepository(s).log(
            room_id=body.room_id,
            transcript=(
                f"[ui] play playlist #{body.playlist_id} "
                f"(mode={mode})"
            ),
            matched_handler="playlist",
            matched_path=None,
            online=True,
            latency_ms=latency_ms,
        )
        # Play history for the "Recently played" tab (UI-initiated).
        await record_media_play(
            s,
            room_id=body.room_id,
            source="playlist",
            title=first.get("title"),
            artist=first.get("artist"),
            library_track_id=first["id"],
        )

    response = Response(
        text="ok",
        matched_handler="playlist",
        music_action="start",
        music_stream_url=mpd_stream_url_for(body.room_id),
    )
    await _admin_dispatch_music(response, body.room_id)

    return {
        "played": True,
        "playlist_id": body.playlist_id,
        "playlist_name": played.name,
        "mode": mode,
        "track_id": first["id"],
        "title": first.get("title"),
        "artist": first.get("artist"),
        "latency_ms": latency_ms,
        # The whole playlist as the room's queue (2026-11-12).
        "total": played.total,
        "queued": played.queued,
        "skipped": played.skipped,
        "loading": played.loading,
        "up_next": {"session_id": played.session_id} if played.session_id else None,
    }


_MUSIC_ACTIONS = {
    "pause": "pause the music",
    "resume": "resume",
    "stop": "stop the music",
    "skip": "next",
    "next": "next",
    "previous": "previous",
}
#: ``scope=room`` on a stop: the room alone — in a group it leaves and the
#: others play on — as the spoken "stop here" (2026-11-15).
_STOP_HERE_TRANSCRIPT = "stop the music here"


# What a control that did not happen answers, by ``Response.failure``.
_MUSIC_FAILURE_STATUS = {
    "unreachable": 502,   # the room's music player didn't answer
    "not_playing": 409,   # it answered: nothing is playing to act on
    "no_speakers": 503,   # no room has a music player yet
}

# Which part of the house a music control or a cast that didn't happen
# failed on, by ``Response.failure``: ``failed`` in the error body, beside
# the ``detail`` in words. Nothing failed for a 409 (the player answered).
_MUSIC_FAILED_PART = {
    "unreachable": "music_player",
    "no_speakers": "satellite",
}


class _MusicFailure(HTTPException):
    """A room's music control or a cast that didn't happen, naming the part
    that failed (``failed`` in the body; ``_music_failure_body``):

    * ``music_player`` — the room's music player, which runs on the domovoi
      server (one MPD daemon per room), didn't answer: refused, gone, or
      frozen. The room's satellite has nothing to do with it.
    * ``satellite`` — no satellite has connected yet, so no room has a
      speaker to play on.

    The app and the dashboard pick their hint from it. Before 2026-10-01 the
    app read every 5xx from a cast as "its speaker isn't answering (is the
    office satellite online?)" while office's satellite was connected and
    the server's music player was the one that had frozen (ft)."""

    def __init__(self, status_code: int, detail: str, failed: str) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.failed = failed


@app.exception_handler(_MusicFailure)
async def _music_failure_body(request: Request, exc: _MusicFailure) -> JSONResponse:
    # ``failed`` first: a client that keeps only the head of an error body
    # (the app's message keeps 200 characters) still has it.
    return JSONResponse(
        status_code=exc.status_code,
        content={"failed": exc.failed, "detail": exc.detail},
    )


def _music_player_detail(room_id: str) -> str:
    return f"the music player for {room_id} on the domovoi server isn't answering"


def _music_player_down(room_id: str) -> _MusicFailure:
    """The room's music player on the server didn't answer (502)."""
    return _MusicFailure(502, _music_player_detail(room_id), "music_player")


def _music_failure_detail(failure: str, room_id: str, response: Response) -> str:
    if failure == "unreachable":
        return _music_player_detail(room_id)
    if failure == "not_playing":
        return f"nothing is playing in {room_id}"
    return response.text


@app.post(
    "/v1/admin/music/{action}/{room_id}",
    # Device tier: pause / resume / stop / skip in a room. A guest (no
    # credential) may pause, resume, skip and go back while the room is
    # playing — never stop — unless an admin banned it, throttled per
    # address (domovoi/guest_queue.py).
    dependencies=[Depends(require_device_or_active_room_guest), Depends(room_ids.require_room_id_path)],
)
async def admin_music_action(
    action: str,
    room_id: str,
    request: Request,
    scope: Literal["group", "room"] | None = Query(
        None,
        description=(
            "stop only: `group` (the default) stops every room of the room's "
            "group, as pause pauses it; `room` stops this room alone (it "
            "leaves the group, the others play on). Ignored for the other "
            "actions and for a room in no group."
        ),
    ),
) -> dict[str, Any]:
    """A room's transport control (the dashboard's, the app's and the
    kiosk's buttons), routed as its spoken equivalent.

    A control that did not happen answers non-2xx (``Response.failure``:
    502 the room's player didn't answer, 409 nothing was playing, 503 no
    room has a player), never a 200 carrying the spoken apology. Before
    2026-10-01 a pause MPD never got answered 200 "I couldn't reach the
    music player.", and the app and the dashboard, handing playback off,
    took the room for paused (ft, office's MPD frozen). A 200 carries
    ``ok: true``. A 502 or 503 also names the part that failed
    (``failed``: ``music_player`` or ``satellite``, ``_MusicFailure``). A
    voice turn says what it always said.

    A stop in a room of a group stops the whole group (``scope=group``, the
    default), as a pause pauses it; ``scope=room`` stops this room alone —
    it leaves the group (owner, 2026-11-15). Before 1.3.0's change a stop
    was always the room alone."""
    transcript = _MUSIC_ACTIONS.get(action)
    if action == "stop" and scope == "room":
        transcript = _STOP_HERE_TRANSCRIPT
    if transcript is None:
        raise HTTPException(
            status_code=400,
            detail=f"invalid action {action!r}; valid: {sorted(_MUSIC_ACTIONS)}",
        )
    response = await _admin_route_intent(transcript, room_id, request=request)
    await _admin_dispatch_music(response, room_id)
    failure = response.failure
    if failure is not None:
        status = _MUSIC_FAILURE_STATUS.get(failure, 502)
        detail = _music_failure_detail(failure, room_id, response)
        part = _MUSIC_FAILED_PART.get(failure)
        if part is not None:
            raise _MusicFailure(status, detail, part)
        raise HTTPException(status_code=status, detail=detail)
    return {"ok": True, **_admin_response_dict(response)}


@app.post(
    "/v1/admin/music/mpd-rescan",
    # Device tier: the MPD half of a post-write refresh, nothing else.
    dependencies=[Depends(require_device)],
)
async def admin_music_mpd_rescan() -> dict[str, Any]:
    """Tell every provisioned room's MPD to rescan MUSIC_DIR.

    The playability half of what ``/v1/admin/library/reindex`` does, on
    its own and without the library sweep. It exists because the per-room
    MPD daemons are reachable only from this process (``_room_ports`` is
    filled when a satellite connects to ``/v1/stream/{room_id}``), so the
    web process cannot fan the ``update`` out itself after it writes an
    uploaded file.

    Device tier, deliberately: it takes no caller input, touches no
    database, and asks each daemon to re-read a directory it already
    watches — the same class of work as the playback and queue routes
    above, and strictly less than the "rescan my library" voice command
    that ``/v1/intent`` already reaches on this tier. The library-wide
    sweep below stays admin-gated (CORE-4); this is not it.
    """
    from domovoi.clients.mpd import iter_mpd_clients

    rooms = iter_mpd_clients()
    updated = 0
    for room_id, mpd in rooms:
        try:
            await mpd.update_library()
            updated += 1
        except Exception as e:
            log.warning("mpd-rescan: MPD update failed for room=%s: %s", room_id, e)
    return {"rooms": len(rooms), "updated": updated}


class _TracksRemovedBody(BaseModel):
    file_paths: list[str] = Field(default_factory=list, max_length=200)


@app.post(
    "/v1/admin/music/tracks-removed",
    # Admin tier: only an admin takes a song out of the library (the web's
    # DELETE /api/music/library/{id} and the duplicates clean-up), and this
    # is that delete's second half.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_music_tracks_removed(body: _TracksRemovedBody) -> dict[str, Any]:
    """Library songs just taken out of the library leave every room's
    player (S2-18): a room playing one goes on to the next song in its
    queue, or stops when nothing comes after it; every copy leaves the
    queues. See ``domovoi/music_track_removed.py``."""
    from domovoi.music_track_removed import drop_removed_tracks

    rooms = await drop_removed_tracks(app, body.file_paths)
    return {"rooms": rooms}


@app.post(
    "/v1/admin/library/reindex",
    # Admin tier: a full library sweep plus an MPD rescan per room.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_library_reindex() -> dict[str, Any]:
    """Kick the library indexer in the background, then tell every
    per-room MPD to rescan MUSIC_DIR.

    Returns immediately with a queued ack — the sweep (~1 s per 1 k
    files) plus the per-room MPD updates run as one asyncio task so the
    request returns while it works.

    The MPD update half is what makes hand-placed and web-uploaded
    files *playable*: on the Windows + Docker Desktop host, inotify
    events from the bind-mounted MUSIC_DIR don't reach the MPD
    containers, so their ``auto_update`` never fires and a freshly
    dropped file stays invisible to ``play-track`` until something
    issues ``update``. This mirrors the two-step the voice "rescan my
    library" path (``MusicHandler._rescan_library``) already runs, so
    the web "Rescan library" button and uploads behave the same as the
    spoken command.
    """
    from domovoi.clients.mpd import iter_mpd_clients
    from domovoi.workers.library_indexer import index_music_dir

    async def _reindex_then_update_mpd() -> None:
        try:
            await index_music_dir()
        except Exception as e:
            log.warning("admin reindex: library indexer failed: %s", e)
        # "Rescan library" asks the Cover Art Archive again about tracks it
        # had no art for, or that were skipped (V058).
        try:
            from domovoi.db.session import session_scope as _scope

            async with _scope() as s:
                await s.execute(text(
                    "DELETE FROM library_cover_art WHERE state IN ('no_art', 'skipped')"
                ))
                await s.commit()
        except Exception as e:  # noqa: BLE001 — a lane without V058
            log.debug("admin reindex: couldn't clear cover-art misses: %s", e)
        # Each per-room MPD has its own database file, so every daemon
        # has to rescan — `update` on one doesn't index the new file in
        # the others.
        for room_id, mpd in iter_mpd_clients():
            try:
                await mpd.update_library()
            except Exception as e:
                log.warning(
                    "admin reindex: MPD update failed for room=%s: %s", room_id, e
                )

    asyncio.create_task(_reindex_then_update_mpd(), name="admin-library-reindex")
    return {"queued": True, "worker": "library_indexer"}


@app.post(
    "/v1/admin/library/enrich",
    # Admin tier: a long rate-limited run against outside services.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_library_enrich() -> dict[str, Any]:
    """Kick the library enricher in the background.

    The enricher is rate-limited (~1 req/sec against AcoustID +
    Shazam), so this can take ~13 minutes for a fresh 750-track
    library. Voice path replies with an ETA + final announcement;
    the web caller doesn't get the announcement, just the queued ack.

    It is only queued when it can do something (fix B3): under
    ``INTERNET_ACCESS=never`` the answer is the 409 internet-off
    refusal; disabled, offline, no provider (no AcoustID key and no
    Shazam add-on) or a sweep already running answer
    ``{"queued": false, "reason": ...}`` and start nothing.
    """
    from domovoi import egress
    from domovoi.workers import library_enricher

    if egress.internet_turned_off():
        raise egress.http_exception("library song recognition")
    if not settings.library_enricher_enabled:
        return {"queued": False, "reason": "disabled"}
    probe = getattr(app.state, "probe", None)
    if probe is not None and not probe.online:
        return {"queued": False, "reason": "offline"}
    if not library_enricher.provider_available():
        return {"queued": False, "reason": "no_provider"}
    if library_enricher.enrich_running():
        return {"queued": False, "reason": "running"}

    asyncio.create_task(library_enricher.enrich_library(), name="admin-library-enrich")
    return {"queued": True, "worker": "library_enricher"}


class EnrichRequeueWindow(BaseModel):
    """When the tracks to put back were marked ``disagreed``:
    ``since <= enriched_at < until``, ISO 8601 with a timezone."""

    model_config = ConfigDict(extra="forbid")
    since: AwareDatetime
    until: AwareDatetime

    @model_validator(mode="after")
    def _ordered(self) -> "EnrichRequeueWindow":
        if self.until <= self.since:
            raise ValueError("until must be after since")
        return self


class EnrichRepairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requeue_disagreed: EnrichRequeueWindow | None = None


@app.post(
    "/v1/admin/library/enrich/repair",
    # Admin tier, like the sweep it repairs after: it rewrites names
    # library-wide and reads every matched file's tags.
    dependencies=[Depends(require_admin_mutation)],
)
async def admin_library_enrich_repair(
    body: EnrichRepairRequest | None = None,
) -> dict[str, Any]:
    """RETIRED without a body (2026-11-28): ``410`` pointing at the
    re-match (``/v1/admin/library/enrich/rematch``), which puts the file's
    own names back behind a dry run the owner approves by its
    ``batch_id``; the immediate repair would now rewrite that whole list
    unasked. ``{"queued": false, "reason": "running"}`` while a sweep is in
    progress.

    With ``{"requeue_disagreed": {"since": ..., "until": ...}}`` it runs
    no repair: instead every track marked ``disagreed`` with
    ``since <= enriched_at < until`` goes back in the enrichment queue
    (``library_enricher.requeue_disagreed``; the undo for a repair that
    marked tracks wrongly), and a sweep is started when one can run.
    ``{"requeued": n, "sweep": "queued" | <reason it isn't>}``."""
    from domovoi.workers import library_enricher

    if library_enricher.enrich_running():
        return {"queued": False, "reason": "running"}
    if body is not None and body.requeue_disagreed is not None:
        window = body.requeue_disagreed
        out = await library_enricher.requeue_disagreed(window.since, window.until)
        if out["skipped"]:
            return {"queued": False, "reason": out["skipped"]}
        # The tracks are queued either way; a sweep that can't start now
        # (internet off, offline, no provider) picks them up later.
        try:
            sweep = await admin_library_enrich()
        except HTTPException:
            sweep = {"queued": False, "reason": "internet_off"}
        return {
            "requeued": out["requeued"],
            "sweep": "queued" if sweep.get("queued") else sweep.get("reason", "not_queued"),
        }
    # Retired 2026-11-28: under the strict name check the repair would
    # rewrite every track the re-match's dry run lists, at once and with
    # nobody approving the list. The re-match does the same work behind a
    # dry run and its batch_id.
    raise HTTPException(status_code=410, detail={
        "reason": "retired",
        "message": "the repair is retired; use the re-match: POST "
                   "/v1/admin/library/enrich/rematch (a dry run that changes nothing), "
                   "then the same with {\"apply\": true, \"batch_id\": ...}",
        "use": "/v1/admin/library/enrich/rematch",
    })


class EnrichRematchRequest(BaseModel):
    """``apply`` false (the default): the dry run. ``apply`` true: apply
    the dry run whose ``batch_id`` is given, or only ``track_ids`` of it."""

    model_config = ConfigDict(extra="forbid")
    apply: bool = False
    batch_id: UUID | None = None
    track_ids: list[int] | None = Field(default=None, min_length=1, max_length=20000)


_REMATCH_STATUS = "/v1/admin/library/enrich/rematch/status"
_JOB_ERROR_STATUS = {"changed": 409, "running": 409, "not_in_dry_run": 422, "error": 500}


def _rematch_job_answer(job: Any) -> Any:
    """A re-match job as a route's answer: its result once done (200), the
    refusal it ended in (409 / 422 / 500), or 202 while it still runs."""
    if job.state == "done":
        return {**(job.result or {}), "job_id": job.id}
    if job.state == "failed":
        error = job.error or {"reason": "error"}
        return JSONResponse(status_code=_JOB_ERROR_STATUS.get(error.get("reason"), 500),
                            content={"detail": error, "job_id": job.id})
    return JSONResponse(status_code=202, content={
        "running": True, "job": job.as_dict(with_result=False), "status": _REMATCH_STATUS})


def _start_rematch_job(kind: str, params: dict[str, Any], factory: Any) -> Any:
    from domovoi.workers import library_rematch

    try:
        return library_rematch.start_job(kind, params, factory)
    except library_rematch.Busy as e:
        raise HTTPException(status_code=409, detail={
            "reason": "busy", "message": f"a re-match {e.job.kind} is running",
            "job": e.job.as_dict(with_result=False), "status": _REMATCH_STATUS,
        }) from e


@app.post(
    "/v1/admin/library/enrich/rematch",
    # Security tier (no pre-setup grace): applied, it rewrites names
    # library-wide; the dry run reads every matched file's tags.
    dependencies=[Depends(require_admin_security)],
)
async def admin_library_enrich_rematch(body: EnrichRematchRequest | None = None) -> Any:
    """Hold every track song recognition matched to the strict name check
    (``domovoi/workers/library_rematch.py``). No body, or ``{"apply":
    false}``: the DRY RUN, which changes nothing and lists every track
    that fails, with its proposed action (``restore_rematch``,
    ``restore_review`` or ``bad_encoding``) and a ``batch_id`` naming
    exactly that list. ``{"apply": true, "batch_id": ..., "track_ids":
    [...]?}`` applies it (or only those tracks of it), logged in
    ``library_tag_changes`` (cause ``rematch``), and starts a sweep for the
    tracks put back in the queue when one can run; the same apply again
    answers ``already_applied``.

    Each runs as a background job: the answer comes inline when the job
    ends within :data:`library_rematch.INLINE_WAIT_SEC`, else ``202``
    ``{"running": true, "job", "status"}`` and ``GET .../rematch/status``
    has it. The same request while its job runs joins it; another is
    ``409`` ``busy``. ``409`` ``changed`` (``detail.batch_id`` is the
    current one: run the dry run again) or ``running`` (a sweep); ``422``
    ``not_in_dry_run``. No network: reads the files' tags only."""
    from domovoi.workers import library_rematch

    body = body or EnrichRematchRequest()
    if not body.apply:
        if body.batch_id is not None or body.track_ids is not None:
            raise HTTPException(status_code=422, detail="batch_id and track_ids are for apply=true")
        job = _start_rematch_job("dry_run", {}, library_rematch.dry_run)
    else:
        if body.batch_id is None:
            raise HTTPException(status_code=422, detail="apply=true needs the dry run's batch_id")
        batch_id = str(body.batch_id)
        track_ids = sorted(set(body.track_ids or ()))

        async def run_apply() -> dict[str, Any]:
            out = await library_rematch.apply(batch_id, track_ids)
            out["sweep"] = "not_needed"
            if out["rematch"] and not out["already_applied"]:
                # Started from the job, so the requeued tracks are looked
                # up even if the caller went away.
                try:
                    sweep = await admin_library_enrich()
                except HTTPException:
                    sweep = {"queued": False, "reason": "internet_off"}
                out["sweep"] = "queued" if sweep.get("queued") else sweep.get("reason", "not_queued")
            return out

        job = _start_rematch_job("apply", {"batch_id": batch_id, "track_ids": track_ids}, run_apply)
    return _rematch_job_answer(await library_rematch.wait_for(job))


@app.get(_REMATCH_STATUS, dependencies=[Depends(require_admin_security_read)])
async def admin_library_enrich_rematch_status() -> dict[str, Any]:
    """The running or last re-match job (dry run, apply or undo): ``{"job":
    {"id", "kind", "params", "state", "started_at", "finished_at",
    "error", "result"}}``, or ``{"job": null}`` before the first one. A
    security read, like the routes it reports on."""
    from domovoi.workers import library_rematch

    job = library_rematch.current_job()
    return {"job": job.as_dict() if job is not None else None}


class TagChangesUndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: UUID


@app.post(
    "/v1/admin/library/tag-changes/undo",
    # Security tier: it rewrites names library-wide, like the runs it undoes.
    dependencies=[Depends(require_admin_security)],
)
async def admin_library_tag_changes_undo(body: TagChangesUndoRequest) -> Any:
    """Undo one batch of ``library_tag_changes`` (an enricher sweep, a
    repair, a re-match or an undo): each track gets its ``old`` values back
    where its title, artist and recording id still equal the batch's
    ``new``; one ``old`` would leave waiting for song recognition is stamped
    ``disagreed`` instead, its undone answer kept for "Needs review"; a
    track a person edited by hand (outcome ``manual`` or ``reviewed``) is
    never touched (``library_tag_changes.undo_batch``). Runs as a re-match
    job (see the rematch route): inline, ``202`` while it runs, ``409``
    while a sweep, repair or other job runs. Undoing a batch again changes
    nothing."""
    from domovoi import library_tag_changes
    from domovoi.workers import library_enricher, library_rematch

    batch_id = str(body.batch_id)

    async def run_undo() -> dict[str, Any]:
        if library_enricher.enrich_running():
            return {"skipped": "running"}
        library_enricher._sweep_running = True
        try:
            return await library_tag_changes.undo_batch(batch_id)
        finally:
            library_enricher._sweep_running = False

    if library_enricher.enrich_running() and not library_rematch.job_running():
        raise HTTPException(status_code=409, detail={"reason": "running"})
    job = _start_rematch_job("undo", {"batch_id": batch_id}, run_undo)
    return _rematch_job_answer(await library_rematch.wait_for(job))


@app.get("/v1/admin/library/tag-changes", dependencies=[Depends(require_admin_security_read)])
async def admin_library_tag_changes(limit: int = 50) -> dict[str, Any]:
    """The most recent ``library_tag_changes`` batches, newest first:
    ``batch_id``, ``cause``, ``changes``, ``undone``, ``first_at``,
    ``last_at``. A security read, like the undo it serves."""
    from domovoi import library_tag_changes

    return {"batches": await library_tag_changes.list_batches(limit)}


# ─── Streaming ────────────────────────────────────────────────────────────


async def _refuse_ws(ws: WebSocket, code: str, detail: str) -> None:
    """Turn a WS upgrade away with nothing created.

    Accept-then-close so the peer gets a readable 1008 close frame and a
    one-line ``error`` payload (the satellite client and the Android app
    already handle both from the hello gate) instead of a bare handshake
    failure. Called BEFORE any session object exists, so no registry —
    ``active_sessions``, ``active_dropins``, ``satellite_full_duplex`` —
    is touched on this path.
    """
    try:
        await ws.accept()
        await ws.send_text(json.dumps({"type": "error", "code": code}))
    except Exception:  # noqa: BLE001 — peer may already be gone
        pass
    try:
        await ws.close(code=1008)
    except Exception:  # noqa: BLE001
        pass
    # The detail carries the path and Origin the caller chose, and this is
    # refused before anything proved who asked: the warning names the socket's
    # kind only (domovoi/untrusted_text.py).
    kind = "/".join(ws.scope.get("path", "").split("/")[:3])
    log.warning("ws upgrade refused (%s) on %s", code, shown(kind, 32))
    log.info("ws upgrade refused (%s): %s", code, shown(detail, 160))


@app.websocket("/v1/stream/{room_id}")
async def stream(ws: WebSocket, room_id: str) -> None:
    """Bidirectional audio + control stream for Pi satellites.

    See `domovoi/streaming.py` for the wire protocol.

    A browser page may open a WebSocket to any host — the same-origin
    policy does not apply to upgrades — so ``Origin`` is checked here
    against the LAN regex before a session exists. Satellites and every
    other non-browser client send no ``Origin``, which passes; the
    credential that actually authenticates a satellite is still the
    pairing token in its ``hello`` frame.
    """
    # Whatever opens a room socket talks to this server, even one refused
    # below: it is not a device set up for a different one (S3-4,
    # join_problems.identity_checked).
    source = _room_device_source(ws)
    if source is not None:
        join_problems.stream_opened(source)
    try:
        if not room_ids.is_room_id(room_id):
            await _refuse_ws(ws, "bad_room_id", f"/v1/stream/{room_id!r} is not a room id")
            return
        if not origin_allowed(ws.headers.get("origin")):
            await _refuse_ws(
                ws, "cross_origin",
                f"/v1/stream/{room_id} from Origin {ws.headers.get('origin')!r}",
            )
            return
        session = StreamSession(ws, room_id)
        web_hop.note_lan_caller(ws)
        await session.run()
    finally:
        if source is not None:
            join_problems.stream_closed(source)


@app.websocket("/v1/room-audio/{satellite_id}")
async def room_audio(ws: WebSocket, satellite_id: str) -> None:
    """Timed room audio for one speaker (1.5.0): the room's sound, stamped
    with when each sample plays, plus the clock service. Wire protocol:
    docs/ROOM_AUDIO_PROTOCOL.md. Auth: the device's pairing token in its
    hello, checked as on ``/v1/stream`` (never pairs or parks here)."""
    if not origin_allowed(ws.headers.get("origin")):
        await _refuse_ws(
            ws, "cross_origin",
            f"/v1/room-audio/{satellite_id} from Origin {ws.headers.get('origin')!r}",
        )
        return
    from domovoi.room_playout.service import get_playout
    from domovoi.room_playout.session import RoomAudioSession

    await RoomAudioSession(ws, satellite_id, get_playout(app)).run()


async def _phone_caller(ws: WebSocket) -> tuple[str | None, dict[str, Any]]:
    """``(person name or None, the call log's fields)`` for a phone that
    calls a room: its device key's device and that device's claim. Best
    effort: nothing proven, nothing named."""
    from domovoi import calls_store

    fields: dict[str, Any] = {"kind": "phone_room"}
    try:
        async with session_scope() as s:
            if not await calls_store.has_tables(s):
                return None, {}
            dev = await calls_store.device_for_key(s, chat_access.presented_device_key(ws))
    except Exception as e:  # noqa: BLE001 — an unnamed caller
        log.debug("drop-in: the calling phone couldn't be named (%s)", type(e).__name__)
        return None, fields
    if dev is not None and dev.shared_screen:
        # A shared screen cannot call a room (CALLS.md 2.2): the caller refuses it.
        return None, {**fields, "shared_screen": True}
    if dev is None:
        return None, fields
    fields["caller_device_id"] = dev.device_id
    fields["caller_person_id"] = dev.person_id
    return dev.person_name, fields


def _phone_leg_id(raw_phone_id: str | None, device_id: str | None) -> str:
    """A phone leg's id in ``active_dropins``: ``phone-<device>`` for a
    device the server proved (by its key), else ``phone-anon-<the query's
    id>``, an id of another kind, so a caller without a key can never hold
    a keyed device's id (R8M-ROOMS-3). Never a room's id: the prefix."""
    if device_id:
        return f"phone-{device_id}"
    raw = raw_phone_id or "phone"
    if raw.startswith("phone-"):
        raw = raw[len("phone-"):]
    return f"phone-anon-{raw}"


@app.websocket("/v1/dropin/{room_id}")
async def phone_dropin(ws: WebSocket, room_id: str) -> None:
    """Drop-in-only stream for phones — joins the existing intercom bridge
    as a call peer WITHOUT registering as a satellite (no wake-word
    routing, no MPD, no eviction of the room's Pi).

    See `domovoi/phone_dropin.py` for the wire protocol. ``phone_id``
    (query param) is the caller's identity in ``active_dropins``; give it
    a stable per-device value so busy-checks work.

    DEVICE TIER. This socket carries a room's live microphone, so the
    upgrade itself is the gate: the caller presents the household
    ``X-Device-Token`` header (Android, satellites) or ``?token=`` (a
    browser, which cannot set headers — the same value the dashboard
    sends as the header elsewhere), or an admin ``Authorization: Bearer``.
    Anything else is closed 1008 here, before a ``PhoneDropinSession``
    exists, so the refusal leaves ``active_dropins`` untouched and the
    target room never learns a call was attempted.

    No pre-setup grace (CORE-14): before an admin exists the upgrade is
    closed 1008 with ``code: setup_required`` whatever it presents — the
    WebSocket form of the security tier's 501. While the call is open the
    credential is read again every 30 s, as a plugin socket's is (CORE-44).
    """
    from domovoi.phone_dropin import PhoneDropinSession

    if not room_ids.is_room_id(room_id):
        await _refuse_ws(ws, "bad_room_id", f"/v1/dropin/{room_id!r} is not a room id")
        return
    if not origin_allowed(ws.headers.get("origin")):
        await _refuse_ws(
            ws, "cross_origin",
            f"/v1/dropin/{room_id} from Origin {ws.headers.get('origin')!r}",
        )
        return
    verdict = await admin_auth_mod.live_mic_websocket_admission(ws)
    if verdict == "setup_required":
        await _refuse_ws(
            ws, "setup_required",
            f"/v1/dropin/{room_id} before first-run admin setup — a room's "
            "live microphone is not part of the pre-setup grace",
        )
        return
    if verdict not in ("ok", "admin"):
        await _refuse_ws(
            ws, "unauthorized",
            f"/v1/dropin/{room_id} needs {admin_auth_mod.DEVICE_TOKEN_HEADER} "
            "(or ?token=) or an admin Bearer",
        )
        return

    from domovoi import kids_room

    if await kids_room.is_kids_room(room_id):
        # A kids' room (1.6.0): only /v1/kids-listen reaches it, with its
        # own rules (parents and admins, the chime, the light, the log).
        await _refuse_ws(ws, "kids_room", f"/v1/dropin/{room_id}: a kids' room")
        return

    from domovoi.phone_voice import PHONE_ID_RE

    raw_phone_id = ws.query_params.get("phone_id")
    # The same device-id shape the phone's voice turns take: the id is a
    # registry key and is spoken in ring mode.
    if raw_phone_id is not None and raw_phone_id != "" and not PHONE_ID_RE.match(raw_phone_id):
        await _refuse_ws(ws, "bad_phone_id", f"/v1/dropin/{room_id}: phone_id is not a device id")
        return
    # Who is calling (1.6.0): a keyed phone's person, said to a rung room
    # and kept in the call log. A phone without a key still calls, as before.
    caller_label, log_fields = await _phone_caller(ws)
    if log_fields.get("shared_screen"):
        # A shared screen cannot open a room's microphone, at home or away
        # (CALLS.md 2.2; the away path refuses it as "not_a_member").
        await _refuse_ws(ws, "not_a_member", f"/v1/dropin/{room_id}: a shared screen cannot call a room")
        return
    keyed_device = log_fields.get("caller_device_id")
    # A keyed phone's id comes from who its key proves it is, never from the
    # query: it cannot claim another device's id (R8-CALLS-1). A phone with
    # no key gets an id of its own kind, so it can never hold
    # phone-<device>, the id the house uses for a keyed device's calls, and
    # keep that phone from calling (R8M-ROOMS-3).
    phone_id = _phone_leg_id(raw_phone_id, keyed_device)
    if phone_id in ws.app.state.active_sessions:
        await _refuse_ws(ws, "bad_phone_id", f"/v1/dropin/{room_id}: phone_id names a room")
        return
    # At most 20 calls into rooms an hour from one phone (CALLS.md 8.4),
    # counted by its device when its key names one, else by its phone_id.
    from domovoi import calls as calls_mod

    if not calls_mod.registry(ws.app).phone_may_call(str(log_fields.get("caller_device_id") or phone_id)):
        await _refuse_ws(ws, "rate", f"/v1/dropin/{room_id}: too many calls from one phone")
        return
    session = PhoneDropinSession(ws, phone_id=phone_id, target_room=room_id,
                                 caller_label=caller_label, call_log_fields=log_fields)

    async def _still() -> bool | str:
        # CORE-44: the credential that opened the call is read again every
        # 30 s; a rotated token, a sign-out or an idled-out session ends it
        # (1008). And what the upgrade checked about the room and the
        # caller still holds (R8M-ROOMS-2): the room didn't become a kids'
        # room, a keyed phone's key still names that device, not a shared
        # screen.
        if not await admin_auth_mod.device_websocket_still_admitted(ws, verdict):
            return False
        if await kids_room.is_kids_room(room_id):
            return "kids_room"
        if keyed_device:
            # Read directly, so a database error counts as a failed check
            # (three in a row end the call), never as a changed device.
            from domovoi import calls_store

            async with session_scope() as s:
                now = await calls_store.device_for_key(s, chat_access.presented_device_key(ws))
            if now is None or now.device_id != keyed_device:
                return "device_changed"
            if now.shared_screen:
                return "not_a_member"
        return True

    await admin_auth_mod.run_while_admitted(
        ws, verdict, session.run(), what=f"drop-in {phone_id}->{room_id}", still=_still)


@app.websocket("/v1/kids-listen/{room_id}")
async def kids_listen(ws: WebSocket, room_id: str) -> None:
    """Kids' room listen-in (1.6.0): a parent's or an admin's phone hears
    a kids' room and can talk back, for 30 minutes at a time. Wire
    protocol and refusal codes: docs/API_REFERENCE.md, "Kids' room
    listen-in"; the rules: domovoi/kids_room.py and domovoi/kids_listen.py.

    Gates, in order, each closing 1008 before anything opens: the room id;
    ``Origin``; a caller on the public internet (a listen-in is for the home
    network; the away path never carries one); the live-microphone device
    tier (household token or admin Bearer; nothing before setup); then
    WHO: the device key (``X-Domovoi-Device-Key``) and its person's claim,
    or a live admin Bearer on a keyed device, against the room's parents.
    A refusal from a keyed device is written to the listen log.

    While it runs, every 30 s, the credential that opened it AND the
    listener's right to this room are read again; either failing ends it.
    """
    from domovoi import kids_room
    from domovoi.kids_listen import KidsListenSession

    if not room_ids.is_room_id(room_id):
        await _refuse_ws(ws, "bad_room_id", f"/v1/kids-listen/{room_id!r} is not a room id")
        return
    if not origin_allowed(ws.headers.get("origin")):
        await _refuse_ws(
            ws, "cross_origin",
            f"/v1/kids-listen/{room_id} from Origin {ws.headers.get('origin')!r}",
        )
        return
    # Fail closed (R8-KIDS-3): an empty or unreadable address is not home,
    # and on WSL neither is a caller a proxy on the PC says is outside
    # (web_hop.home_caller).
    if not web_hop.home_caller(ws):
        await _refuse_ws(ws, "not_home_network", f"/v1/kids-listen/{room_id} from a public address")
        return
    verdict = await admin_auth_mod.live_mic_websocket_admission(ws)
    if verdict == "setup_required":
        await _refuse_ws(ws, "setup_required", f"/v1/kids-listen/{room_id} before first-run admin setup")
        return
    if verdict not in ("ok", "admin"):
        await _refuse_ws(ws, "unauthorized", f"/v1/kids-listen/{room_id} without a household credential")
        return

    from domovoi.phone_voice import PHONE_ID_RE

    raw_phone_id = ws.query_params.get("phone_id")
    if raw_phone_id is not None and raw_phone_id != "" and not PHONE_ID_RE.match(raw_phone_id):
        await _refuse_ws(ws, "bad_phone_id", f"/v1/kids-listen/{room_id}: phone_id is not a device id")
        return
    try:
        async with session_scope() as s:
            who = await kids_room.listener_from(ws, s)
            room, code = await kids_room.authorize(s, room_id, who)
            if room is not None and code is not None:
                await kids_room.log_refused(s, room, who, code)
    except Exception as e:  # noqa: BLE001 — can't check: refused
        log.warning("kids-listen %s: the check couldn't run (%s)", room_id, type(e).__name__)
        await _refuse_ws(ws, "unavailable", f"/v1/kids-listen/{room_id}: check failed")
        return
    if code is not None or room is None:
        await _refuse_ws(ws, code or kids_room.NOT_KIDS_ROOM, f"/v1/kids-listen/{room_id}: {code}")
        return
    # The leg's id is the device the server just proved, never the query's
    # (R8M-ROOMS-3); the query's id only names a caller with no device.
    phone_id = _phone_leg_id(raw_phone_id, who.device_id)
    if phone_id in ws.app.state.active_sessions:
        await _refuse_ws(ws, "bad_phone_id", f"/v1/kids-listen/{room_id}: phone_id names a room")
        return

    session = KidsListenSession(ws, phone_id=phone_id, room=room, listener=who)

    async def _still() -> bool | str:
        if not await admin_auth_mod.device_websocket_still_admitted(ws, verdict):
            session.end_reason = "not_allowed"
            return False
        if await session.still_allowed():
            return True
        # The listener lost the right to this room (a parent taken off it,
        # the room unmarked): the phone heard `listen_stopped` with the
        # code and words; the close reason is the same code.
        return session.stopped_code or False

    await admin_auth_mod.run_while_admitted(
        ws, verdict, session.run(), what=f"kids listen-in {phone_id}->{room_id}", still=_still)


# ─── Calls (1.6.0, phase C1: ringing at home) ────────────────────────────


async def _calls_gate(ws: WebSocket, what: str) -> tuple[str, Any] | None:
    """The gates every calls socket shares, in order, each closing 1008
    before anything opens: ``Origin``; a caller on the public internet
    (calls at home are for the home network); the live-microphone device
    tier (household token or admin Bearer, nothing before setup); the
    device key of a claimed, non-shared device holding a ring key; and the
    device not being locked out for failed proofs. Returns ``(verdict,
    device)`` or None when refused. ``what`` is the log's name for the
    socket: never a device id or a call id."""
    from domovoi import calls, calls_store

    if not origin_allowed(ws.headers.get("origin")):
        await _refuse_ws(ws, "cross_origin", f"{what} from another Origin")
        return None
    # Fails closed: an address that can't be read isn't home. The web's
    # ring-key route uses the same rule (net_safety.is_home_peer).
    if not web_hop.home_caller(ws):
        await _refuse_ws(ws, "not_home_network", f"{what} not from the home network")
        return None
    verdict = await admin_auth_mod.live_mic_websocket_admission(ws)
    if verdict == "setup_required":
        await _refuse_ws(ws, "setup_required", f"{what} before first-run admin setup")
        return None
    if verdict not in ("ok", "admin"):
        await _refuse_ws(ws, "unauthorized", f"{what} without a household credential")
        return None
    try:
        async with session_scope() as s:
            dev = await calls_store.device_for_key(s, chat_access.presented_device_key(ws))
    except Exception as e:  # noqa: BLE001 — can't check: refused
        log.warning("%s: the check couldn't run (%s)", what, type(e).__name__)
        await _refuse_ws(ws, "unavailable", f"{what}: check failed")
        return None
    code = calls_store.listen_refusal(dev)
    if code is not None:
        await _refuse_ws(ws, code, f"{what}: {code}")
        return None
    assert dev is not None
    if calls.registry(ws.app).limiter.locked_for(dev.device_id) > 0:
        await _refuse_ws(ws, "too_many_tries", f"{what}: locked out after failed proofs")
        return None
    web_hop.note_lan_caller(ws)
    return verdict, dev


@app.websocket("/v1/calls/listen")
async def calls_listen(ws: WebSocket) -> None:
    """A phone's line for being rung at home (1.6.0 calls, phase C1). Wire
    protocol: docs/API_REFERENCE.md, "Calls"; the rules: domovoi/calls.py.

    After the shared gates (:func:`_calls_gate`) the house sends a
    challenge and the phone signs it with its ring key within 10 seconds;
    anything else closes 4401 ``ring_key_proof`` and counts toward the
    lockout. Then ``{"type": "listening"}``, and ``ring`` /
    ``ring_cancel`` events as rooms call this phone's person; the phone
    answers with ``answer`` / ``decline`` frames. One line per phone: a
    newer one ends the older. Every 30 s the credential, the device key,
    its claim and its ring key are read again; any change ends the line.
    Nothing records when a line was open."""
    from domovoi import calls, calls_store

    gate = await _calls_gate(ws, "calls listen")
    if gate is None:
        return
    verdict, dev = gate
    reg = calls.registry(ws.app)
    fingerprint = calls.house_fingerprint()
    if fingerprint is None:
        await _refuse_ws(ws, "identity_unavailable", "calls listen: no server identity")
        return
    await ws.accept()
    proof = await calls.prove(ws, context=calls.LISTEN_CONTEXT, subject=dev.device_id,
                              ring_key=dev.ring_key, fingerprint=fingerprint)
    if proof != calls.PROOF_OK:
        # Only a signature that arrived and didn't verify counts toward the
        # lockout; a dropped or late handshake doesn't.
        if proof == calls.PROOF_BAD:
            reg.limiter.fail(dev.device_id)
        try:
            await ws.close(code=calls.CLOSE_PROOF, reason=calls.PROOF_REASON)
        except Exception:  # noqa: BLE001 — already gone
            pass
        return
    reg.limiter.ok(dev.device_id)
    line = calls.ListenLine(device_id=dev.device_id, person_id=int(dev.person_id),
                            person_name=dev.person_name, ws=ws)
    old = reg.add_line(line)
    if old is not None:
        # A home socket closes; an away line's request ends (R8M-ROOMS-6:
        # it had no socket, and its phone went on thinking it listened).
        from domovoi import calls_away

        await calls_away.close_line(old, "replaced")
    await line.send({"type": "listening", "calls": 1,
                     "ring_timeout_sec": int(getattr(settings, "dropin_ring_timeout_sec", 30.0) or 30)})

    async def _still() -> bool | str:
        if not await admin_auth_mod.device_websocket_still_admitted(ws, verdict):
            return False
        # The same key must still name the same device, claimed by the
        # same person, holding the same ring key.
        async with session_scope() as s:
            now = await calls_store.device_for_key(s, chat_access.presented_device_key(ws))
        if (now is None or calls_store.listen_refusal(now) is not None or now.device_id != dev.device_id
                or now.person_id != dev.person_id or now.ring_key != dev.ring_key):
            return "device_changed"
        return True

    try:
        await admin_auth_mod.run_while_admitted(ws, verdict, calls.run_line(reg, line), what="calls listen",
                                                still=_still)
    finally:
        reg.remove_line(line)


@app.websocket("/v1/calls/{call_id}/audio")
async def calls_audio(ws: WebSocket, call_id: str) -> None:
    """The answering phone's call audio (1.6.0 calls): 16 kHz mono int16
    PCM both ways, as ``/v1/dropin``. The call id alone never opens it: the
    shared gates (:func:`_calls_gate`), the device that ANSWERED, within
    10 seconds of the answer, once, and the ring-key proof over the call id
    (context ``domovoi-calls-audio-v1``). The id never reaches a log line:
    this route logs ``/v1/calls/{call_id}/audio`` and uvicorn's line is
    rewritten (domovoi/calls.py CallIdLogFilter)."""
    from domovoi import calls, calls_store

    what = "calls audio /v1/calls/{call_id}/audio"
    if not calls.valid_call_id(call_id):
        await _refuse_ws(ws, "bad_call_id", f"{what}: not a call id")
        return
    gate = await _calls_gate(ws, what)
    if gate is None:
        return
    verdict, dev = gate
    reg = calls.registry(ws.app)
    fingerprint = calls.house_fingerprint()
    if fingerprint is None:
        await _refuse_ws(ws, "identity_unavailable", f"{what}: no server identity")
        return
    # Used up here, before the proof: one socket per call id, whatever
    # happens next.
    call = reg.reserve_audio(call_id, dev.device_id)
    if call is None:
        await _refuse_ws(ws, "no_such_call", f"{what}: no answered call for this phone")
        return
    if calls.phone_leg_id(dev.device_id) in ws.app.state.active_dropins:
        # The phone is already in a call under this id: a second leg would
        # take its place in active_dropins, and the first call would drop
        # off the dashboard's live list (R8M-ROOMS-3).
        reg.fail_audio(call)
        await _refuse_ws(ws, "busy", f"{what}: this phone is already in a call")
        return
    await ws.accept()
    proof = await calls.prove(ws, context=calls.AUDIO_CONTEXT, subject=call_id, ring_key=dev.ring_key,
                              fingerprint=fingerprint)
    if proof != calls.PROOF_OK:
        if proof == calls.PROOF_BAD:
            reg.limiter.fail(dev.device_id)
        reg.fail_audio(call)
        try:
            await ws.close(code=calls.CLOSE_PROOF, reason=calls.PROOF_REASON)
        except Exception:  # noqa: BLE001 — already gone
            pass
        return
    reg.limiter.ok(dev.device_id)
    if not reg.audio_proven(call):
        try:
            await ws.send_text(json.dumps({"type": "error", "code": "call_gone"}))
            await ws.close(code=1008, reason="call_gone")
        except Exception:  # noqa: BLE001 — already gone
            pass
        return
    session = calls.CallAudioSession(ws, phone_id=calls.phone_leg_id(dev.device_id), call=call)

    async def _still() -> bool | str:
        # The credential, and (as the waiting line does) the same key still
        # naming the same device, claimed by the same person (R8M-ROOMS-2).
        if not await admin_auth_mod.device_websocket_still_admitted(ws, verdict):
            return False
        async with session_scope() as s:
            now = await calls_store.device_for_key(s, chat_access.presented_device_key(ws))
        if (now is None or calls_store.listen_refusal(now) is not None or now.device_id != dev.device_id
                or now.person_id != dev.person_id):
            return "device_changed"
        return True

    await admin_auth_mod.run_while_admitted(ws, verdict, session.run(), what="call audio", still=_still)


def ws_max_message_bytes() -> int:
    """What ``ws_max_size`` is set to: a little over the body limit a
    plugin socket enforces itself, and never under 4 MiB."""
    from domovoi.transport_guard import default_body_limit

    return max(4 * 1024 * 1024, default_body_limit() + 64 * 1024)


async def _admin_is_claimed() -> bool:
    async with admin_auth_mod.session_scope() as s:
        return await admin_auth_mod.has_admin_auth(s)


def _arm_admin_reset_cli() -> None:
    """``--reset-admin`` on a claimed house: a one-time code for the
    dashboard's "Forgot password?" (domovoi/admin_reset.py). Nothing else
    changes until it is used. The code is shown here and kept nowhere (the
    house stores its hash), so it takes a terminal."""
    from domovoi import admin_reset, host_kind

    if not admin_reset.house_folder_is_ours():
        print("nothing was changed: run this as the user Domovoi runs as. "
              "on a server set up by provision.sh:")
        print("cd /opt/domovoi && sudo -u domovoi -H .venv/bin/python -m domovoi.main --reset-admin")
        raise SystemExit(1)
    if not admin_auth_mod.stdout_is_terminal():
        print("nothing was changed: run this in a terminal, so the reset code can be shown.")
        raise SystemExit(1)
    on_windows = host_kind.is_wsl()
    code = admin_reset.generate_code()
    armed = asyncio.run(admin_reset.arm(
        admin_reset.code_sha256(code),
        admin_reset.SOURCE_PC if on_windows else admin_reset.SOURCE_SERVER,
        admin_reset.BY_COMMAND,
    ))
    if armed != "armed":
        print("nothing was changed: there is no admin password to reset.")
        raise SystemExit(1)
    # Plain ASCII output — Windows consoles default to cp1252.
    print(f"reset code: {admin_reset.display_code(code)}")
    print(f"open the dashboard{' on this PC' if on_windows else ''}, choose sign in, "
          "then 'Forgot password?', and type the code.")
    print("it works once, for 15 minutes. until then your old password still works.")


def _reset_admin_cli() -> None:
    """``python -m domovoi.main --reset-admin`` (design §7.2 password
    recovery). Local CLI only — this never has an HTTP surface.

    A claimed house gets a reset code (:func:`_arm_admin_reset_cli`). A
    house never set up, and a Mac's (which has no reset code yet), is put
    back before setup instead: drop the admin credential + every bearer
    session, then regenerate the one-time setup code. That code is printed
    only when stdout is a terminal, the same rule as the boot banner: run
    under a service manager or with its output captured, it says where the
    code is instead."""
    from domovoi import host_kind

    if not host_kind.is_mac_vm() and asyncio.run(_admin_is_claimed()):
        _arm_admin_reset_cli()
        return
    code = asyncio.run(admin_auth_mod.reset_admin())
    # Plain ASCII output — Windows consoles default to cp1252.
    print("admin credential and all sessions cleared.")
    if admin_auth_mod.stdout_is_terminal():
        print(f"new setup code: {code}")
        print(f"(also written to {admin_auth_mod.setup_code_path()})")
        print("open the dashboard to choose a new admin password.")
        admin_auth_mod._print_setup_qr(code)
    else:
        print("a new setup code was written (not shown: stdout is not a terminal).")
        print(admin_auth_mod.setup_code_whereabouts() + ".")


def main() -> None:
    import sys

    if "--reset-admin" in sys.argv[1:]:
        _reset_admin_cli()
        return

    import uvicorn

    # A frozen core restarts itself instead of waiting for a power cycle
    # (incident 2026-10-14): the loop watchdog's thread starts now and
    # watches the loop from the end of startup (domovoi/loop_watchdog.py).
    from domovoi import loop_watchdog

    watchdog = loop_watchdog.install(settings)

    # What was using the disk when the house stalls, for the Health page's
    # freeze details (domovoi/disk_activity.py).
    disk_activity.install(watchdog.loop_age if watchdog is not None else lambda: None)

    # Helper programs (docker, nvidia-smi, git, a plugin's own) are started
    # off the event loop: on a stalled disk, starting one took the whole
    # house with it (domovoi/offloop_spawn.py).
    from domovoi import offloop_spawn

    offloop_spawn.install()
    # And log lines are written by a thread of their own, once uvicorn has
    # set its handlers up (domovoi/log_offload.py, in the lifespan).
    log_offload.request()

    # WSL only: this run's secret for the dashboard's hop (domovoi/web_hop.py).
    web_hop.renew()

    # From a SIGTERM on, the process gets shutdown_deadline_sec to be gone,
    # whatever hangs (domovoi/lifecycle.py) — below the unit's
    # TimeoutStopSec, so the journal gets the stacks, not a bare SIGKILL.
    with lifecycle.exit_watchdog(float(settings.shutdown_deadline_sec)):
        uvicorn.run(
            "domovoi.main:app",
            host="0.0.0.0",
            port=settings.core_port,
            log_level=settings.log_level.lower(),
            # Once shutdown begins, requests and sockets still open after
            # this are cancelled and the lifespan teardown runs. Without it
            # uvicorn waits for every connection to finish on its own, which
            # a satellite that stopped answering never does.
            timeout_graceful_shutdown=float(settings.shutdown_grace_sec),
            # Ping each Pi's WebSocket every ws_ping_interval_sec; if no
            # pong comes back within ws_ping_timeout_sec, uvicorn closes
            # the WS, which trips StreamSession's receiver-loop
            # finally block and evicts the stale session from
            # `active_sessions`. Without this, dead WSes accumulated under
            # flaky wifi and broadcast/intercom writes vanished silently.
            ws_ping_interval=settings.ws_ping_interval_sec,
            ws_ping_timeout=settings.ws_ping_timeout_sec,
            # CORE-7: over this many concurrent connections uvicorn answers
            # 503 instead of accepting work it has no memory for. Every
            # satellite WebSocket holds an utterance buffer and a frame
            # buffer for as long as it is open, so "accept everything" is a
            # promise this box cannot keep.
            limit_concurrency=settings.max_concurrent_connections,
            # The largest WebSocket message uvicorn buffers (its default is
            # 16 MiB): a satellite's frames are audio, small JSON and 128 KiB
            # log chunks, and a plugin socket is closed over the body limit.
            ws_max_size=ws_max_message_bytes(),
            # Off on a WSL host: WebHopMiddleware takes the dashboard's
            # forwarded address instead (domovoi/web_hop.py).
            proxy_headers=web_hop.proxy_headers_enabled(),
        )


if __name__ == "__main__":
    main()


def _house_facts_settings() -> dict:
    from domovoi.house_facts import settings_snapshot

    return settings_snapshot()


def _listenbrainz_status() -> dict:
    from domovoi.workers.listenbrainz_fetch import listenbrainz_status

    return listenbrainz_status()
