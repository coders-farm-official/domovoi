"""Pi satellite client — wake-word + VAD + barge-in over WebSocket.

Owns local audio (mic capture, wake word, VAD endpointing, barge-in
detection, playback). Streams PCM to the Domovoi server and plays back
the PCM TTS audio it sends back. Wire protocol lives in
`domovoi/streaming.py`.

Run on a Pi:
    python -m satellite.client
    python -m satellite.client --config /path/to/config.toml
    python -m satellite.client --list-devices

On first run with no config, an example is written to ~/.domovoi/config.toml
and the process exits so the user can edit it.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import itertools
import json
import logging
import queue
import random
import re
import secrets
import shutil
import signal
import os
import socket
import subprocess
import sys
import threading
import time
import tomllib
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import sounddevice as sd
import webrtcvad
import websockets
from websockets.exceptions import ConnectionClosed

from satellite import (
    _volume,
    adaptive_gate,
    base_packages,
    chime,
    code_sync,
    config_writer,
    debug_audio,
    devices,
    diagnostics,
    discovery,
    display_power,
    enrolment,
    engine_platform,
    kiosk,
    health,
    log_buffer,
    log_spool,
    mic_dsp,
    net_settings,
    pc_engine,
    problem_ring,
    remote_config,
    sound_sync,
    support_shell,
    wake_claim,
    wake_gate,
    wake_model_sync,
    wake_words,
    wifi_adapt,
    wifi_profiles,
)
from satellite import alsa_names, not_started
from satellite._resample import StreamingResampler
from satellite.devices import DeviceProfile
from satellite.leds import LEDConfig, LEDController

log = logging.getLogger("satellite")

# Mic capture format. Whisper expects 16 kHz mono int16; we capture in that
# format directly so there's nothing to resample on the way to the server.
SAMPLE_RATE = 16_000
FRAME_MS = 30
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)  # 480
FRAME_BYTES = FRAME_SAMPLES * 2  # int16 = 2 bytes/sample
# How the satellite acknowledges its wake word ([wake] ack_mode), before it
# starts listening for the command — see `_acknowledge_wake`:
#   greeting — a spoken line from the greeting bank, played to the end
#   chime    — a short two-note chime (satellite/chime.py)
#   none     — the LED alone; listening starts at once
ACK_MODES = ("greeting", "chime", "none")
# Longest an acknowledgement may hold the mic closed. The shipped bank's
# clips run 0.3-4.1 s as rendered (median 1.0 s for the Piper voices, 1.8 s
# for the Edge ones, which carry ~0.85 s of trailing silence); a player
# that is still going at the cap is killed and listening starts anyway.
_ACK_GREETING_CAP_SEC = 4.0
_ACK_CHIME_CAP_SEC = 1.5
# After the acknowledgement's player exits, how many more mic frames still
# belong to it: the output path's latency plus the room's reverb. Dropped
# unheard, like everything the mic took in while the sound played.
_ACK_TAIL_FRAMES = 210 // FRAME_MS
# Talking through the wake word ("Domovoi, play X" in one breath): before an
# acknowledgement plays, the satellite looks at what the mic heard just
# after the wake word (`_post_wake_window`). If the person is still talking
# it plays nothing and the capture opens at once with those frames as its
# start; if they paused it acknowledges as usual. "Still talking" is at
# least _TALK_MIN_VOICED frames the capture's own speech test (its gate and
# VAD) calls speech among the last _TALK_WINDOW_FRAMES of that window:
# 3 of 6 (90 of 180 ms). A word in progress is voiced for most of 180 ms,
# stop consonants and all; a breath or a click is not 90 ms of voice.
# Those 6 frames come AFTER a guard of _TALK_GUARD_FRAMES (180 ms, a little
# over two 80 ms wake-model chunks) counted from the frame after the chunk
# that fired. The model fires while the wake word is still ending - its
# score crosses the threshold on the chunk that holds the word's last
# syllable, so the rest of that syllable and the room's echo of it follow
# in the next 1-2 chunks; with patience above 1 it fires later, inside
# the guard as well. Without the guard someone who says "Domovoi" and
# waits would be judged "still talking" on their own wake word. Guard
# frames are kept in the capture's start when the person IS talking (they
# may hold its first syllable). The window is the frames already queued
# (a claim wait) topped up from the mic to guard + 6 frames, so a
# satellite with no claim wait still has them; that top-up (at most
# 360 ms) is the most this adds before a greeting.
# Someone who stops for ~300 ms after the wake word and then talks is
# "paused": the 6 deciding frames (180-360 ms after the fire) are mostly
# silence, and they get the greeting, with what they say under it
# dropped and the capture hearing what follows, as before. Seeing past a
# 300 ms pause would mean holding every greeting back longer still, which
# lands it on top of the people who wait for it.
_TALK_GUARD_FRAMES = 180 // FRAME_MS
_TALK_WINDOW_FRAMES = 180 // FRAME_MS
_TALK_MIN_VOICED = 3
# When a talk-through start counts as speech on its own (`_capture`): it is
# normally NOT proof of speech, so SAT-23's false-wake limit still ends a
# capture whose window caught only a cough or a TV word. But "Domovoi,
# stop" in one breath can fit wholly inside the window, and must not end
# as a false wake. So the start is proof when it is clearly speech: at
# least _TALK_PROVEN_VOICED of the 6 deciding frames voiced (120 of the
# 180 ms, most of it; a cough is 1-3 frames) AND their median
# level at least _TALK_PROVEN_DB over the room's pre-wake floor (a voice
# addressed to the device, not a far-off TV a few dB over the room). No
# known floor (a wake straight after boot): not proof. A proven start that
# is followed by silence ends at the silence timeout and is transcribed;
# a blank transcript gets the core's "Sorry, I didn't catch that."
_TALK_PROVEN_VOICED = 4
_TALK_PROVEN_DB = 10.0
# Where the chime is written (satellite/chime.py makes it); under the sound
# cache dir, beside the synced clips. sound_sync prunes only .mp3 files.
CHIME_FILE = "chime.wav"

# Silent frames after speech at which a capture tells the core it has
# paused (`speech_pause`, 240 ms), so the core can start transcribing while
# this side keeps counting toward `listen.silence_timeout`. Sent only to a
# core whose `ready` lists the feature — an older core answers an unknown
# message with `error`, which ends the turn here. The default; `[listen]
# speech_pause_ms` sets it per satellite (see `_speech_pause_frames`).
SPEECH_PAUSE_FRAMES = 8
# The range `[listen] speech_pause_ms` is held to, in frames: below 3 (90 ms)
# the gap between two words is a "pause", and past 20 (600 ms) the hint
# comes too late to buy anything.
SPEECH_PAUSE_FRAMES_MIN = 3
SPEECH_PAUSE_FRAMES_MAX = 20

# `[listen] response_deadline_sec`: how long the satellite waits, after it
# sent a capture's `utterance_end` (or `noisy_capture`), for the core's
# FIRST answer to it — a `transcript`, `response_start`, reply audio,
# `response_end` or `error` — before it gives up on the turn, shows the
# error ring and listens for the wake word again (`_reply_deadline_expired`).
# 0 turns it off. Why 75 s: a current core caps speech recognition at 40 s
# (max(20 s, 3 x the capture's length), clamped to 40 s), counted from when
# the turn starts on the core, and then speaks an apology whose speech
# synthesis is capped at 10 s: 50 s, plus the network and any queueing on
# the core before the turn starts. 75 s leaves a wide margin over that
# (60 s left too little), so this only fires when the core never answers
# (2026-11-09: speech recognition wedged and every room sat on the yellow
# ring). A cold language-model load happens AFTER the transcript has gone
# out, and the core says an interim line before it, so it never runs into
# this deadline: once anything has arrived for the turn, this deadline is
# off and the backstop below takes over.
RESPONSE_DEADLINE_SEC_DEFAULT = 75.0
RESPONSE_DEADLINE_SEC_MAX = 600.0
# `[listen] response_backstop_sec`: once the core HAS answered something for
# the turn, the longest the satellite waits after the LAST frame of the
# turn (any transcript, response_start, reply audio, response_end or error)
# for the next one, before it gives the turn up the same way. Not counted
# while a reply is playing or draining, during a chat, a call or a wake
# recording, or while music plays: only silence from the core with nothing
# going on in the room counts. 0 turns it off. 240 s is far past every cap
# the core puts on a turn (speech recognition 40 s, the answer's own
# watchdog, an apology of at most 10 s), so it only catches a core that
# stopped part-way through a turn and never said so. A current core also
# sends `working` every 30 s while it works a turn out (its own limit once
# routing has started is about 570 s: a cold model load plus two model
# calls can be silent for longer than 240 s), and each one restarts this
# count, so the backstop fires only when the core has gone completely
# silent: a dead or wedged core, or an older core that never sends
# `working`.
RESPONSE_BACKSTOP_SEC_DEFAULT = 240.0
RESPONSE_BACKSTOP_SEC_MAX = 900.0
# `[listen] wake_pre_speech_timeout` (SAT-23): a capture opened by the wake
# word (or a wake word over a reply) that hears no speech at all within
# this many seconds is a false wake. It ends there — its utterance_end says
# `exit_reason: "no_speech_after_wake"`, and the core ends the turn quietly
# and brings the music back — instead of running to max_record_seconds
# (30 s) with the room's music off. The follow-up capture has its own,
# `followup_pre_speech_timeout` (8 s): the person is answering a question
# and may think first; after a wake word they already know what to say.
WAKE_PRE_SPEECH_SEC_DEFAULT = 5.0
WAKE_PRE_SPEECH_SEC_MIN = 2.0
WAKE_PRE_SPEECH_SEC_MAX = 20.0
# How long the error ring shows when the deadline fires and there is no
# clip to play (the clip, when there is one, holds it while it plays).
REPLY_DEADLINE_ERROR_HOLD_SEC = 1.5
# A reply the server started (`response_start`) and never finished
# (`response_end`) would leave the speaker "speaking" for good: with barge-in
# off the wake word is not listened for. So a reply that has had nothing from
# the server for this long is closed here (`_close_stale_reply`), measured
# from its last audio or `reply_beat`, never from its start, so a long reply
# is not cut. A server that says `reply_beat_sec` in `ready` (8 s) beats all
# through an open reply, including a model that is slow after "One moment.":
# 25 s is three missed beats. An older server sends no beat and may be silent
# for a whole cold model load after that line, so it gets 120 s. Closing
# only releases the wait: nothing queued is dropped, and audio that does
# arrive later is still played.
REPLY_STALE_SEC = 25.0
REPLY_STALE_NO_BEAT_SEC = 120.0
# And with beats but no audio at all: past the server's own give-up (about
# ten minutes), so it only catches a server that is wrong about itself.
REPLY_NO_AUDIO_MAX_SEC = 900.0
REPLY_WATCH_SEC = 1.0
# The canned line played when the deadline fires, if the core has rendered
# one and this satellite has synced it (`_resolve_sound`; the core renders
# it per voice, domovoi/canned_sounds.py `_CANNED`). An older core does not:
# the satellite then plays nothing rather than the network clip, which says
# to move the unit closer to the router, wrong advice here.
NO_ANSWER_CLIP = "server_no_answer.mp3"
# "My server changed" (1.5.0, S3-4): the server at this room's address
# proved a DIFFERENT identity from the one the room was set up for (the
# house was reinstalled without keeping its identity, or another house took
# the address). The room keeps refusing it (no re-pin, ever) and says so:
# this clip, which the core renders per voice like the two above and this
# device synced while it was still connected, and the teal LED pattern
# (satellite/leds.py, "server_changed") instead of the no-server white.
SERVER_CHANGED_CLIP = "server_changed.mp3"
# Said once when the change is first seen, then at most this often, so it
# doesn't nag all night. When it was last said is kept on disk, so a
# restart (or a crash loop) doesn't say it again either. A wake word heard
# meanwhile is someone asking: that is answered with the clip every time.
SERVER_CHANGED_SAY_EVERY_SEC = 12 * 3600.0
SERVER_CHANGED_SAID_SIDECAR = Path("~/.domovoi/server-changed-said").expanduser()

# openWakeWord's `Model.reset()` refills its feature buffer by running the
# speech-embedding model over 4 s of random noise: 41 embedding windows, the
# work of about 26-29 `predict()` calls, done inline. Measured on a desktop
# i9 (openwakeword 0.6.0, hey_jarvis): 97-110 ms against 3.5-4 ms for one
# predict(). On a Pi Zero 2 W, where one `predict()` barely keeps up with
# the 80 ms of audio it is given, that ratio puts it past a second — an
# estimate, not yet measured on a Pi — and the wake path reset the model
# after the acknowledgement, BEFORE the capture opened. The mic queued the
# person's first words meanwhile and the capture then sent them in one
# burst, which fits what the live satellites showed: a short command's
# `speech_pause` reached the core 0.3-0.4 s after the pause itself (garage
# and office, 2026-09-30: every capture of 1.95 s or less started its
# transcript late, every longer one on time). An upgraded satellite's
# `sat_start_backlog_ms` (0-60 expected) confirms or refutes it.
# `_reset_wake_model` hands the model back the noise features it computed
# when it was loaded instead: the same kind of filler, none of the cost
# (0.4 ms). This is the length of noise `reset()` embeds, which is how the
# cached answer recognises the call it stands in for.
_WAKE_RESET_NOISE_SAMPLES = 16_000 * 4

# Log format, shared by the stderr handler (journald picks that up) and by
# the in-memory ring the dashboard reads, so a line looks identical whether
# you read it over SSH or in the browser.
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# The [log] level names a stored config may hold: the dashboard's four
# (remote_config.LOG_LEVELS) and the other names logging itself takes.
LOG_LEVEL_NAMES = frozenset({"DEBUG", "INFO", "WARNING", "WARN", "ERROR", "CRITICAL", "FATAL"})


def _start_logging(level: str) -> None:
    """``logging.basicConfig`` at ``level``, or at INFO when logging refuses
    the level: a client that stops here at every start never reaches the
    server again (security review round 7, R7-SATROOT-2)."""
    try:
        logging.basicConfig(level=level, format=LOG_FORMAT)
    except (ValueError, TypeError):
        # basicConfig adds its handler before it sets the level, so the
        # handler is in place; only the level is left to set.
        logging.basicConfig(format=LOG_FORMAT)
        logging.getLogger().setLevel(logging.INFO)
        log.warning("logging refused the level %r; logging at INFO", str(level)[:40])

# This process's own recent log output, kept in RAM so the core can pull it
# over the existing WS instead of someone SSH-ing to a Pi in another room.
# Module-level rather than a Satellite attribute so `main()` installs the
# handler BEFORE the client is constructed — a startup failure is exactly
# the thing you want to be able to read back afterwards.
LOG_RING = log_buffer.RingLogBuffer()
# When this process started (wall clock), for the diagnostics probes.
_PROCESS_STARTED_WALL = time.time()

# Characters of log text per `logs_chunk` frame. Small on purpose: one 10 MB
# frame is a bad bet at both ends (uvicorn caps inbound WS messages, and JSON
# escaping inflates the payload past its raw byte count), and small frames
# let a big pull interleave with audio on the shared send queue rather than
# blocking it.
LOG_CHUNK_CHARS = 128 * 1024

CONFIG_DIR = Path.home() / ".domovoi"
CONFIG_PATH = CONFIG_DIR / "config.toml"

#: `error {reason: "satellite_id_mismatch"}` (1.5.0), in plain words: the
#: journal and a spare computer's tray say this (at most 200 characters,
#: the tray's limit).
MISMATCH_TEXT = (
    "the Domovoi server did not recognise this device: the name in its hello "
    "and in its address differ. Remove it on the dashboard and set it up again."
)

# The offline spool beside the ring (satellite/log_spool.py): every line
# the ring receives while the WebSocket is down also lands in this bounded
# file, and the next core that lists `log_push` gets it. Installed on the
# root logger in main(), switched by the session lifecycle.
LOG_SPOOL = log_spool.LogSpool(CONFIG_DIR / "log-spool.txt")
LOG_SPOOL_HANDLER = log_spool.SpoolHandler(LOG_SPOOL)
# The red lights the house can't see (satellite/problem_ring.py), sent to a
# house that lists `problem_report`.
PROBLEMS_PATH = CONFIG_DIR / "problems.json"


def _note_problem(sat: Any, code: str) -> None:
    """Keep one of this unit's own problems, and send it now if it can."""
    problem_ring.add(PROBLEMS_PATH, code)
    send = getattr(sat, "_send_problems", None)
    if send is not None:
        send()
# The last-breath record (satellite/health.py): written every ten minutes
# and before anything this process does to itself, carried in the next
# life's hello as `prev_health`.
LAST_HEALTH_PATH = CONFIG_DIR / "last-health.json"
# The root helper that reboots the unit (satellite/scripts/domovoi-reboot,
# installed by stage 1 on cards prepared from 2026-10-09 on, or by hand per
# PROVISIONING.md §8.3). Its absence is checked, never assumed.
REBOOT_HELPER = Path("/usr/local/sbin/domovoi-reboot")
# The root helper that turns the Wi-Fi radio off and on and brings the house
# network back (satellite/scripts/domovoi-wifi-reset; cards prepared from
# 2026-10-17 on, or by hand per PROVISIONING.md §8.3). Checked, never assumed.
WIFI_RESET_HELPER = Path("/usr/local/sbin/domovoi-wifi-reset")
# The router changed its security (satellite/wifi_adapt.py): the root-owned
# helper that rescans and, when the table says so, changes the house
# profile's key-mgmt/PMF to match, then brings it up. Argv-less sudoers line,
# like the two above (cards prepared from 2026-10-22 on; older cards get the
# same check at every boot from satellite/net_settings.py).
WIFI_ADAPT_HELPER = Path("/usr/local/sbin/domovoi-wifi-adapt")
WIFI_ADAPT_TIMEOUT_SEC = 150.0
# How long `nmcli connection up id domovoi-home` may take. nmcli waits up to
# 90 s for the activation by itself; a join at the edge of range (an
# association, the key exchange and DHCP, each retried) can need well over
# the 30 s this used to allow, and a kill here cancels nothing in
# NetworkManager — it only stops waiting for the answer.
NMCLI_UP_TIMEOUT_SEC = 45.0
#: `nmcli device status` on a Pi Zero 2 W under load (a boot, a wake
#: model loading) has taken over five seconds; a slow answer must not read
#: as "no NetworkManager" and send the recovery to wpa_cli (S2-15).
NMCLI_STATUS_TIMEOUT_SEC = 12.0
# The radio reset: off, 3 s, on, up to 15 s for the radio to come back, then
# `nmcli --wait 45 connection up` (satellite/scripts/domovoi-wifi-reset).
WIFI_RESET_TIMEOUT_SEC = 90.0
# The self-restart budget (satellite/health.py RestartBudget): when this
# unit last exited or rebooted itself for a self-check, kept across lives.
SELF_RESTARTS_PATH = CONFIG_DIR / "self-restarts.json"
# Which /var/lib/domovoi/net-settings.json run (satellite/net_settings.py)
# this client has
# already put in its log, so a restart does not log the same run twice.
NET_SETTINGS_LOGGED = CONFIG_DIR / "net-settings.logged"
# A core that takes the socket and never says `ready` leaves the room deaf
# with nothing wrong on the network (the pings are answered). The session is
# given up after [health] ready_deadline_sec and redialled; after
# NO_READY_RESTART_AFTER of those in a row the unit restarts itself, at most
# once per restart-budget window (satellite/health.py RestartBudget).
NO_READY_RESTART_AFTER = 3
NO_READY_EXIT_PREFIX = "the server never finished connecting"
# A self-check exit that has not finished its graceful shutdown in this
# many seconds leaves anyway (os._exit), so systemd can restart the unit.
HEALTH_HARD_EXIT_SEC = 45.0


def _ready_deadline(value: Any) -> float:
    """[health] ready_deadline_sec: 0 (or less) is off, else 30 s at least."""
    seconds = float(value)
    return max(30.0, seconds) if seconds > 0 else 0.0


def _hostname() -> str | None:
    """This unit's host name as the kernel has it now (what its next DHCP
    request and mDNS announce), for the health sample."""
    try:
        return socket.gethostname()[:64] or None
    except OSError:
        return None


#: What a room-stick computer's firmware said about Secure Boot this boot
#: (written by root's domovoi-stick-boot-check.service, the stick's
#: boot-check.sh; tmpfs). Absent on every other satellite.
STICK_BOOT_FILE = Path("/run/domovoi-stick/boot.json")
_STICK_BOOT_FLAGS = ("secure_boot", "ca_2023", "ca_2011", "loader_held", "stick")


def _stick_boot_facts(path: Path | None = None) -> dict[str, Any] | None:
    """The Secure Boot facts of a computer set up from a Domovoi room stick,
    for the health sample (the dashboard warns when Secure Boot is on and
    the firmware lacks Microsoft's 2023 certificate): ``firmware`` ("uefi"
    or "bios") and booleans only. None anywhere else, or when the file is
    not one the stick wrote."""
    if sys.platform == "win32":
        return None
    try:
        raw = (path or STICK_BOOT_FILE).read_bytes()
    except OSError:
        return None
    if len(raw) > 4096:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    out: dict[str, Any] = {}
    if doc.get("firmware") in ("uefi", "bios"):
        out["firmware"] = doc["firmware"]
    for key in _STICK_BOOT_FLAGS:
        if isinstance(doc.get(key), bool):
            out[key] = doc[key]
    return out or None


def _reboot_helper_installed(cfg: Any) -> bool:
    """Whether the root reboot helper is there to ask. Never on a Windows
    satellite: the POSIX path would be a file at the root of the system
    drive, which any account can create."""
    return not engine_platform.is_windows_pc(cfg) and REBOOT_HELPER.exists()


def _player_present(program: str) -> bool:
    """Whether a player program can be started: on PATH, or a path that is
    there. A missing one is the base package a card did not get (mpg123 on
    the office unit, 2026-10-17), told apart before the wake word waits on
    it rather than after."""
    return bool(program) and shutil.which(program) is not None


def _wifi_reset_helper_installed(cfg: Any) -> bool:
    """Whether the root radio-reset helper is there to ask (never on a
    Windows satellite, for the reason `_reboot_helper_installed` gives)."""
    return not engine_platform.is_windows_pc(cfg) and WIFI_RESET_HELPER.exists()


#: Where a wpa_supplicant that wpa_cli can talk to keeps its per-interface
#: control socket (Debian's ctrl_interface=DIR=/run/wpa_supplicant).
WPA_CTRL_DIRS = (Path("/run/wpa_supplicant"), Path("/var/run/wpa_supplicant"))
NMCLI_PATHS = (Path("/usr/bin/nmcli"),)


def _wpa_ctrl_socket(iface: str, dirs: tuple[Path, ...] | None = None) -> bool | None:
    """True when a wpa_supplicant control socket for ``iface`` exists (wpa_cli
    can reach it), False when none does, None when a folder that may hold it
    can't be read by this account."""
    unreadable = False
    for d in dirs or WPA_CTRL_DIRS:
        try:
            if (d / iface).exists():
                return True
        except OSError:
            unreadable = True
            continue
        try:
            if d.exists() and not os.access(d, os.X_OK):
                unreadable = True
        except OSError:
            unreadable = True
    return None if unreadable else False


def _nm_installed(paths: tuple[Path, ...] | None = None) -> bool:
    """NetworkManager is on this image (its nmcli is), answering or not."""
    try:
        return any(p.exists() for p in (paths or NMCLI_PATHS)) or shutil.which("nmcli") is not None
    except OSError:
        return False


def _hard_exit(code: int) -> None:
    """The backstop for a self-check exit stuck in its own shutdown."""
    try:
        log.error("self-check: shutdown did not finish in %.0fs; leaving now", HEALTH_HARD_EXIT_SEC)
        logging.shutdown()
    finally:
        os._exit(code)

# Pre-rendered canned MP3 the satellite plays locally when the
# Domovoi server is unreachable. Generated by the server at startup
# using the configured TTS voice (see domovoi/canned_sounds.py)
# and rsynced to the Pi as part of the satellite/ tree.
CANNED_NETWORK_ISSUES_MP3 = Path(__file__).resolve().parent / "sounds" / "network_issues.mp3"

# Wake-word greeting clips bundled in the satellite/ tree (greet_*.mp3 /
# greet_funny_*.mp3). The live copies are synced from the server into
# SOUNDS_CACHE_DIR (see sound_sync); this bundled dir is the offline/first-run
# fallback. Played when the wake word fires; see _acknowledge_wake.
GREETINGS_DIR = Path(__file__).resolve().parent / "sounds" / "greetings"

# Server-synced sound cache (greetings + canned clips), mirrored over
# HTTP on connect and preferred over the bundled clips above.
SOUNDS_CACHE_DIR = CONFIG_DIR / "sounds"

# Runtime voice selection. A "switch to <name>" voice command writes the
# chosen voice name here; it overrides the [voice] name in config so a
# switch survives restarts without editing the TOML. Absent → use config.
VOICE_SIDECAR = CONFIG_DIR / "voice"

# Runtime wake-word selection (Feature #5 — wake-word training). When a
# trained model is "pushed" from the dashboard, the server sends a
# `set_wake_word` control frame carrying the model SLUG; we write it here so
# the switch survives restarts without editing the TOML. The slug is also the
# stem of the `<slug>.onnx` mirrored into WAKE_MODELS_DIR, and the
# openWakeWord prediction-dict key — all three must agree or the Pi loads a
# model that never fires. Absent/empty → fall back to the [wake] config. See
# `_effective_wake_word` / `_effective_wake_model_path`, which mirror the
# `_effective_voice` sidecar-override pattern exactly.
WAKE_SIDECAR = CONFIG_DIR / "wake"
WAKE_MODELS_DIR = CONFIG_DIR / "wake_models"
# Several wake words per room (1.4.0, satellite/wake_words.py): the room's
# whole list, main word first, each with its own threshold (null = the
# [wake] threshold). Kept only while the room has more than one word, and
# used only while its first entry is the main word WAKE_SIDECAR / the config
# names, so a single-word push from an older core leaves one word running.
WAKE_WORDS_SIDECAR = CONFIG_DIR / "wake_words.json"
# LEGACY: the per-word detection threshold older satellites stored beside a
# pushed wake model. It overrode the [wake] threshold, so a room woke at the
# pushed word's 0.5 while its Settings tab showed the 0.8 set there
# (2026-11-11). A push now writes the threshold into [wake] threshold itself
# (`_store_wake_threshold`), and `_migrate_wake_threshold_sidecar` moves a
# leftover file into the config at start and deletes it. The file is only
# written now when that config write fails, so the value the push carried
# still takes effect (and the health report's wake_threshold vs
# wake_threshold_setting shows the difference).
WAKE_THRESHOLD_SIDECAR = CONFIG_DIR / "wake_threshold"

# Satellite pairing token (WS auth, V002). A per-device secret generated on
# first boot and sent in every `hello` frame's `pairing_token`. The server
# stores only its sha256 and, trust-on-first-use, binds this room to it: a
# later connection for the same room must present the same token or be
# refused. Mirrors the other runtime sidecars (voice / wake / synced_sha) —
# a plain file under the config dir, generated once and then read verbatim.
# Deleting it (or an admin "reset pairing" on the server) makes the next
# connect re-pair. Best-effort chmod 0o600: readable only by the Pi user.
PAIRING_TOKEN_SIDECAR = CONFIG_DIR / "pairing_token"
# Written by the setup portal and shown to the customer as the AP drops.
# The dashboard asks them to match it before this satellite is trusted,
# which is what turns trust-on-first-use into an actual decision.
APPROVAL_CODE_SIDECAR = CONFIG_DIR / "approval_code"
# The core's last verdict about this device, written the first time a
# session is ACCEPTED and rewritten to `not-approved` whenever the core
# answers `awaiting_approval`. Approval gates the microphone (see
# `_start_voice_input`), and the gate has to survive a reboot in BOTH
# directions. A satellite approved months ago must not come up deaf because
# its server happens to be down while it boots — that is precisely when the
# network-degraded canned clip is the only useful thing it can say — and a
# satellite nobody has approved yet must not start listening merely because
# it restarted. Only the core can settle which of those a device is, so its
# verdict is what gets written down.
#
# THREE states, because the file being ABSENT is a real one: every
# satellite already installed in a house boots into this code having never
# written it. Absent therefore means "never decided", and
# `_was_ever_approved` settles it once from `_prior_acceptance_evidence` —
# receipts the OLD code left behind that only a core-accepted session can
# produce. Without that, an upgrade would make three working rooms deaf
# until their core answered, and a core that is down would keep them deaf
# for the whole outage.
#
# FOUR states, because "there is a file and it says neither word" is a
# real one too and used to be read as a YES. Every one of them is named,
# and the decision is a table in `_approval_decision` rather than a string
# comparison with a default: both mistakes this gate has already made were
# defaults. A record that could not be parsed defaulted to approved; a
# record that could not be written defaulted to whatever unlinking left
# behind. The rule now is fail CLOSED on a record that is damaged, absent
# or uncorrectable, and fail OPEN only where a RECEIPT agrees.
APPROVED_MARKER = CONFIG_DIR / "approved"
# The first line of that file. `provisioning_mode._write_not_approved()`
# writes the same word when it re-provisions a device — keep them in step.
_APPROVAL_YES = "approved"
_APPROVAL_NO = "not-approved"
# Not a word in the file: what `_read_approval_record` returns when there
# IS a file and it carries neither verdict — truncated, corrupt, or
# unreadable. Distinct from None ("there is no file") so the log can say
# which, and so a damaged record gets repaired rather than merely obeyed.
_APPROVAL_DAMAGED = "damaged"

# Self-upgrade (Feature 10). The satellite mirrors the server's
# `satellite/` source tree on an `upgrade` frame, verifying each file body
# against the manifest sha256, then restarts to run the new code.
#   SATELLITE_ROOT          — the live `satellite/` package dir we overwrite.
#   SYNCED_SHA_SIDECAR      — the version LABEL of the last applied upgrade
#                             (reported back in the hello frame's `synced_sha`).
#   SYNCED_MANIFEST_SIDECAR — the last applied manifest, so the NEXT sync can
#                             prune-within-previous (never blind-globs the tree).
#   UPGRADE_PENDING_MARKER  — written just before the restart; the post-restart
#                             watchdog reads it and rolls back from the tarball
#                             if the new code never reaches a `ready` frame.
#   UPGRADE_BACKUP          — atomic tarball of the whole tree taken before any
#                             write, for that rollback.
#   CODE_EXT_ALLOW          — extensions the code channel carries (mirrors the
#                             server-side allowlist; bundled sounds/*.mp3 ride
#                             the separate /v1/sounds channel, not this one).
SATELLITE_ROOT = Path(__file__).resolve().parent
SYNCED_SHA_SIDECAR = CONFIG_DIR / "synced_sha"
SYNCED_MANIFEST_SIDECAR = CONFIG_DIR / "synced_manifest.json"
UPGRADE_PENDING_MARKER = CONFIG_DIR / "upgrade_pending.json"
UPGRADE_BACKUP = CONFIG_DIR / "satellite_backup.tar"
CODE_EXT_ALLOW = frozenset({".py", ".toml", ".txt", ".md", ".service", ".sh", ".json"})


def _read_synced_sha() -> str | None:
    """The version label of the last applied upgrade, read from the sidecar.
    None when no upgrade has ever landed (or the sidecar is unreadable)."""
    try:
        if SYNCED_SHA_SIDECAR.is_file():
            sha = SYNCED_SHA_SIDECAR.read_text(encoding="utf-8").strip()
            if sha:
                return sha
    except OSError:
        pass
    return None


_PAIRING_TOKEN_OVERRIDE: str | None = None


def _effective_pairing_token() -> str | None:
    """This satellite's WS pairing token (V002), generated on first boot.

    Reads ``PAIRING_TOKEN_SIDECAR`` if present; otherwise generates a fresh
    ``secrets.token_hex(32)`` (256-bit), writes it (best-effort chmod 0o600),
    and returns it. A filesystem error is non-fatal — we return whatever we
    have (possibly None), so a read-only config dir degrades to a tokenless
    (older-protocol) hello rather than crashing the client. The value is sent as the
    hello frame's ``pairing_token``; the server binds the room to its sha256
    on first sight and refuses any later mismatch."""
    if _PAIRING_TOKEN_OVERRIDE:
        # The approving house's own token, when it could not be saved over
        # the sidecar (_adopt_approved_house): still the right one this boot.
        return _PAIRING_TOKEN_OVERRIDE
    try:
        if PAIRING_TOKEN_SIDECAR.is_file():
            tok = PAIRING_TOKEN_SIDECAR.read_text(encoding="utf-8").strip()
            if tok:
                return tok
    except OSError as e:
        log.warning("pairing: could not read token sidecar: %s", e)
        return None
    # Absent (or empty) — generate + persist a new one.
    token = secrets.token_hex(32)
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        PAIRING_TOKEN_SIDECAR.write_text(token + "\n", encoding="utf-8")
        try:
            PAIRING_TOKEN_SIDECAR.chmod(0o600)
        except OSError:
            # chmod is a no-op / unsupported on some filesystems (Windows,
            # certain SD-card mounts) — the token is still written.
            pass
        log.info("pairing: generated a new pairing token (first boot)")
    except OSError as e:
        log.warning("pairing: could not write token sidecar: %s", e)
        return None
    return token


def _effective_voice(cfg: "Config") -> str | None:
    """The voice this satellite should speak in: the runtime sidecar
    selection if present, else the configured ``[voice] name``, else None
    (→ the server's default voice)."""
    try:
        if VOICE_SIDECAR.is_file():
            name = VOICE_SIDECAR.read_text(encoding="utf-8").strip()
            if name:
                return name
    except OSError:
        pass
    return cfg.voice_name


# A pushed wake word's slug, as a file name: the stem of `<slug>.onnx` in
# WAKE_MODELS_DIR. The words-list rule (wake_words.clean_slug), with room
# for the core's longest trained-model slug (wake_model_card: 80). No path
# separator, so it never names a file outside the cache.
_WAKE_FILE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")


def _safe_wake_slug(raw: object) -> str | None:
    """``raw`` stripped when it is a wake-word slug, else None."""
    if isinstance(raw, str) and _WAKE_FILE_SLUG_RE.match(raw.strip()):
        return raw.strip()
    return None


def _oww_models_dir() -> Path | None:
    """Where openWakeWord keeps its own words' models
    (``<package>/resources/models``, where the installers put them:
    satellite/pc_install.py, win_install.py, install-pc.sh), found without
    importing it. None when it isn't installed."""
    try:
        import importlib.util

        spec = importlib.util.find_spec("openwakeword")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).parent / "resources" / "models"


def _stock_wake_model_present(slug: str) -> bool:
    """Whether openWakeWord's own model for the stock word ``slug`` is on
    this device (``<slug>_v0.1.onnx`` or any version of it). A device
    carries only the stock words its installer fetched: a spare PC has
    hey_jarvis alone (pc_install.OWW_MODELS)."""
    if slug not in _STOCK_WAKE_WORDS:
        return False
    models = _oww_models_dir()
    if models is None:
        return False
    try:
        return any(p.is_file() for p in models.glob(f"{slug}_v*.onnx")) \
            or (models / f"{slug}.onnx").is_file()
    except OSError:
        return False


def _wake_slug_loadable(slug: str) -> bool:
    """Whether this device can load ``slug``: its ``<slug>.onnx`` is in the
    cache, or it is one of openWakeWord's own words AND that word's model
    is on this device. Anything else fails the model load, and with it
    every start (security review R7F-SAT-1)."""
    try:
        if (WAKE_MODELS_DIR / f"{slug}.onnx").is_file():
            return True
    except (OSError, ValueError):
        pass
    return _stock_wake_model_present(slug)


# Sidecar slugs already reported as unloadable: one warning each per run,
# not one per hello.
_WARNED_UNLOADABLE_WAKE: set[str] = set()


def _sidecar_wake_slug() -> str | None:
    """The pushed wake word in WAKE_SIDECAR, when it is one this device can
    load; None when there is none or it can't (logged once: the configured
    word is used instead)."""
    try:
        if not WAKE_SIDECAR.is_file():
            return None
        slug = _safe_wake_slug(WAKE_SIDECAR.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not slug:
        return None
    if not _wake_slug_loadable(slug):
        if slug not in _WARNED_UNLOADABLE_WAKE:
            _WARNED_UNLOADABLE_WAKE.add(slug)
            log.warning("wake word %r was pushed, but there is no model for it in %s; "
                        "listening for the configured wake word instead", slug, WAKE_MODELS_DIR)
        return None
    return slug


def _effective_wake_word(cfg: "Config") -> str:
    """The wake word this satellite should listen for: the runtime sidecar
    slug if present (a model pushed from the dashboard) AND loadable here,
    else the configured ``[wake] wake_word``. The openWakeWord prediction
    dict is keyed by the loaded model's STEM, so this value MUST equal the
    stem of whatever model `_effective_wake_model_path` loads — both derive
    from `_sidecar_wake_slug`. A pushed word with no model (a model download
    that failed, an injected frame) falls back to the configured word, so
    the device still starts (R7F-SAT-1). Mirrors `_effective_voice`."""
    return _sidecar_wake_slug() or cfg.wake_word


def _effective_wake_model_path(cfg: "Config") -> str | None:
    """The custom wake-model file to load: the sidecar slug's mirrored
    ``<slug>.onnx`` under WAKE_MODELS_DIR if both the sidecar is set AND that
    file exists, else the configured ``[wake] wake_word_model_path``, else
    None (→ openWakeWord loads the named built-in). Returns a str path (the
    openWakeWord loader takes a path string). Mirrors `_effective_voice`'s
    precedence: a dashboard-pushed model overrides the TOML. A pushed
    stock word with no file here loads by name (None), never the TOML's
    file, whose stem is another word."""
    slug = _sidecar_wake_slug()
    if slug:
        model = WAKE_MODELS_DIR / f"{slug}.onnx"
        try:
            if model.is_file():
                return str(model)
        except (OSError, ValueError):
            pass
        return None
    if cfg.wake_word_model_path and cfg.wake_word_model_path.exists():
        return str(cfg.wake_word_model_path)
    return None


def _effective_wake_threshold(cfg: "Config") -> float:
    """The detection threshold to compare openWakeWord scores against: the
    configured ``[wake] threshold``, unless a legacy WAKE_THRESHOLD_SIDECAR
    is still on disk (present + parseable). Normally there is none: the
    start-up migration moves it into the config and deletes it. It survives
    only when that config write failed, and then it is what this device has
    been using, so it stays in effect rather than silently changing the
    room's sensitivity; the health report shows it beside the setting."""
    try:
        if WAKE_THRESHOLD_SIDECAR.is_file():
            raw = WAKE_THRESHOLD_SIDECAR.read_text(encoding="utf-8").strip()
            if raw:
                return float(raw)
    except (OSError, ValueError):
        pass
    return cfg.wake_threshold


def _wake_words_limit(cfg: "Config") -> int:
    """How many wake words this device runs at once
    (satellite/wake_words.py ``device_limit``): it says so in its hello, and
    loads no more whatever it is sent."""
    try:
        is_pc = bool(pc_engine.is_pc(cfg))
    except Exception:  # noqa: BLE001 - a stand-in config in a test
        is_pc = False
    return wake_words.device_limit(is_pc=is_pc, model=None if is_pc else wake_words.board_model())


#: openWakeWord's own words, which it can load by name (no file here).
_STOCK_WAKE_WORDS = frozenset({"hey_jarvis", "alexa", "hey_mycroft", "hey_rhasspy",
                               "timer", "weather"})


def _effective_wake_words(cfg: "Config") -> list[dict[str, Any]]:
    """The words this room listens for, main word first, at most
    `_wake_words_limit`: ``[{"slug", "path", "threshold"}]``. ``path`` is
    the model file to load (None: openWakeWord's built-in of that name);
    ``threshold`` the word's own (the main word's is always the effective
    [wake] threshold, as before; an extra word without one of its own uses
    the [wake] threshold too). An extra word whose model isn't in the cache
    is left out (logged): loading it by name would fail the whole load."""
    first = _effective_wake_word(cfg)
    main_threshold = _effective_wake_threshold(cfg)
    words = [{"slug": first, "path": _effective_wake_model_path(cfg), "threshold": main_threshold}]
    stored = wake_words.read_list(WAKE_WORDS_SIDECAR, first) or []
    if len(stored) < 2:
        return words
    limit = _wake_words_limit(cfg)
    for extra in stored[1:]:
        if len(words) >= limit:
            log.info("wake words: this device runs %d; %r and any after it are not loaded",
                     limit, extra["slug"])
            break
        model = WAKE_MODELS_DIR / f"{extra['slug']}.onnx"
        if model.is_file():
            path: str | None = str(model)
        elif _stock_wake_model_present(extra["slug"]):
            path = None
        else:
            log.warning("wake words: no model for %r in %s yet; not listening for it",
                        extra["slug"], WAKE_MODELS_DIR)
            continue
        words.append({"slug": extra["slug"], "path": path,
                      "threshold": extra["threshold"] if extra["threshold"] is not None
                      else main_threshold})
    return words


def _hello_wake_words(cfg: "Config") -> list[str]:
    """The words this room listens for, for its hello (main word first).
    Never fails the hello: the main word alone when the list can't be read."""
    try:
        return [w["slug"] for w in _effective_wake_words(cfg)]
    except Exception as e:  # noqa: BLE001 - a hello always goes out
        log.debug("wake words for the hello: %s", e)
        return [_effective_wake_word(cfg)]


def _clear_wake_threshold_sidecar(why: str) -> None:
    """Remove a wake threshold a pushed model left behind
    (WAKE_THRESHOLD_SIDECAR), so ``[wake] threshold`` is the one in effect
    after the next start. Best-effort."""
    try:
        if WAKE_THRESHOLD_SIDECAR.is_file():
            old = WAKE_THRESHOLD_SIDECAR.read_text(encoding="utf-8", errors="replace").strip()
            WAKE_THRESHOLD_SIDECAR.unlink()
            log.info("wake threshold override %s removed: %s", old or "(empty)", why)
    except OSError as e:
        log.warning("could not remove the wake threshold override: %s", e)


def _merge_into_config(
    config_path: Path, changes: dict[str, Any], current: "Config | None", what: str,
) -> Path | None:
    """Merge ``changes`` ({"section.key": value}) into the config file at
    ``config_path``, preserving comments: the merged text must parse and load
    as this satellite's Config, and must not make it ignore a setting it uses
    now (``current``), or nothing is written. Keeps the original as
    ``<name>.bak``. Returns the backup path, or None when nothing was written
    (logged, prefixed with ``what``). The one write path for a dashboard
    set_config and a pushed wake word's threshold."""
    try:
        original = config_path.read_text(encoding="utf-8")
    except OSError as e:
        log.warning("%s: can't read %s: %s", what, config_path, e)
        return None
    try:
        merged = config_writer.apply_changes(original, changes)
        loaded = Config.from_toml(tomllib.loads(merged))
    except Exception as e:
        log.error(
            "%s: merged config doesn't load (%s); aborting, "
            "nothing written", what, e,
        )
        return None
    # A Pi loads a stored value it can't use on its profile's default
    # (and says so); a change must not be the one that makes it do that.
    newly = set(loaded.settings_ignored) - set(getattr(current, "settings_ignored", ()) or ())
    if newly:
        log.error("%s: the change would be ignored at load (%s); aborting, nothing written",
                  what, "; ".join(sorted(newly)))
        return None
    backup = config_path.with_name(config_path.name + ".bak")
    try:
        backup.write_text(original, encoding="utf-8")
        config_path.write_text(merged, encoding="utf-8")
    except OSError as e:
        log.error("%s: failed to write %s: %s", what, config_path, e)
        return None
    return backup


def _wake_threshold_value(raw: object) -> float | None:
    """A wake threshold as the [wake] setting stores it (0-1, the range the
    dashboard's Wake sensitivity slider offers), or None if ``raw`` isn't
    one."""
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not (0.0 <= value <= 1.0):  # also refuses NaN
        return None
    return round(value, 4)


def _store_wake_threshold(
    value: float, current: "Config | None", why: str, config_path: Path | None = None,
) -> bool:
    """Write ``value`` into ``[wake] threshold`` (the setting the Settings tab
    shows and the device uses), through the same merge + backup as a
    dashboard set_config, and drop any legacy WAKE_THRESHOLD_SIDECAR so the
    one number is the one in effect. True when the config now holds it."""
    path = config_path if config_path is not None else CONFIG_PATH
    if _merge_into_config(path, {"wake.threshold": value}, current, "wake threshold") is None:
        return False
    removed = ""
    try:
        if WAKE_THRESHOLD_SIDECAR.is_file():
            WAKE_THRESHOLD_SIDECAR.unlink()
            removed = f"; {WAKE_THRESHOLD_SIDECAR} removed"
    except OSError as e:
        removed = f"; {WAKE_THRESHOLD_SIDECAR} could not be removed ({e})"
    log.info("wake sensitivity set to %s in %s: %s%s", value, path, why, removed)
    return True


def _migrate_wake_threshold_sidecar(cfg: "Config", config_path: Path) -> float | None:
    """At start: move a legacy WAKE_THRESHOLD_SIDECAR (left by older software
    after a wake-word push) into ``[wake] threshold`` and delete it, so the
    Settings tab shows the sensitivity the device has been using. Behaviour
    is unchanged: the file's value was the one in effect. An empty or
    not-a-number file was being ignored already (the config value was in
    effect), so it is just deleted. If the config can't be written the file
    stays and keeps applying (see `_effective_wake_threshold`); the next
    start tries again. Returns the value now in ``[wake] threshold`` when it
    changed, else None. Never raises."""
    try:
        if not WAKE_THRESHOLD_SIDECAR.is_file():
            return None
        raw = WAKE_THRESHOLD_SIDECAR.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError:
        raw = "(not text)"                       # ignored at load too: garbage, below
    except OSError as e:
        log.warning("legacy wake threshold file %s can't be read (%s); left in place",
                    WAKE_THRESHOLD_SIDECAR, e)
        return None
    value = _wake_threshold_value(raw)
    if value is None:
        _clear_wake_threshold_sidecar(
            f"it held {raw[:32]!r}, not a threshold, so the [wake] threshold "
            f"{cfg.wake_threshold} was already the one in effect")
        return None
    try:
        if value == round(float(cfg.wake_threshold), 4):
            _clear_wake_threshold_sidecar("the [wake] threshold already matches it")
            return None
        if _store_wake_threshold(
            value, cfg,
            "moved from the legacy wake threshold file a wake-word push left; "
            "the device was already using it",
            config_path=config_path,
        ):
            return value
    except Exception as e:  # noqa: BLE001 — a start-up tidy-up never stops the satellite
        log.warning("could not move the legacy wake threshold into the config: %s", e)
    return None


def _resolve_sound(relpath: str) -> Path:
    """A single clip path — the synced cache copy if present, else bundled."""
    cached = SOUNDS_CACHE_DIR / relpath
    if cached.is_file():
        return cached
    return Path(__file__).resolve().parent / "sounds" / relpath


def _server_changed_say_due(now: float, path: Path | None = None) -> bool:
    """Whether "my server changed" is due: never said, or said at least
    SERVER_CHANGED_SAY_EVERY_SEC ago by the wall clock (a time in the
    future, a clock set back, counts as due)."""
    try:
        last = float((path or SERVER_CHANGED_SAID_SIDECAR).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return not (0 <= now - last < SERVER_CHANGED_SAY_EVERY_SEC)


def _server_changed_said(now: float, path: Path | None = None) -> None:
    target = path or SERVER_CHANGED_SAID_SIDECAR
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # Whole seconds, rounded DOWN: rounded to nearest, a time up to half a
        # second ahead of the clock read back as "in the future" (so due),
        # and the room said it again on the next reconnect attempt.
        target.write_text(f"{int(now)}\n", encoding="utf-8")
    except OSError as e:
        log.debug("could not record when the server change was said: %s", e)


def _greetings_dir() -> Path:
    """Greetings dir to pick from — the synced cache if it has clips, else
    the bundled dir."""
    cached = SOUNDS_CACHE_DIR / "greetings"
    if cached.is_dir() and any(cached.glob("greet_*.mp3")):
        return cached
    return GREETINGS_DIR

# Pattern for parsing `iw dev wlan0 link` output. Both rates and SSID
# share their own anchored line — captured non-greedily so an SSID with
# a colon doesn't swallow downstream lines.
_IW_RX_RE = re.compile(r"rx bitrate:\s*([\d.]+)\s*MBit/s", re.IGNORECASE)
_IW_TX_RE = re.compile(r"tx bitrate:\s*([\d.]+)\s*MBit/s", re.IGNORECASE)
_IW_SSID_RE = re.compile(r"^\s*SSID:\s*(.+?)\s*$", re.MULTILINE)
# The received signal strength of the AP, which is what says whether the
# link is good. The rates above are of the LAST frame, and an idle link's
# last frame is a beacon at 1 Mbit/s.
_IW_SIGNAL_RE = re.compile(r"^\s*signal:\s*(-?\d+(?:\.\d+)?)\s*dBm", re.IGNORECASE | re.MULTILINE)
# `iw dev wlan0 info`: "type managed" (a client) or "type AP" (hosting).
_IW_TYPE_RE = re.compile(r"^\s*type\s+(\S+)", re.IGNORECASE | re.MULTILINE)


def _parse_iw_link(out: str, mode_of=None) -> dict[str, Any]:
    """``iw dev wlan0 link`` -> rx/tx bitrate, SSID and signal (dBm). A link
    that is "Not connected" carries no numbers; ``mode_of()`` is then asked
    whether the radio is hosting an access point instead (``mode: "ap"``)."""
    if "Not connected" in out:
        link: dict[str, Any] = {"rx_mbits": None, "tx_mbits": None, "ssid": None, "signal_dbm": None}
        mode = mode_of() if mode_of is not None else None
        if mode:
            link["mode"] = mode
        return link
    rx = _IW_RX_RE.search(out)
    tx = _IW_TX_RE.search(out)
    ssid = _IW_SSID_RE.search(out)
    signal = _IW_SIGNAL_RE.search(out)
    dbm: float | int | None = None
    if signal:
        value = float(signal.group(1))
        # A real reading is between about -100 and 0 dBm; anything else is
        # a driver that printed something we do not understand.
        if -120.0 <= value <= 0.0:
            dbm = int(value) if value.is_integer() else round(value, 1)
    return {
        "rx_mbits": float(rx.group(1)) if rx else None,
        "tx_mbits": float(tx.group(1)) if tx else None,
        "ssid": ssid.group(1).strip() if ssid else None,
        "signal_dbm": dbm,
        "mode": "managed",
    }


def _sudo_refused(stderr: str) -> bool:
    """sudo's own refusal (no sudoers line for this exact command), as
    opposed to the command running and failing."""
    text = (stderr or "").lower()
    return "a password is required" in text or "not allowed to execute" in text or (
        text.startswith("sudo:") and "may not run sudo" in text
    )


# ─── Config ───────────────────────────────────────────────────────────────

@dataclass
class Config:
    room_id: str
    domovoi_url: str
    # The Ed25519 fingerprint of the server that prepared this device's
    # image, baked into config.toml at adoption. Empty on a hand-built
    # unit and on any card prepared before server identities existed, in
    # which case the root-owned image pin and then the trust-on-first-use
    # record stand in for it (satellite/server_identity.py).
    server_fingerprint: str
    # Satellite kind: "voice" (the historical default) or "video" (a
    # screen-bearing kiosk build). Reported to the server in the hello
    # frame; drives which per-type controls the dashboard offers.
    sat_type: str
    # Whether the voice-input stack (wake word / VAD / capture) runs at
    # all. Defaults from the device profile's voice_capable — false on the
    # mic-less video-kiosk profile — so a fresh video build boots silent
    # and flipping one key enables voice when a mic is added. TTS playback,
    # announce, and music are unaffected by this switch.
    mic_enabled: bool
    wake_word: str
    wake_threshold: float
    wake_word_model_path: Path | None
    # How the wake word is acknowledged before listening: one of ACK_MODES.
    wake_ack_mode: str
    input_device: int | None
    output_device: int | None
    vad_aggressiveness: int
    silence_timeout: float
    max_record_seconds: float
    followup_pre_speech_timeout: float
    barge_in: bool
    vad_aggressiveness_during_tts: int
    barge_in_min_speech_ms: int
    barge_in_require_wake_word: bool
    noise_gate_dbfs: float
    noise_gate_auto_calibrate: bool
    noise_gate_calibration_sample_sec: float
    noise_gate_calibration_margin_db: float
    noise_gate_recalibrate_interval_sec: float
    noise_gate_noisy_capture_dbfs: float
    music_alsa_device: str
    mic_gain_enabled: bool
    mic_gain_card: int
    mic_gain_control: str | None
    mic_gain_target_dbfs: float
    mic_gain_tolerance_db: float
    mic_gain_pga_min: int
    mic_gain_pga_max: int
    mic_gain_sample_sec: float
    tts_prebuffer_sec: float
    tts_playback_gain: float
    music_prime_sec: float
    music_buffer_sec: float
    leds_enabled: bool
    leds_num: int
    leds_brightness: int
    leds_xvf_host_path: str
    # Video-satellite display behavior ([display]); inert on voice builds.
    display_idle_mode: str
    display_power_method: str
    display_kiosk_url: str | None
    kiosk_watch_interval_sec: float
    output_mixer_card: str
    output_mixer_control: str | None
    greeting_funny_chance: float
    sounds_sync_enabled: bool
    voice_name: str | None
    device: DeviceProfile
    wifi_enabled: bool
    wifi_poll_interval_sec: float
    wifi_min_healthy_mbits: float
    wifi_cooldown_sec: float
    wifi_degraded_after_disconnect_sec: float
    log_level: str
    # [listen] early_commit: let the core end a capture early when what it
    # has heard so far is a whole command (declared as `capture_control` in
    # the hello). Defaulted so a Config built without it keeps working.
    early_commit: bool = True
    # [listen] speech_pause_ms: how much silence after speech counts as a
    # pause worth telling the core about (`speech_pause`), in ms; whole
    # 30 ms frames, SPEECH_PAUSE_FRAMES_MIN..MAX of them. Defaulted, like
    # early_commit, to what it has always been.
    speech_pause_ms: int = SPEECH_PAUSE_FRAMES * FRAME_MS
    # [listen] adaptive_gate: each capture's own speech gate (noisy rooms,
    # 1.5.0; satellite/adaptive_gate.py): the room's level just before the
    # wake word + 6 dB, then the speaker's own level - 15 dB. Off: the
    # fixed [noise_gate] dbfs alone, as before.
    adaptive_gate: bool = True
    # [listen] response_deadline_sec: see RESPONSE_DEADLINE_SEC_DEFAULT.
    response_deadline_sec: float = RESPONSE_DEADLINE_SEC_DEFAULT
    # [listen] response_backstop_sec: see RESPONSE_BACKSTOP_SEC_DEFAULT.
    response_backstop_sec: float = RESPONSE_BACKSTOP_SEC_DEFAULT
    # [listen] wake_pre_speech_timeout: see WAKE_PRE_SPEECH_SEC_DEFAULT.
    # 0 turns it off (the capture waits for speech up to
    # max_record_seconds, as before).
    wake_pre_speech_timeout: float = WAKE_PRE_SPEECH_SEC_DEFAULT
    # [wake] patience_frames / cooldown_sec: how many 80 ms chunks in a row
    # the score must be over the threshold, and how long after a turn no
    # wake counts (satellite/wake_gate.py). Defaulted so a Config built
    # without them keeps working.
    wake_patience_frames: int = wake_gate.PATIENCE_DEFAULT
    wake_cooldown_sec: float = wake_gate.COOLDOWN_SEC_DEFAULT
    # [health]: the telemetry sampler, the last-health sidecar and the
    # self-checks (satellite/health.py). Defaulted so a Config built without
    # the section keeps working; the example config documents each key.
    health_enabled: bool = True
    health_sample_interval_sec: float = 60.0
    health_rss_limit_mb: float = 300.0
    health_fd_limit: int = 512
    health_no_server_escalate_min: float = 5.0
    health_reboot_after_min: float = 15.0
    # The link-down ladder (satellite/health.py CheckInput).
    health_link_down_escalate_min: float = 2.0
    health_link_down_retry_min: float = 2.5
    health_link_down_reboot_min: float = 10.0
    health_reboot_backoff_cap_min: float = 60.0
    health_write_interval_sec: float = 600.0
    health_log_push_interval_sec: float = 30.0
    health_mic_silence_sec: float = 30.0
    health_heartbeat_stale_sec: float = 60.0
    # The wake-stall self-check (satellite/health.py CheckInput.wake_stall_for).
    health_wake_stall_sec: float = 120.0
    # How long a session may stay open without the core's `ready` (0: for
    # ever). Longer than a first-time room set-up on the core takes.
    health_ready_deadline_sec: float = 120.0
    # Spare computers (generic_pc, S1 2026-10-13); inert on a Pi.
    # [satellite] room_name: the name it was enrolled with (the tray shows
    # it; room_id is what it connects as).
    room_name: str = ""
    # [satellite] requested_room (1.5.0): the existing room it was enrolled
    # into ("Add a satellite to the Kitchen", the payload's `in=`); sent in
    # the hello so the approval card pre-selects that room, until the first
    # `ready` (the core accepted it: the room is the server's to say from
    # then on). Cleared here and in config.toml then.
    requested_room: str = ""
    # [pc] permissions: "automatic" (updates and restarts from the core run
    # on arrival, like a Pi) or "ask" (they wait for the person's OK).
    permissions: str = "automatic"
    # [audio] volume_backend: "" = the profile's (amixer on a Pi, "auto"
    # on a PC: wpctl, then pactl, then amixer).
    volume_backend: str = ""
    # [control] enabled: the local control socket; None = the profile's
    # (on for generic_pc, off on a Pi).
    control_enabled: bool | None = None
    # [device] full_duplex on generic_pc: a USB speakerphone that cancels
    # its own echo. None = the profile's (no).
    full_duplex_override: bool | None = None
    # [pc] server_search: how a spare computer looks for a core that moved
    # ("sweep", "names", "address"; "" = the profile's, pc_engine.server_search).
    server_search: str = ""
    # Stored settings a Pi could not use and replaced with its profile's
    # default at load (see _refuse_or_ignore): said in the hello and in every
    # health sample, so the dashboard shows it. Empty on a healthy config,
    # and always on a spare computer (Windows too): it refuses such a value
    # at load instead.
    settings_ignored: tuple[str, ...] = ()

    @classmethod
    def load(cls, path: Path) -> "Config":
        with open(path, "rb") as f:
            return cls.from_toml(tomllib.load(f))

    @classmethod
    def from_toml(cls, d: dict[str, Any]) -> "Config":
        """A Config from a parsed config.toml. Raises ValueError on a value
        this satellite does not know (a typo'd profile, sat_type, display
        mode or ack_mode) — `load` at startup, and `_apply_config_changes`
        before it writes a dashboard edit."""
        sat = d.get("satellite", {})
        wake = d.get("wake", {})
        audio = d.get("audio", {})
        listen = d.get("listen", {})
        barge = d.get("barge_in", {})
        gate = d.get("noise_gate", {})
        mic_gain = d.get("mic_gain", {})
        playback = d.get("playback", {})
        music = d.get("music", {})
        leds = d.get("leds", {})
        greeting = d.get("greeting", {})
        sounds = d.get("sounds", {})
        voice = d.get("voice", {})
        wifi = d.get("wifi", {})
        logc = d.get("log", {})
        healthc = d.get("health", {})
        wake_model = wake.get("wake_word_model_path")
        # Resolve the device profile FIRST: it supplies the per-board
        # defaults that the .get() calls below fall back to, so an explicit
        # value in the user's TOML still wins but a fresh config on the
        # right board gets sane defaults. `resolve` raises on an unknown
        # name — a typo'd profile must fail loud, not silently run HAT
        # logic on the XVF (or vice versa).
        profile = devices.resolve(str(d.get("device", {}).get("profile", devices.DEFAULT_PROFILE)))
        # Satellite kind — fail loud on a typo, like devices.resolve: a
        # "vido" satellite silently running as voice would just look like a
        # dashboard bug from symptoms.
        sat_type = str(sat.get("sat_type", "voice"))
        if sat_type not in ("voice", "video"):
            raise ValueError(
                f"unknown [satellite] sat_type {sat_type!r}. "
                "Valid values: voice, video."
            )
        mic = d.get("mic", {})
        display = d.get("display", {})
        idle_mode = str(display.get("idle_mode", "clock"))
        if idle_mode not in ("clock", "blank", "art"):
            raise ValueError(
                f"unknown [display] idle_mode {idle_mode!r}. "
                "Valid values: clock, blank, art."
            )
        power_method = str(display.get("power_method", "auto"))
        if power_method not in ("auto", "wlopm", "xset", "backlight", "none"):
            raise ValueError(
                f"unknown [display] power_method {power_method!r}. "
                "Valid values: auto, wlopm, xset, backlight, none."
            )
        # The wake acknowledgement. A config written before [wake] ack_mode
        # existed keeps what its [greeting] enabled switch chose: a spoken
        # greeting (the default) or nothing. The one change such a satellite
        # sees is that the greeting now plays BEFORE it listens rather than
        # over the command. A typo fails loud, like sat_type.
        ack_mode = wake.get("ack_mode")
        if ack_mode is None or ack_mode == "":
            ack_mode = "greeting" if bool(greeting.get("enabled", True)) else "none"
        ack_mode = str(ack_mode)
        if ack_mode not in ACK_MODES:
            raise ValueError(
                f"unknown [wake] ack_mode {ack_mode!r}. "
                f"Valid values: {', '.join(ACK_MODES)}."
            )
        speech_pause_ms = _speech_pause_ms(listen.get("speech_pause_ms"))
        # Settings this branch checks at load (2026-10-13). A spare computer
        # refuses a bad one and does not start: it has a terminal and a
        # person at it, and a silent default could undo what they chose. A
        # Pi has neither (no SSH): it logs loudly, uses its profile's
        # default for that key, and says so in its hello and health, rather
        # than never starting until its card is reflashed.
        ignored: list[str] = []
        on_pc = profile.name in engine_platform.PC_PROFILES

        def _refuse_or_ignore(ok: bool, value: Any, default: Any, problem: str, note: str) -> Any:
            if ok:
                return value
            if on_pc:
                raise ValueError(problem)
            log.error("config: %s; using the %s profile's default %r instead", problem, profile.name, default)
            ignored.append(note)
            return default

        pc = d.get("pc", {})
        permissions = str(pc.get("permissions", "automatic"))
        permissions = _refuse_or_ignore(
            permissions in ("automatic", "ask"), permissions, "automatic",
            f"unknown [pc] permissions {permissions!r}. Valid values: automatic, ask.",
            "[pc] permissions setting ignored: not automatic or ask")
        volume_backend = str(audio.get("volume_backend", "") or "")
        volume_backend = _refuse_or_ignore(
            not volume_backend or volume_backend in engine_platform.VOLUME_BACKENDS, volume_backend, "",
            f"unknown [audio] volume_backend {volume_backend!r}. Valid values: "
            f"{', '.join(engine_platform.VOLUME_BACKENDS)}.",
            "volume backend setting ignored: not a known backend")
        control_enabled = d.get("control", {}).get("enabled")
        fd_override = d.get("device", {}).get("full_duplex")
        # Device names that reach aplay -D / mpg123 -a / amixer: an ALSA
        # name can be a pipe to a shell command (file:"|cmd"), so only plain
        # hardware-facing names are taken (satellite/alsa_names.py). The
        # players check again at the moment of use, and set_config refuses
        # such a name before it is ever written. On Windows the names reach
        # PortAudio and the player instead: only "default", a device number
        # or a plain name (devices.valid_windows_device); a bad one is
        # refused at load like any spare computer's setting (a person is at
        # the keyboard, and the tray says why it did not start).
        music_device = str(music.get("alsa_device", profile.music_alsa_device))
        input_device = audio.get("input_device")
        output_device = audio.get("output_device")
        if profile.name == "windows_pc":
            for where, value in (("[audio] input_device", input_device),
                                 ("[audio] output_device", output_device),
                                 ("[music] alsa_device", music_device)):
                if not devices.valid_windows_device(value):
                    raise ValueError(
                        f"{where} {str(value)[:40]!r} is not a Windows audio device: use "
                        '"default", a device number, or a name from --list-devices'
                    )
        else:
            music_device = _refuse_or_ignore(
                alsa_names.safe_pcm(music_device), music_device, profile.music_alsa_device,
                f"[music] alsa_device {music_device!r} is not a plain ALSA device name "
                "(e.g. default, hw:1,0, plughw:CARD=Array,DEV=0)",
                "music device setting ignored: not a plain ALSA name")
        mixer_card = str(audio.get("output_mixer_card", profile.output_mixer_card))
        mixer_card = _refuse_or_ignore(
            alsa_names.safe_card(mixer_card), mixer_card, str(profile.output_mixer_card),
            f"[audio] output_mixer_card {mixer_card!r} is not a card index or name",
            "output mixer card setting ignored: not a card index or name")
        mixer_control = (str(audio["output_mixer_control"]) if audio.get("output_mixer_control")
                         else profile.output_mixer_control)
        mixer_control = _refuse_or_ignore(
            mixer_control is None or alsa_names.safe_control(mixer_control), mixer_control,
            profile.output_mixer_control,
            f"[audio] output_mixer_control {mixer_control!r} is not a mixer control name",
            "output mixer control setting ignored: not a mixer control name")
        server_search = str(pc.get("server_search", "") or "")
        if server_search and server_search not in pc_engine.SERVER_SEARCH:
            raise ValueError(
                f"unknown [pc] server_search {server_search!r}. Valid values: "
                f"{', '.join(pc_engine.SERVER_SEARCH)}."
            )
        # A level logging does not know made logging.basicConfig raise at
        # every start, before anything else ran: one unsigned set_config
        # frame took the room away for good (security review round 7,
        # R7-SATROOT-2). Every board starts on INFO instead and says so; a
        # Pi also lists it as ignored, so a dashboard change that would
        # store such a level is refused (_merge_into_config).
        log_level = str(logc.get("level", "INFO")).upper()
        if log_level not in LOG_LEVEL_NAMES:
            log.warning("config: unknown [log] level %r (valid: %s); using INFO instead",
                        log_level[:40], ", ".join(remote_config.LOG_LEVELS))
            if not on_pc:
                ignored.append("log level setting ignored: not a known level")
            log_level = "INFO"
        return cls(
            room_id=str(sat.get("room_id", "kitchen")),
            domovoi_url=str(sat.get("domovoi_url", "ws://domovoi.local:6370")),
            server_fingerprint=str(sat.get("server_fingerprint", "") or ""),
            sat_type=sat_type,
            mic_enabled=bool(mic.get("enabled", profile.voice_capable)),
            wake_word=str(wake.get("wake_word", "hey_jarvis")),
            wake_threshold=float(wake.get("threshold", wake_gate.THRESHOLD_DEFAULT)),
            wake_word_model_path=Path(wake_model).expanduser() if wake_model else None,
            wake_ack_mode=ack_mode,
            input_device=input_device,
            output_device=output_device,
            vad_aggressiveness=int(listen.get("vad_aggressiveness", 2)),
            silence_timeout=float(listen.get("silence_timeout", 1.2)),
            max_record_seconds=float(listen.get("max_record_seconds", 30)),
            followup_pre_speech_timeout=float(listen.get("followup_pre_speech_timeout", 8.0)),
            # Off unless the config says otherwise: a satellite that listens
            # during its own playback is a satellite that can interrupt
            # itself on speaker echo, and a false interruption mid-answer
            # is worse than waiting for the answer to finish. A room opts
            # in, and gets the wake-word gate (below) first.
            barge_in=bool(barge.get("enabled", False)),
            vad_aggressiveness_during_tts=int(barge.get("vad_aggressiveness_during_tts", profile.vad_during_tts)),
            barge_in_min_speech_ms=int(barge.get("min_speech_ms", 250)),
            barge_in_require_wake_word=bool(barge.get("require_wake_word", profile.barge_require_wake_word)),
            noise_gate_dbfs=float(gate.get("dbfs", profile.noise_gate_dbfs)),
            noise_gate_auto_calibrate=bool(gate.get("auto_calibrate", profile.noise_gate_auto_calibrate)),
            noise_gate_calibration_sample_sec=float(gate.get("calibration_sample_sec", 5.0)),
            noise_gate_calibration_margin_db=float(gate.get("calibration_margin_db", 5.0)),
            noise_gate_recalibrate_interval_sec=float(gate.get("recalibrate_interval_sec", 600.0)),
            # Absolute dBFS floor for the "I'm having trouble hearing
            # you" trigger. The original implementation compared the
            # capture median against `gate + N dB`, which fired on every
            # successful capture because speech is naturally 20+ dB above
            # the gate (that's the whole point of the gate). The new
            # signal is "is the audio actually saturated" — median above
            # this floor means the room is clipping-loud, which is the
            # only case Whisper genuinely can't transcribe. Default -10
            # dBFS keeps normal speech (-25 to -35) well below the
            # trigger; bump tighter (e.g., -15) only if you've got a
            # specific reason. The retired `noisy_capture_threshold_db`
            # key is read but ignored — silently dropped on next config
            # rewrite.
            noise_gate_noisy_capture_dbfs=float(gate.get("noisy_capture_dbfs", -10.0)),
            music_alsa_device=music_device,
            # Boot-time mic-gain auto-tune. Walks ALSA's PGA Capture
            # Volume up or down so ambient lands in a dBFS window the
            # noise-gate auto-tune (which runs immediately after) can
            # actually trust. See satellite/mic_gain.py.
            mic_gain_enabled=bool(mic_gain.get("enabled", profile.mic_gain_enabled)),
            mic_gain_card=int(mic_gain.get("card", profile.mic_gain_card)),
            mic_gain_control=(
                str(mic_gain["control_name"])
                if mic_gain.get("control_name")
                else None
            ),
            mic_gain_target_dbfs=float(mic_gain.get("target_dbfs", -55.0)),
            mic_gain_tolerance_db=float(mic_gain.get("tolerance_db", 5.0)),
            mic_gain_pga_min=int(mic_gain.get("pga_min", 0)),
            mic_gain_pga_max=int(mic_gain.get("pga_max", 119)),
            mic_gain_sample_sec=float(mic_gain.get("sample_sec", 2.5)),
            # Buffer this many seconds of TTS audio in the receiver
            # before opening the playback stream. Insulates against
            # bursty WS delivery — without it, PortAudio's small
            # default buffer underruns the moment the queue dips empty,
            # producing the mid-word chop. 0.5 s is enough cushion for
            # LAN delivery jitter without adding noticeable startup
            # latency. Set to 0 to disable (immediate playback).
            tts_prebuffer_sec=float(playback.get("tts_prebuffer_sec", 0.5)),
            # Linear gain applied to TTS playback PCM. TTS engines normalize
            # to a moderate level well below full scale, so on a line-level
            # output (XVF3800 3.5mm) the voice can sound quiet even at mixer
            # max. >1.0 boosts it, hard-clipped to avoid distortion. 1.0 =
            # unchanged. The same factor is applied (via mpg123 --scale) to
            # the locally-played greeting + canned clips, which are rendered
            # by the same (quiet) TTS engines, so they match the voice level,
            # and to the wake chime's samples (satellite/chime.py). Music
            # (mpg123) is unaffected — MPD's MP3s are already hot.
            tts_playback_gain=float(playback.get("gain", 1.0)),
            # Music prepare/resume handshake: how long mpg123 buffers
            # MPD's always-on silence stream before we tell the
            # server we're ready for song frames. The server
            # then resumes the paused queue. Sized to comfortably
            # exceed mpg123's startup + ALSA devbuffer fill so the
            # first song frame arrives at a primed pipeline. 0 disables
            # the handshake (mpg123 spawns the same way but no
            # music_ready frame is sent — server's fallback timer will
            # eventually resume MPD).
            music_prime_sec=float(music.get("prime_sec", 1.0)),
            # Seconds of the room's stream held before the first note:
            # the only Wi-Fi cushion music gets (engine_platform.
            # MUSIC_BUFFER_SEC_DEFAULT says why).
            music_buffer_sec=_music_buffer_sec(music.get("buffer_sec")),
            leds_enabled=bool(leds.get("enabled", profile.leds_enabled_default)),
            leds_num=int(leds.get("num_leds", profile.leds_num)),
            leds_brightness=int(leds.get("brightness", profile.leds_brightness)),
            leds_xvf_host_path=str(leds.get("xvf_host_path", profile.led_xvf_host_path)),
            # Video-satellite display behavior: what the kiosk page shows
            # when nothing plays, how the panel's power is driven, and an
            # optional URL override for the kiosk browser. Inert on voice
            # builds (validated above so typos fail loud either way).
            display_idle_mode=idle_mode,
            display_power_method=power_method,
            display_kiosk_url=(
                str(display["kiosk_url"]) if display.get("kiosk_url") else None
            ),
            kiosk_watch_interval_sec=float(
                display.get("kiosk_watch_interval_sec", 30.0)
            ),
            # Hardware output-volume mixer (driven by the server's
            # volume commands). Card + control default per device profile;
            # override in [audio] for a non-standard board.
            output_mixer_card=mixer_card,
            output_mixer_control=mixer_control,
            # How often the wake greeting (ack_mode "greeting") is one of the
            # funny lines. [greeting] enabled is read above, only to derive
            # ack_mode for a config that predates it; [greeting] reply_wait,
            # which belonged to a greeting played over the capture, is no
            # longer read.
            greeting_funny_chance=float(greeting.get("funny_chance", 0.2)),
            # Pull rendered sound clips (greetings/canned) from the
            # server on connect instead of relying on a manual rsync.
            sounds_sync_enabled=bool(sounds.get("sync_enabled", True)),
            # Which registered voice this satellite speaks in. The
            # config value is the baseline; a runtime "switch to <name>"
            # command writes ~/.domovoi/voice, which overrides it (see
            # _effective_voice). None → the server's default voice.
            voice_name=(str(voice["name"]) if voice.get("name") else None),
            device=profile,
            # WiFi self-heal — see [wifi] in the example config for the
            # incident this defends against. Defaults are tuned for the
            # 2.4 GHz Pi Zero 2 W radio on a typical home network.
            wifi_enabled=bool(wifi.get("enabled", getattr(profile, "wifi_enabled_default", True))),
            wifi_poll_interval_sec=float(wifi.get("poll_interval_sec", 60.0)),
            wifi_min_healthy_mbits=float(wifi.get("min_healthy_mbits", 5.0)),
            wifi_cooldown_sec=float(wifi.get("cooldown_sec", 300.0)),
            wifi_degraded_after_disconnect_sec=float(
                wifi.get("degraded_after_disconnect_sec", 30.0)
            ),
            log_level=log_level,
            # The core may stop this satellite listening as soon as it has
            # heard a whole command ("pause the music"), instead of waiting
            # out silence_timeout. Whatever is said after that is lost —
            # turn off in a room where people pause mid-command.
            early_commit=bool(listen.get("early_commit", True)),
            speech_pause_ms=speech_pause_ms,
            adaptive_gate=bool(listen.get("adaptive_gate", True)),
            response_deadline_sec=_response_deadline_sec(listen.get("response_deadline_sec")),
            response_backstop_sec=_seconds_setting(
                listen.get("response_backstop_sec"), "response_backstop_sec",
                RESPONSE_BACKSTOP_SEC_DEFAULT, RESPONSE_BACKSTOP_SEC_MAX,
            ),
            wake_pre_speech_timeout=_wake_pre_speech_sec(listen.get("wake_pre_speech_timeout")),
            wake_patience_frames=wake_gate.patience_setting(wake.get("patience_frames")),
            wake_cooldown_sec=wake_gate.cooldown_setting(wake.get("cooldown_sec")),
            # Health telemetry and self-checks — see [health] in the example
            # config for what each one guards.
            health_enabled=bool(healthc.get("enabled", True)),
            health_sample_interval_sec=max(10.0, float(healthc.get("sample_interval_sec", 60.0))),
            health_rss_limit_mb=float(healthc.get("rss_limit_mb", 300.0)),
            health_fd_limit=int(healthc.get("fd_limit", 512)),
            health_no_server_escalate_min=float(healthc.get("no_server_escalate_min", 5.0)),
            health_reboot_after_min=float(healthc.get("reboot_after_min", 15.0)),
            health_link_down_escalate_min=max(1.0, float(healthc.get("link_down_escalate_min", 2.0))),
            health_link_down_retry_min=max(1.0, float(healthc.get("link_down_retry_min", 2.5))),
            health_link_down_reboot_min=max(5.0, float(healthc.get("link_down_reboot_min", 10.0))),
            health_reboot_backoff_cap_min=max(15.0, float(healthc.get("reboot_backoff_cap_min", 60.0))),
            health_write_interval_sec=float(healthc.get("write_interval_sec", 600.0)),
            health_log_push_interval_sec=max(5.0, float(healthc.get("log_push_interval_sec", 30.0))),
            health_mic_silence_sec=float(healthc.get("mic_silence_sec", 30.0)),
            health_heartbeat_stale_sec=float(healthc.get("heartbeat_stale_sec", 60.0)),
            health_wake_stall_sec=max(30.0, float(healthc.get("wake_stall_sec", 120.0))),
            health_ready_deadline_sec=_ready_deadline(healthc.get("ready_deadline_sec", 120.0)),
            room_name=str(sat.get("room_name", "") or ""),
            requested_room=str(sat.get("requested_room", "") or ""),
            permissions=permissions,
            settings_ignored=tuple(ignored),
            volume_backend=volume_backend,
            control_enabled=control_enabled if isinstance(control_enabled, bool) else None,
            full_duplex_override=fd_override if isinstance(fd_override, bool) else None,
            server_search=server_search,
        )


def _speech_pause_ms(value: Any) -> int:
    """`[listen] speech_pause_ms` as the capture will use it: whole 30 ms
    frames, SPEECH_PAUSE_FRAMES_MIN..MAX of them; absent means the default
    (240). Anything else fails loud, like a typo'd ack_mode — the
    dashboard's own range keeps an edit from getting here."""
    if value is None:
        return SPEECH_PAUSE_FRAMES * FRAME_MS
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"[listen] speech_pause_ms must be a number of ms, not {value!r}")
    frames = int(round(value / FRAME_MS))
    if not SPEECH_PAUSE_FRAMES_MIN <= frames <= SPEECH_PAUSE_FRAMES_MAX:
        raise ValueError(
            f"[listen] speech_pause_ms {value!r} is outside "
            f"{SPEECH_PAUSE_FRAMES_MIN * FRAME_MS}-{SPEECH_PAUSE_FRAMES_MAX * FRAME_MS} ms"
        )
    return frames * FRAME_MS


def _seconds_setting(value: Any, key: str, default: float, maximum: float) -> float:
    """A `[listen]` number of seconds from 0 (off) to `maximum`; absent
    means `default`. Anything else fails loud, like speech_pause_ms — the
    dashboard's own range keeps an edit from getting here."""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"[listen] {key} must be a number of seconds, not {value!r}")
    if not 0 <= value <= maximum:
        raise ValueError(f"[listen] {key} {value!r} is outside 0-{maximum:.0f} s")
    return float(value)


def _wake_pre_speech_sec(value: Any) -> float:
    """`[listen] wake_pre_speech_timeout`: 0 (off), or WAKE_PRE_SPEECH_SEC_MIN
    to WAKE_PRE_SPEECH_SEC_MAX seconds, as the follow-up wait (a wait under
    2 s would end a capture while the person is still drawing breath);
    absent means the default (5)."""
    sec = _seconds_setting(
        value, "wake_pre_speech_timeout", WAKE_PRE_SPEECH_SEC_DEFAULT, WAKE_PRE_SPEECH_SEC_MAX,
    )
    if 0 < sec < WAKE_PRE_SPEECH_SEC_MIN:
        raise ValueError(
            f"[listen] wake_pre_speech_timeout {value!r} must be 0 (off) or "
            f"{WAKE_PRE_SPEECH_SEC_MIN:.0f}-{WAKE_PRE_SPEECH_SEC_MAX:.0f} s"
        )
    return sec


def _response_deadline_sec(value: Any) -> float:
    """`[listen] response_deadline_sec`: 0 (off) to
    RESPONSE_DEADLINE_SEC_MAX seconds; absent means the default (75)."""
    return _seconds_setting(
        value, "response_deadline_sec", RESPONSE_DEADLINE_SEC_DEFAULT, RESPONSE_DEADLINE_SEC_MAX,
    )


def _music_buffer_sec(value: Any) -> float:
    """`[music] buffer_sec`: 0 to MUSIC_BUFFER_SEC_MAX seconds; absent
    means the default (3). Anything else fails loud, like speech_pause_ms
    — the dashboard's own range keeps an edit from getting here."""
    from satellite.engine_platform import MUSIC_BUFFER_SEC_DEFAULT, MUSIC_BUFFER_SEC_MAX

    if value is None:
        return MUSIC_BUFFER_SEC_DEFAULT
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"[music] buffer_sec must be a number of seconds, not {value!r}")
    if not 0.0 <= float(value) <= MUSIC_BUFFER_SEC_MAX:
        raise ValueError(
            f"[music] buffer_sec {value!r} is outside 0-{MUSIC_BUFFER_SEC_MAX:g} s"
        )
    return float(value)


# ─── Wake model reset ─────────────────────────────────────────────────────


def _prime_wake_reset(oww: Any) -> bool:
    """Keep the noise features a freshly loaded openWakeWord model computed
    for its feature buffer, so `_reset_wake_model` can hand them back
    instead of computing them again (see _WAKE_RESET_NOISE_SAMPLES). Call
    it once, straight after the model is built and before any `predict`.
    False — and every reset stays a full one — for a model that isn't
    shaped the way this expects."""
    pre = getattr(oww, "preprocessor", None)
    features = getattr(pre, "feature_buffer", None)
    if (
        pre is None
        or not callable(getattr(pre, "_get_embeddings", None))
        or not isinstance(features, np.ndarray)
        or features.ndim != 2
        or not len(features)
    ):
        return False
    oww._domovoi_noise_features = features.copy()
    return True


def _lighten_wake_streaming(oww: Any) -> bool:
    """Make openWakeWord's per-chunk melspectrogram read only the samples it
    uses. Call once, straight after the model is built.

    openWakeWord 0.6.0 keeps the last 10 s of audio in a deque of Python
    ints (160,000 of them) and, on EVERY 80 ms chunk, copies the whole
    deque into a list to slice the last 1,760 samples off it
    (`AudioFeatures._streaming_melspectrogram`: `list(self.raw_data_buffer)
    [-n_samples-160*3:]`). That copy touches every one of those objects
    twice (a reference taken, then dropped), 12.5 times a second, on a
    board with a 512 KB cache: measured at 25-45 % of the whole predict()
    on an x86 PC (0.65-1.1 ms of 1.6-3 ms), and the Zero 2 W's cores are
    far worse at it. The office satellite idled at 73-93 % of a core
    (2026-10-17). This takes the same samples from the right-hand end of
    the deque instead — identical values, identical scores (pinned by a
    test against the library's own method) — and nothing else changes.

    False, and the library's own method stays, for a model that is not
    shaped as expected (a later openWakeWord, a stand-in)."""
    pre = getattr(oww, "preprocessor", None)
    own = getattr(pre, "__dict__", None)
    buf = getattr(pre, "raw_data_buffer", None)
    if (
        not isinstance(own, dict)
        or not isinstance(buf, deque)
        or not callable(getattr(pre, "_get_melspectrogram", None))
        or not isinstance(getattr(pre, "melspectrogram_buffer", None), np.ndarray)
        or not isinstance(getattr(pre, "melspectrogram_max_len", None), int)
        or not callable(getattr(type(pre), "_streaming_melspectrogram", None))
    ):
        return False

    def _streaming_melspectrogram(n_samples: int) -> None:
        raw = pre.raw_data_buffer
        if len(raw) < 400:
            raise ValueError("The number of input frames must be at least 400 samples @ 16khz (25 ms)!")
        want = min(len(raw), n_samples + 160 * 3)
        tail = list(itertools.islice(reversed(raw), want))
        tail.reverse()
        pre.melspectrogram_buffer = np.vstack(
            (pre.melspectrogram_buffer, pre._get_melspectrogram(tail))
        )
        if pre.melspectrogram_buffer.shape[0] > pre.melspectrogram_max_len:
            pre.melspectrogram_buffer = pre.melspectrogram_buffer[-pre.melspectrogram_max_len:, :]

    own["_streaming_melspectrogram"] = _streaming_melspectrogram
    return True


#: How often the wake loop logs what the model made of the room (seconds).
WAKE_STATS_EVERY_SEC = 600.0


def _reset_wake_model(oww: Any) -> None:
    """`oww.reset()`, without recomputing the noise features it refills the
    feature buffer with: the library's own reset runs, but its one call to
    embed 4 s of noise is answered with the features `_prime_wake_reset`
    kept. Milliseconds instead of over a second on a Pi Zero 2 W, and the
    buffer ends up holding the same kind of filler. A model that was not
    primed (or a stand-in) just gets `reset()`; so does any other call to
    the embedding, should a later openWakeWord make one."""
    noise = getattr(oww, "_domovoi_noise_features", None)
    pre = getattr(oww, "preprocessor", None)
    own = getattr(pre, "__dict__", None)
    if not isinstance(noise, np.ndarray) or not isinstance(own, dict):
        oww.reset()
        return
    compute = pre._get_embeddings
    shadowed = own.get("_get_embeddings")

    def _noise_features(x: Any, *args: Any, **kwargs: Any) -> Any:
        if not args and not kwargs and getattr(x, "shape", None) == (_WAKE_RESET_NOISE_SAMPLES,):
            return noise.copy()
        return compute(x, *args, **kwargs)

    own["_get_embeddings"] = _noise_features
    try:
        oww.reset()
    finally:
        if shadowed is None:
            own.pop("_get_embeddings", None)
        else:
            own["_get_embeddings"] = shadowed


# ─── Audio helpers ────────────────────────────────────────────────────────

def _frame_dbfs(frame_bytes: bytes) -> float:
    """Peak-normalized dBFS of an int16 PCM frame. -inf for pure silence."""
    arr = np.frombuffer(frame_bytes, dtype=np.int16)
    if arr.size == 0:
        return float("-inf")
    rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))
    if rms < 1.0:
        return float("-inf")
    return 20.0 * np.log10(rms / 32767.0)


def _percentile_dbfs(samples: list[float], pct: float) -> float | None:
    """Return the ``pct``th percentile of a list of dBFS values, ignoring
    -inf (pure silence). None when the input is too small to be meaningful.
    """
    finite = [s for s in samples if s != float("-inf")]
    if len(finite) < 50:  # ~1.5 s of frames at 30 ms each — too few to trust
        return None
    finite.sort()
    idx = int(pct * (len(finite) - 1))
    return finite[idx]


def _muted_under_capture(sat: Any) -> bool:
    """Muted from the device now, or at any point since this capture opened
    (a spare computer's Mute; a Pi has none)."""
    return bool(getattr(sat, "_muted", False)) or (
        getattr(sat, "_mute_count", 0) != getattr(sat, "_utt_mute_count", 0))


def _call_opened_under_capture(sat: Any) -> bool:
    """A call opened on this device while a capture that began outside it
    was running, and the server takes `capture_cancel`: the command is not
    to be answered into the call. A command said during a call (the wake
    word, "hang up") goes on."""
    call = getattr(sat, "dropin_active", None)
    return (call is not None and call.is_set()
            and not getattr(sat, "_utt_in_call", False)
            and "capture_cancel" in getattr(sat, "_core_features", frozenset()))


def _capture_stats_str(
    sent: int,
    gate_pass: int,
    voiced: int,
    capture_dbfs: list[float],
    gate_dbfs: float,
) -> str:
    """One-line debug summary of a capture window. Surfaces the four
    quantities you actually need to debug "why didn't endpointing
    work":

      * ``frames``            — how many were captured total.
      * ``gate_pass``         — how many were loud enough to clear the
                                noise gate. 0/N means the gate is too
                                tight (or the mic too quiet); N/N means
                                ambient is louder than the gate (gate
                                too loose, or room genuinely noisy).
      * ``voiced``            — how many of those gate-passing frames
                                webrtcvad classified as speech. Big gap
                                between gate_pass and voiced means VAD
                                is rejecting frames the gate let through
                                — usually background noise that's loud
                                but not speech-shaped.
      * ``dBFS median/p95/max``— the loudness distribution of the
                                window, so you can compare against the
                                gate threshold and spot whether the
                                room shifted mid-utterance.
    """
    finite = [d for d in capture_dbfs if d != float("-inf")]
    if finite:
        finite.sort()
        median = finite[len(finite) // 2]
        p95 = finite[int(0.95 * (len(finite) - 1))]
        max_d = finite[-1]
        dist = f"dBFS median={median:.1f} p95={p95:.1f} max={max_d:.1f}"
    else:
        dist = "dBFS median=-inf (all silent)"
    duration_sec = sent * FRAME_MS / 1000.0
    return (
        f"frames={sent} ({duration_sec:.1f}s), gate_pass={gate_pass}/{sent}, "
        f"voiced={voiced}/{sent}, gate={gate_dbfs:.1f}, {dist}"
    )


# ─── Music: one mpg123 run, and when to try it again ──────────────────────

# What a music_start's stream_url may be: an http(s) URL with no whitespace
# or control characters. It goes into mpg123's argv as-is.
_STREAM_URL_RE = re.compile(r"https?://[^\s\x00-\x1f\x7f]+", re.IGNORECASE)


def _is_stream_url(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 2048
        and _STREAM_URL_RE.fullmatch(value) is not None
    )


class _VoicedCounter:
    """The capture's per-frame speech test (loud enough for the gate, and
    VAD calls it speech) as a callable that counts: `voiced` of `seen`.
    Used on frames around a wake acknowledgement that never reach a
    capture - the talk-through window and what is dropped under the
    sound - so the log and `utterance_end` can say how much voice was in
    them. In-memory only; no extra I/O."""

    def __init__(self, vad: Any, gate_dbfs: float) -> None:
        self.vad = vad
        self.gate_dbfs = gate_dbfs
        self.seen = 0
        self.voiced = 0

    def __call__(self, frame: bytes) -> bool:
        self.seen += 1
        try:
            v = _frame_dbfs(frame) >= self.gate_dbfs and bool(
                self.vad.is_speech(frame, SAMPLE_RATE)
            )
        except Exception:  # noqa: BLE001 - a short frame is not speech
            v = False
        if v:
            self.voiced += 1
        return v


@dataclass
class _MusicRun:
    """One mpg123 process playing one stream URL.

    ``exited`` is set by the watcher thread once the process is reaped,
    with ``rc`` and the tail of its stderr filled in first. ``supervised``
    says who reports an exit: True while the thread that started it is
    still watching for a refused connection (and may retry), False once the
    stream is playing — an exit after that is the watcher's to report.
    """

    proc: Any
    url: str
    attempt: int
    started: float
    exited: threading.Event = field(default_factory=threading.Event)
    rc: int | None = None
    stderr_tail: str = ""
    supervised: bool = True
    # Set by the watcher once the player says it decoded the stream's first
    # frame (`_MUSIC_AUDIO_RE`): audio arrived, not just a connection.
    audio: threading.Event = field(default_factory=threading.Event)


# The line a stream player prints once audio has actually arrived: mpg123's
# header for the first decoded frame ("MPEG 1.0 L III cbr192 44100 j-s"),
# and the same word from the Windows player (satellite/win_player.py).
_MUSIC_AUDIO_RE = re.compile(r"^MPEG\b")


# What mpg123 prints when the stream is not up YET: the port refused (MPD's
# output not opened since its daemon started), or it accepted and closed
# before a byte (a daemon restored paused, or Docker's port proxy in front
# of a container that refused). Worth another try in a moment. Anything
# else — a bad ALSA device, a 404, a crash — is not.
_MUSIC_RETRYABLE_MARKERS = (
    "connection refused",
    "unable to establish connection",
    "cannot resolve/connect",
    "no data at all from network resource",
    "connection reset",
)
_MPG123_PREFIX_RE = re.compile(r"^\[[^\]]*\]\s*(?:error:\s*)?", re.IGNORECASE)


def _music_exit_is_retryable(rc: int | None, stderr_tail: str) -> bool:
    if not rc:
        return False
    text = stderr_tail.lower()
    return any(marker in text for marker in _MUSIC_RETRYABLE_MARKERS)


def _music_exit_reason(rc: int | None, stderr_tail: str) -> str:
    """One line for the log and the core: the line naming the connection
    failure when there is one (mpg123 prints three for a refused port),
    else its last line, without the ``[src/file.c:func():NN] error:``
    prefix."""
    lines = [ln.strip() for ln in stderr_tail.splitlines() if ln.strip()]
    for ln in lines:
        if any(marker in ln.lower() for marker in _MUSIC_RETRYABLE_MARKERS):
            return _MPG123_PREFIX_RE.sub("", ln)[:200]
    if lines:
        return _MPG123_PREFIX_RE.sub("", lines[-1])[:200]
    return f"mpg123 exited with status {rc}"


def _signal_player(proc: Any, *, kill: bool = False) -> None:
    """Terminate (or kill) a music player and everything it forked.

    mpg123's `-b` output buffer runs in a forked child process, which goes
    on playing what it holds when only mpg123 itself is signalled. The
    player is started as the leader of its own process group
    (`start_new_session`), so the whole group is signalled — even after
    mpg123 itself is gone, which is when an orphaned buffer would still be
    playing. Falls back to the process alone where there is no such group
    (no POSIX process groups, a stand-in without a pid): never anything
    else's group, since a pid that is not a group leader names none."""
    sig = getattr(signal, "SIGKILL" if kill else "SIGTERM", None)
    pid = getattr(proc, "pid", None)
    killpg = getattr(os, "killpg", None)
    if sig is not None and killpg is not None and isinstance(pid, int) and pid > 0:
        try:
            killpg(pid, sig)
            return
        except OSError:
            pass
    if kill:
        proc.kill()
    else:
        proc.terminate()


# ─── Satellite ────────────────────────────────────────────────────────────

class Satellite(pc_engine.SpareDeviceEngine):
    """Owns the audio I/O threads + the WebSocket connection.

    Threads:
      - sounddevice InputStream callback     →  raw_q (raw 30 ms PCM frames)
      - mic_thread (audio state machine)     →  send_q (text/bytes for server)
      - playback_thread                      →  consumes playback_q, writes OutputStream
      - asyncio main task                    →  WebSocket I/O (sender + receiver)

    Cross-thread signalling:
      - shutdown_event       — global stop
      - response_done        — set on `response_end`, cleared at top of each turn
      - playback_active      — true between `response_start` and `response_end`
      - stop_playback        — set on barge-in to drain the playback queue
    """

    # Absurdity guard for the loaded `noise_gate.dbfs`. Anything tighter
    # than this means VAD never sees a "loud" frame, `speaking` stays
    # False, and capture runs to max_record_seconds before exiting —
    # the symptom is "every command takes the full max-record window
    # to respond, no matter how short the utterance was." Numerically
    # the same value as the auto-tune safety cap; intentional, since
    # both guards exist to protect the same failure mode.
    _NOISE_GATE_ABSURDITY_LIMIT_DBFS = -28.0
    _NOISE_GATE_FALLBACK_DBFS = -45.0

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        # The XVF3800's DSP presets (satellite/mic_dsp.py): None unless this
        # is an XVF3800 with xvf_host installed; then the hello says
        # `"mic_dsp": false` and the core never sends a preset.
        self._mic_dsp = mic_dsp.XvfDsp.create(cfg)

        # Sanity-check the loaded threshold. If the user has 0.0 (or
        # anything tighter than ~-28 dBFS) in their config, no realistic
        # speech will pass the gate. Log loudly and fall back to a
        # known-sane default; auto-tune will pull it tighter from
        # ambient measurements over the next few minutes.
        if cfg.noise_gate_dbfs > self._NOISE_GATE_ABSURDITY_LIMIT_DBFS:
            log.warning(
                "noise_gate.dbfs = %.1f in config is tighter than the safety "
                "limit (%.1f dBFS) — no realistic speech would pass the gate. "
                "Falling back to %.1f dBFS until auto-tune produces a valid "
                "threshold from real ambient measurements. Edit "
                "~/.domovoi/config.toml [noise_gate] dbfs to a value below "
                "%.1f to silence this warning.",
                cfg.noise_gate_dbfs,
                self._NOISE_GATE_ABSURDITY_LIMIT_DBFS,
                self._NOISE_GATE_FALLBACK_DBFS,
                self._NOISE_GATE_ABSURDITY_LIMIT_DBFS,
            )
            cfg.noise_gate_dbfs = self._NOISE_GATE_FALLBACK_DBFS

        # Cap raw_q to ~2 s of mic frames. The sounddevice callback
        # produces one frame every 30 ms forever; the wake-word loop
        # consumes them one at a time and runs `oww.predict()` (CPU-
        # heavy on Pi Zero 2 W). Any sustained predict-over-realtime
        # spike — GC pause, thermal throttle, swap — would otherwise
        # let the queue grow unbounded, making wake detection process
        # audio from minutes ago. The "shout the wake word and it
        # finally fires several minutes later" symptom is exactly
        # this. With a bounded queue and drop-oldest semantics in the
        # callback, lag is capped at the queue size, so the detector
        # always sees recent audio.
        self.raw_q: queue.Queue[bytes] = queue.Queue(
            maxsize=int(2.0 * 1000 / FRAME_MS)
        )
        # Counter + last-log timestamp for rate-limited "we dropped
        # frames" warnings. Without this, a single stuck moment would
        # spam the journal at 33 Hz.
        self._raw_q_drops = 0
        self._raw_q_callbacks = 0
        self._raw_q_last_drop_log = 0.0
        self.playback_q: queue.Queue[tuple[int, bytes]] = queue.Queue()
        # The thread → asyncio bridge to the core. Non-None ONLY while a
        # session is up: created at the top of `_run_session`, nulled in
        # `_on_session_ended`. While it is None, `_emit_text` /
        # `_emit_audio` drop at the source. An earlier draft left the old
        # queue in place across an outage: the mic thread kept running the
        # wake → capture path (the canned-clip branch only arms after
        # `wifi.degraded_after_disconnect_sec`), every frame landed in a
        # queue nothing drained, and the next session replaced it wholesale
        # — up to `max_record_seconds` of PCM per wake, held for the whole
        # outage and then lost silently.
        self.send_q: asyncio.Queue[tuple[str, Any]] | None = None
        # Counter + last-log timestamp for the rate-limited "capture dropped,
        # core unreachable" warning — same shape as the raw_q overflow
        # warning above, for the same reason: `_emit_audio` runs at frame
        # rate during a capture. Both reset when a session comes up, so the
        # first drop of each outage logs at once.
        self._offline_drops = 0
        self._offline_drop_last_log = 0.0

        self.shutdown_event = threading.Event()
        # Set when a startup step fails unrecoverably. main() turns this into
        # a non-zero exit so Restart=on-failure actually retries; a clean
        # exit here is how a satellite silently ceases to exist.
        self.fatal_error: str | None = None
        self.response_done = threading.Event()
        self.playback_active = threading.Event()
        self.stop_playback = threading.Event()
        # Set by the receiver when a `response_end` frame carries
        # `expect_followup=true`. The mic-thread inner loop checks this
        # and, if set, captures the next utterance without going back
        # to the wake-word listen — so a "did I get that right?"
        # question doesn't force the user to say "Hey Jarvis" again.
        self.expect_followup = threading.Event()
        # Two-way drop-in (Feature 4) — open-mic mode. Set by the receiver
        # on a `dropin_start` frame; the mic thread observes it and switches
        # from the wake→capture→response cycle to a continuous open-mic relay
        # loop (`_dropin_loop`), streaming every frame to the peer while still
        # running openWakeWord so "hey jarvis, hang up" ends the call.
        # `_dropin_rate` is the inbound relay PCM rate (16 kHz) the playback
        # thread must use so peer audio isn't chipmunked (it is NOT the last
        # response_start TTS rate). UNTESTED on the dev host — Pi-only.
        self.dropin_active = threading.Event()
        self._dropin_rate = 16_000
        # A `dropin_start` with `await_ready` that came while a reply was
        # still playing ("Dropping in on the kitchen."): its number, until
        # the reply has played out and the call opens (`_open_dropin`), or a
        # dropin_end / disconnect drops it. None when no call is waiting.
        self._dropin_pending: int | None = None
        self._dropin_seq = 0
        # Wake-word training (Feature #5) — clip-recording mode. Like
        # `dropin_active`, this is a mic-thread STATE (set by the receiver
        # thread on a `start_wake_recording` frame, observed by the mic
        # thread), NOT a second raw_q consumer: a single mic thread owns the
        # queue, so two consumers would each steal half the frames. While set
        # it SUSPENDS the normal wake loop and runs `_wake_recording_loop`,
        # which captures N short positive clips and streams them to the
        # server (each as utterance_start(trigger='wake_clip') → PCM →
        # utterance_end). The server writes a WAV per clip instead of routing.
        # `_wake_rec_params` carries {slug, clip_seconds, target_count} from
        # the start frame. UNTESTED on the dev host — Pi-only (no PortAudio).
        self.wake_recording = threading.Event()
        self._wake_rec_params: dict[str, Any] | None = None
        # Conversational chat mode (Feature #8) — Letta-backed open mic. Like
        # `dropin_active` and `wake_recording`, this is a mic-thread STATE: the
        # receiver thread sets it on a `chat_start` frame and clears it on
        # `chat_end`, the mic thread observes it in its outer loop. While set it
        # SUSPENDS the wake loop and runs `_chat_loop`, which runs one normal
        # STT→Letta→TTS turn at a time WITHOUT the wake-word gate (the user can
        # just keep talking). It is NOT a peer relay like drop-in — chat audio
        # follows the ordinary capture+respond path, only minus the wake word.
        # The server clears chat mode and sends `chat_end` on an exit phrase
        # ("that's all", "stop", "never mind"), which breaks this loop. Gated
        # server-side on settings.chat_mode_enabled AND on this board having AEC
        # (supports_full_duplex) — `_enter_chat` refuses on a half-duplex board
        # exactly as `_enter_dropin` does, since an open mic over a speaker that
        # leaks back into the capture would loop on its own TTS. UNTESTED on the
        # dev host — Pi-only (no PortAudio).
        self.chat_active = threading.Event()
        # Effective wake word — the openWakeWord prediction-dict key. Seeded
        # from the sidecar/config here so any early read is safe, then
        # re-resolved authoritatively in `_load_wake_model` (which loads the
        # matching model). Every `pred.get(...)` site reads this, not the raw
        # cfg value, so a dashboard-pushed slug override is honored.
        self._wake_word = _effective_wake_word(cfg)
        # Effective detection threshold (per-word sidecar override else config).
        # Cached like _wake_word; refreshed in _load_wake_model. Every
        # pred.get(...) compares against this, not the raw cfg value.
        self._wake_threshold = _effective_wake_threshold(cfg)
        # The room's extra wake words (1.4.0) and each one's threshold: more
        # openWakeWord prediction keys beside `_wake_word`. Set by
        # `_load_wake_model`; none until then.
        self._wake_thresholds: dict[str, float] = {}
        # Self-upgrade (Feature 10) rollback latch. Set True by the `ready`
        # frame handler once the freshly-upgraded code connects successfully;
        # the post-restart watchdog reads it to decide whether the upgrade
        # took (leave it) or wedged (restore the tarball + bounce).
        self._upgrade_confirmed = False
        # Cap the inbound relay backlog during a call (~0.3 s at 30 ms/frame)
        # so playback latency can't grow unbounded if the consumer falls
        # behind — drop oldest to stay live.
        self._DROPIN_MAX_PLAYBACK_FRAMES = max(4, int(0.3 * 1000 / FRAME_MS))
        # Set when the receiver enqueues at least one audio frame for
        # the current response (cleared on `response_start`). Lets the
        # `response_end` handler distinguish "we have audio still
        # draining out the speakers, defer LED + response_done until
        # the playback thread's close_stream signals drain" from
        # "empty response, drain is instantaneous, release immediately."
        self._response_audio_received = threading.Event()
        # How many `response_start`s this client has seen. The flags above
        # keep the previous reply's state until the next one starts, so a
        # capture notes this count to tell its own reply from the last one
        # (`_reply_may_be_playing`).
        self._response_starts = 0
        # How many times a barge-in has cut a reply here: a `pi_action`
        # waiting for its reply to drain is dropped when the count moved
        # (`_deferred_pi_action`, TURN-18).
        self._barge_count = 0
        # The count above when the current capture began (`_begin_utterance`)
        # and whether that capture's utterance_end is still to go
        # (`_turn_capturing`). A `response_end` that arrives while it is,
        # with no `response_start` since, ends something from before this
        # turn — an announcement still draining when the wake word came, or
        # the one or the reply the new capture cut off (the core sends that
        # one's interrupted end AFTER the utterance_start) — and must not
        # release this turn's wait for its own reply.
        self._turn_mark = 0
        self._turn_capturing = False
        # Pre-buffer state. While `_prebuffer_active` is True, the
        # receiver accumulates binary audio frames in `_prebuffer_buffer`
        # instead of pushing them to playback_q — gives the playback
        # thread N seconds of audio cushion before it opens the
        # PortAudio stream, so bursty WS delivery (slow Pi WiFi, busy
        # event loop on the server, anything that makes chunks
        # arrive in fits and starts) doesn't underrun the small default
        # ALSA buffer mid-word.
        self._prebuffer_active = False
        self._prebuffer_buffer: list[bytes] = []
        self._prebuffer_target_bytes = 0
        self._prebuffer_accumulated = 0
        # When `response_end` arrives but audio is still draining, the
        # receiver stashes the post-response LED state here ("listening"
        # for follow-ups, "idle" otherwise) and the playback thread's
        # close_stream applies it after `out_stream.stop()` returns —
        # i.e., when PortAudio has actually clocked the last samples out
        # of the speaker. Without this, the green "speaking" LED ends
        # the moment the server finishes streaming bytes, which
        # is several hundred ms before the user hears the last syllable.
        self._post_playback_state: str | None = None

        # Set during run(). `_async_shutdown` mirrors `shutdown_event` on the
        # asyncio side so the signal handler can interrupt awaits (websocket
        # recv, reconnect sleep) without waiting on a network round-trip.
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ws: websockets.WebSocketClientProtocol | None = None
        self._async_shutdown: asyncio.Event | None = None

        # Set on response_start so the playback thread knows the rate.
        self.audio_sample_rate: int = 16_000

        # Carries voiced frames captured by the barge-in monitor so the
        # next utterance starts with the user's first syllables, not silence.
        self._barge_prefix: list[bytes] = []

        self._input_stream: sd.RawInputStream | None = None
        self._mic_thread: threading.Thread | None = None
        self._playback_thread: threading.Thread | None = None

        # Approval gates the microphone. Both halves of the voice-input
        # stack — the capture stream and the mic thread, which is also the
        # only place the wake model is ever loaded — start together in
        # `_start_voice_input`, once, either at boot on an already-approved
        # device or on the `ready` frame that accepts a session. The lock
        # and the flag are what make "once" true: `ready` arrives on every
        # reconnect, and a flapping link delivers them faster than a mic
        # opens.
        self._voice_input_lock = threading.Lock()
        self._voice_input_started = False
        # Latched when the core parks this device and the refusal CANNOT be
        # written down. "Reset pairing" has to reach the microphone, and on
        # a device whose config dir refuses writes it cannot reach it
        # through the record — the record still says whatever it said
        # before, so the next boot would come up listening. So it reaches
        # it here instead: capture stops now and nothing reopens it for the
        # rest of this process. See the `awaiting_approval` branch.
        self._voice_gate_closed = False
        # Set by `_note_session_accepted` when its own call is the one that
        # opened the voice stack, and cleared by the mic thread when it
        # repaints the ring. It is what keeps the mic thread's `resync()`
        # to the ONE transition it exists for — "the person just clicked
        # Approve, don't say idle until the wake word is armed". On the
        # BOOT path nothing sets it, so the mic thread never repaints, and
        # a ring already showing `no-server`, `no-microphone` or
        # `startup-failed` — colours written straight to the hardware,
        # which the controller's cached state knows nothing about — is
        # left exactly where it was. Repainting those from the cache is
        # how an approved satellite booting into a dead core ended up
        # looking idle for the whole outage.
        self._ring_handoff_pending = False
        # Set by the mic thread once the wake model is loaded, the mic is
        # calibrated and the wake loop is about to run — i.e. the first
        # moment the device can actually answer. The LED ring waits on
        # this before it comes off the awaiting-approval colour: the wake
        # model is ~10-15 s of ONNX on a Pi Zero 2 W, and it now loads
        # AFTER approval rather than at boot, so a ring that went idle on
        # the `ready` frame would tell the person who just clicked Approve
        # to try the wake word a quarter of a minute before it works.
        # That is the same false affordance F-V013 is about, pointing the
        # other way.
        self._wake_armed = threading.Event()

        # Set whenever the playback thread is NOT holding the output device.
        # Cleared when it opens a stream; re-set when it closes one. The
        # music deferral (_start_music_when_idle) waits on this so mpg123
        # doesn't race PortAudio's internal buffer drain — `out_stream.stop()`
        # blocks until queued audio finishes clocking out, which can be
        # several seconds AFTER playback_q.empty() is true.
        self._playback_idle = threading.Event()
        self._playback_idle.set()  # initially no stream → device is free

        # mpg123 subprocess for music streaming. Spawned on `music_start` text
        # frames from the server, killed on `music_stop`, when the wake
        # word fires (so the mic captures clean audio for the next command),
        # and when TTS playback starts (so TTS isn't competing with music
        # through ALSA — Pi OS Lite has no software mixer).
        self._music_proc: subprocess.Popen | None = None
        self._music_lock = threading.Lock()
        self._music_url: str | None = None

        # The player (mpg123 for a greeting, aplay for the chime) of the wake
        # acknowledgement. The mic thread waits on it before listening (see
        # `_acknowledge_wake`); it is held here so `_stop_ack` can cut it
        # short from another thread — a drop-in, chat or wake recording
        # that starts, or shutdown.
        self._ack_proc: subprocess.Popen | None = None
        self._ack_lock = threading.Lock()
        # Whether a wake greeting played for the in-flight turn, and which
        # clip (its file name, greet_<hash>.mp3). Sent on utterance_end and
        # speech_pause with `ack_before_capture`, which tells the server the
        # greeting finished before the capture opened. Set when a greeting
        # plays, reset when reported (and at the start of each wake).
        self._greeting_played_this_turn = False
        self._greeting_clip_name: str | None = None
        # Whether an acknowledgement (greeting or chime) played before the
        # in-flight capture, with everything the mic heard under it dropped.
        self._ack_before_capture = False
        # Talking through the wake word (see _TALK_WINDOW_FRAMES): the frames
        # heard after the wake word that open the capture instead of being
        # dropped, and the utterance_end counts about the acknowledgement
        # (`ack_voiced_frames`, `ack_skipped_talking`). Both taken by the
        # capture that follows, reset at each wake.
        self._wake_prefix: list[bytes] = []
        self._ack_report: dict[str, Any] = {}

        # The core's early commit: set by an `end_capture` for the capture
        # in progress, checked by `_stream_capture` before every frame, and
        # cleared when each capture starts. See `_capture_utt`.
        self._end_capture = threading.Event()
        self._capture_lock = threading.Lock()
        # One turn per wake word (1.5.0, satellite/wake_claim.py): the
        # claims this device sends, shared by the mic thread and the
        # receiver.
        self._claims = wake_claim.ClaimBook()

        # State-indicator LEDs. Backend depends on the device profile:
        # APA102 over SPI on the ReSpeaker HAT, or the WS2812 ring driven
        # via xvf_host on the XVF3800. The controller owns its own worker
        # thread so hardware writes don't compete with the audio threads;
        # set_state() calls are non-blocking — they just signal the worker.
        self._leds = LEDController(LEDConfig(
            enabled=cfg.leds_enabled,
            num_leds=cfg.leds_num,
            brightness=cfg.leds_brightness,
            backend=cfg.device.led_backend,
            xvf_host_path=cfg.leds_xvf_host_path,
        ))
        # The "can't reach the house" light is drawn by this synced code, so
        # a change of its colour reaches rooms already set up.
        global _paint_no_server
        _paint_no_server = self._leds.paint_no_server

        # Support sessions (1.5.0, satellite/support_shell.py): an admin's
        # shell as this account, declared only by a Pi on a prepared card
        # whose account can't use sudo. Decided once, at start. Every open,
        # input and allow frame must carry the server's signature for this
        # satellite id and this connection.
        self._support = support_shell.SupportShell(
            declared=support_shell.should_declare(is_pc=pc_engine.is_pc(cfg)),
            emit=self._emit_text,
            on_open=self._support_opened,
            on_end=self._support_ended,
            busy=self._support_busy,
            satellite_id=lambda: self.cfg.room_id,
        )

        # WiFi self-heal state. The watcher thread polls
        # `iw dev wlan0 link` every `wifi_poll_interval_sec` and, ONLY
        # while the WS is down and the core does not answer a TCP
        # connect, runs the reassociate. `_network_degraded` arms when
        # either the reassociate fails to restore the path OR the WS has
        # been gone past `wifi_degraded_after_disconnect_sec` — the next
        # wake word plays a canned local MP3 instead of trying to stream.
        # Cleared as soon as the WS is up again. The rx rate is reported,
        # never acted on: see `_wifi_watcher_thread_run` for why.
        self._network_degraded = threading.Event()
        self._ws_disconnected_since: float | None = None
        self._wifi_thread: threading.Thread | None = None

        # Health monitor state (see the "Health monitor" section). The
        # sampler and the sidecar are built in `run()` when [health] is on;
        # the counters below are class defaults so a Satellite built
        # field-by-field (the tests) has them too.
        self._health_thread: threading.Thread | None = None

        # Video-satellite display state (sat_type == "video" only). The
        # kiosk browser runs in its OWN systemd unit (domovoi-kiosk.service)
        # — this client only tracks panel power (as last driven by
        # set_display), watches kiosk liveness, and reports both via
        # display_status frames.
        self._display_on = True
        self._kiosk_alive: bool | None = None
        self._kiosk_thread: threading.Thread | None = None

        # A spare computer's half (satellite/pc_engine.py): mute, the
        # connection state the tray shows, "ask me" approvals, the control
        # channel. Inert on a Pi.
        self._pc_init()

    # ── Mic ingestion ─────────────────────────────────────────────────

    def _start_voice_input(self, *, fatal: bool) -> bool:
        """Open the microphone and start the mic thread — at most once.

        The approval gate's one door. A satellite waiting for a human to
        approve it on the dashboard used to run the whole voice stack
        anyway: the wake word fired, the greeting played, an utterance was
        captured and streamed into a socket the core had already closed.
        Nothing was transmitted, but the device recorded a room while
        nobody had approved it — a false affordance, and the wrong answer
        to "is this thing on yet?".

        So neither half starts until a session has been accepted. The mic
        thread is the only place `_load_wake_model` runs, so gating it also
        means an unapproved device never loads the model.

        `fatal` says what a microphone that will not open means. At boot it
        means what it always did — raise, and let the process die so
        `Restart=on-failure` brings it back. On the `ready` frame we are on
        the event loop inside the receiver task, where a raise would be
        swallowed and the client would reconnect forever with no mic, so
        the same outcome is arranged the way the wake-model failure
        arranges it: set `fatal_error`, ask for shutdown, exit non-zero.

        Returns True only when this call is the one that started it.
        """
        if not self.cfg.mic_enabled:
            return False
        with self._voice_input_lock:
            if self._voice_input_started or self._voice_gate_closed:
                return False
            try:
                # Muted from this device (a spare computer, kept across
                # restarts): the mic thread starts, the stream does not;
                # unmute opens it.
                if not getattr(self, "_muted", False):
                    self._start_mic()
                # Under the SAME guard as the stream, and the flag is set
                # only once both are up. A half-start is the shape that
                # hurts: `Thread.start()` raises "can't start new thread"
                # under memory or thread pressure, which is an ordinary
                # Tuesday on a Pi Zero 2 W. Latching the flag before the
                # thread — as this did — leaves PortAudio filling `raw_q`
                # with nobody draining it, no wake word, no `fatal_error`
                # for systemd to act on, and every later `ready` told the
                # microphone is already up. Rolling back instead makes it
                # retryable, and the lock still makes a second opener
                # impossible: a concurrent caller is blocked right here,
                # not reading the flag.
                thread = threading.Thread(
                    target=self._mic_thread_run, daemon=True, name="mic"
                )
                thread.start()
            except Exception as e:
                # `_start_mic` has already logged what it could not open and
                # written "no-microphone" to the ring; don't say it twice.
                # Close anything that did open, so a retry starts clean.
                self._stop_mic()
                self._mic_thread = None
                self._voice_input_started = False
                if fatal:
                    raise
                self.fatal_error = f"microphone: {e}"
                self.shutdown_event.set()
                self._request_async_shutdown()
                return False
            self._mic_thread = thread
            self._voice_input_started = True
            return True

    def _start_voice_input_at_boot(self) -> None:
        """:meth:`_start_voice_input` at boot, for a device approved before.
        A microphone that won't open here stops the client before it
        connects, so a set_config that named a device this Pi doesn't have
        (or turned the microphone on in a room without one) was for good:
        no frame could reach it to undo that (security review round 7). A
        Pi tries again with the last good copy's ``audio.input_device`` and
        ``mic.enabled``, then with their defaults, says so, and raises the
        first failure only when none opens."""
        try:
            self._start_voice_input(fatal=True)
            return
        except Exception as first:
            if pc_engine.is_pc(self.cfg):
                raise
            path = _LAST_GOOD_ARMED.get("path", CONFIG_PATH)
            for what, repl, alt in _mic_fallbacks(path):
                log.error("the microphone would not open with config.toml's settings (%s); "
                          "trying %s (%s)", first, what, _describe_repair(repl))
                self.cfg.input_device = alt.input_device
                self.cfg.mic_enabled = alt.mic_enabled
                if not self.cfg.mic_enabled:
                    log.error("running with the microphone off, as %s has it", what)
                    _add_to_last_good(repl)
                    return
                try:
                    self._start_voice_input(fatal=True)
                except Exception as e:  # noqa: BLE001 - the next one, or the first error
                    log.error("the microphone would not open with %s either: %s", what, e)
                    continue
                _add_to_last_good(repl)
                return
            raise first

    def _close_voice_gate(self) -> None:
        """Take the microphone away now, and keep it away until the core
        itself says otherwise.

        The escape hatch for the one case the record cannot cover: the core
        has parked this device and `_write_approval_record` could not land
        the refusal, so a restart would bring it back up listening from a
        record nothing could correct. The gate is a boot-time gate
        everywhere else — tearing capture down underneath a running wake
        loop is a hazard of its own, and while the record CAN be written a
        restart settles it properly — but "reset pairing does not reach the
        microphone" is not an answer, so here it reaches it directly.

        Stopping the capture stream starves the mic thread rather than
        killing it: every consumer reads `raw_q.get(timeout=0.1)` and
        `continue`s on `queue.Empty`, so the thread idles instead of
        wedging, and no wake word can fire because no frame arrives. The
        latch is what stops the stream being reopened by anything short of
        the core changing its mind.

        NOT for the life of the process, which is what this used to mean
        and what the log line used to say. Nothing cleared the latch, so an
        admin who reset a room's pairing and then approved it again got a
        satellite that was online, approved, and permanently deaf, with a
        `fatal_error` of None and a `shutdown_event` nothing had set, so
        systemd never intervened either. The frame that reopens it is
        `ready` — which IS the core accepting this device, i.e. the
        approval itself — through :meth:`_reopen_voice_gate`. That is the
        same reasoning the sibling branch at the call site already used for
        NOT latching there; it applies here too, and this is the branch
        that ships.
        """
        with self._voice_input_lock:
            if self._voice_gate_closed:
                return
            self._voice_gate_closed = True
            self._stop_mic()
        log.error(
            "the core is not approving this device and the refusal could "
            "not be written to %s, so a restart alone would bring it back "
            "up listening. Capture has been stopped instead: this satellite "
            "will not answer its wake word until a core accepts a session "
            "from it again, which reopens it without a restart. Give it a "
            "writable config dir to make the refusal survive a reboot on "
            "its own.",
            APPROVED_MARKER,
        )

    def _reopen_voice_gate(self) -> None:
        """Give the microphone back, because the core has just said yes.

        The undo half of :meth:`_close_voice_gate`, and the reason that one
        is allowed to be blunt. A `ready` frame is the core accepting this
        device — there is no other frame it could be — so obeying the
        refusal that closed the gate and then ignoring the acceptance that
        followed would be obeying half of what the core said.

        The capture STREAM is what comes back, not the mic thread.
        `_close_voice_gate` left that thread alive on purpose, starved on an
        empty `raw_q` rather than killed mid-wake-loop, and
        `_voice_input_started` still says so. Starting a second one would
        put two wake loops on one queue, each seeing half the audio. So the
        gate is unlatched and the stream is reopened under the same lock
        `_start_voice_input` takes, and `_start_voice_input` then declines
        exactly as it does on any other reconnect.

        A microphone that will not reopen is handled the way the `ready`
        frame handles one that will not open at all: this runs inside the
        receiver task, where a raise would be swallowed, so it sets
        `fatal_error` and asks for shutdown instead and lets
        `Restart=on-failure` have it.
        """
        with self._voice_input_lock:
            if not self._voice_gate_closed:
                return
            self._voice_gate_closed = False
            if (self._voice_input_started and self._input_stream is None
                    and not getattr(self, "_muted", False)):
                try:
                    self._start_mic()
                except Exception as e:
                    # `_start_mic` has already logged it and painted the
                    # ring; roll back to the state a retry can use.
                    self._stop_mic()
                    self._mic_thread = None
                    self._voice_input_started = False
                    self.fatal_error = f"microphone: {e}"
                    self.shutdown_event.set()
                    self._request_async_shutdown()
                    return
        log.warning(
            "a core has accepted this device again, so the microphone is "
            "open again — but the refusal that closed it could not be "
            "written to %s and the acceptance may not have been written "
            "either, so what happens at the next boot is decided by "
            "whatever is still on that disk, not by what just happened on "
            "the wire.",
            APPROVED_MARKER,
        )

    def _request_async_shutdown(self) -> None:
        """Poke the asyncio side so `run`'s loop stops waiting on the network."""
        if self.loop is None or self._async_shutdown is None:
            return
        try:
            self.loop.call_soon_threadsafe(self._async_shutdown.set)
        except RuntimeError:
            pass  # loop already closed; the threading event is enough

    def _start_mic(self) -> None:
        # Capture format depends on the device profile. The HAT codec gives
        # int16; we ask sounddevice for 1 channel and PortAudio downmixes
        # its stereo. The XVF3800 USB firmware is int32, 2-channel
        # (ch0 = Conference, ch1 = ASR beam) — we capture both and SLICE
        # the ASR channel (downmixing it with Conference would corrupt the
        # beamformed stream), then arithmetic-shift the left-justified
        # 32-bit samples down to int16. Either way the rest of the pipeline
        # (raw_q, _frame_dbfs, webrtcvad, openWakeWord) sees 16 kHz mono
        # int16 exactly as before. Buffer size = exactly one VAD frame for
        # predictable timing.
        dev = self.cfg.device
        select = dev.capture_select_channel
        channels = dev.capture_channels
        _log_capture_environment(self.cfg.input_device)
        if select is not None:
            log.info(
                "mic capture: %s %dch, selecting channel %d (ASR beam) → mono int16",
                dev.capture_dtype, channels, select,
            )

        corrector = CaptureRateCorrector(SAMPLE_RATE, FRAME_SAMPLES)
        self._capture_corrector = corrector
        # Describe a handful of raw blocks once the corrector has decided,
        # spaced out so at least one lands on speech rather than silence.
        probe_state = {"left": 6, "skip": 0}

        def _enqueue(data: bytes) -> None:
            try:
                self.raw_q.put_nowait(data)
            except queue.Full:
                # Consumer (wake-word predict) fell behind realtime.
                # Drop the OLDEST frame to make room for the newest —
                # we'd rather lose two-second-old audio than buffer
                # more lag. See raw_q init for the full rationale.
                try:
                    self.raw_q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self.raw_q.put_nowait(data)
                except queue.Full:
                    pass  # double-failure; next callback will succeed
                self._raw_q_drops += 1
                now = time.monotonic()
                if now - self._raw_q_last_drop_log > 30.0:
                    elapsed = now - self._raw_q_last_drop_log
                    log.warning(
                        "mic queue overflowing: %d of %d callbacks dropped "
                        "in the last %.0fs (%.0f callbacks/s; %d queued; "
                        "capture ratio %.1fx). Wake-word predict is falling "
                        "behind realtime — likely thermal throttling, swap, "
                        "or another CPU hog. Wake-word will still fire on "
                        "recent audio (queue is bounded) but you may see "
                        "missed detections.",
                        self._raw_q_drops, self._raw_q_callbacks,
                        elapsed if elapsed < 1e6 else 0.0,
                        self._raw_q_callbacks / elapsed if 0 < elapsed < 1e6 else 0.0,
                        self.raw_q.qsize(), corrector.ratio,
                    )
                    self._raw_q_drops = 0
                    self._raw_q_callbacks = 0
                    self._raw_q_last_drop_log = now

        def cb(indata, frames, time_info, status) -> None:  # noqa: ANN001
            # Counted unconditionally, so the overflow warning can report
            # the callback rate it was measured against. Seen on hardware:
            # ~6500 "frames dropped in 30s" from a stream whose 30 ms
            # blocks can only fire ~1000 times in 30 s. Either the stream
            # really is firing 6x faster than PortAudio negotiated, or the
            # count means something other than it says - and only a number
            # from inside this callback can tell those apart.
            self._raw_q_callbacks += 1
            # Never reset: the health monitor reads its delta to know the
            # stream is still delivering (self-check 1).
            self._mic_frames_total += 1
            if status:
                log.debug("mic status: %s", status)
            if corrector.measured and probe_state["left"] > 0:
                probe_state["skip"] += 1
                if probe_state["skip"] % 200 == 1:      # ~every 0.8s at 8x, 6s at 1x
                    probe_state["left"] -= 1
                    log.info(
                        "capture block %d/6: %s",
                        6 - probe_state["left"],
                        _describe_capture_block(bytes(indata), channels, select),
                    )
            if select is None:
                data = bytes(indata)
            else:
                data = devices.select_channel_int16(indata, dev.capture_dtype, channels, select)
            # Speaker calibration listens on this stream (a no-op unless a
            # calibration step armed its window): the block as captured,
            # with its capture time, before the rate corrector touches it.
            rp = self._room_player
            if rp is not None:
                rp.calibrator.on_mic(data, time_info, len(data) // 2, SAMPLE_RATE)
            # Everything the consumer sees goes through the corrector, which
            # is a pass-through on a healthy stream and the only thing that
            # makes an 8x-fast one usable.
            for frame in corrector.feed(data):
                _enqueue(frame)

        try:
            self._input_stream = debug_audio.input_stream(
                sd,
                samplerate=SAMPLE_RATE,
                channels=channels,
                dtype=dev.capture_dtype,
                blocksize=FRAME_SAMPLES,
                callback=cb,
                device=self.cfg.input_device,
            )
            # Anchor the overflow window to the stream's start, so the first
            # warning measures a real interval rather than time since boot.
            self._raw_q_last_drop_log = time.monotonic()
            self._raw_q_callbacks = 0
            self._input_stream.start()
        except sd.PortAudioError as e:
            # PortAudio renders an unplugged microphone as "Error querying
            # device -1", where -1 is "the system default input" and the real
            # answer is almost always that nothing is plugged into the USB
            # port. This log line is the only place most people can find
            # that out, and it has to earn that.
            which = (
                "the system default input"
                if self.cfg.input_device is None
                else f"input_device={self.cfg.input_device!r}"
            )
            # Two call sites now, and the ring is the honest channel for
            # both. At boot (an already-approved device) this runs before
            # the client connects, so a mic-less unit never reaches the
            # core at all. On the `ready` frame (the approval gate's
            # opener) there IS a live socket — but the process is about to
            # set `fatal_error` and exit for systemd to restart, which
            # would take any dashboard report down with it before anyone
            # read it, and the restart lands in the same failure. Telling
            # the core first, and only then dying, would put a mic-less
            # unit on the dashboard instead of only on the ring; it is
            # worth doing and it is not this hotfix.
            _setup_status("no-microphone")
            _note_problem(self, "no_microphone")
            log.error(
                "could not open the microphone (%s): %s. Check the mic array "
                "is plugged in and powered — `%s -m satellite.client "
                "--list-devices` lists what this Pi can actually see. Pin a "
                "specific one with [audio] input_device in %s, or set [mic] "
                "enabled = false for a satellite that has no microphone.",
                which, e, sys.executable, CONFIG_PATH,
            )
            raise

    def _stop_mic(self) -> None:
        if self._input_stream is not None:
            try:
                self._input_stream.stop()
                self._input_stream.close()
            except Exception:
                pass
            self._input_stream = None

    def _drain_mic(self, judge: Callable[[bytes], Any] | None = None) -> int:
        """Drop every mic frame queued so far; returns how many. ``judge``,
        when given, sees each dropped frame first (`_VoicedCounter`)."""
        dropped = 0
        try:
            while True:
                frame = self.raw_q.get_nowait()
                if judge is not None:
                    judge(frame)
                dropped += 1
        except queue.Empty:
            pass
        return dropped

    # ── Sender bridge (thread → asyncio) ──────────────────────────────

    # Both emitters return True when the frame was handed to a live session's
    # queue and False when it was dropped because no session is up. Callers
    # that go on to wait for the core's reply (`_stream_capture`) use that to
    # skip a wait nothing will satisfy. The queue is read into a local first:
    # `_on_session_ended` nulls it from the loop thread while these run on
    # the mic / wifi threads, so the None check and the use must see the
    # same object. A frame that slips into the outgoing session's queue in
    # that window is harmless — the queue is unreferenced once nulled.

    def _emit_text(self, payload: dict[str, Any]) -> bool:
        loop, q = self.loop, self.send_q
        if loop is None or q is None:
            # Status frames (wifi / volume / voice / config / display) are
            # dropped silently: `_run_session` re-emits every one of them on
            # reconnect, so nothing is lost and nothing is worth a log line.
            return False
        loop.call_soon_threadsafe(q.put_nowait, ("text", json.dumps(payload)))
        return True

    def _begin_utterance(self, trigger: str) -> bool:
        """Open a capture on the core: `utterance_start` with this
        connection's next capture number (`utt`), which the capture's
        hints and its `utterance_end` repeat. An older core reads only the
        trigger.

        It also starts the capture's clock (`_capture_clock`) and says how
        far behind the room the capture begins: `backlog_ms`, the mic audio
        already queued and not yet read, and — after a wake word —
        `wake_ms`, the time from the wake word to now (the acknowledgement
        and anything else done before listening). Numbers only; a core
        that doesn't know them ignores them."""
        self._utt_seq += 1
        self._utt_started = time.monotonic()
        # A new capture supersedes whatever reply was open (the server
        # cancels it): it is no longer watched.
        self._reply_open = self._reply_given_up = False
        # Whatever was playing before this capture is not its reply: mark
        # where this turn's replies start (see `_turn_mark`), then drop a
        # release still deferred until that audio drains (close_stream) — in
        # that order, so a response_end the receiver handles meanwhile is
        # either seen as stale or has its deferred release dropped here.
        self._turn_mark = getattr(self, "_response_starts", 0)
        self._turn_capturing = trigger != "wake_clip"
        self._post_playback_state = None
        # A new capture: no reply awaited yet, none heard (the deadline arms
        # when this capture's closing frame goes out).
        self._reply_wait_since = None
        self._reply_heard = False
        self._reply_dropped = False
        self._reply_activity_at = None
        self._turn_progress_at = self._utt_started
        msg: dict[str, Any] = {
            "type": "utterance_start", "trigger": trigger, "utt": self._utt_seq,
            "backlog_ms": self._mic_backlog_ms(),
        }
        # Taken once: a wake time is about the capture right after it, never
        # a later one.
        woke, self._woke_at = self._woke_at, None
        score, self._wake_score = self._wake_score, None
        fired, self._wake_fired = self._wake_fired, None
        # The claim this device owns the turn by (1.5.0, `_claim_wake`):
        # the core ties this capture to it. Taken once, like the wake time.
        claim, self._owner_claim = getattr(self, "_owner_claim", None), None
        self._capture_claim = claim if trigger in ("wake_word", "barge_in") else None
        if self._capture_claim is not None:
            msg["claim"] = claim
        if trigger == "wake_word" and woke is not None:
            msg["wake_ms"] = max(0, int(round((self._utt_started - woke) * 1000)))
            # Which of the room's words fired (1.4.0), so the room's history
            # says what woke it. An older core ignores the field.
            if fired:
                msg["wake_word"] = fired
            # The wake's peak score (satellite/wake_gate.py), kept with the
            # turn on the core. An older core ignores the field.
            if score is not None:
                msg["wake_score"] = round(float(score), 3)
        # After a wake word the count is the wake's: a mute (and unmute)
        # during the greeting cancels this capture too.
        count = None
        if trigger == "wake_word":
            count, self._woke_mute_count = getattr(self, "_woke_mute_count", None), None
        self._utt_mute_count = getattr(self, "_mute_count", 0) if count is None else count
        # A wake while a call is waiting for the reply to finish is said
        # knowing of it ("hang up"): the call opening doesn't cancel it. The
        # call's own loop sets this for its commands.
        self._utt_in_call = getattr(self, "_dropin_pending", None) is not None
        # A wake-word training clip is recorded by its own loop.
        self._utt_start_sent = trigger == "wake_clip" or not getattr(self, "_muted", False)
        if not self._utt_start_sent:
            return False
        return self._emit_text(msg)

    def _mic_backlog_ms(self) -> int:
        """Mic audio captured and not yet read, in ms: how far behind the
        room this thread is right now. 0 when it can't be told."""
        try:
            return max(0, int(self.raw_q.qsize())) * FRAME_MS
        except Exception:
            return 0

    def _capture_clock(self, started: float | None) -> dict[str, int]:
        """What a capture's `speech_pause` / `speech_resume` /
        `utterance_end` say about when they were sent, for the core's
        timing record (it can't see this side's clock): `sat_ms`, the time
        since the capture's `utterance_start` on this satellite's monotonic
        clock, and `backlog_ms` (see `_mic_backlog_ms`). A message sent
        late because this side fell behind shows a backlog; one delayed on
        the way shows a `sat_ms` smaller than the core's own gap."""
        clock = {"backlog_ms": self._mic_backlog_ms()}
        if started is not None:
            clock["sat_ms"] = max(0, int(round((time.monotonic() - started) * 1000)))
        return clock

    def _speech_pause_frames(self) -> int:
        """Silent frames after speech that make a `speech_pause`:
        `[listen] speech_pause_ms` in frames, SPEECH_PAUSE_FRAMES when the
        config doesn't say."""
        ms = getattr(self.cfg, "speech_pause_ms", None)
        if isinstance(ms, bool) or not isinstance(ms, (int, float)):
            return SPEECH_PAUSE_FRAMES
        return min(
            SPEECH_PAUSE_FRAMES_MAX,
            max(SPEECH_PAUSE_FRAMES_MIN, int(round(ms / FRAME_MS))),
        )

    def _emit_audio(self, frame: bytes) -> bool:
        if getattr(self, "_muted", False):
            return False  # muted from this device: no frame leaves it
        loop, q = self.loop, self.send_q
        if loop is None or q is None:
            self._note_offline_drop()
            return False
        loop.call_soon_threadsafe(q.put_nowait, ("bytes", frame))
        return True

    def _note_offline_drop(self) -> None:
        """Count an audio frame dropped for want of a session; warn, rate-limited.

        Runs at frame rate from the mic thread during a capture, so the
        warning is held to one per 30 s the way the raw_q overflow warning
        is. The count is the running total for this outage (reset when a
        session comes up), so the latest line always carries the size of
        what the user said into the void.
        """
        self._offline_drops += 1
        now = time.monotonic()
        if now - self._offline_drop_last_log > 30.0:
            log.warning(
                "core unreachable: dropping captured audio at the source "
                "(%d frames so far this outage). The utterance is lost, not "
                "queued — it will not be delivered on reconnect.",
                self._offline_drops,
            )
            self._offline_drop_last_log = now

    def _support_busy(self) -> str | None:
        """Why a support session can't open now, or None."""
        if self.dropin_active.is_set():
            return "the room is in a drop-in call"
        if self.wake_recording.is_set():
            return "the room is recording wake-word clips"
        return None

    def _screen_support_leds(self, changes: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """A device that offers support sessions keeps its light: a remote
        set_config can't turn it off or down to nothing
        (support_shell.screen_led_changes)."""
        support = getattr(self, "_support", None)
        return support_shell.screen_led_changes(changes, bool(support and support.declared))

    def _support_opened(self) -> None:
        """A support session opened: the light, then the process is made
        non-dumpable (the shell runs as this account and must not attach to
        it) and the systemd watchdog is armed and fed from the event loop,
        so a client stopped or frozen from inside the shell is killed with
        its whole unit (satellite/support_shell.py)."""
        self._leds.set_support(True)
        support_shell.make_undumpable()
        support_shell.sd_notify(
            f"WATCHDOG_USEC={support_shell.WATCHDOG_SEC * 1_000_000}\nWATCHDOG=1")
        loop = getattr(self, "loop", None)
        if loop is not None and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(self._feed_support_watchdog(), loop)

    async def _feed_support_watchdog(self) -> None:
        """While a session is open, tell systemd the event loop is alive.
        After the session it stops: the restart that follows replaces the
        process, and if it doesn't come the watchdog restarts the unit."""
        while self._support.active:
            support_shell.sd_notify("WATCHDOG=1")
            await asyncio.sleep(support_shell.WATCHDOG_FEED_SEC)

    def _support_ended(self, reason: str, by_server: bool) -> None:
        """A support session ended: the light goes back, then the service
        restarts so nothing the shell started lives on (the unit's cgroup
        kill takes every child). It waits up to 15 s for the room's end
        line to be said first. If the restart can't be asked for, the
        process exits non-zero, so systemd restarts the unit and clears
        every process in it."""
        self._leds.set_support(False)

        def _restart() -> None:
            time.sleep(2.0)
            until = time.monotonic() + 15.0
            while time.monotonic() < until and (
                self.playback_active.is_set() or self._leds.state in ("speaking", "thinking")
            ):
                time.sleep(0.25)
            log.info("support session ended (%s): restarting the service", reason)
            if not self._restart_service():
                log.error("support session ended: the restart could not be asked for; "
                          "exiting so systemd restarts the unit")
                os._exit(1)

        threading.Thread(target=_restart, daemon=True, name="support-restart").start()

    async def _answer_diag(self, probe: Any) -> None:
        """Answer a `diag_request`: run the named probe on a worker thread
        and send its `diag_result` (capped and scrubbed in
        satellite/diagnostics.py). One probe at a time on this device."""
        lock = getattr(self, "_diag_lock", None)
        if lock is None:
            lock = self._diag_lock = asyncio.Lock()
        async with lock:
            token = _effective_pairing_token()
            ctx = diagnostics.Context(
                server_url=self.cfg.domovoi_url,
                log_tail=LOG_RING.tail,
                synced_sha=_read_synced_sha(),
                board=pc_engine.board_for(self.cfg) if pc_engine.is_pc(self.cfg) else "",
                audio_devices=sd.query_devices,
                started_at=_PROCESS_STARTED_WALL,
                known_secrets=tuple(v for v in (token,) if v),
                mic_dsp=getattr(self, "_mic_dsp", None),
                hash_salt=_pinned_fingerprint(self.cfg)[0] or "",
            )
            result = await asyncio.to_thread(diagnostics.run_probe, probe, ctx)
        self._emit_text({"type": "diag_result", **result})

    async def _send_logs(self, request_id: str, max_bytes: int | None) -> None:
        """Answer a `get_logs` frame: stream the log ring back in chunks.

        Always sends at least one frame and marks exactly one frame `final`,
        including for an empty buffer — the core resolves its pending request
        on `final`, so a silent path would leave the dashboard waiting on a
        timeout that tells the user nothing.
        """
        text = LOG_RING.tail(max_bytes)
        stats = LOG_RING.stats()
        sent_chunks = 0
        for seq, piece, final in log_buffer.chunk_text(text, LOG_CHUNK_CHARS):
            frame: dict[str, Any] = {
                "type": "logs_chunk",
                "request_id": request_id,
                "seq": seq,
                "data": piece,
                "final": final,
            }
            if final:
                # Rides the last frame so the dashboard can say "10.0 MB
                # buffered, 1.0 MB shown" without a second round trip.
                frame["stats"] = stats
            self._emit_text(frame)
            sent_chunks += 1
            if not final:
                # Yield between chunks so a multi-MB pull doesn't starve the
                # audio frames sharing this send queue.
                await asyncio.sleep(0)
        log.info(
            "get_logs: sent %d byte(s) of log text in %d chunk(s) (ring holds %d)",
            len(text.encode("utf-8", errors="replace")), sent_chunks, stats["bytes"],
        )

    # ── Music streaming ───────────────────────────────────────────────

    # Which request for music is the current one. Bumped by every
    # music_start that starts (or takes over) a stream, by every stop, and
    # when a stream is given up on — so a retry, a `music_ready` or a
    # failure report belonging to an older request can tell it is stale and
    # step aside. Read and written under `_music_lock`. Class defaults so a
    # Satellite built field-by-field (the tests) has them too.
    _music_gen: int = 0
    # Bumped ONLY by a stop (`_stop_music`: music_stop, a wake word, a
    # barge-in, a response, a drop-in, chat, shutdown) — never by a start.
    # A music_start snapshots it when its frame arrives; if it has moved by
    # the time the turn is over and the speaker is free, something stopped
    # the music while the start waited, and the start is dropped instead of
    # spawning mpg123 over the capture. `_music_gen` cannot do this job: a
    # newer start bumps it too, so two starts in a row would cancel each
    # other.
    _music_stop_gen: int = 0
    # `_music_stop_gen` as the core's last music_stop left it: a start
    # dropped by that stop was dropped because the core asked, and is not
    # reported back to it (`_report_dropped_start`).
    _music_core_stop_gen: int = 0
    # Bumped by every music_start frame the receiver hands on. A dropped
    # start is reported only while it is the newest one: a newer start has
    # taken over, and its own music_ready or report is what the core needs.
    _music_start_seq: int = 0
    # The run `_music_proc` belongs to (exit status, who reports its exit).
    _music_run: _MusicRun | None = None

    # A stream that refuses the connection is tried again for this long
    # after the first attempt, then given up on. Sized past the core's
    # music_ready fallback (5 s): an older core never opens a closed stream
    # before telling us to connect, but its fallback resume does open it,
    # and the next try then connects.
    MUSIC_RETRY_WINDOW_SEC = 8.0
    # Pause before each retry: the first quickly (the core may be opening
    # the stream right now), then backing off; the last entry repeats.
    MUSIC_RETRY_BACKOFF_SEC = (0.25, 0.5, 1.0, 1.5)
    # How long a new mpg123 is watched for a refused connection, whatever
    # `[music] prime_sec` says (the longer of the two applies). A refused
    # mpg123 exits about 230 ms after it is spawned on a Pi (office,
    # 2026-09-30), so a prime_sec below that, judged alone, would take a
    # refused stream for a connected one: music_ready, then the watcher
    # reporting the exit with no retry. music_ready still goes out at
    # prime_sec; this only decides how long an exit still means "not up
    # yet, try again". A full second, as the window was with prime_sec = 0
    # before this grace existed: well past that 230 ms, because a Pi busy
    # with the wake-word model starts mpg123 slower, and a longer grace
    # costs nothing (a refusal inside it is retried, not reported).
    MUSIC_CONNECT_GRACE_SEC = 1.0
    # How long a new player may take to decode the stream's first frame.
    # Up for `music_prime_sec` used to count as playing, so a stream that
    # connected and sent nothing got its music_ready, MPD resumed, and the
    # room stayed silent (2026-11-22). Under the core's 5 s music_ready
    # fallback, so the failure report cancels it. MPD's always-on stream
    # sends silence frames while paused, so a working stream decodes at once.
    MUSIC_AUDIO_TIMEOUT_SEC = 4.0
    # How long a music_start waits for the speaker once no turn holds it
    # (`_music_hold_reason`): the last sentence of an announcement still
    # playing. Past it the playback thread is taken to be stuck and the
    # start is dropped.
    MUSIC_SPEAKER_WAIT_SEC = 10.0
    # How often a waiting music_start looks again.
    MUSIC_HOLD_POLL_SEC = 0.05
    # A reply whose audio has run out while its response is still open
    # (no response_end) for this long shows the "thinking" ring instead of
    # "speaking": the core said a line ahead of its answer (a cold model
    # load's "Just a moment, …") and is still working it out. Well past the
    # gap between two sentences of one answer.
    REPLY_QUIET_RING_SEC = 3.0

    # From the wake word until the mic thread is back listening for the
    # next one: the acknowledgement, the capture, the wait for the reply,
    # its playback, and every follow-up capture and reply after it. Written
    # by the mic thread only; set BEFORE the wake's `_stop_music`, cleared
    # at the top of `_wait_for_wake`. See `_music_hold_reason`.
    _turn_open: bool = False

    def _music_hold_reason(self) -> str | None:
        """Why the music must not start right now, or None when it may.

        mpg123 plays into the same room the microphone listens to, and
        nothing makes the array's echo cancellation take it out: a capture
        with music under it hears one long sentence, never finds the silence
        that ends it, and runs to `max_record_seconds` — then the lyrics
        are transcribed and answered (dining room, 2026-09-30). So no music
        while a turn is open (`_turn_open`: a wake acknowledgement, a
        capture, the reply, a follow-up window), a capture of any kind is
        running (`_capture_utt`), or the room is in chat mode, a drop-in
        call or a wake-word recording. A music_start that arrives then is
        held, not dropped (`_start_music_when_idle`).

        Read without locks (plain attribute and Event reads), from the
        music-defer thread, once more under `_music_lock` right before the
        spawn: the wake path marks the turn open BEFORE its `_stop_music`,
        which takes that lock, so a start either sees the turn and waits, or
        spawned just before and is stopped by that very `_stop_music`."""
        if self._turn_open:
            return "a turn is in progress"
        if self._capture_utt is not None:
            return "a capture is open"
        if getattr(self, "_ack_proc", None) is not None:
            return "the wake acknowledgement is playing"
        for name, what in (
            ("chat_active", "chat mode"),
            ("dropin_active", "a drop-in call"),
            ("wake_recording", "a wake-word recording"),
        ):
            flag = getattr(self, name, None)
            if flag is not None and flag.is_set():
                return what
        return None

    def _start_music_when_idle(
        self, url: str, stop_gen: int | None = None, start_seq: int | None = None,
    ) -> None:
        """Wait until the turn is over and the playback thread releases the
        ALSA device, then spawn mpg123.

        First the turn (`_music_hold_reason`): a music_start that arrives
        while a capture, a follow-up window, a wake acknowledgement or a
        reply is in progress is HELD until the mic thread is back listening
        for the wake word — however long that takes, because the core sends
        it for a reason (a dashboard cast, an announcement's restart, the
        auto-resume after a reply). It used to spawn at once whenever the
        speaker was free, and the speaker frees itself in the same instant
        as a follow-up capture opens.

        Then the speaker. Pi OS Lite has no software ALSA mixer (see project
        memory), so the satellite's TTS output stream and mpg123 cannot hold
        the card at the same time. The playback thread sets `_playback_idle`
        AFTER its `out_stream.stop()` returns — that's the signal that
        PortAudio has drained its internal buffer and ALSA is genuinely
        free. Polling on `playback_q.empty()` alone is not enough: bytes
        handed to PortAudio keep clocking out for seconds after the queue is
        empty. At most `MUSIC_SPEAKER_WAIT_SEC` of this wait, counted only
        while no turn holds the start.

        After mpg123 is up, `_supervise_music` waits `music_prime_sec` for
        the ALSA devbuffer to fill against MPD's always-on silence stream,
        then emits `music_ready` so the server resumes the paused queue.
        Song frames arrive at an already-primed pipeline — no first-second
        underrun stutter. A stream that refuses the connection is retried
        there too.

        ``stop_gen`` is `_music_stop_gen` as it was when the music_start
        frame arrived (the receiver takes it; taken here when None). A
        music_stop, a wake word, a barge-in or a reply's response_start
        inside either wait means the music is no longer wanted: nothing is
        spawned. So a start held through a turn is dropped when that turn
        gets a reply (the core decides the music again at its end) and plays
        when it gets none — a follow-up nobody answered. A newer music_start
        does not count; it takes over instead.

        A start dropped here is reported to the core (`music_failed`, see
        `_report_dropped_start`) unless the core's own music_stop dropped
        it: the core arms a fallback that resumes the room's MPD 5 s after
        every music_start, and a start that never played, unreported, left
        MPD playing to a silent room with the dashboard reading "playing"
        (office, 2026-11-22). ``start_seq`` is `_music_start_seq` as the
        receiver set it for this frame (None: not checked).
        """
        if stop_gen is None:
            stop_gen = self._music_stop_gen
        held: str | None = None
        speaker_waited = 0.0
        gen: int | None = None
        while True:
            if self.shutdown_event.is_set():
                return
            if stop_gen != self._music_stop_gen:
                log.info("music: not starting %s; it was stopped while it waited", url)
                self._report_dropped_start(url, stop_gen, start_seq, "stopped_while_waiting")
                return
            reason = self._music_hold_reason()
            if reason is not None:
                if held is None:
                    log.info("music: holding %s until the turn is over (%s)", url, reason)
                held = reason
                self.shutdown_event.wait(self.MUSIC_HOLD_POLL_SEC)
                continue
            if not self._playback_idle.is_set():
                if speaker_waited >= self.MUSIC_SPEAKER_WAIT_SEC:
                    log.warning(
                        "playback thread didn't release output stream in %.0fs; "
                        "skipping music", self.MUSIC_SPEAKER_WAIT_SEC,
                    )
                    self._report_dropped_start(url, stop_gen, start_seq, "speaker_busy")
                    return
                t0 = time.monotonic()
                self._playback_idle.wait(timeout=self.MUSIC_HOLD_POLL_SEC)
                speaker_waited += time.monotonic() - t0
                continue
            with self._music_lock:
                # Again under the lock every stop takes (see
                # `_music_hold_reason`): a turn that opened since is waited
                # for; one that opens after this is the one whose
                # `_stop_music` stops what this spawns.
                if self._music_hold_reason() is not None:
                    continue
                if held is not None:
                    log.info("music: the turn is over; starting %s", url)
                gen = self._start_music_locked(url, stop_gen)
            break
        # None: nothing was spawned — the music was stopped while this
        # start waited, or the subprocess could not be spawned at all
        # (mpg123 not installed). Nothing to supervise; the core is told,
        # so its fallback does not resume MPD into a silent room.
        if gen is None:
            self._report_dropped_start(
                url, stop_gen, start_seq,
                "stopped_while_waiting" if stop_gen != self._music_stop_gen
                else "player could not be started",
            )
            return
        self._supervise_music(url, gen)

    def _report_dropped_start(
        self, url: str, stop_gen: int, start_seq: int | None, reason: str,
    ) -> None:
        """Tell the core a music_start it sent will not play (``music_failed``,
        attempts 0), when its `ready.features` lists the frame. Not when the
        core's own music_stop dropped it (it knows), not when a newer
        music_start has arrived since (that one is the room's music now),
        and not at shutdown. Under `_music_lock`, as every music frame is
        sent, so no newer request's frames can precede it."""
        with self._music_lock:
            if self.shutdown_event.is_set():
                return
            if self._music_core_stop_gen > stop_gen:
                return
            if start_seq is not None and start_seq != self._music_start_seq:
                return
            if "music_failed" not in getattr(self, "_core_features", frozenset()):
                return
            log.info("music: telling the server %s will not play (%s)", url, reason)
            self._emit_text({
                "type": "music_failed",
                "stream_url": url,
                "reason": reason,
                "attempts": 0,
            })

    def _start_music(self, url: str, stop_gen: int | None = None) -> int | None:
        """Spawn mpg123 to consume MPD's HTTP stream and play through the HAT.

        mpg123 handles MP3 decode + ALSA output natively — no Python decode
        in the hot path. `-o alsa` is non-optional: on Pi OS Trixie mpg123
        ships with JACK as the default output module, so without `-o alsa`
        it tries to connect to a non-existent JACK server and segfaults.
        `-a` sets the ALSA *device* once the backend is selected.

        Idempotent: a second call with the same URL takes over the running
        subprocess instead of spawning another; a different URL replaces
        it. Returns this request's generation (see `_music_gen`), or None
        when nothing could be spawned — including when ``stop_gen`` (see
        `_start_music_when_idle`) is no longer `_music_stop_gen`: checked
        under the lock, so a stop is either seen here or lands after the
        spawn and stops it.
        """
        with self._music_lock:
            return self._start_music_locked(url, stop_gen)

    def _start_music_locked(self, url: str, stop_gen: int | None) -> int | None:
        """`_start_music`'s body; the caller holds `_music_lock`."""
        if stop_gen is not None and stop_gen != self._music_stop_gen:
            log.info("music: not starting %s; it was stopped while it waited", url)
            return None
        if self._music_proc is not None and self._music_proc.poll() is None:
            run = self._music_run
            if self._music_url == url and run is not None and run.proc is self._music_proc:
                # Same stream already playing. This request takes it
                # over (a fresh prepare on the server wants its own
                # music_ready); a supervisor still running for an older
                # request sees the new generation and steps aside.
                self._music_gen += 1
                run.supervised = True
                # The music look again: whatever took the ring off it
                # while this stream played on (a dropped session) is over.
                self._leds.set_state("music")
                return self._music_gen
            self._stop_music_locked()
        self._music_gen += 1
        if not self._spawn_music_locked(url, attempt=1):
            return None
        # Lively "music playing" LED look (rainbow on the XVF ring;
        # a no-op on backends without a music state). A wake word or
        # TTS will overwrite this with listening/speaking; the
        # music_stop frame returns the ring to idle, and so does giving
        # up on a stream that never played (`_give_up_music_locked`).
        self._leds.set_state("music")
        return self._music_gen

    def _spawn_music_locked(self, url: str, *, attempt: int) -> bool:
        """Start one mpg123 run against ``url`` and its watcher. Caller
        holds `_music_lock`. False (and no music state left behind) when
        mpg123 cannot be spawned."""
        if not _is_stream_url(url):
            log.error("music: refusing to start %r (not an http(s) URL)", str(url)[:120])
            self._music_proc = None
            self._music_url = None
            self._music_run = None
            return False
        self._room_yield()
        if attempt == 1:
            log.info("starting music: %s (alsa=%s)", url, self.cfg.music_alsa_device)
        else:
            log.info("retrying music (attempt %d): %s", attempt, url)
        try:
            # Two separate buffers, each guarding against a different
            # source of stutter:
            #   `-b` + `--preload` — mpg123's output buffer of decoded
            #                       audio (at least 1 MiB, about 6 s),
            #                       filled to `[music] buffer_sec` before
            #                       the first note. Absorbs WiFi blips on
            #                       the Pi Zero 2 W's 2.4 GHz radio that
            #                       would otherwise starve the output.
            #                       The stream arrives no faster than it
            #                       plays, so what is held at the start
            #                       is the whole cushion; mpg123's own
            #                       start point (20 %, ~1.2 s) was too
            #                       little. mpg123 runs it in
            #                       a forked child process, which is why
            #                       the player gets a process group of
            #                       its own (`start_new_session`) and is
            #                       stopped as a group (`_signal_player`):
            #                       signalled alone, the child could play
            #                       out what it holds into the next
            #                       capture.
            #   `--devbuffer 1.0` — 1 s buffer between decoder and ALSA
            #                       hardware. mpg123's default device
            #                       buffer is tens of ms; on a CPU-
            #                       constrained Pi any GC pause or
            #                       wake-word predict spike longer than
            #                       that drains it and the speakers
            #                       click/glitch. 1 s is comfortably
            #                       beyond any realistic Python hiccup
            #                       and adds imperceptible pause/stop
            #                       latency for music.
            proc = subprocess.Popen(
                self._platform.audio_out.stream_argv(
                    self.cfg.music_alsa_device, url, self.cfg.music_buffer_sec),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except FileNotFoundError:
            log.error("mpg123 not installed on this Pi (sudo apt install mpg123)")
            self._music_proc = None
            self._music_url = None
            self._music_run = None
            return False
        run = _MusicRun(proc=proc, url=url, attempt=attempt, started=time.monotonic())
        self._music_proc = proc
        self._music_url = url
        self._music_run = run
        # Watch the subprocess so we surface mpg123 errors instead of
        # leaving a silent zombie when something fails (jack default
        # backend, ALSA device unavailable, stream refused, etc.).
        threading.Thread(
            target=self._music_watch,
            args=(run,),
            daemon=True,
            name="music-watch",
        ).start()
        return True

    def _music_retry_delay(self, attempts: int) -> float:
        steps = self.MUSIC_RETRY_BACKOFF_SEC
        return float(steps[min(attempts, len(steps)) - 1])

    def _supervise_music(self, url: str, gen: int) -> None:
        """See one music request through: ``music_ready`` once its stream
        plays, a retry when the stream refused, or a failure report when it
        will not play. Runs on the music-defer thread.

        The stream it was sent to may not be serving yet: a room whose MPD
        daemon has not played since it started has no stream until the
        player is unpaused (office, 2026-09-30 — refused at once, no retry,
        rainbow LEDs over a silent room). A current core opens the stream
        before it sends music_start; an older core leaves it closed until
        its music_ready fallback resumes MPD a few seconds later. So a
        refused connection is tried again with a short backoff for up to
        `MUSIC_RETRY_WINDOW_SEC`, then given up on (`_give_up_music_locked`).

        Every step re-checks the generation under `_music_lock` first: a
        music_stop, a newer music_start, a wake, a response or a drop-in all
        stop the music through `_stop_music` or `_start_music`, which bump
        it, and this request then leaves quietly — no respawn over the mic
        or the TTS, no music_ready, no failure report. A retry also leaves
        when a turn has opened (`_music_hold_reason`) without anything
        stopping the music, which should not happen; it stops the music
        then rather than respawn it into the capture.

        Two windows per mpg123 run, both counted from when this request
        starts watching it: `music_prime_sec`, at the end of which a run
        still up gets the request's one `music_ready` — once its first
        frame has decoded (`run.audio`); a run with no audio within
        `MUSIC_AUDIO_TIMEOUT_SEC` is stopped and given up on; and the connect
        grace, the longer of the prime and `MUSIC_CONNECT_GRACE_SEC`, for
        which an exit still means the stream was not up yet (retry) rather
        than a stream that played and dropped (the watcher's report). With
        the default prime (1.0 s) the two end together; a prime_sec set
        below a refused mpg123's lifetime no longer turns a refusal into a
        "connected" stream.
        """
        began = time.monotonic()
        prime = max(0.0, self.cfg.music_prime_sec)
        grace = max(prime, self.MUSIC_CONNECT_GRACE_SEC)
        # With prime 0 the handshake is off (no music_ready), but a refused
        # stream is still worth a retry. Otherwise one music_ready per
        # request: a run retried after it (an exit inside the grace) does not
        # send another.
        ready_due = prime > 0.0
        attempts = 1
        while True:
            with self._music_lock:
                if self._music_gen != gen:
                    return
                run = self._music_run
            if run is None:
                return
            watched_from = time.monotonic()
            if ready_due:
                # Ready means audio arrived: wait for the player to decode the
                # first frame (or exit), then out the rest of the prime window.
                deadline = watched_from + self.MUSIC_AUDIO_TIMEOUT_SEC
                while not (run.audio.is_set() or run.exited.is_set()):
                    left = deadline - time.monotonic()
                    if left <= 0 or self.shutdown_event.is_set():
                        break
                    run.audio.wait(timeout=min(left, 0.05))
                if not (run.audio.is_set() or run.exited.is_set()):
                    if self.shutdown_event.is_set():
                        return
                    with self._music_lock:
                        if self._music_gen == gen and self._music_run is run:
                            _signal_player(run.proc, kill=True)
                            self._give_up_music_locked(
                                run, f"no audio from the stream within "
                                f"{self.MUSIC_AUDIO_TIMEOUT_SEC:g}s", attempts,
                            )
                    return
                run.exited.wait(timeout=max(0.0, watched_from + prime - time.monotonic()))
                if self.shutdown_event.is_set():
                    return
                with self._music_lock:
                    if self._music_gen != gen or self._music_run is not run:
                        return
                    if not run.exited.is_set():
                        # Priming against the stream. Under the lock, so a
                        # stop or a newer start (and anything it sends) is
                        # ordered after this frame.
                        self._emit_text({"type": "music_ready"})
                        ready_due = False
            # The rest of the connect grace (nothing left of it with the
            # default prime).
            run.exited.wait(timeout=max(0.0, watched_from + grace - time.monotonic()))
            if self.shutdown_event.is_set():
                return
            with self._music_lock:
                if self._music_gen != gen or self._music_run is not run:
                    return
                if not run.exited.is_set():
                    # Connected. An exit from here on is the watcher's to
                    # report.
                    run.supervised = False
                    return
            reason = _music_exit_reason(run.rc, run.stderr_tail)
            delay = self._music_retry_delay(attempts)
            retry = (
                _music_exit_is_retryable(run.rc, run.stderr_tail)
                and time.monotonic() + delay - began <= self.MUSIC_RETRY_WINDOW_SEC
            )
            if not retry:
                with self._music_lock:
                    if self._music_gen == gen and self._music_run is run:
                        self._give_up_music_locked(run, reason, attempts)
                return
            log.info(
                "music: stream not available yet (%s); retrying in %.2fs", reason, delay,
            )
            if self.shutdown_event.wait(timeout=delay):
                return
            with self._music_lock:
                if self._music_gen != gen or self._music_run is not run:
                    return
                if self._music_hold_reason() is not None:
                    # Every path that opens a turn stops the music first, so
                    # this should not happen; never respawn into it.
                    log.warning("music: not retrying %s; a turn is in progress", url)
                    self._stop_music_locked()
                    return
                attempts += 1
                if not self._spawn_music_locked(url, attempt=attempts):
                    self._give_up_music_locked(run, "mpg123 could not be started", attempts)
                    return

    def _give_up_music_locked(self, run: _MusicRun, reason: str, attempts: int) -> None:
        """This music will not play: say so on the ring and to the server.

        Caller holds `_music_lock` and has checked that ``run`` is still the
        current request's. Clears the music state (a later music_start for
        the same URL spawns afresh), takes the ring off "music" — only if it
        is still showing it — and reports ``music_failed`` when the server's
        `ready.features` lists it; an older server answers an unknown frame
        with `error`, so it hears nothing and the log line is the record.
        Emitted under the lock so no newer request's frames can precede it.
        """
        self._music_gen += 1
        self._music_proc = None
        self._music_url = None
        self._music_run = None
        log.error(
            "music: giving up on %s after %d attempt(s): %s", run.url, attempts, reason,
        )
        # With no session the ring is the outage's (the no-server colour,
        # drawn straight onto the ring): a stream that ends then must not
        # turn it off. The hand-back (`_repaint_ring`) drops the music look.
        if self.send_q is not None:
            self._leds.set_state_if("music", "idle")
        if "music_failed" in self._core_features:
            self._emit_text({
                "type": "music_failed",
                "stream_url": run.url,
                "reason": reason,
                "attempts": attempts,
            })

    def _music_watch(self, run: _MusicRun) -> None:
        """Reap one mpg123 run, log its stderr if it exits non-zero, and
        hand its exit to whoever owns it: the supervisor while it is still
        watching the connection (it retries or gives up), else — the stream
        had been playing and nothing asked it to stop — report it here."""
        proc = run.proc
        lines: collections.deque[str] = collections.deque(maxlen=10)
        try:
            # Line by line, as it comes: the first decoded frame's header
            # line marks audio arriving (`run.audio`, `_supervise_music`).
            for raw in iter(proc.stderr.readline, b"") if proc.stderr is not None else ():
                line = raw.decode(errors="replace").rstrip()
                if not run.audio.is_set() and _MUSIC_AUDIO_RE.match(line):
                    run.audio.set()
                if line.strip():
                    lines.append(line)
        except Exception:
            pass
        rc = proc.wait()
        tail = list(lines)
        if rc != 0:
            log.warning("mpg123 exited rc=%s; stderr tail:\n%s", rc, "\n".join(tail))
        with self._music_lock:
            run.rc = rc
            run.stderr_tail = "\n".join(tail)
            run.exited.set()
            if self._music_run is run and not run.supervised:
                self._give_up_music_locked(
                    run, _music_exit_reason(rc, run.stderr_tail), run.attempt,
                )

    def _music_holds_ring(self) -> bool:
        """Whether the ring at rest should show music: a stream playing, or
        one this satellite is still trying to play (`_music_run` lives
        through `_supervise_music`'s retry gap, when no mpg123 runs), or
        the room player's music (`RoomPlayer.music_playing`: audio queued
        past the end of any spoken sound, so an answer alone on the synced
        playout is not music; while one still plays it can't tell, and
        `_settle_ring` asks again once it has ended). Before the room
        player can tell (a fresh connection), its output being open
        counts. False when it can't tell."""
        try:
            with self._music_lock:
                if self._music_run is not None:
                    return True
                if self._music_proc is not None and self._music_proc.poll() is None:
                    return True
            rp = getattr(self, "_room_player", None)
            if rp is None:
                return False
            music = rp.music_playing() if hasattr(rp, "music_playing") else None
            return bool(rp.playing) if music is None else bool(music)
        except Exception:  # noqa: BLE001 — a ring decision, never fatal
            return False

    def _ring_at_rest(self) -> str:
        """The ring's resting state now: "music" while the music holds the
        ring (`_music_holds_ring`), "idle" otherwise."""
        return "music" if self._music_holds_ring() else "idle"

    #: How often the ring's re-check polls for the room's spoken answer to
    #: end, how long after it ends it looks, and the most it waits.
    RING_RECHECK_POLL_SEC = 0.1
    RING_RECHECK_SETTLE_SEC = 0.2
    RING_RECHECK_MAX_SEC = 180.0

    def _settle_ring(self) -> None:
        """End of a turn (a reply played out, an answer with no speech, an
        error, a turn given up on): back to the resting state, unless the
        next capture already shows "listening". Every end-of-turn path goes
        through here: going straight to "idle" turned the ring off over the
        room's music after "what time is it" said over it (SAT-21).

        An answer on the room's synced playout is often still playing when
        its turn ends (the core streams it faster than it plays), and music
        under it can't be told from the answer until the answer is over:
        the ring is looked at again then (`_recheck_ring_after_room_speech`)."""
        self._leds.set_state_unless("listening", self._ring_at_rest())
        self._recheck_ring_after_room_speech()

    def _rest_ring(self) -> None:
        """`_settle_ring` for a path that owns the ring outright (the mic
        thread giving up on a follow-up, a call or a chat ending): the
        resting state even over "listening"."""
        self._leds.set_state(self._ring_at_rest())
        self._recheck_ring_after_room_speech()

    def _recheck_ring_after_room_speech(self) -> None:
        """While the room's synced playout is speaking, wait for it to end
        and then match the resting ring (idle or music) to the room's
        player. Only the resting states are touched, so a turn begun
        meanwhile keeps its ring; a newer end of turn replaces this wait."""
        rp = getattr(self, "_room_player", None)
        if rp is None or not self._room_speech_playing():
            return
        gen = self._ring_recheck_gen = getattr(self, "_ring_recheck_gen", 0) + 1

        def wait() -> None:
            deadline = time.monotonic() + self.RING_RECHECK_MAX_SEC
            while self._room_speech_playing():
                if (self.shutdown_event.wait(self.RING_RECHECK_POLL_SEC)
                        or self._ring_recheck_gen != gen
                        or time.monotonic() > deadline):
                    return
            if self.shutdown_event.wait(self.RING_RECHECK_SETTLE_SEC):
                return
            if self._ring_recheck_gen == gen:
                self._match_resting_ring()

        threading.Thread(target=wait, daemon=True, name="ring-recheck").start()

    def _match_resting_ring(self) -> None:
        """A resting ring (idle or music) matched to the player; any other
        state is left to its owner."""
        if self._music_holds_ring():
            self._leds.set_state_if("idle", "music")
        else:
            self._leds.set_state_if("music", "idle")

    def _repaint_ring(self) -> None:
        """Repaint the ring when it is handed back (a session accepted, the
        wake word armed), with its resting state matched to the player
        first. The room's player runs on through an outage (the server's
        music players outlive a core restart) and nothing from the core
        redraws the ring until the next turn: 2026-11-28, a group's dining
        room stayed dark while its music played. Only the resting states
        (idle, music) are judged; anything else (a call, a turn) is left to
        its owner."""
        self._match_resting_ring()
        self._leds.resync()

    def _is_music_playing(self) -> bool:
        """True if a music mpg123 subprocess is currently running. Checked at
        wake time (before _stop_music) so a spoken wake greeting can be
        skipped while music is playing — straight to listening rather than
        abruptly following the music with a greeting clip (see
        `_acknowledge_wake`)."""
        with self._music_lock:
            if self._music_proc is not None and self._music_proc.poll() is None:
                return True
        rp = getattr(self, "_room_player", None)
        return rp is not None and rp.playing

    # ── Room audio: the timed room player (1.5.0) ─────────────────────────

    #: The room player (satellite/room_player.py) once a core accepted the
    #: session; it keeps its own socket to /v1/room-audio and reconnects.
    _room_player: Any = None

    def _room_audio_enabled(self) -> bool:
        """Whether this device plays room audio: everything but a test run
        (``DOMOVOI_ROOM_AUDIO=0``, set by the satellite tests' conftest)."""
        return os.environ.get("DOMOVOI_ROOM_AUDIO", "1") != "0"

    def _room_device_free(self) -> bool:
        """The speaker is not held by a reply, an acknowledgement or the
        plain music stream. A Pi's ALSA card takes one stream at a time; a
        PC's sound server (or WASAPI's shared mode) mixes, so it always is."""
        if pc_engine.is_pc(self.cfg):
            return True
        if not self._playback_idle.is_set() or self._ack_proc is not None:
            return False
        with self._music_lock:
            return self._music_proc is None or self._music_proc.poll() is not None

    def _room_yield(self) -> None:
        """A local sound is about to open the speaker: on a Pi the room
        player gives it up first (it comes back once the speaker is free;
        the server ducks the room for a turn, so little is lost)."""
        rp = self._room_player
        if rp is not None and not pc_engine.is_pc(self.cfg):
            rp.release_output()

    def _room_control_delay(self, at_us: Any) -> float:
        """Seconds until the server time ``at_us`` of a timed room control
        (0 when absent, or before the room player's clock has converged).
        Capped at one second: a bad stamp never holds a change back long."""
        if isinstance(at_us, bool) or not isinstance(at_us, (int, float)):
            return 0.0
        rp = self._room_player
        try:
            wait = rp.seconds_until(float(at_us)) if rp is not None else None
        except Exception:  # noqa: BLE001 — a timing hint, never a failure
            wait = None
        return 0.0 if wait is None else max(0.0, min(1.0, wait))

    def _apply_output_volume_at(self, level: int, delay: float) -> None:
        if delay > 0:
            time.sleep(delay)
        self._apply_output_volume(level)

    def _start_room_player(self) -> None:
        """Once per process, after the first `ready`: the room player
        connects to /v1/room-audio/{id} with the pairing token and plays the
        room's synced sound. Imported here so an interrupted code sync that
        lacks the module costs room audio, never the satellite."""
        if self._room_player is not None or not self._room_audio_enabled():
            return
        url = self.cfg.domovoi_url.rstrip("/")
        if not url.startswith(("ws://", "wss://")):
            return
        try:
            from satellite import room_player
        except Exception:  # noqa: BLE001
            log.exception("room audio: player unavailable")
            return
        self._room_player = room_player.RoomPlayer(
            f"{url}/v1/room-audio/{self.cfg.room_id}", self.cfg.room_id,
            _effective_pairing_token, device=self.cfg.output_device,
            device_free=self._room_device_free, stop_event=self.shutdown_event,
            has_mic=lambda: bool(self.cfg.mic_enabled),
        )
        self._room_player.start()
        threading.Thread(target=self._watch_resting_ring, daemon=True,
                         name="ring-watch").start()

    # ── The resting ring follows the room's player (1.5.1) ────────────────
    #
    # Music the core starts outside a turn reaches a synced room as audio on
    # the playout, with no music_start frame (streaming.send_music_start ->
    # room_sound.start_music): a plugin's play (Sleep's Storytime, through
    # sdk.playback.play_url + dispatch from its worker), a dashboard cast, a
    # story's next passage. The ring was only ever matched to the player at
    # the end of a turn, so the garage's story (2026-12-03, #1374) played
    # under an idle ring (OFF on an XVF3800) when it began after "Okay, a
    # bedtime story…" had ended. This watch matches the RESTING ring (idle,
    # music) to the player every RING_WATCH_SEC: music shows at once, and
    # goes only once nothing has played for RING_WATCH_OFF_SEC (the gap
    # between two passages is not the end). Any other state (a turn, a
    # call, the no-server colour) belongs to its owner and is never touched.

    #: How often the watch looks, and how long the music must be gone before
    #: the ring goes back to idle.
    RING_WATCH_SEC = 1.0
    RING_WATCH_OFF_SEC = 4.0
    _ring_music_gone_since: float | None = None

    def _ring_watch_step(self, now: float) -> None:
        """One look: the resting ring matched to the player (see above).

        Not while no session is open (`send_q` is None): the no-server
        colour is drawn onto the ring once and must stay through the outage
        (an "idle" written now would cover it, and on an XVF3800 idle is
        OFF); the reconnect's `_repaint_ring` matches the ring again. Not
        while the room's playout is speaking either (an announcement, a
        timer, another device's reply over the music): `music_playing`
        can't tell music under speech, and the look would flap off and on."""
        if getattr(self, "send_q", None) is None or self._room_speech_playing():
            self._ring_music_gone_since = None
            return
        if self._music_holds_ring():
            self._ring_music_gone_since = None
            self._leds.set_state_if("idle", "music")
            return
        if self._ring_music_gone_since is None:
            self._ring_music_gone_since = now
        if now - self._ring_music_gone_since >= self.RING_WATCH_OFF_SEC:
            self._leds.set_state_if("music", "idle")

    def _watch_resting_ring(self) -> None:
        while not self.shutdown_event.wait(self.RING_WATCH_SEC):
            try:
                self._ring_watch_step(time.monotonic())
            except Exception:  # noqa: BLE001 — a ring decision, never fatal
                log.debug("ring watch: look failed", exc_info=True)

    def _stop_music(self, *, by_core: bool = False) -> None:
        with self._music_lock:
            # A stop, not a replacement (`_start_music` calls the locked
            # half directly): a music_start still waiting for the speaker
            # is cancelled by this too (see `_music_stop_gen`).
            self._music_stop_gen += 1
            if by_core:
                # The core's music_stop: a start it drops is not reported.
                self._music_core_stop_gen = self._music_stop_gen
            self._stop_music_locked()

    def _stop_music_locked(self) -> None:
        # Caller holds self._music_lock.
        # Whatever was playing (or being retried) is no longer wanted: a
        # retry, music_ready or failure report still on its way is stale.
        self._music_gen += 1
        self._music_run = None
        proc = self._music_proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                log.info("stopping music")
                _signal_player(proc)
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    _signal_player(proc, kill=True)
                    proc.wait(timeout=1.0)
            else:
                # mpg123 itself has gone; the output buffer it forked may
                # not have (see `_signal_player`).
                _signal_player(proc)
        except Exception as e:
            log.warning("music stop failed: %s", e)
        self._music_proc = None
        self._music_url = None

    # ── Wake-word greeting clips ───────────────────────────────────────

    def _pick_greeting(self) -> Path | None:
        """Choose a random greeting clip, weighting the funny ones by
        ``greeting_funny_chance``. Returns None when the bank is empty."""
        d = _greetings_dir()
        if not d.is_dir():
            return None
        funny = list(d.glob("greet_funny_*.mp3"))
        generic = [p for p in d.glob("greet_*.mp3")
                   if not p.name.startswith("greet_funny_")]
        use_funny = funny and random.random() < self.cfg.greeting_funny_chance
        pool = funny if use_funny else generic
        if not pool:  # one category empty — fall back to the other
            pool = generic or funny
        return random.choice(pool) if pool else None

    # ── Wake acknowledgement ──────────────────────────────────────────
    #
    # When the wake word fires the satellite says so — a spoken greeting, a
    # chime, or the LED alone ([wake] ack_mode) — and only THEN listens. The
    # sound plays to its end while the mic thread waits, and everything the
    # mic took in meanwhile, plus a short tail for the output path and the
    # room, is dropped unheard. Nothing said over the acknowledgement is
    # kept, by design. The greeting used to play over the capture, trusting
    # the XVF3800's echo cancellation to keep it out of the command; what got
    # through made the satellite answer its own greeting (office satellite,
    # 2026-09-28: "Back so soon?" routed as a command). Listening after the
    # acknowledgement removes the cause instead of filtering the symptom.

    _ack_player_missing_said: bool = False

    def _acknowledge_wake(
        self, music_was_playing: bool, woke_at: float,
        post_wake: list[bytes] | None = None, *, sound_heard: bool = False,
    ) -> None:
        """Acknowledge the wake word the way `cfg.wake_ack_mode` says, and
        return once the capture may start. Blocking: a greeting or chime
        plays to its end (or its cap), then the mic frames it overlapped and
        `_ACK_TAIL_FRAMES` more are dropped. Sets the turn's greeting fields
        and `_ack_before_capture` for the capture that follows.

        `post_wake` is what the mic heard after the wake word, read before
        any sound (`_post_wake_window`). When the person is still talking
        in it (see _TALK_WINDOW_FRAMES) nothing plays - no greeting, no
        chime - and those frames become the start of the capture
        (`_wake_prefix`), so "Domovoi, play X" in one breath keeps its
        "play X". A pause gets the acknowledgement as before, and the
        window is dropped with everything under it.

        Nothing heard while a sound plays is ever kept or trusted.
        `sound_heard` (this device's reply still playing or draining, or
        the room player's output open, when the window was read): its
        echo could pass for talking, so no decision is made on it and the
        acknowledgement plays as before. After local music
        (`music_was_playing`, stopped before the window was read) the
        decision is made on frames read after the stop, and a "talking"
        verdict skips the chime but keeps no frames - the capture opens
        at once with the next one.

        When music was playing (checked before `_stop_music`), a spoken
        greeting is skipped — a line on top of just-stopped music is an
        abrupt interruption, so the LED alone says "listening". The chime
        still plays: it is the short "I stopped the music to listen" cue a
        person expects, and it is over before they have begun to speak.

        Best-effort throughout: an empty bank, a missing player or an
        unwritable chime file means listening at once, as "none" does."""
        mode = self.cfg.wake_ack_mode
        self._greeting_played_this_turn = False
        self._greeting_clip_name = None
        self._ack_before_capture = False
        self._wake_prefix = []
        self._ack_report = {}
        if mode == "none":
            return
        if mode == "greeting" and music_was_playing:
            log.info("wake ack: greeting skipped (music was playing); listening at once")
            return
        window_note = ""
        sound_heard = sound_heard or self._sound_playing_here()
        if post_wake and sound_heard:
            window_note = "; no talk-through check (a sound was playing)"
        elif post_wake:
            heard = self._voiced_counter()
            flags = [heard(f) for f in post_wake]
            # The deciding frames: those after the guard (the wake word's
            # own tail), never the guard itself.
            recent = flags[_TALK_GUARD_FRAMES:][-_TALK_WINDOW_FRAMES:]
            if sum(recent) >= _TALK_MIN_VOICED:
                # Still talking: play nothing, listen now. Nothing plays, so
                # nothing is recorded over a sound.
                self._ack_report = {"ack_skipped_talking": True}
                if not music_was_playing:
                    self._wake_prefix = list(post_wake)
                log.info(
                    "wake ack: skipped, still talking after the wake word (%d of the "
                    "last %d frames voiced); listening at once %s",
                    sum(recent), len(recent),
                    "without them (music was playing)" if music_was_playing
                    else f"with the {len(post_wake)} frames heard since the wake word",
                )
                return
            window_note = (
                f"; {sum(recent)} of the last {len(recent)} frames after the wake "
                f"word voiced (a pause)"
            )
        device = self.cfg.music_alsa_device
        clip: Path | None = None
        argv: list[str] = []
        if mode == "greeting":
            clip = self._pick_greeting()
            if clip is None:
                log.info("wake ack: no greeting clips here yet; listening at once")
                return
            argv = self._platform.audio_out.mp3_argv(
                device, str(clip), self.cfg.tts_playback_gain
            )
            cap, what = _ACK_GREETING_CAP_SEC, clip.name
            if not _player_present(argv[0]):
                # The greetings are MP3s and mpg123 is not on this unit (a
                # base package a card's setup failed to install; the boot
                # step puts it back, satellite/base_packages.py). The chime
                # is a WAV that aplay plays - the same player the setup
                # clips use - so the wake word is still acknowledged out
                # loud, as a chime rather than a greeting, and the log says
                # why once.
                if not self._ack_player_missing_said:
                    self._ack_player_missing_said = True
                    log.warning(
                        "wake ack: %s is not installed, so the spoken greetings "
                        "cannot play; acknowledging with the chime (aplay) until "
                        "it is (the 'system packages' lines in this log say why "
                        "it is missing)",
                        argv[0],
                    )
                clip = None
        if clip is None and mode != "none":
            try:
                # The gain goes into the samples: aplay has no --scale, and
                # this is the same factor mpg123 applies to the greetings.
                path = chime.ensure(SOUNDS_CACHE_DIR / CHIME_FILE, self.cfg.tts_playback_gain)
            except OSError as e:
                log.warning("wake ack: could not write the chime (%s); listening at once", e)
                return
            argv = self._platform.audio_out.wav_argv(device, str(path))
            cap, what = _ACK_CHIME_CAP_SEC, "chime"
        dropped = self._voiced_counter()
        played = self._play_ack(argv, cap, judge=dropped)
        if played is None:
            return
        played_ms, cut, under, status = played
        if self.shutdown_event.is_set() or self._ack_superseded():
            # Shutting down, or a drop-in, chat or wake recording took over
            # while it played: this wake's capture never happens, so there
            # is no tail to wait out and nothing to report.
            log.info("wake ack: %s stopped after %d ms; no capture follows", what, played_ms)
            return
        if status is not None and status > 0 and not cut:
            # The player gave up on its own (a busy or missing ALSA device,
            # an unreadable clip) — the person may have heard nothing.
            # Listening goes ahead as usual; this says why it was silent.
            log.warning(
                "wake ack: %s exited with status %d after %d ms, so the %s "
                "may not have been heard; check [music] alsa_device (%r)",
                argv[0], status, played_ms, what, device,
            )
        under += self._drain_mic(dropped)
        under_voiced = dropped.voiced
        tail = self._discard_mic_frames(_ACK_TAIL_FRAMES, dropped)
        if clip is not None:
            self._greeting_played_this_turn = True
            self._greeting_clip_name = clip.name
        self._ack_before_capture = True
        # How much voice the drop threw away: a person talking over the
        # greeting shows up here (and on utterance_end) as voiced frames.
        self._ack_report = {"ack_voiced_frames": dropped.voiced}
        log.info(
            "wake ack: %s played %d ms%s; dropped %d mic frames under it (%d voiced) "
            "+ %d tail (%d voiced); listening %d ms after the wake word%s",
            what, played_ms, f" (cut at the {cap:.1f} s cap)" if cut else "",
            under, under_voiced, tail, dropped.voiced - under_voiced,
            int((time.monotonic() - woke_at) * 1000), window_note,
        )

    def _voiced_counter(self) -> _VoicedCounter:
        """The capture's speech test as a counter (`_VoicedCounter`): this
        wake's capture gate (`_capture_gate`, from the pre-wake floor, not
        consumed) or the fixed noise gate, and VAD at the capture's level."""
        gate = self._capture_gate(getattr(self, "_pre_wake_dbfs", None))
        return _VoicedCounter(
            webrtcvad.Vad(self.cfg.vad_aggressiveness),
            gate.threshold() if gate is not None else self.cfg.noise_gate_dbfs,
        )

    def _post_wake_window(self) -> list[bytes]:
        """What the mic heard after the wake word fired, for the
        talk-through check (see _TALK_GUARD_FRAMES / _TALK_WINDOW_FRAMES):
        every frame queued since (a claim wait), then frames read from the
        mic until there are guard + window frames (bounded: a stalled mic
        gives up after that long plus 0.2 s). The wake loop's unscored
        remainder is under one frame (80 ms chunks of 30 ms frames leave
        less than 480 samples) and is not used. These are taken off the
        queue: the caller hands them to `_acknowledge_wake`, which keeps
        them as the capture's start or drops them."""
        frames: list[bytes] = []
        try:
            while True:
                frames.append(self.raw_q.get_nowait())
        except queue.Empty:
            pass
        wanted = _TALK_GUARD_FRAMES + _TALK_WINDOW_FRAMES
        deadline = time.monotonic() + wanted * FRAME_MS / 1000 + 0.2
        while len(frames) < wanted and not self.shutdown_event.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                frames.append(self.raw_q.get(timeout=min(0.1, left)))
            except queue.Empty:
                continue
        return frames

    def _sound_playing_here(self) -> bool:
        """Something this device is playing could be in the mic: its own
        reply (playing or draining) or the room's speech
        (`_reply_playing_here`), or the room player's output open (room
        music is not stopped by `_stop_music`)."""
        if self._reply_playing_here():
            return True
        rp = getattr(self, "_room_player", None)
        try:
            return bool(rp is not None and rp.playing)
        except Exception:  # noqa: BLE001 - a hint only
            return False

    def _ack_would_sound(self, music_was_playing: bool) -> bool:
        """Whether `_acknowledge_wake` means to play something, and so
        needs the talk-through window: not for "none", nor a greeting
        after music (both listen at once)."""
        mode = self.cfg.wake_ack_mode
        return mode != "none" and not (mode == "greeting" and music_was_playing)

    def _ack_superseded(self) -> bool:
        """Whether a mode that owns the mic and the speaker — a drop-in, a
        chat or a wake recording — has begun since the wake word. The
        receiver that starts one also stops the player (`_stop_ack`); this
        covers a start that lands before the player is registered, which
        `_stop_ack` cannot see."""
        return (
            self.dropin_active.is_set()
            or self.chat_active.is_set()
            or self.wake_recording.is_set()
        )

    def _ack_fields(self) -> dict[str, Any]:
        """What a capture tells the core about the wake acknowledgement
        before it, on its `speech_pause` hints and its `utterance_end`.

        `greeting_played` / `greeting_clip` say a spoken greeting played and
        which line: every core screens a greeting-played transcript for it.
        `ack_before_capture` (only when true) says that acknowledgement
        finished before the capture opened, with what the mic heard under
        it dropped — so the capture cannot hold the whole greeting, and a
        core that knows the field still strips a greeting copy off the front
        (the safety net for an echo tail) but never drops a transcript for
        being nothing but the greeting: "Yes." after the greeting "Yes?" is
        the person answering. A core that predates the field screens as it
        always has; both fields are optional and ignored when unknown."""
        fields: dict[str, Any] = {"greeting_played": self._greeting_played_this_turn}
        if self._greeting_played_this_turn and self._greeting_clip_name:
            fields["greeting_clip"] = self._greeting_clip_name
        if self._ack_before_capture:
            fields["ack_before_capture"] = True
        return fields

    def _play_ack(
        self, argv: list[str], cap_sec: float,
        judge: Callable[[bytes], Any] | None = None,
    ) -> tuple[int, bool, int, int | None] | None:
        """Run one acknowledgement player and wait for it: at most
        ``cap_sec``, after which it is killed — and no longer once shutdown
        begins or a drop-in, chat or wake recording takes over. Returns
        (milliseconds it ran, whether it was cut at the cap, mic frames
        dropped while it ran, the player's exit status — negative when a
        signal ended it, None if it would not die), or None when the player
        could not start (not installed), in which case nothing played.

        The mic queue is drained while it waits, not only after: the queue
        holds ~2 s and a long greeting runs longer, and a full queue drops
        frames with a "wake-word predict is falling behind" warning that
        would be false here."""
        self._stop_ack()  # never two at once
        self._room_yield()
        t0 = time.monotonic()
        # A platform whose player is slow to start plays the acknowledgement
        # in-process instead (Windows: engine_platform.WindowsAudioOut).
        spawn = getattr(self._platform.audio_out, "spawn_ack", None)
        try:
            proc = spawn(argv) if spawn is not None else subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as e:
            log.warning(
                "wake ack: could not run %s (%s); listening without the "
                "acknowledgement", argv[0], e,
            )
            return None
        with self._ack_lock:
            self._ack_proc = proc
        cut = False
        dropped = 0
        try:
            while True:
                try:
                    proc.wait(timeout=0.05)
                    break
                except subprocess.TimeoutExpired:
                    pass
                dropped += self._drain_mic(judge)
                cut = time.monotonic() - t0 >= cap_sec
                if cut or self.shutdown_event.is_set() or self._ack_superseded():
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
                    break
        finally:
            with self._ack_lock:
                if self._ack_proc is proc:
                    self._ack_proc = None
        return int((time.monotonic() - t0) * 1000), cut, dropped, proc.returncode

    def _discard_mic_frames(self, n: int, judge: Callable[[bytes], Any] | None = None) -> int:
        """Drop the next ``n`` mic frames as they arrive — the tail of an
        acknowledgement. Bounded, so a mic that has stopped delivering can't
        hold the wake here: it gives up after ``n`` frames' worth of time
        plus half a second. Returns how many it dropped. ``judge`` sees
        each one, as in `_drain_mic`."""
        deadline = time.monotonic() + n * FRAME_MS / 1000 + 0.5
        dropped = 0
        while dropped < n and not self.shutdown_event.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                frame = self.raw_q.get(timeout=min(0.1, left))
            except queue.Empty:
                continue
            if judge is not None:
                judge(frame)
            dropped += 1
        return dropped

    def _stop_ack(self) -> None:
        """Cut a wake acknowledgement short, from any thread. The mic
        thread waiting on it (`_play_ack`) then carries on at once."""
        with self._ack_lock:
            proc = self._ack_proc
            self._ack_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception:
                pass

    async def _sync_sounds(self) -> None:
        """Mirror the server's rendered sound clips into the local
        cache (greetings + canned). Best-effort and non-fatal; the blocking
        HTTP runs in a thread so it doesn't stall the event loop. Called on
        connect and on a `sounds_changed` push from the server."""
        if not self.cfg.sounds_sync_enabled:
            return
        try:
            n = await asyncio.to_thread(
                sound_sync.sync,
                sound_sync.http_base_from_ws(self.cfg.domovoi_url),
                SOUNDS_CACHE_DIR,
                _effective_voice(self.cfg),
                expected_fingerprint=_pinned_fingerprint(self.cfg)[0],
            )
            if n:
                log.info("sound sync: %d clip(s) updated from server", n)
        except Exception as e:
            log.warning("sound sync failed (using cached/bundled clips): %s", e)

    # ── Playback ──────────────────────────────────────────────────────

    def _drain_playback_q(self) -> None:
        try:
            while True:
                self.playback_q.get_nowait()
        except queue.Empty:
            pass

    def _flush_prebuffer(self) -> None:
        """Push the receiver-side prebuffer to playback_q in order, then
        deactivate. Idempotent — called when the prebuffer target is hit
        (target accumulated bytes) AND on response_end (force flush for
        short responses that never reached the target). Both code paths
        run in the asyncio receiver coroutine, so no lock needed."""
        if not self._prebuffer_active:
            return
        for chunk in self._prebuffer_buffer:
            self.playback_q.put((self.audio_sample_rate, chunk))
        log.info(
            "prebuffer flushed: %d chunks / %d bytes (~%.2fs of audio at %d Hz)",
            len(self._prebuffer_buffer),
            self._prebuffer_accumulated,
            self._prebuffer_accumulated / max(1, self.audio_sample_rate * 2),
            self.audio_sample_rate,
        )
        self._prebuffer_buffer = []
        self._prebuffer_accumulated = 0
        self._prebuffer_active = False

    def _playback_thread_run(self) -> None:
        # `device_rate` is set on profiles whose output device only accepts
        # a fixed rate (XVF3800 USB UAC). When set, we open the stream once
        # at that rate and resample the server's TTS PCM to it; None keeps
        # the original behavior of opening at whatever rate each response
        # declares (the HAT's plug device resamples for free).
        device_rate = self.cfg.device.playback_sample_rate
        gain = self.cfg.tts_playback_gain  # linear boost for TTS PCM (1.0 = none)
        current_sr: int | None = None   # source (server) rate of the open pipeline
        stream_rate: int | None = None  # rate the device is actually open at
        out_stream: sd.RawOutputStream | None = None
        resampler: StreamingResampler | None = None

        def close_stream(release: bool = True) -> None:
            nonlocal out_stream, current_sr, stream_rate, resampler
            if out_stream is not None:
                try:
                    # stop() blocks until PortAudio's internal buffer drains
                    # — the device is genuinely free only after this returns.
                    out_stream.stop()
                    out_stream.close()
                except Exception:
                    pass
                out_stream = None
                current_sr = None
                stream_rate = None
                resampler = None  # a new response gets a fresh filter state
                self._playback_idle.set()
            elif release and self._post_playback_state is not None:
                # The release of a reply that never got a stream (the device
                # refused it), with nothing more queued: this thread holds
                # no device, so say so. `response_start` cleared the flag,
                # and only the branch above sets it again: left cleared,
                # every music_start after a reply the device refused waited
                # out its speaker wait and was dropped — the music never
                # came back.
                self._playback_idle.set()
            if not release:
                # A reset before the next chunk's stream opens (a new rate,
                # or the first chunk of a reply): more audio is about to
                # play, so whatever response_end deferred until the drain
                # is not due yet. Released here, it opened the follow-up
                # capture while the question was still being asked whenever
                # the reply's response_end was handled before its first
                # chunk was taken (a short reply in one burst; a prebuffer
                # flushed by response_end).
                return
            # If `response_end` deferred its LED + response_done release
            # because audio was still draining, fire it now — `out_stream.stop()`
            # has just blocked until the speaker actually clocked out the
            # last samples, so the user sees green for the full audible
            # duration of the response.
            pending = self._post_playback_state
            if pending is not None:
                self._post_playback_state = None
                if pending == "listening":
                    self._leds.set_state("listening")
                else:
                    self._settle_ring()
                self.response_done.set()

        def open_stream(src_sr: int) -> bool:
            """Open the output device for a pipeline sourced at ``src_sr``.
            Returns False if the device couldn't be opened at all — the
            caller then drops the chunk rather than crashing the thread."""
            nonlocal out_stream, current_sr, stream_rate, resampler
            # Leave `latency` unset — PortAudio uses the device's default
            # 'high', well-tested against the HAT's I2S duplex (an explicit
            # latency=0.4 once made TTS chop worse). Server-side
            # sentence pipelining handles the inter-sentence gap.
            rate = src_sr if device_rate is None else device_rate
            self._room_yield()
            try:
                out_stream = debug_audio.output_stream(
                    sd,
                    samplerate=rate, channels=1, dtype="int16",
                    device=self.cfg.output_device,
                )
                out_stream.start()
            except Exception as e:
                if device_rate is None:
                    log.warning("opening output stream at %d Hz failed: %s", rate, e)
                    out_stream = None
                    return False
                # A USB UAC device may reject our preferred rate — fall back
                # to its advertised default and resample to that instead, so
                # a rate mismatch never leaves the assistant silent.
                try:
                    info = sd.query_devices(self.cfg.output_device, "output")
                    rate = int(info["default_samplerate"])
                except Exception:
                    rate = 48_000
                log.warning(
                    "output open at %d Hz failed (%s); falling back to device "
                    "default %d Hz", device_rate, e, rate,
                )
                try:
                    out_stream = debug_audio.output_stream(
                        sd,
                        samplerate=rate, channels=1, dtype="int16",
                        device=self.cfg.output_device,
                    )
                    out_stream.start()
                except Exception as e2:
                    log.warning("output fallback open at %d Hz failed: %s", rate, e2)
                    out_stream = None
                    return False
            stream_rate = rate
            current_sr = src_sr
            resampler = StreamingResampler(src_sr, rate) if rate != src_sr else None
            self._playback_idle.clear()
            if self.dropin_active.is_set():
                # Diagnostic: PortAudio's chosen OUTPUT latency is a prime
                # suspect for the drop-in audio lag (it defaults to 'high').
                try:
                    log.info(
                        "drop-in: output stream open at %d Hz, PortAudio latency=%.3fs",
                        rate, float(out_stream.latency),
                    )
                except Exception:
                    pass
            log.info(
                "opening output stream at %d Hz (src=%d Hz, device=%s%s)",
                rate, src_sr, self.cfg.output_device,
                "" if resampler is None else ", resampling",
            )
            return True

        try:
            # Tracks the last time we logged a "queue drained mid-response"
            # warning, rate-limited so a continuous starvation event
            # doesn't spam the journal at 10 Hz.
            last_starvation_log = 0.0
            # A reply gone quiet mid-response (`REPLY_QUIET_RING_SEC`):
            # when its audio ran out, and whether the ring was handed to
            # "thinking" for it.
            starved_since: float | None = None
            quiet_ring = False
            # The response the stall is counted for (`_response_starts`):
            # a new response_start starts the count again.
            starved_for = getattr(self, "_response_starts", 0)
            while not self.shutdown_event.is_set():
                try:
                    sr, data = self.playback_q.get(timeout=0.1)
                except queue.Empty:
                    # Release the output device while idle so mpg123 (music
                    # playback) can claim it. Pi OS Lite has no software
                    # mixer, so only one process can hold the ALSA card at
                    # a time. We re-open lazily on the next audio chunk.
                    #
                    # EXCEPT during a drop-in: peer audio is intermittent
                    # (gaps when the other side is silent), so releasing the
                    # card between chunks would thrash the device open/closed
                    # for the whole call. Keep it open until the call ends.
                    #
                    # This is also where a release response_end deferred
                    # until the drain fires (`close_stream`): everything has
                    # played. Not while anything is queued — a response_end
                    # that flushed the receiver's prebuffer may have just
                    # queued its audio — and with no stream open too, when
                    # the reply never got one (the device refused it), so the
                    # turn never waits on a drain that is not coming.
                    if (
                        not self.playback_active.is_set()
                        and not self.dropin_active.is_set()
                    ):
                        starved_since, quiet_ring = None, False
                        if self.playback_q.empty() and (
                            out_stream is not None
                            or self._post_playback_state is not None
                        ):
                            close_stream()
                    elif out_stream is not None and self.playback_active.is_set():
                        # Direct evidence of TTS chop: stream is open,
                        # playback_active is still set (response_end
                        # hasn't arrived), but the queue just ran dry.
                        # PortAudio's internal buffer is going to underrun
                        # any moment. Rate-limit at 1/sec because while
                        # we're starved this branch fires every 100ms.
                        now = time.monotonic()
                        starts = getattr(self, "_response_starts", 0)
                        if starts != starved_for:
                            # A new response: its own stall, from now.
                            starved_for, starved_since, quiet_ring = starts, None, False
                        if starved_since is None:
                            starved_since = now
                        if quiet_ring:
                            continue
                        if (
                            now - starved_since >= self.REPLY_QUIET_RING_SEC
                            and not self.dropin_active.is_set()
                        ):
                            # Not a glitch: the core said a line ahead of
                            # its answer ("Just a moment, I'm waking up my
                            # language model.") and is still working it
                            # out. The ring stops showing speech nobody
                            # hears (a blue pulse for minutes, 2026-11-28)
                            # and shows the core thinking until the answer
                            # speaks or the turn ends.
                            quiet_ring = True
                            self._leds.set_state_if("speaking", "thinking")
                            log.info(
                                "reply paused mid-response for %.1fs; the server "
                                "is still working on it (thinking ring)",
                                now - starved_since,
                            )
                            continue
                        if now - last_starvation_log > 1.0:
                            log.warning(
                                "playback queue drained mid-response — TTS bytes "
                                "arriving slower than playback consumes them. "
                                "Expect audio glitch."
                            )
                            last_starvation_log = now
                    continue

                starved_since = None
                if quiet_ring:
                    # The answer is here: the ring speaks again.
                    quiet_ring = False
                    self._leds.set_state_if("thinking", "speaking")

                if self.stop_playback.is_set():
                    self._drain_playback_q()
                    self.stop_playback.clear()
                    continue

                if sr != current_sr:
                    close_stream(release=False)
                    if not open_stream(sr):
                        continue  # device unavailable; drop this chunk

                # Resample to the device rate when the profile pins one;
                # `process` may return b"" while the FIR primes on the first
                # chunk (next chunk releases it).
                out = resampler.process(data) if resampler is not None else data
                if not out:
                    continue

                # Make-up gain for quiet TTS, hard-clipped so a peak can't
                # wrap/distort. Done in float to avoid double quantization.
                if gain != 1.0:
                    boosted = np.frombuffer(out, dtype=np.int16).astype(np.float32) * gain
                    out = np.clip(boosted, -32768, 32767).astype(np.int16).tobytes()

                # Slice writes so a barge-in stop has a ~100 ms upper bound
                # on how much queued audio still plays. Granularity is in the
                # OUTPUT (device) rate since `out` is already post-resample.
                slice_bytes = stream_rate * 2 // 10  # 100 ms @ int16 mono
                i = 0
                while i < len(out):
                    if self.stop_playback.is_set() or self.shutdown_event.is_set():
                        break
                    chunk = out[i : i + slice_bytes]
                    try:
                        out_stream.write(chunk)
                    except Exception as e:
                        log.warning("playback write failed: %s", e)
                        break
                    i += slice_bytes
        finally:
            close_stream()

    # ── Noise-gate auto-calibration ────────────────────────────────────

    # Threshold tighter than this would gate out most conversational
    # speech (around -30 dBFS at typical mic distance). Hard-coded
    # because it's a sanity belt against contaminated calibrations,
    # not a knob the user should be tuning.
    _NOISE_GATE_SAFETY_CAP_DBFS = -28.0

    def _derive_threshold(self, samples: list[float]) -> float | None:
        """Compute a noise-gate threshold from a list of frame dBFS values.

        Uses the median — robust against brief speech contamination in
        the sample (e.g., the user said "Hey Jarvis" while the wake
        model was still loading and the calibration window swallowed
        those frames). p95 was the original choice because it tracks
        louder *ambient* noises (HVAC cycles, fridge) but it gets
        fooled by even a 1 second speech outlier in a 5 second sample.
        Periodic recalibration with the 30 s rolling buffer + EWMA
        catches the louder ambient noises over time without
        single-sample fragility.

        Returns None when the result is suspect — too few samples to
        be statistically meaningful, or a derived threshold above
        ``_NOISE_GATE_SAFETY_CAP_DBFS`` (which would silently break
        endpointing). The caller treats None as "skip this round, keep
        the existing threshold."
        """
        finite = [s for s in samples if s != float("-inf")]
        if len(finite) < 50:  # ~1.5 s at 30 ms/frame — too few to trust
            return None
        finite.sort()
        median = finite[len(finite) // 2]
        threshold = median + self.cfg.noise_gate_calibration_margin_db
        if threshold > self._NOISE_GATE_SAFETY_CAP_DBFS:
            return None
        return threshold

    def _sample_ambient_median_dbfs(self, sample_sec: float) -> float:
        """Drain raw_q for ``sample_sec`` of ambient and return the
        median dBFS. Used by the mic-gain auto-tune as its measurement
        callback. Returns -inf if no usable samples arrived."""
        target_count = max(10, int(sample_sec * 1000 / FRAME_MS))
        deadline = time.monotonic() + sample_sec + 1.5
        samples: list[float] = []
        while len(samples) < target_count and time.monotonic() < deadline:
            try:
                frame = self.raw_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if self.shutdown_event.is_set():
                break
            samples.append(_frame_dbfs(frame))
        finite = [s for s in samples if s != float("-inf")]
        if not finite:
            return float("-inf")
        finite.sort()
        return finite[len(finite) // 2]

    def _calibrate_mic_gain_initial(self) -> None:
        """One-time hardware-gain calibration before the noise-gate
        software-threshold calibration.

        Runs first because the noise-gate calibration *trusts* its
        ambient sample to derive the threshold. If hardware mic gain is
        wrong (PGA way too high, ambient at -10 dBFS), the noise-gate
        derivation hits its safety cap and falls back to a default that
        doesn't actually fit the room — and VAD then chews through 100%
        gate-passing frames forever.

        Bisect/interpolate the ALSA PGA Capture Volume until ambient
        lands inside ``mic_gain.target_dbfs ± tolerance_db``. Each
        iteration drains the mic queue (so the new gain shows in the
        sample, not the old buffered frames) and re-samples.

        No-op when ``mic_gain.enabled = false``, when amixer isn't
        installed, or when no recognized capture control exists on the
        configured card. The noise-gate calibration runs anyway.
        """
        if not self.cfg.mic_gain_enabled:
            return
        from satellite.mic_gain import tune_to_target

        def sample() -> float:
            # Drain stale frames first — anything currently in raw_q was
            # captured at the *previous* PGA setting and would skew the
            # next measurement. Then wait briefly so the new gain
            # propagates through sounddevice's input buffer before we
            # start consuming.
            self._drain_mic()
            time.sleep(0.15)
            return self._sample_ambient_median_dbfs(self.cfg.mic_gain_sample_sec)

        try:
            tune_to_target(
                sample_fn=sample,
                card=self.cfg.mic_gain_card,
                control_name=self.cfg.mic_gain_control,
                target_dbfs=self.cfg.mic_gain_target_dbfs,
                tolerance_db=self.cfg.mic_gain_tolerance_db,
                pga_min=self.cfg.mic_gain_pga_min,
                pga_max=self.cfg.mic_gain_pga_max,
            )
        except Exception as e:
            # Audio calibration is best-effort; never break boot.
            log.warning("mic-gain auto-tune raised: %s — continuing", e)

    def _calibrate_noise_gate_initial(self) -> None:
        """One-time calibration on satellite boot.

        Drains a few seconds of ambient audio from the input queue and
        derives the noise-gate threshold from it. Runs in the mic
        thread *while the wake-word model is still loading* — the
        sounddevice callback has been pushing frames into ``raw_q``
        since `_start_mic` was called, so by the time the wake model
        finishes (~10–15 s on Pi Zero 2 W), there's plenty of ambient
        material waiting. We just sample the first few seconds.

        No-op when ``noise_gate.auto_calibrate = false`` in config.
        """
        if not self.cfg.noise_gate_auto_calibrate:
            return

        target_count = int(
            self.cfg.noise_gate_calibration_sample_sec * 1000 / FRAME_MS
        )
        deadline = time.monotonic() + self.cfg.noise_gate_calibration_sample_sec + 2.0
        samples: list[float] = []
        while len(samples) < target_count and time.monotonic() < deadline:
            try:
                frame = self.raw_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if self.shutdown_event.is_set():
                return
            samples.append(_frame_dbfs(frame))

        derived = self._derive_threshold(samples)
        if derived is None:
            # Either too few samples or the result hit the safety cap
            # (sample looked contaminated with speech). Surface the
            # actual stats so the user can tell which case they're in.
            finite = [s for s in samples if s != float("-inf")]
            if finite:
                finite.sort()
                median = finite[len(finite) // 2]
                p95 = finite[int(0.95 * (len(finite) - 1))]
                log.info(
                    "noise gate: boot calibration deferred (median=%.1f "
                    "p95=%.1f + margin %.1f = %.1f dBFS, would-be threshold "
                    "tighter than safety cap %.1f dBFS — sample looks "
                    "contaminated). Keeping default %.1f dBFS until rolling "
                    "recalibration adapts.",
                    median, p95,
                    self.cfg.noise_gate_calibration_margin_db,
                    median + self.cfg.noise_gate_calibration_margin_db,
                    self._NOISE_GATE_SAFETY_CAP_DBFS,
                    self.cfg.noise_gate_dbfs,
                )
            else:
                log.info(
                    "noise gate: boot calibration deferred (only %d "
                    "non-silent samples in window — too few to derive a "
                    "threshold). Keeping default %.1f dBFS.",
                    len(samples), self.cfg.noise_gate_dbfs,
                )
            return
        log.info(
            "noise gate calibrated: %.1f → %.1f dBFS (sampled %d frames)",
            self.cfg.noise_gate_dbfs, derived, len(samples),
        )
        self.cfg.noise_gate_dbfs = derived

    def _maybe_recalibrate(self, samples: list[float]) -> None:
        """Periodic / event-triggered recalibration via EWMA so a
        single transient (one HVAC cycle, a passing motorcycle) doesn't
        slam the threshold to a wildly different value.

        ``new = 0.7 * old + 0.3 * derived``. Reaches steady state in
        ~5 cycles of disagreement, fast enough to track real ambient
        shifts (windows opened, washing machine started, season change)
        without overreacting to single events.
        """
        if not self.cfg.noise_gate_auto_calibrate:
            return
        derived = self._derive_threshold(samples)
        if derived is None:
            return
        old = self.cfg.noise_gate_dbfs
        smoothed = 0.7 * old + 0.3 * derived
        # Only log + apply when the change is meaningful — avoids spam
        # in the journal during steady state.
        if abs(smoothed - old) < 1.0:
            return
        log.info(
            "noise gate auto-tune: %.1f → %.1f dBFS (target derived from %d samples: %.1f)",
            old, smoothed, len(samples), derived,
        )
        self.cfg.noise_gate_dbfs = smoothed

    # ── WiFi self-heal ─────────────────────────────────────────────────

    def _check_wifi_link(self) -> dict[str, Any] | None:
        """Run `iw dev wlan0 link` and parse rx/tx bitrate + SSID.

        Returns ``None`` when iw isn't installed or the call fails.
        Otherwise a dict with rx_mbits / tx_mbits / ssid / signal_dbm (any
        of which may be None: all of them when wlan0 isn't associated, the
        "Not connected." case) and ``mode`` ("managed", or "ap" when the
        radio is hosting an access point — see `_parse_iw_link`).

        Used by the WiFi watcher and also by the post-reassociate
        re-sample. Both code paths tolerate None — they just skip the
        round and try again on the next tick.
        """
        try:
            result = subprocess.run(
                ["iw", "dev", "wlan0", "link"],
                capture_output=True, text=True, timeout=5.0,
            )
        except FileNotFoundError:
            log.warning("wifi watcher: `iw` not installed; disabling further checks")
            self.cfg.wifi_enabled = False
            return None
        except subprocess.TimeoutExpired:
            log.warning("wifi watcher: `iw dev wlan0 link` timed out")
            return None
        if result.returncode != 0:
            return None
        return _parse_iw_link(result.stdout or "", self._wifi_mode)

    def _wifi_mode(self) -> str | None:
        """``"ap"`` when the radio is hosting an access point, ``"managed"``
        when it is a client, None when ``iw`` would not say. Asked only
        when ``iw dev wlan0 link`` says "Not connected" — which is also what
        it says while the radio hosts the setup hotspot."""
        try:
            r = subprocess.run(
                ["iw", "dev", "wlan0", "info"],
                capture_output=True, text=True, timeout=5.0,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode != 0:
            return None
        m = _IW_TYPE_RE.search(r.stdout or "")
        if not m:
            return None
        kind = m.group(1).lower()
        return "ap" if kind == "ap" else kind[:16]

    def _nm_manages_wifi(self) -> bool:
        """Whether NetworkManager owns wlan0 on this device.

        A portal-onboarded satellite is NM end to end - the setup AP is an
        NM access-point profile, and the join is `nmcli device wifi
        connect`. Under NM, wpa_supplicant is driven over D-Bus and wpa_cli
        usually cannot reach its control socket at all, so the reassociate
        below is a no-op on exactly the devices the portal creates.

        Why it said no is kept in ``_nm_probe_note`` (nmcli missing, timed
        out, NetworkManager not running, wlan0 unmanaged or not listed), for
        :meth:`_wifi_stack` and the log.
        """
        self._nm_probe_note = None
        try:
            r = subprocess.run(
                ["nmcli", "-t", "-f", "DEVICE,STATE", "device", "status"],
                capture_output=True, text=True, timeout=NMCLI_STATUS_TIMEOUT_SEC,
            )
        except FileNotFoundError:
            self._nm_probe_note = "no nmcli"
            return False
        except subprocess.TimeoutExpired:
            self._nm_probe_note = f"nmcli did not answer within {NMCLI_STATUS_TIMEOUT_SEC:.0f} s"
            return False
        except (OSError, subprocess.SubprocessError) as e:
            self._nm_probe_note = f"nmcli: {e}"
            return False
        if r.returncode != 0:
            err = ((r.stderr or "") + (r.stdout or "")).strip().splitlines()
            self._nm_probe_note = f"nmcli rc={r.returncode}" + (f": {err[-1][:160]}" if err else "")
            return False
        for line in (r.stdout or "").splitlines():
            device, _, state = line.partition(":")
            if device.strip() == "wlan0":
                if state.strip() == "unmanaged":
                    self._nm_probe_note = "NetworkManager lists wlan0 as unmanaged"
                    return False
                return True
        self._nm_probe_note = "NetworkManager does not list wlan0"
        return False

    _nm_probe_note: str | None = None
    _wifi_stack_said: str | None = None

    def _wifi_stack(self) -> str:
        """Which network stack owns wlan0, for the link recovery (S2-15).

        * ``"nm"``: NetworkManager answers and manages wlan0.
        * ``"wpa_supplicant"``: a wpa_supplicant with its own control socket
          for wlan0 (``/run/wpa_supplicant/wlan0``), the one thing
          ``wpa_cli -i wlan0`` can talk to. NetworkManager's supplicant has
          no such socket (it is driven over D-Bus): wpa_cli then fails with
          "Failed to connect to non-global ctrl_ifname: wlan0", which is
          what the Mac test sitting's Pi logged on every recovery.
        * ``"nm_unreachable"``: no such socket, but NetworkManager is on this
          image and did not answer (or called wlan0 unmanaged).
        * ``"other"``: neither (systemd-networkd, iwd, ...): nothing here
          can reconnect it; the self-check's restart is what brings it back.
        * ``"unknown"``: the socket folder can't be read by this account:
          wpa_cli is tried as before.
        """
        if self._nm_manages_wifi():
            return "nm"
        sock = _wpa_ctrl_socket("wlan0")
        if sock is True:
            return "wpa_supplicant"
        if sock is None:
            return "unknown"
        if _nm_installed():
            return "nm_unreachable"
        return "other"

    def _reconnect_wifi_nm(self) -> bool:
        """Bring the HOUSE network back, through NetworkManager.

        NM normally reconnects on its own; this is for the case where it has
        given up, which is what leaves a satellite with no address at all -
        `hostname -I` empty, nothing reaching the core, and every surface an
        operator can see reporting something else entirely.

        Never "whatever NetworkManager picks": `nmcli device connect wlan0`
        lets it choose any available profile, and the setup hotspot's
        always is — a satellite that lost its router recovered onto its own
        setup network and stayed there for 18 days (2026-10-12). What runs
        is decided by `wifi_profiles.plan_recovery`: the home profile by
        name where the sudoers allows it, the old command only where it
        cannot land on an access point, and nothing at all while the link
        is up and the house network is not in the last scan.
        """
        link = self._check_wifi_link() if self.cfg.wifi_enabled else None
        associated = bool(link and link.get("rx_mbits") is not None) or bool(
            link and link.get("ssid")
        )
        ap_active = bool(link and link.get("mode") == "ap")
        last_ssid = (self._last_wifi_link or {}).get("ssid") or (link or {}).get("ssid")
        plan = wifi_profiles.plan_recovery(
            wifi_profiles.list_wifi_profiles(),
            visible=wifi_profiles.visible_ssids(),
            associated=associated,
            ap_active=ap_active,
            last_ssid=last_ssid,
        )
        if not plan.steps:
            log.warning("wifi recovery not run: %s", plan.reason)
            return False
        log.info("wifi recovery: %s", plan.reason)
        for i, step in enumerate(plan.steps):
            try:
                r = subprocess.run(
                    ["sudo", "-n", *step.argv],
                    capture_output=True, text=True, timeout=NMCLI_UP_TIMEOUT_SEC,
                )
            except subprocess.TimeoutExpired as e:
                log.warning("wifi recovery (%s): %s", step.label, e)
                return self._wifi_reset_radio(f"`nmcli {step.label}` timed out", associated, ap_active)
            except (OSError, subprocess.SubprocessError) as e:
                log.warning("wifi recovery (%s): %s", step.label, e)
                return False
            if r.returncode == 0:
                log.info("wifi recovery: nmcli %s: OK", step.label)
                return True
            err = (r.stderr or "").strip()
            if _sudo_refused(err) and i + 1 < len(plan.steps):
                # This unit's sudoers predates the command: the next step
                # is the one it allows.
                log.info("wifi recovery: sudo does not allow `nmcli %s` on this unit; "
                         "trying the next way", step.label)
                continue
            log.warning(
                "wifi recovery: nmcli %s failed: rc=%d stderr=%r%s",
                step.label, r.returncode, err,
                " (check the sudoers entry: `sudo -n " + " ".join(step.argv)
                + "` must run without prompting)" if _sudo_refused(err) else "",
            )
            if _sudo_refused(err):
                return False
            # The router may have changed its security since setup: look
            # before cycling the radio, which cannot fix that.
            adapted = self._wifi_adapt(associated, ap_active)
            if adapted is not None:
                return adapted
            return self._wifi_reset_radio(
                f"`nmcli {step.label}` failed (rc={r.returncode})", associated, ap_active,
            )
        return False

    # ── The router changed its security ──────────────────────────────
    #: Plain words for a security change no profile edit can fix (WPA3-only
    #: on a Pi Zero 2 W ...), or None. Feeds the self-check (no reboots,
    #: a rescan every few minutes), the health record and the ring.
    _wifi_mismatch: str | None = None
    _wifi_adapt_missing_said: bool = False

    def _wifi_mismatch_set(self, words: str, kind: str) -> None:
        if self._wifi_mismatch == words:
            return
        self._wifi_mismatch = words
        log.error("wifi: %s - not rebooting over it; rescanning every %.0f min",
                  words, wifi_adapt.MISMATCH_RETRY_SEC / 60)
        last = getattr(self, "_last_health", None)
        if last is not None:
            last.note_action("wifi_mismatch", f"{kind}: {words}")
        # Red, not the no-server white: this one needs the router changed.
        _setup_status("join-failed")
        _note_problem(self, "wifi_join_failed")

    def _wifi_mismatch_clear(self, why: str) -> None:
        if self._wifi_mismatch is None:
            return
        log.info("wifi: the router mismatch is over (%s)", why)
        self._wifi_mismatch = None

    def _wifi_adapt(self, associated: bool, ap_active: bool) -> bool | None:
        """Run the security check (satellite/scripts/domovoi-wifi-adapt).
        True/False when it decided the outcome (joined; or a mismatch no
        change can fix, recorded); None when the radio reset should run as
        before (nothing to change, the router not in the scan, no helper)."""
        if associated or ap_active:
            return None
        if not WIFI_ADAPT_HELPER.exists():
            if not self._wifi_adapt_missing_said:
                self._wifi_adapt_missing_said = True
                log.info("wifi recovery: no %s on this unit (cards prepared before "
                         "2026-10-22); the router's security is checked at boot only",
                         WIFI_ADAPT_HELPER)
            return None
        try:
            r = subprocess.run(
                ["sudo", "-n", str(WIFI_ADAPT_HELPER)],
                capture_output=True, text=True, timeout=WIFI_ADAPT_TIMEOUT_SEC,
            )
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("wifi recovery (security check): %s", e)
            return None
        lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
        for ln in lines[:-1]:
            log.info("wifi recovery (security check): %s", ln[:300])
        state, kind = wifi_adapt.parse_result(lines[-1] if lines else "")
        if r.returncode == 0 and state in ("adapted", "connected"):
            log.info("wifi recovery: the router's security %s; joined",
                     "changed and the house profile followed" if state == "adapted"
                     else "check found the link up")
            self._wifi_mismatch_clear("joined")
            return True
        if r.returncode == 7 and kind in wifi_adapt.MISMATCH_WORDS:
            self._wifi_mismatch_set(wifi_adapt.MISMATCH_WORDS[kind], kind)
            return False
        if _sudo_refused(r.stderr or ""):
            log.warning("wifi recovery: sudo does not allow %s (check the sudoers "
                        "entry)", WIFI_ADAPT_HELPER)
            return None
        # Anything else: the router is not a mismatch (any more).
        self._wifi_mismatch_clear(f"the security check says {state or 'nothing'}")
        return None

    _wifi_reset_missing_said: bool = False

    def _wifi_reset_radio(self, why: str, associated: bool, ap_active: bool) -> bool:
        """The next rung when bringing the house network back by name timed
        out or failed: the radio off and on, then the house profile again,
        through the argv-less root helper (satellite/scripts/domovoi-wifi-reset,
        cards prepared from 2026-10-17 on). A brcmfmac radio that has stopped
        associating at the edge of range is what this clears; the office unit
        at -77 dBm timed out `nmcli connection up` again and again and only a
        reboot brought it back (2026-10-17).

        Only for a link that is genuinely down: never while the radio is
        associated (that would drop a working link) and never while it hosts
        the setup hotspot (the helper refuses anyway while that profile is
        saved). False, and said once, on a unit without the helper."""
        if associated or ap_active:
            return False
        # `iw` may not have been asked (the watcher off, or no iw): then
        # NetworkManager's own word decides. Connected means not down.
        if health.nm_connected(health.read_nm_state()) is True:
            log.info("wifi recovery: %s, but NetworkManager says connected; not "
                     "turning the radio off", why)
            return False
        if not _wifi_reset_helper_installed(self.cfg):
            if not self._wifi_reset_missing_said:
                self._wifi_reset_missing_said = True
                log.warning(
                    "wifi recovery: %s, and this unit has no %s to turn the radio "
                    "off and on (cards prepared before 2026-10-17; PROVISIONING.md "
                    "§8.3) - the next recovery tries again, then a reboot",
                    why, WIFI_RESET_HELPER,
                )
            return False
        log.warning("wifi recovery: %s; turning the radio off and on, then the house "
                    "network again (%s)", why, WIFI_RESET_HELPER)
        try:
            r = subprocess.run(
                ["sudo", "-n", str(WIFI_RESET_HELPER)],
                capture_output=True, text=True, timeout=WIFI_RESET_TIMEOUT_SEC,
            )
        except (OSError, subprocess.SubprocessError) as e:
            log.warning("wifi recovery (radio reset): %s", e)
            return False
        if r.returncode == 0:
            log.info("wifi recovery: radio reset + house network: OK")
            return True
        out = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        log.warning(
            "wifi recovery: radio reset failed: rc=%d %s%s", r.returncode,
            out[-1][:200] if out else "",
            " (check the sudoers entry for " + str(WIFI_RESET_HELPER) + ")"
            if _sudo_refused(r.stderr or "") else "",
        )
        return False

    def _reassociate_wifi(self) -> bool:
        """Recover the Wi-Fi link, by whichever mechanism owns it.

        NetworkManager first when it manages the device: `wpa_cli` cannot
        talk to an NM-driven supplicant, so on a portal-onboarded satellite
        the wpa_supplicant path below simply fails every time.

        Returns True when wpa_cli prints OK. False on any failure —
        sudo prompt (sudoers entry missing or wrong path), wpa_cli
        unavailable, command timeout, non-zero exit. Callers treat
        False as "give up this round, the next watcher tick will
        retry after cooldown."

        Both the autonomous watcher and the voice-triggered path
        ("Hey Jarvis, fix the wifi") call this directly. The watcher
        owns its own cooldown bookkeeping; voice deliberately bypasses
        cooldown — user intent overrides the safety throttle.
        """
        # Shared by every caller (the watcher, the health self-check, a
        # voice request): each loop honours the other's last recovery, so
        # they never take turns tearing the link down seconds apart.
        self._last_reassociate_at = time.monotonic()
        # Which stack owns wlan0 (NetworkManager first, via _nm_manages_wifi).
        stack = self._wifi_stack()
        if stack == "nm":
            return self._reconnect_wifi_nm()
        if stack in ("nm_unreachable", "other"):
            return self._recover_wifi_without_wpa_cli(stack)
        try:
            result = subprocess.run(
                ["sudo", "-n", "/usr/sbin/wpa_cli", "-i", "wlan0", "reassociate"],
                capture_output=True, text=True, timeout=5.0,
            )
        except FileNotFoundError as e:
            log.warning("wpa_cli reassociate: missing binary (%s)", e)
            return False
        except subprocess.TimeoutExpired:
            log.warning("wpa_cli reassociate: timed out after 5s")
            return False
        if result.returncode == 0 and "OK" in result.stdout:
            log.info("wpa_cli reassociate: OK")
            return True
        log.warning(
            "wpa_cli reassociate failed: rc=%d stdout=%r stderr=%r. "
            "Check the sudoers entry from PROVISIONING.md step 6.7 — "
            "`sudo -n /usr/sbin/wpa_cli -i wlan0 reassociate` should "
            "print OK without prompting for a password.",
            result.returncode, result.stdout.strip(), result.stderr.strip(),
        )
        return False

    def _recover_wifi_without_wpa_cli(self, stack: str) -> bool:
        """The link recovery where ``wpa_cli`` can't work (S2-15): never
        run it there, say once why, and on NetworkManager's image try the
        radio reset (it goes through nmcli, so it helps only once
        NetworkManager answers again, and it never touches a link that is
        associated). False otherwise: the self-check counts the failure and
        brings its restart forward, which is what restores a stack nobody
        here can drive."""
        why = self._nm_probe_note or "unknown"
        if stack == "nm_unreachable":
            words = (f"NetworkManager runs this room's network but did not answer ({why}); "
                     "wpa_cli can't reach its supplicant")
        else:
            words = (f"this room's network is run by neither NetworkManager ({why}) nor a "
                     "wpa_supplicant with its own control socket; nothing here can reconnect it")
        if self._wifi_stack_said != words:
            self._wifi_stack_said = words
            log.warning("wifi recovery: %s", words)
        if stack != "nm_unreachable":
            return False
        link = self._check_wifi_link() if self.cfg.wifi_enabled else None
        associated = bool(link and link.get("rx_mbits") is not None) or bool(link and link.get("ssid"))
        ap_active = bool(link and link.get("mode") == "ap")
        return self._wifi_reset_radio("NetworkManager did not answer", associated, ap_active)

    @property
    def _platform(self) -> "engine_platform.Platform":
        """This engine's platform seams (satellite/engine_platform.py): the
        player argv, the volume control, how it restarts itself. Made on
        first use, so a Satellite a test builds without __init__ has them
        too; a Pi gets exactly what it always had."""
        plat = self.__dict__.get("_platform_seams")
        if plat is None:
            plat = engine_platform.for_profile(self.cfg, request_exit=self._request_exit)
            self.__dict__["_platform_seams"] = plat
        return plat

    def _request_exit(self, code: int) -> None:
        """End the process with ``code`` once shutdown has run. A laptop
        restarts itself this way (engine_platform.EXIT_RESTART): its unit
        starts the engine again, and no privilege is needed."""
        self.exit_code = code
        self.shutdown_event.set()
        loop = getattr(self, "loop", None)
        event = getattr(self, "_async_shutdown", None)
        if loop is not None and event is not None:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def _restart_service(self) -> bool:
        """Restart this satellite's own service to apply a config change
        that needs a fresh process (e.g. an audio-device or LED change
        pushed from the web UI), or new code.

        A Pi runs `sudo -n /usr/bin/systemctl --no-block restart
        domovoi-satellite.service` (the self-restart sudoers line in
        `satellite/PROVISIONING.md`); a laptop exits with
        engine_platform.EXIT_RESTART and its unit starts it again. Returns
        True when the restart is on its way, False when it could not be
        asked for (a missing sudoers line, a missing binary, a timeout).
        """
        return self._platform.service.restart()

    def _emit_wifi_status(self, link: dict[str, Any]) -> None:
        """Push the latest link sample to the server. No-op when
        the WS isn't connected (the bridge silently drops). Server
        caches per-room so WifiHandler's diagnostic path can answer
        "how's your wifi" without a round-trip."""
        # The health sample carries the latest link reading rather than
        # running `iw` a second time.
        self._last_wifi_link = {
            "rx_mbits": link.get("rx_mbits"),
            "tx_mbits": link.get("tx_mbits"),
            "ssid": link.get("ssid"),
            "signal_dbm": link.get("signal_dbm"),
            "mode": link.get("mode"),
        }
        # `signal_dbm` and `mode` are new keys on an existing message: an
        # older core reads the three it knows and ignores them.
        self._emit_text({
            "type": "wifi_status",
            "rx_mbits": link.get("rx_mbits"),
            "tx_mbits": link.get("tx_mbits"),
            "ssid": link.get("ssid"),
            "signal_dbm": link.get("signal_dbm"),
            "mode": link.get("mode"),
        })

    # ── Health monitor ────────────────────────────────────────────────
    # One thread, ticking every 30 s and sampling every [health]
    # sample_interval_sec (60 s). Its own thread rather than a hook in the
    # Wi-Fi watcher's tick: that watcher exits when `iw` is missing or
    # [wifi] enabled=false, and a unit without Wi-Fi still has a mic, a
    # memory budget and a core to lose. The sample and the self-check table
    # live in satellite/health.py; the spool in satellite/log_spool.py.
    # This is the wiring: what the client knows about itself goes into the
    # sample, and what the table decides is acted on here.

    _health_thread: threading.Thread | None = None
    _mic_frames_total: int = 0
    _wake_heartbeat: float | None = None
    _reconnects: int = 0
    _session_ready_seen: bool = False
    _last_wifi_link: dict[str, Any] | None = None
    _prev_health: dict[str, Any] | None = None
    _health_sampler: "health.Sampler | None" = None
    _last_health: "health.LastHealth | None" = None
    _health_last_sample: dict[str, Any] | None = None
    _health_last_tick: float | None = None
    _health_last_sample_at: float | None = None
    _health_last_frames: int = 0
    _health_prev_frames: int = 0
    _health_mic_silent_since: float | None = None
    _health_mic_reopened_at: float | None = None
    _health_last_wifi_recovery: float | None = None
    # Failed self-check link recoveries since the server was last reachable.
    _health_recovery_failures: int = 0
    _health_last_reboot_note: float | None = None
    # When the wake-stall self-check last flagged (None: not this stall).
    _health_wake_stall_noted: float | None = None
    _health_last_push: float = 0.0
    _health_samples: int = 0
    _health_process_started: float | None = None
    _last_server_error: str | None = None
    # Since when the client has been idle (monotonic; None: busy at the
    # last check). See CheckInput.idle_for.
    _health_idle_since: float | None = None
    # Two consecutive observations before any self-check acts, and at most
    # three self-restarts an hour across lives (satellite/health.py).
    _health_persistence: "health.Persistence | None" = None
    _health_budget: "health.RestartBudget | None" = None
    # When a held-back (budget-spent) check last said so, per check.
    _health_suppressed_said: dict[str, float] | None = None
    # When any Wi-Fi recovery last ran — the watcher's, the self-check's or
    # a voice-asked one — so the two loops never take turns tearing the
    # link down seconds apart. Stamped by `_reassociate_wifi`.
    _last_reassociate_at: float | None = None

    def _no_server_since(self) -> float | None:
        """Since when this process has had no socket to the core: the end
        of the last session, or the process start when it never had one.
        None while a socket is open — accepted or not yet: the core took
        the connection, so the network path demonstrably works, and the
        window between `hello` (which clears `_ws_disconnected_since`) and
        `ready` must not fall through to the process start (that read as
        "no server for days" during every reconnect of a long-lived
        process, with whatever stale gateway reading the last sample had).
        A process that boots into a dead network has never had a session
        to lose, and its outage still counts — `_ws_disconnected_since` is
        only stamped when a session ends."""
        if self.ws is not None:
            return None
        if self._ws_disconnected_since is not None:
            return self._ws_disconnected_since
        return self._health_process_started

    def _health_mic_expected(self) -> bool:
        """The capture stream should be delivering frames: the voice stack
        was started and the voice gate is open. The gate is the one place
        capture is stopped on purpose (an approval refusal that could not
        be written down); nothing else pauses it — not playback, music,
        barge-in, chat or a drop-in call, all of which read the same live
        stream. A stream that is None here (a reopen that failed) is one
        that should be live and is not."""
        return bool(
            self._voice_input_started
            and not getattr(self, "_voice_gate_closed", False)
            # Muted from the device: the stream is closed on purpose.
            and not getattr(self, "_muted", False)
        )

    def _hcfg(self, name: str, default: Any) -> Any:
        """A [health] setting, with its default for a Config built without
        the section (older code paths and the field-by-field tests)."""
        return getattr(self.cfg, "health_" + name, default)

    # ── The network settings root applies at boot ─────────────────────
    # satellite/net_settings.py runs as root from domovoi-provisioning.service
    # before this process (and at the end of setup) and records what it did
    # in /var/lib/domovoi/net-settings.json (root's directory; never the
    # satellite user's home, where root would follow a planted link). Its
    # journal is not the core's: the
    # record is read here and logged, so the change lands in the log the
    # core retains for this room (the spool while disconnected, the live
    # push after). And while the record is older than this code, the unit
    # has been upgraded but not rebooted: the health sample says so.

    _net_report_mtime: float | None = None
    _net_report: dict[str, Any] | None = None
    _net_report_read: bool = False
    _net_reboot_needed: str | None = None
    _net_reboot_said: bool = False
    #: What the boot step did this boot (net_settings.assess), for the
    #: health sample; None where there is nothing to say (not Linux).
    _net_step: dict[str, Any] | None = None

    def _check_net_settings(self) -> None:
        if engine_platform.is_windows_pc(getattr(self, "cfg", None)):
            # Root's record lives under /var/lib on a Linux box; on Windows
            # that path is the system drive's root, writable by anyone.
            self._net_step, self._net_reboot_needed = None, None
            return
        try:
            mtime: float | None = net_settings.REPORT_PATH.stat().st_mtime
        except OSError:
            mtime = None
        if not self._net_report_read or mtime != self._net_report_mtime:
            self._read_net_report(mtime)
        # Re-assessed every tick, not only when the record changes: "still
        # running" turns into "did not run" as the boot gets older.
        if sys.platform != "linux":
            self._net_step, self._net_reboot_needed = None, None
        else:
            self._net_step, self._net_reboot_needed = net_settings.assess(
                self._net_report, unit_state=net_settings.boot_step_unit_state(),
                boot_id=net_settings._boot_id(), uptime=net_settings._uptime(),
            )
        if self._net_reboot_needed and not self._net_reboot_said:
            self._net_reboot_said = True
            log.warning("reboot needed: %s", self._net_reboot_needed)
        elif not self._net_reboot_needed:
            self._net_reboot_said = False

    # ── The base system packages root repairs at boot ─────────────────
    # satellite/base_packages.py: mpg123 never reached the office unit
    # (2026-10-17). Root's boot step installs a missing one online; this
    # process can only look (dpkg-query, read-only), say so once in the log
    # (and so in the core's retained log), and put "reboot needed" on the
    # dashboard while anything is missing — only on a unit where a reboot
    # runs that step.

    _base_missing: list[str] | None = None
    _base_checked_at: float | None = None
    _base_reboot_needed: str | None = None
    _base_said: tuple[str, ...] | None = None
    _base_report_logged: str | None = None
    #: How often the packages are looked up again (seconds).
    BASE_PACKAGES_RECHECK_SEC = 600.0

    def _check_base_packages(self, now: float) -> None:
        if (
            sys.platform != "linux"
            or engine_platform.is_windows_pc(getattr(self, "cfg", None))
            or net_settings.boot_step_unit_state() != "enabled"
        ):
            self._base_missing, self._base_reboot_needed = None, None
            return
        if (
            self._base_checked_at is not None
            and now - self._base_checked_at < self.BASE_PACKAGES_RECHECK_SEC
        ):
            return
        self._base_checked_at = now
        report = base_packages.read_report()
        if (report is not None and report.get("state") == "failed"
                and not report.get("detail") and report.get("errors")):
            # A run recorded by an older boot step: no reason on "failed",
            # only apt's errors. Make one, for the log and the card (S2-13).
            report = dict(report, detail=base_packages.failure_reason(
                [str(e) for e in report.get("errors") or []]))
        if report is not None:
            run_id = f"{report.get('boot_id')}:{report.get('ts')}"
            if run_id != self._base_report_logged:
                self._base_report_logged = run_id
                state = report.get("state")
                if state == "repaired":
                    log.info("base packages (installed as root at boot): %s",
                             ", ".join(map(str, report.get("installed") or [])))
                elif state in ("failed", "no_network"):
                    log.warning(
                        "base packages (root's boot step): %s - still missing %s%s",
                        state, ", ".join(map(str, report.get("still_missing") or [])),
                        f" ({report.get('detail')})" if report.get("detail") else "",
                    )
                    errors = [str(e) for e in (report.get("errors") or [])]
                    if errors:
                        log.warning("base packages: apt said: %s", " | ".join(errors)[-600:])
        gone = base_packages.missing()
        offline = base_packages.internet_off()
        self._base_missing = gone
        self._base_reboot_needed = base_packages.reboot_note(
            gone, report, net_settings._boot_id(), offline=offline,
        )
        if gone and tuple(gone) != self._base_said:
            self._base_said = tuple(gone)
            log.warning(
                "system packages missing: %s (%s)", ", ".join(gone),
                "internet access is turned off on this card, so they come only "
                "from its own package caches; prepare the card again with the "
                "internet on, or install them by hand" if offline
                else self._base_reboot_needed,
            )
        elif not gone:
            self._base_said = None

    def _read_net_report(self, mtime: float | None) -> None:
        """Read root's record and put a run nobody has logged yet into this
        process's log (once per run, across restarts)."""
        first = not self._net_report_read and not self._net_reboot_said
        self._net_report_read = True
        self._net_report_mtime = mtime
        report = net_settings.read_report() if mtime is not None else None
        self._net_report = report
        # Root's boot-time security check found a router this radio cannot
        # join (this boot's record only): the self-check backs off from the
        # start instead of rebooting into the same answer.
        ws = (report or {}).get("wifi_security")
        if (isinstance(ws, dict) and ws.get("state") == "mismatch"
                and ws.get("kind") in wifi_adapt.MISMATCH_WORDS
                and report.get("boot_id") == net_settings._boot_id()):
            self._wifi_mismatch_set(wifi_adapt.MISMATCH_WORDS[ws["kind"]], ws["kind"])
        if report is not None:
            run_id = f"{report.get('boot_id')}:{report.get('ts')}"
            try:
                logged = NET_SETTINGS_LOGGED.read_text(encoding="utf-8").strip()
            except OSError:
                logged = ""
            if run_id != logged:
                when = report.get("when") or "boot"
                for what in report.get("changed") or []:
                    log.info("network settings (applied as root at %s): changed: %s", when, what)
                for what in report.get("skipped") or []:
                    log.info("network settings (applied as root at %s): left alone: %s", when, what)
                for what in report.get("errors") or []:
                    log.warning("network settings (applied as root at %s): could not: %s", when, what)
                if not (report.get("changed") or report.get("errors")) and first:
                    log.info("network settings v%s in place (host name %s)",
                             report.get("version"), report.get("hostname"))
                try:
                    NET_SETTINGS_LOGGED.write_text(run_id + "\n", encoding="utf-8")
                except OSError:
                    pass

    def _core_endpoint(self) -> tuple[str | None, int | None]:
        """``(host, port)`` of the configured core, or ``(None, None)``
        before discovery has resolved `auto`."""
        try:
            from urllib.parse import urlsplit

            parts = urlsplit(self.cfg.domovoi_url)
            host = parts.hostname
            port = parts.port or (443 if parts.scheme in ("wss", "https") else 80)
        except ValueError:
            return None, None
        if not host:
            return None, None
        return host, port

    def _wake_stall_for(self, now: float, mic_expected: bool) -> float | None:
        """For the wake-stall self-check (satellite/health.py, check 2b):
        seconds the wake word has not been listened for while the turn in
        its way has not moved, with a session up; None whenever that is
        not a fault. The wake loop's heartbeat is stamped only while it
        listens, so on its own it would read a long answer, a chain of
        follow-ups or a call as a stall; instead the clock runs from the
        later of the heartbeat and the turn's last progress (a capture
        opening or closing, any frame for it), and stops altogether while a
        capture is open, a reply is playing or draining (playback_active /
        `_playback_idle`), or a call, chat or wake recording owns the mic.
        Music plays while the wake loop listens, so it never counts."""
        if not mic_expected or self._wake_heartbeat is None:
            return None
        if not (self.ws is not None and self._session_ready_seen):
            return None
        if (
            self.dropin_active.is_set()
            or self.chat_active.is_set()
            or self.wake_recording.is_set()
            or getattr(self, "_turn_capturing", False)
            or self.playback_active.is_set()
        ):
            return None
        idle_out = getattr(self, "_playback_idle", None)
        if idle_out is not None and not idle_out.is_set():
            return None
        last = self._wake_heartbeat
        if self._turn_progress_at is not None:
            last = max(last, self._turn_progress_at)
        return max(0.0, now - last)

    def _health_idle(self) -> bool:
        """No turn open, no call, no chat, no recording: the wake loop must
        be ticking and RSS has no reason to be high."""
        return not (
            self._turn_open
            or self.dropin_active.is_set()
            or self.chat_active.is_set()
            or self.wake_recording.is_set()
        )

    def _health_process_facts(self, now: float) -> dict[str, Any]:
        """What only this process knows: the mic rate, the wake loop's
        heartbeat, queue depths, the socket state, the log stores."""
        frames = self._mic_frames_total
        fps: float | None = None
        if self._health_last_sample_at is not None and now > self._health_last_sample_at:
            fps = round((frames - self._health_last_frames) / (now - self._health_last_sample_at), 1)
        self._health_last_frames = frames
        ws_up = self.ws is not None and self._session_ready_seen
        since = self._no_server_since()
        down_for = None if since is None else round(now - since, 1)
        send_q = self.send_q
        return {
            # Stored settings this Pi replaced with its profile's default at
            # load; absent when there are none.
            **({"settings_ignored": list(self.cfg.settings_ignored)}
               if getattr(self.cfg, "settings_ignored", ()) else {}),
            "mic_expected": self._health_mic_expected(),
            # Mute itself (a spare computer's; a Pi has none): the house
            # must not take "not capturing yet" for it.
            "muted": bool(getattr(self, "_muted", False)),
            "mic_fps": fps,
            "mic_q": self.raw_q.qsize(),
            "playback_q": self.playback_q.qsize(),
            "send_q": send_q.qsize() if send_q is not None else 0,
            "wake_loop_age_s": (
                round(now - self._wake_heartbeat, 1) if self._wake_heartbeat is not None else None
            ),
            "idle": self._health_idle(),
            # Seconds this satellite has waited for the core's first answer
            # (transcript, reply, error) to the capture it just sent; 0 when
            # it is not waiting for one (no turn, or the core has answered).
            # A number, never null, so a stuck turn reads as a climbing line.
            # The reply deadline ([listen] response_deadline_sec) ends the
            # wait, so it stays below that unless the deadline is off.
            "awaiting_response_s": self._awaiting_response_s(now),
            # The wake threshold the detector compares scores against, and
            # the [wake] threshold setting: they differ only while a legacy
            # threshold file (~/.domovoi/wake_threshold) is still in effect,
            # on older software or when moving it into the config failed.
            **self._health_wake_facts(),
            "ws": "up" if ws_up else "down",
            "ws_down_for_s": down_for,
            "reconnects": self._reconnects,
            "wifi": self._last_wifi_link,
            # Upgraded but not rebooted: the network settings root applies at
            # boot are not in place yet (satellite/net_settings.py). The
            # dashboard shows it; absent (None) when nothing is pending.
            # Also while a base system package is missing: the boot step
            # installs it (satellite/base_packages.py).
            "reboot_needed": self._net_reboot_needed or self._base_reboot_needed,
            # What root's boot-time network step did this boot (applied /
            # unchanged / skipped / failed / not run / not installed /
            # running, with the reason), and the name the router should
            # be showing for this unit.
            "net_step": self._net_step,
            "hostname": _hostname(),
            # A room-stick computer's Secure Boot state; absent elsewhere.
            **({"boot": boot} if (boot := _stick_boot_facts()) else {}),
            "log_ring": {k: v for k, v in LOG_RING.stats().items() if k != "max_bytes"},
            "log_spool": {k: v for k, v in LOG_SPOOL.stats().items() if k != "max_bytes"},
        }

    def _health_wake_facts(self) -> dict[str, Any]:
        """`wake_threshold` (in effect: what the running detector loaded, or
        what it would load) and `wake_threshold_setting` ([wake] threshold),
        and `wake_word`: the wake model the detector actually loaded (its
        slug, the stem of the model file, or the built-in's name, e.g.
        "domovoi_v1", "hey_jarvis"), so the dashboard can say which word the
        room answers to. `wake_word` is absent until a model has loaded; the
        thresholds are absent when they can't be read."""
        out: dict[str, Any] = {}
        try:
            setting = float(self.cfg.wake_threshold)
            in_effect = getattr(self, "_wake_threshold", None)
            if in_effect is None:
                in_effect = _effective_wake_threshold(self.cfg)
            out["wake_threshold"] = round(float(in_effect), 3)
            out["wake_threshold_setting"] = round(setting, 3)
        except Exception:  # noqa: BLE001 — a health sample never fails on this
            out = {}
        loaded = getattr(self, "_wake_model_loaded", None)
        if isinstance(loaded, str) and loaded:
            out["wake_word"] = loaded[:64]
        return out

    def _health_link_facts(self) -> dict[str, Any]:
        """The last sample's view of the network, for an offline_diag entry
        (probing again on the asyncio thread would stall the reconnect)."""
        s = self._health_last_sample or {}
        age = (
            round(time.monotonic() - self._health_last_sample_at, 1)
            if self._health_last_sample_at is not None else None
        )
        return {
            "gateway": s.get("gateway"),
            "gateway_ok": s.get("gateway_ok"),
            "core_ok": s.get("core_ok"),
            "core_host_ok": s.get("core_host_ok"),
            "default_route": s.get("default_route"),
            "nm_state": s.get("nm_state"),
            "wifi": self._last_wifi_link,
            "probe_age_s": age,
        }

    def _health_write(self, extra: dict[str, Any] | None = None) -> None:
        if self._last_health is None:
            return
        try:
            self._last_health.write(self._health_last_sample, extra)
        except Exception as e:  # noqa: BLE001
            log.debug("health: last-health write failed: %s", e)

    _last_relocate_at: float | None = None

    # -- "my server changed" (1.5.0, S3-4) ----------------------------------

    _server_changed_fp: str | None = None

    def _server_changed(self, fingerprint: str) -> None:
        """The server at this room's address proved a different identity.
        Show it (teal, satellite/leds.py) for as long as it lasts, and say
        it: once now, then at most every SERVER_CHANGED_SAY_EVERY_SEC.
        Trust is untouched: the caller has already refused the server."""
        first = self._server_changed_fp is None
        self._server_changed_fp = fingerprint
        if first:
            log.warning(
                "this room's server changed (now %s): showing it on the ring and "
                "telling the room; set this room up again to use the new server",
                fingerprint,
            )
        self._leds.set_state("server_changed")
        if _server_changed_say_due(time.time()):
            self._say_server_changed()

    def _say_server_changed(self) -> bool:
        """Play the "my server changed" clip, when this device has it.
        Returns True when it was played (and records when)."""
        clip = _resolve_sound(SERVER_CHANGED_CLIP)
        if not clip.is_file():
            log.info("no %s synced yet: the server change is shown on the ring only",
                     SERVER_CHANGED_CLIP)
            return False
        _server_changed_said(time.time())
        self._play_canned_mp3(clip, "server-changed")
        if self._server_changed_fp:
            self._leds.set_state("server_changed")
        return True

    def _server_changed_cleared(self) -> None:
        """A session is up: whatever this room's server is, it is not a
        different one any more."""
        if self._server_changed_fp is None:
            return
        self._server_changed_fp = None
        self._leds.set_state_if("server_changed", "idle")

    def _relocate_server(self) -> None:
        """The core has been unreachable for a while: look for it again, in
        the usual order (its name, this address, the sweep), and switch to
        what proves to be this device's server. When the old address's
        machine REFUSES the connect only the sweep is skipped: the names are
        cheap and key-checked, and a refusal can come from whatever took the
        old address after the core moved (`_locate_server`)."""
        try:
            found, is_auto, _last = _locate_server(self.cfg)
        except Exception as e:  # noqa: BLE001 — never take the connect loop down
            log.warning("server search failed: %s", e)
            return
        if found is None:
            log.info("server search: nothing answered as this device's server; "
                     "keeping %s", self.cfg.domovoi_url)
            return
        _adopt_located(self.cfg, CONFIG_PATH, found, is_auto)

    def _note_connect_failure(self, exc: BaseException) -> None:
        """One offline_diag entry per failed connect while disconnected,
        and the sidecar written at once (the next attempt may be the one
        the process does not come back from)."""
        if self._last_health is None:
            return
        entry = {
            "ts": time.time(),
            "failure": health.classify_connect_failure(exc),
            "detail": str(exc)[:200],
            **self._health_link_facts(),
            "action": None,
        }
        self._last_health.note_offline(entry)
        self._health_write()

    def _note_session_ended_before_ready(self) -> None:
        """The core took the socket and closed it before `ready`: refused,
        parked, or the fail-closed path. Recorded like a failed connect,
        with the last `error` reason the receiver saw."""
        if self._last_health is None:
            return
        entry = {
            "ts": time.time(),
            "failure": "no_ready" if self._session_no_ready else "closed_before_ready",
            "detail": self._last_server_error or "",
            **self._health_link_facts(),
            "action": None,
        }
        self._last_health.note_offline(entry)
        self._health_write()

    def _send_problems(self) -> None:
        """What `problems.json` holds, to a house that asks for it. An older
        one is sent nothing (it would answer `error`). Nothing is deleted
        here: the house's `problem_ack` does that."""
        try:
            if "problem_report" not in getattr(self, "_core_features", frozenset()):
                return
            events = problem_ring.pending(PROBLEMS_PATH)
            if events:
                self._problems_sent_at = time.monotonic()
                self._emit_text({"type": "problem_report", "events": events})
        except Exception:  # noqa: BLE001 — a diagnostic stops nothing
            log.debug("problem report not sent", exc_info=True)

    #: What the house did not take (over its limit, or the frame was lost)
    #: is offered again this often, with the health samples.
    PROBLEMS_RESEND_SEC = 600.0
    _problems_sent_at: float = 0.0

    def _on_core_accepted_health(self) -> None:
        """`ready` arrived: the previous life's record is delivered, the
        spool goes to a core that takes it, and live pushes start.

        The record is let go only when the core lists `health`: an older
        core answers `ready` just the same but never recorded the field,
        and the next core that does would then never hear of the outage
        (seen on the container proof against a main-checkout core)."""
        if self._prev_health is not None and "health" in self._core_features:
            self._prev_health = None
            if self._last_health is not None:
                self._last_health.clear_previous()
        self._send_problems()
        if "log_push" in self._core_features:
            chunks = LOG_SPOOL.drain()
            for piece in chunks:
                self._emit_text({"type": "log_push", "lines": piece, "offline": True})
            if chunks:
                log.info(
                    "log spool: pushed %d chunk(s) of lines logged while "
                    "disconnected to the core", len(chunks),
                )
            LOG_SPOOL_HANDLER.set_mode("online")
            self._health_last_push = time.monotonic()
        else:
            LOG_SPOOL_HANDLER.set_mode("off")

    def _push_live_logs(self, now: float) -> None:
        if "log_push" not in self._core_features or self.ws is None:
            return
        if now - self._health_last_push < self._hcfg("log_push_interval_sec", 30.0):
            return
        self._health_last_push = now
        text, dropped = LOG_SPOOL_HANDLER.push.take()
        if not text and not dropped:
            return
        self._emit_text({
            "type": "log_push", "lines": text, "offline": False, "dropped": dropped,
        })

    def _health_sample_now(self, now: float) -> dict[str, Any]:
        facts = self._health_process_facts(now)
        host, port = self._core_endpoint()
        assert self._health_sampler is not None
        sample = self._health_sampler.sample(
            facts, core_host=host, core_port=port, probe_core=facts["ws"] == "down",
        )
        if now - self._problems_sent_at >= self.PROBLEMS_RESEND_SEC:
            self._send_problems()
        if facts["ws"] == "up":
            sample["core_ok"] = True
        self._health_last_sample = sample
        self._health_last_sample_at = now
        self._health_samples += 1
        if "health" in self._core_features:
            self._emit_text({"type": "health", **sample})
        if self._health_samples % 10 == 1:
            log.info(
                "health: rss=%s MB hwm=%s MB fds=%s thr=%s cpu=%s%% temp=%sC "
                "throttled=%s mic_fps=%s wake_age=%ss ws=%s reconnects=%d",
                _mb(sample.get("rss_kb")), _mb(sample.get("hwm_kb")), sample.get("fds"),
                sample.get("threads"), sample.get("cpu_pct"), sample.get("soc_temp_c"),
                hex(sample["throttled"]) if isinstance(sample.get("throttled"), int) else None,
                sample.get("mic_fps"), sample.get("wake_loop_age_s"), sample.get("ws"),
                self._reconnects,
            )
        return sample

    def _health_checks(self, now: float) -> None:
        """Self-checks 1-5 on the latest facts; what they decide passes the
        persistence filter (two observations in a row) and, for anything
        that ends the process, the restart budget, then is acted on."""
        frames = self._mic_frames_total
        mic_expected = self._health_mic_expected()
        if mic_expected and self._health_last_tick is not None:
            if frames == self._health_prev_frames:
                if self._health_mic_silent_since is None:
                    self._health_mic_silent_since = self._health_last_tick
            else:
                self._health_mic_silent_since = None
                self._health_mic_reopened_at = None
        else:
            self._health_mic_silent_since = None
        self._health_prev_frames = frames
        idle = self._health_idle()
        if not idle:
            self._health_idle_since = None
        elif self._health_idle_since is None:
            # The first check that sees the client idle again. Before the
            # first check ever (None tick) the process start stands in.
            self._health_idle_since = (
                now if self._health_last_tick is not None
                else (self._health_process_started or now)
            )
        s = self._health_last_sample or {}
        nm_connected = health.nm_connected(s.get("nm_state"))

        def _flag(key: str) -> bool | None:
            v = s.get(key)
            return v if isinstance(v, bool) else None

        rss_kb = s.get("rss_kb")
        since = self._no_server_since()
        if since is None:
            # The server is back: the next outage starts its ladder over.
            self._health_recovery_failures = 0
            self._wifi_mismatch_clear("the server is reachable again")
        last_recovery = max(
            (t for t in (self._health_last_wifi_recovery, self._last_reassociate_at) if t is not None),
            default=None,
        )
        stall = self._wake_stall_for(now, mic_expected)
        stall_limit = float(self._hcfg("wake_stall_sec", 120.0))
        if stall is None or stall < stall_limit:
            # The stall is over (or never was): the next one is flagged at once.
            self._health_wake_stall_noted = None
        ci = health.CheckInput(
            now=now,
            mic_expected=mic_expected,
            mic_silent_for=(
                now - self._health_mic_silent_since
                if self._health_mic_silent_since is not None else None
            ),
            mic_reopened_at=self._health_mic_reopened_at,
            mic_thread_alive=bool(self._mic_thread is not None and self._mic_thread.is_alive()),
            wake_heartbeat_age=(
                now - self._wake_heartbeat if self._wake_heartbeat is not None else None
            ),
            idle=idle,
            idle_for=(now - self._health_idle_since) if self._health_idle_since is not None else None,
            rss_mb=(rss_kb / 1024.0) if isinstance(rss_kb, (int, float)) else None,
            rss_limit_mb=float(self._hcfg("rss_limit_mb", 300.0)),
            fds=s.get("fds") if isinstance(s.get("fds"), int) else None,
            fd_limit=int(self._hcfg("fd_limit", 512)),
            no_server_for=(now - since) if since is not None else None,
            nm_connected=nm_connected,
            gateway_ok=_flag("gateway_ok"),
            default_route=_flag("default_route"),
            core_host_ok=_flag("core_host_ok"),
            ap_mode=(self._last_wifi_link or {}).get("mode") == "ap",
            last_wifi_recovery=last_recovery,
            last_reboot_note=self._health_last_reboot_note,
            escalate_after=float(self._hcfg("no_server_escalate_min", 5.0)) * 60.0,
            reboot_after=float(self._hcfg("reboot_after_min", 15.0)) * 60.0,
            reboot_helper=_reboot_helper_installed(self.cfg),
            link_down_escalate_after=float(self._hcfg("link_down_escalate_min", 2.0)) * 60.0,
            link_down_retry=float(self._hcfg("link_down_retry_min", 2.5)) * 60.0,
            link_down_reboot_after=float(self._hcfg("link_down_reboot_min", 10.0)) * 60.0,
            recovery_failures=self._health_recovery_failures if since is not None else 0,
            recent_reboots=(
                self._health_budget.count("reboot", health.REBOOT_BACKOFF_WINDOW_S)
                if self._health_budget is not None else 0
            ),
            reboot_backoff_cap=float(self._hcfg("reboot_backoff_cap_min", 60.0)) * 60.0,
            wifi_mismatch=getattr(self, "_wifi_mismatch", None),
            wifi_mismatch_retry=wifi_adapt.MISMATCH_RETRY_SEC,
            mic_silence_limit=float(self._hcfg("mic_silence_sec", 30.0)),
            heartbeat_limit=float(self._hcfg("heartbeat_stale_sec", 60.0)),
            wake_stall_for=stall,
            wake_stall_limit=stall_limit,
            awaiting_response=self._awaiting_response_s(now),
            last_wake_stall_note=self._health_wake_stall_noted,
        )
        self._health_last_tick = now
        if self._health_persistence is None:
            self._health_persistence = health.Persistence(2)
        decided = self._health_persistence.filter(health.decide(ci), s.get("seq"))
        self._health_apply(decided, now)

    def _health_apply(self, decisions: list[health.Decision], now: float) -> None:
        """Act on what passed the persistence filter, in table order. The
        first process-ending action the restart budget allows ends the list;
        one it refuses is said (at most every 10 min per check) and skipped,
        so the recoverable actions behind it still run."""
        if not decisions:
            return
        changed = False
        for d in decisions:
            if d.action in health.TERMINAL_ACTIONS and not self._health_budget_allows(d):
                changed = self._health_suppressed(d, now) or changed
                continue
            log.error("self-check: %s -> %s", d.reason, d.action)
            if self._last_health is not None:
                self._last_health.note_action(d.action, d.reason)
            changed = True
            if self._health_persistence is not None:
                self._health_persistence.forget(d.check)
            if d.action == "exit":
                if self._health_exit(d.reason):
                    return
            elif d.action == "reopen_mic":
                self._health_reopen_mic(d.reason, now)
            elif d.action == "flag":
                # Said (above) and written down (below); nothing to do.
                if d.check == "wake_stall":
                    self._health_wake_stall_noted = now
            elif d.action == "wifi_recover":
                self._health_last_wifi_recovery = now
                self._health_write()
                ok = self._reassociate_wifi()
                # Counted for the link-down ladder (satellite/health.py
                # CheckInput): two failures in one outage bring the reboot
                # forward. A recovery that worked starts the count over.
                self._health_recovery_failures = 0 if ok else self._health_recovery_failures + 1
                log.error(
                    "self-check: link recovery %s",
                    "requested" if ok else
                    f"FAILED ({self._health_recovery_failures} in this outage)",
                )
            elif d.action == "reboot":
                self._health_last_reboot_note = now
                self._health_reboot(d.reason)
            elif d.action == "reboot_needed":
                self._health_last_reboot_note = now
                log.error(
                    "self-check: a reboot would be needed, but %s is not installed "
                    "on this unit (PROVISIONING.md §8.3); nothing more this process "
                    "can do", REBOOT_HELPER,
                )
        if changed:
            self._health_write()

    def _health_budget_allows(self, d: "health.Decision") -> bool:
        return self._health_budget is None or self._health_budget.allows(d.action)

    def _health_suppressed(self, d: "health.Decision", now: float) -> bool:
        """A process-ending check the restart budget holds back: counted
        always, said and written down at most every 10 minutes per check.
        Returns True when it was said (the sidecar is then rewritten)."""
        if self._health_budget is not None:
            self._health_budget.note_suppressed(d.action, d.reason)
            if self._last_health is not None:
                self._last_health.restart_budget = self._health_budget.summary()
        said = self._health_suppressed_said
        if said is None:
            said = self._health_suppressed_said = {}
        last = said.get(d.check)
        if last is not None and now - last < 600.0:
            return False
        said[d.check] = now
        budget = self._health_budget
        log.error(
            "self-check: %s -> %s HELD BACK: the restart budget is spent "
            "(at most %d self-restarts an hour, %d of them a reboot; %d in the "
            "last hour); only logging until it frees up",
            d.reason, d.action,
            budget.limit if budget is not None else 0,
            budget.reboot_limit if budget is not None else 0,
            len(budget.recent()) if budget is not None else 0,
        )
        if self._last_health is not None:
            self._last_health.note_action(d.action + "_held", d.reason)
        return True

    def _health_exit(self, reason: str) -> bool:
        """Exit non-zero so `Restart=on-failure` brings the unit back, with
        the reason on disk first — it is what the next hello carries.
        Counted against the restart budget; False (and nothing done) when
        the budget is spent."""
        if self._health_budget is not None:
            if not self._health_budget.allows("exit"):
                self._health_suppressed(
                    health.Decision("exit", reason, check="exit"), time.monotonic()
                )
                return False
            self._health_budget.record("exit", reason)
        if self._last_health is not None:
            self._last_health.last_exit_reason = reason
            if self._health_budget is not None:
                self._last_health.restart_budget = self._health_budget.summary()
        self._health_write()
        log.error("self-check: exiting so systemd restarts the unit: %s", reason)
        self.fatal_error = f"self-check: {reason}"
        self.shutdown_event.set()
        self._request_async_shutdown()
        # The graceful path closes the capture stream, and a stream on a
        # USB array that stopped answering is exactly what can block in
        # PortAudio's stop/close — a process that never exits is a unit
        # systemd never restarts. The record is on disk already; past
        # HEALTH_HARD_EXIT_SEC the process leaves without the rest.
        backstop = threading.Timer(HEALTH_HARD_EXIT_SEC, _hard_exit, args=(1,))
        backstop.daemon = True
        backstop.start()
        return True

    def _health_reopen_mic(self, reason: str, now: float) -> None:
        with self._voice_input_lock:
            # Re-read under the lock: the voice gate may have closed since
            # the check ran, and a reopen must never undo it — that gate is
            # the approval refusal reaching the microphone.
            if not self._voice_input_started or getattr(self, "_voice_gate_closed", False):
                return
            # Muted from the device (a spare computer): closed on purpose,
            # and a mute that landed after the check decided must win.
            if getattr(self, "_muted", False):
                return
            self._stop_mic()
            try:
                self._start_mic()
            except Exception as e:  # noqa: BLE001 — logged by _start_mic
                failed = e
            else:
                failed = None
        # Either way this was the reopen; the next decision is the exit
        # (or, past `mic_reopen_retry`, another reopen).
        self._health_mic_reopened_at = now
        self._health_mic_silent_since = None
        self._health_prev_frames = self._mic_frames_total
        if failed is not None:
            self._health_exit(f"could not reopen the capture stream: {failed}")
            return
        log.warning("self-check: capture stream reopened (%s)", reason)
        # The array may have been unplugged and come back with its firmware
        # values: put the chosen preset back on it.
        self._mic_dsp_reapply("mic reopened", only_active=True)

    def _health_reboot(self, reason: str) -> None:
        if not _reboot_helper_installed(self.cfg):
            log.warning("self-check: a reboot is called for (%s), but this device has no "
                        "reboot helper; not rebooting", reason)
            return
        if self._health_budget is not None:
            self._health_budget.record("reboot", reason)
        previous = self._last_health.last_exit_reason if self._last_health is not None else None
        if self._last_health is not None:
            self._last_health.last_exit_reason = f"reboot: {reason}"
            if self._health_budget is not None:
                self._last_health.restart_budget = self._health_budget.summary()
        self._health_write()
        try:
            LOG_SPOOL_HANDLER.flush()
        except Exception:  # noqa: BLE001
            pass
        try:
            result = subprocess.run(
                ["sudo", "-n", str(REBOOT_HELPER)],
                capture_output=True, text=True, timeout=30.0,
            )
            failure = (
                None if result.returncode == 0
                else f"rc={result.returncode} stderr={(result.stderr or '').strip()!r}"
            )
        except (OSError, subprocess.SubprocessError) as e:
            failure = str(e)
        if failure is None:
            return
        # No reboot is coming: this life's exit reason must not claim one
        # (a later requested shutdown would otherwise be reported as it).
        if self._last_health is not None:
            self._last_health.last_exit_reason = previous
            self._last_health.note_action("reboot_failed", failure)
        self._health_write()
        log.error(
            "self-check: reboot helper failed (%s) — check the sudoers line for "
            "%s; not asked again for %s min", failure, REBOOT_HELPER,
            self._hcfg("reboot_after_min", 15.0),
        )

    def _health_tick(self) -> None:
        now = time.monotonic()
        try:
            self._check_net_settings()
        except Exception as e:  # noqa: BLE001
            log.debug("network settings record: %s", e)
        try:
            self._check_base_packages(now)
        except Exception as e:  # noqa: BLE001
            log.debug("base packages: %s", e)
        self._push_live_logs(now)
        interval = float(self._hcfg("sample_interval_sec", 60.0))
        if self._health_last_sample_at is None or now - self._health_last_sample_at >= interval - 1.0:
            self._health_sample_now(now)
        self._health_checks(now)
        if self.shutdown_event.is_set():
            return
        write_every = float(self._hcfg("write_interval_sec", 600.0))
        written = self._last_health.last_written if self._last_health is not None else None
        if written is None or now - written >= write_every:
            self._health_write()

    def _health_monitor_thread_run(self) -> None:
        tick = min(30.0, float(self._hcfg("sample_interval_sec", 60.0)))
        while not self.shutdown_event.is_set():
            if self.shutdown_event.wait(tick):
                return
            try:
                self._health_tick()
            except Exception as e:  # noqa: BLE001 — the monitor outlives its own bugs
                log.exception("health monitor: tick failed")
                if self._last_health is not None:
                    self._last_health.note_action("tick_failed", repr(e))
                    self._health_write()

    # ── Output volume ──────────────────────────────────────────────────
    # The server's volume commands drive the satellite's hardware
    # output gain — a single ALSA mixer control (the XVF3800's `PCM`) that
    # both TTS playback and music pass through, so one knob controls
    # Domovoi's voice and the music together. The Pi owns the hardware, so
    # the server sends a `set_volume` frame and we run amixer; we
    # report the resulting level back via `volume_status` so the server's
    # cache (and relative "turn it up" bumps) track the real value.

    def _emit_volume_status(self, level: int) -> None:
        self._last_volume = int(level)
        self._emit_text({"type": "volume_status", "level": int(level)})
        self._control_notify()

    def _emit_voice_status(self) -> None:
        """Tell the server which registered voice we speak in, so it
        synthesizes this room's responses + greetings in it. Sent on connect
        and after a set_voice action. A null name → the server falls back to
        its default voice for this room."""
        self._emit_text({"type": "voice_status", "voice": _effective_voice(self.cfg)})

    # Web-editable config fields, keyed by `section.key` to match the
    # server's satellite_config_schema. Read from the loaded cfg so
    # the reported value is the EFFECTIVE one (profile defaults show
    # through even when the TOML line is commented out). Keep in sync with
    # domovoi/satellite_config_schema.py.
    def _config_report(self) -> dict[str, Any]:
        c = self.cfg
        return {
            "wake.threshold": c.wake_threshold,
            "wake.ack_mode": c.wake_ack_mode,
            "wake.patience_frames": c.wake_patience_frames,
            "wake.cooldown_sec": c.wake_cooldown_sec,
            "barge_in.enabled": c.barge_in,
            "barge_in.min_speech_ms": c.barge_in_min_speech_ms,
            "barge_in.require_wake_word": c.barge_in_require_wake_word,
            "barge_in.vad_aggressiveness_during_tts": c.vad_aggressiveness_during_tts,
            "noise_gate.dbfs": c.noise_gate_dbfs,
            "noise_gate.auto_calibrate": c.noise_gate_auto_calibrate,
            "listen.vad_aggressiveness": c.vad_aggressiveness,
            "listen.silence_timeout": c.silence_timeout,
            "listen.max_record_seconds": c.max_record_seconds,
            "listen.followup_pre_speech_timeout": c.followup_pre_speech_timeout,
            "listen.early_commit": c.early_commit,
            "listen.speech_pause_ms": c.speech_pause_ms,
            "listen.response_deadline_sec": c.response_deadline_sec,
            "listen.response_backstop_sec": c.response_backstop_sec,
            "listen.wake_pre_speech_timeout": c.wake_pre_speech_timeout,
            "greeting.funny_chance": c.greeting_funny_chance,
            "sounds.sync_enabled": c.sounds_sync_enabled,
            "playback.tts_prebuffer_sec": c.tts_prebuffer_sec,
            "playback.gain": c.tts_playback_gain,
            "log.level": c.log_level,
            # advanced
            "audio.input_device": c.input_device,
            "audio.output_device": c.output_device,
            "audio.output_mixer_card": c.output_mixer_card,
            "audio.output_mixer_control": c.output_mixer_control,
            "leds.enabled": c.leds_enabled,
            "leds.num_leds": c.leds_num,
            "leds.brightness": c.leds_brightness,
            "mic.enabled": c.mic_enabled,
            "display.idle_mode": c.display_idle_mode,
            "display.power_method": c.display_power_method,
            "music.alsa_device": c.music_alsa_device,
            "music.buffer_sec": c.music_buffer_sec,
            "mic_gain.enabled": c.mic_gain_enabled,
            "mic_gain.target_dbfs": c.mic_gain_target_dbfs,
            "wifi.enabled": c.wifi_enabled,
            "wifi.min_healthy_mbits": c.wifi_min_healthy_mbits,
        }

    def _mic_dsp_run(self, fn, *args) -> None:
        """Run a preset change on a worker thread and report the state
        (``mic_dsp_state``) when it is done."""
        def work() -> None:
            try:
                state = fn(*args)
            except ValueError as e:
                log.warning("mic_dsp: refused: %s", e)
                return
            except Exception:  # noqa: BLE001 — never take the client down
                log.exception("mic_dsp: preset change failed")
                return
            if state is None:
                return  # skipped: another change held the array
            # Only to a core that knows the frame (an older one answers
            # an unknown frame with `error`).
            if "mic_dsp" in getattr(self, "_core_features", frozenset()):
                self._emit_text(state)
        threading.Thread(target=work, daemon=True, name="mic-dsp").start()

    def _mic_dsp_set(self, preset: object) -> None:
        if getattr(self, "_mic_dsp", None) is None:
            log.warning("set_mic_dsp: this satellite has no XVF3800 DSP control; ignoring")
            return
        if not isinstance(preset, str) or preset not in mic_dsp.PRESETS:
            log.warning("set_mic_dsp: refusing unknown preset %r", str(preset)[:40])
            return
        self._mic_dsp_run(self._mic_dsp.apply, preset)

    def _mic_dsp_reapply(self, reason: str, *, only_active: bool = False) -> None:
        """Put the preset back (and report it). ``only_active``: only when
        a preset of ours is on the chip (a replug at factory needs nothing)."""
        dsp = getattr(self, "_mic_dsp", None)
        if dsp is None or (only_active and not dsp.active):
            return
        self._mic_dsp_run(dsp.reapply, reason)

    def _emit_config_status(self) -> None:
        """Report current config to the server so the web dashboard's
        per-satellite Settings tab can render real values. Sent on connect
        (and naturally again after a set_config restart reconnects)."""
        self._emit_text({"type": "config_status", "config": self._config_report()})

    def _emit_display_status(self) -> None:
        """Report the screen/kiosk state (video satellites only): panel power
        as last driven by set_display, kiosk-service liveness, backlight
        brightness percent when the hardware exposes one, and the configured
        idle behavior. Sent on connect, after each applied set_display, and
        whenever the kiosk watcher observes a liveness flip."""
        alive = kiosk.kiosk_alive()
        self._kiosk_alive = alive
        self._emit_text({
            "type": "display_status",
            "on": self._display_on,
            "kiosk_alive": alive,
            "brightness": display_power.get_brightness(),
            "idle_mode": self.cfg.display_idle_mode,
        })

    def _apply_set_display(self, action: str) -> None:
        """Worker-thread body for a set_display frame: drive the panel or
        bounce the kiosk service, then re-report. Best-effort throughout —
        a board where no power mechanism works still reports honestly."""
        if action in ("on", "off"):
            method = display_power.set_power(
                action == "on", method=self.cfg.display_power_method
            )
            if method is not None:
                self._display_on = action == "on"
        elif action == "restart_kiosk":
            if not kiosk.restart_kiosk():
                log.warning(
                    "restart_kiosk failed — is the sudoers entry from "
                    "VIDEO_SATELLITE.md installed?"
                )
        else:
            log.warning("ignoring unknown set_display action %r", action)
            return
        self._emit_display_status()

    def _kiosk_watcher_thread_run(self) -> None:
        """Poll the kiosk browser service (video satellites only) and
        re-report display_status when its liveness flips, so the dashboard's
        dead-kiosk warning tracks reality without waiting for a reconnect."""
        while not self.shutdown_event.wait(self.cfg.kiosk_watch_interval_sec):
            try:
                alive = kiosk.kiosk_alive()
                if alive != self._kiosk_alive:
                    log.info(
                        "kiosk service %s", "recovered" if alive else "died"
                    )
                    self._emit_display_status()
            except Exception as e:
                log.debug("kiosk watcher tick failed: %s", e)

    def _apply_config_changes(self, changes: dict[str, Any]) -> None:
        """Merge web-edited config into ~/.domovoi/config.toml (preserving
        comments), then restart to apply. Validates the merged file BEFORE
        writing — it must parse, and load as this satellite's Config — and
        keeps a .bak, so a bad edit can't brick the Pi: a value this code
        refuses at startup (say, a wake.ack_mode a newer server offers that
        this satellite doesn't have) is refused here, with nothing written,
        rather than written and then crash-looping the service. Anything
        wrong past that, the .bak is the SSH-side manual escape."""
        # Only the settings the dashboard edits, as exact keys, with plain
        # values (satellite/remote_config.py) — on every board: never the
        # pin, the server address, the room, the profile or a program path.
        changes, refused = remote_config.screen(
            changes, pc=pc_engine.is_pc(getattr(self, "cfg", None)),
            windows=engine_platform.is_windows_pc(getattr(self, "cfg", None)))
        changes, dark = self._screen_support_leds(changes)
        refused = refused + dark
        if refused:
            log.warning("set_config: refusing %s (not a setting the dashboard may change here)",
                        ", ".join(sorted(refused)))
        if not changes:
            return
        backup = _merge_into_config(CONFIG_PATH, changes, getattr(self, "cfg", None), "set_config")
        if backup is None:
            return
        if "wake.threshold" in changes:
            # The sensitivity set on the dashboard is the one in effect from
            # now on: a threshold a pushed wake model left behind would
            # otherwise keep overriding it while the Settings tab showed the
            # new value (false wakes, 2026-11-09).
            _clear_wake_threshold_sidecar("the wake sensitivity was set from the dashboard")
        log.info(
            "set_config: applied %d change(s) to %s (backup at %s); restarting",
            len(changes), CONFIG_PATH, backup,
        )
        self._restart_service()

    def _read_output_volume(self) -> int | None:
        """Current output volume %, or None if this device has no volume
        control the engine drives (a Pi board with no mixer control
        configured) or it can't be read. A Pi's is an amixer control; a
        laptop's the sound server's default sink."""
        return self._platform.volume.get()

    def _apply_output_volume(self, level: int) -> None:
        """Set the output volume, then re-read and report it so the server's
        cache reflects the real level. Best-effort — a board with no
        configured control, or a failed call, is logged and skipped, never
        raised (a failed volume change must not take down the receiver
        path)."""
        backend = self._platform.volume
        if not backend.available():
            log.info(
                "set_volume ignored: no [audio] output_mixer_control configured "
                "for device profile %r. Set it to this board's ALSA playback "
                "control to enable voice/music volume control.",
                self.cfg.device.name,
            )
            return
        level = _volume.clamp(level)
        if not backend.set(level):
            return
        log.info("output volume set to %d%% (%s)", level, self._volume_label())
        actual = self._read_output_volume()
        self._emit_volume_status(actual if actual is not None else level)

    def _volume_label(self) -> str:
        backend = self._platform.volume
        chosen = getattr(backend, "chosen", None)
        backend = (chosen() if callable(chosen) else None) or backend
        if isinstance(backend, engine_platform.AmixerVolume):
            return f"{backend.control} on card {backend.card}"
        return f"the default sink, through {backend.name}"

    def _core_probe(self, timeout: float = 3.0) -> str | None:
        """How the core answers a TCP connect right now: ``"accepted"``,
        ``"refused"`` (its machine answered: the path works, the core is
        not listening) or ``"silent"`` — `health.probe_service`, the same
        probe the health sample takes. None when there is nothing to ask
        (``auto`` before discovery ran): the watcher must not start tearing
        the link down on a guess."""
        host, port = self._core_endpoint()
        if not host or not port:
            return None
        return health.probe_service(host, port, timeout=timeout)

    def _gateway_ok(self) -> bool | None:
        """Whether the default gateway answers (`health.gateway_answers`)."""
        return health.gateway_answers(health.read_default_gateway())

    def _core_path(self) -> str | None:
        """The one reachability rule (`health.path_verdict`), shared with
        the self-checks: only `health.PATH_DOWN` is a reason to touch the
        Wi-Fi. The gateway is asked only when the core's host is silent."""
        outcome = self._core_probe()
        if outcome is None:
            return None
        gateway_ok = self._gateway_ok() if outcome == "silent" else None
        return health.path_verdict(outcome, gateway_ok)

    _ap_said_at: float | None = None

    def _note_ap_mode(self, link: dict[str, Any]) -> None:
        """The radio is hosting an access point (the setup hotspot) on a
        satellite that was set up long ago. Said loudly — at most every 10
        minutes — because the last unit in this state sat there for 18 days
        looking "connected" (the health sample carries it too, as
        `wifi.mode`)."""
        now = time.monotonic()
        if self._ap_said_at is not None and now - self._ap_said_at < 600.0:
            return
        self._ap_said_at = now
        log.error(
            "wifi: this satellite is HOSTING an access point (the setup "
            "hotspot) instead of being on the house network; bringing the "
            "house network back"
        )

    def _wifi_watcher_thread_run(self) -> None:
        """Periodic link poll + recovery when the NETWORK is what broke.

        Loop:
          1. Wait one poll interval (interruptible by shutdown).
          2. Sample link via `_check_wifi_link`; push it to the server
             (no-op if WS down) so the dashboard shows signal and rates.
          3. If WS has been disconnected past the degraded threshold,
             arm the local degraded flag so the next wake word plays
             the canned MP3 instead of trying to stream.
          4. The radio is hosting an access point -> escalate: log, the
             health sample says so, and recover to the house network
             (cooldown permitting). That is never a working state.
          5. WS up -> the link is carrying a live session. Clear degraded
             and LEAVE THE LINK ALONE, whatever the rate reads.
          6. WS down and the link associated -> `_core_path`, the rule the
             self-checks use too. The core accepts, or its machine REFUSES
             (a core restarting), or the gateway answers: the radio is
             fine and nothing here can help, so no recovery. Only when
             nothing answers: honor the cooldown, else recover, settle
             ~3 s, ask again. Still nothing -> arm degraded.

        Why "refused" is not "unreachable": before 2026-10-12 the watcher
        counted a refused connect as an unreachable core, so every core
        restart made every satellite drop and rejoin the Wi-Fi, with a
        fresh DHCP exchange each time, and again every cooldown while the
        core stayed down: exactly the churn that filled the router's
        client list. A refusal comes FROM the core's machine.

        Why not the rate: `iw dev wlan0 link` reports the rate of the last
        frame, and an idle link's last frame is a beacon at 1 Mbit/s. The
        old rule "reassociate below 5 Mbit/s" tore down healthy, idle links
        every cooldown (2026-09-15).

        Disabled at runtime when `cfg.wifi_enabled = false` or when
        `iw` isn't installed (single warning logged, then thread exits).
        """
        if not self.cfg.wifi_enabled:
            log.info("wifi watcher disabled by config")
            return
        last_reassociate = 0.0  # monotonic; 0 means "never"
        # The lossy-link allowance: since when the core has been SILENT
        # (timeouts, not refusals) while the gateway answers, and when that
        # allowance was last spent.
        silent_since: float | None = None
        last_lossy = 0.0
        while not self.shutdown_event.is_set():
            # Interruptible sleep — shutdown_event.wait returns True
            # when the event flips, False on timeout.
            if self.shutdown_event.wait(self.cfg.wifi_poll_interval_sec):
                return
            if not self.cfg.wifi_enabled:
                return  # disabled mid-flight (e.g., iw missing)
            if not self._hcfg("enabled", False):
                # The health tick does this when health runs at all.
                try:
                    self._check_net_settings()
                except Exception as e:  # noqa: BLE001
                    log.debug("network settings record: %s", e)

            # WS-disconnect-too-long degraded check. The wifi watcher
            # is the natural place: it's already polling at the right
            # cadence and consolidates the "should we be in degraded
            # mode" decision in one spot.
            ws_down_for: float | None = None
            if self._ws_disconnected_since is not None:
                ws_down_for = time.monotonic() - self._ws_disconnected_since
                if ws_down_for > self.cfg.wifi_degraded_after_disconnect_sec:
                    if not self._network_degraded.is_set():
                        log.warning(
                            "WS disconnected for %.0fs; arming network_degraded "
                            "so the next wake word gets the canned message",
                            ws_down_for,
                        )
                    self._network_degraded.set()

            link = self._check_wifi_link()
            if link is None:
                continue
            self._emit_wifi_status(link)

            # Any recovery counts toward the cooldown, not only this
            # watcher's own: the health self-check (no server for 5 min,
            # link down) runs the same `_reassociate_wifi`.
            shared = self._last_reassociate_at
            if shared is not None and shared > last_reassociate:
                last_reassociate = shared

            # Only while the core is out of reach: a unit whose core session
            # is up (over another interface) is not stranded by it.
            core_unreachable = ws_down_for is not None or getattr(self, "ws", None) is None
            if link.get("mode") == "ap" and core_unreachable:
                self._note_ap_mode(link)
                now = time.monotonic()
                if last_reassociate > 0 and self.cfg.wifi_cooldown_sec - (now - last_reassociate) > 0:
                    self._network_degraded.set()
                    continue
                self._reassociate_wifi()
                last_reassociate = time.monotonic()
                continue

            rx = link.get("rx_mbits")
            if rx is None:
                # Link is down or output didn't include the rate line
                # (rare). Don't try to reassociate when there's no
                # connection at all — the supplicant will be cycling
                # through its own reconnect logic and we'd just fight it.
                # (The health self-check acts on a link that STAYS down.)
                continue

            if ws_down_for is None:
                silent_since = None
                # A live session is riding this link. Nothing the watcher
                # could do beats that, so it does nothing - the rate is
                # information for the dashboard, not a verdict.
                if self._network_degraded.is_set():
                    log.info(
                        "WS is up (rx=%.1f Mbit/s); clearing degraded flag", rx
                    )
                    self._network_degraded.clear()
                if rx < self.cfg.wifi_min_healthy_mbits:
                    log.debug(
                        "wifi rx=%.1f Mbit/s below %.1f but WS is up; an idle "
                        "link reports the beacon rate - leaving it alone",
                        rx, self.cfg.wifi_min_healthy_mbits,
                    )
                continue

            verdict = self._core_path()
            if verdict == health.PATH_LAN_UP:
                # The router answers and the core's machine is silent: not a
                # dead radio, so not the usual recovery. But a lossy link
                # (2026-05-06: the AP's rate control wedged, frames to the
                # core lost while the router still answered) looks exactly
                # like this, and only a reassociation cures it. So: ONE, after
                # LOSSY_LINK_AFTER_SEC of uninterrupted silence, at most every
                # LOSSY_LINK_EVERY_SEC — never for a refusal (a core restart).
                now = time.monotonic()
                silent_since = silent_since or now
                if (
                    now - silent_since >= LOSSY_LINK_AFTER_SEC
                    and (last_lossy == 0.0 or now - last_lossy >= LOSSY_LINK_EVERY_SEC)
                    and (last_reassociate == 0.0 or now - last_reassociate >= self.cfg.wifi_cooldown_sec)
                ):
                    last_lossy = now
                    log.warning(
                        "the core has been silent for %.0f min while the gateway "
                        "answers (rx=%.1f Mbit/s, signal=%s dBm): one Wi-Fi "
                        "recovery for a possibly lossy link (at most once an hour)",
                        (now - silent_since) / 60.0, rx, link.get("signal_dbm"),
                    )
                    self._reassociate_wifi()
                    last_reassociate = time.monotonic()
                    continue
            else:
                silent_since = None
            if verdict != health.PATH_DOWN:
                # The path works; the core itself is what's not talking (or
                # there is no address to ask yet). Recovering the Wi-Fi
                # would only add a real outage to a perceived one. The
                # connect loop keeps retrying.
                log.info(
                    "WS down for %.0fs but the network is fine (%s); not "
                    "touching the Wi-Fi (rx=%.1f Mbit/s, signal=%s dBm)",
                    ws_down_for, verdict or "no core address yet", rx,
                    link.get("signal_dbm"),
                )
                continue

            now = time.monotonic()
            cooldown_remaining = self.cfg.wifi_cooldown_sec - (now - last_reassociate)
            if last_reassociate > 0 and cooldown_remaining > 0:
                log.warning(
                    "WS down for %.0fs and neither the core's machine nor the "
                    "gateway answers (rx=%.1f Mbit/s); arming degraded mode "
                    "(cooldown blocks recovery for %.0fs more)",
                    ws_down_for, rx, cooldown_remaining,
                )
                self._network_degraded.set()
                continue

            log.warning(
                "WS down for %.0fs and neither the core's machine nor the "
                "gateway answers (rx=%.1f Mbit/s, signal=%s dBm, ssid=%r); "
                "recovering the Wi-Fi",
                ws_down_for, rx, link.get("signal_dbm"), link.get("ssid"),
            )
            ok = self._reassociate_wifi()
            last_reassociate = time.monotonic()
            if not ok:
                self._network_degraded.set()
                continue

            # Settle for the AP/STA to renegotiate before re-probing.
            # 3 s is empirically enough on the incident hardware (rate
            # jumped from 1 → 28+ Mbit/s within a second of reassociate).
            if self.shutdown_event.wait(3.0):
                return
            link2 = self._check_wifi_link()
            if link2 is not None:
                self._emit_wifi_status(link2)
            if self._core_path() != health.PATH_DOWN:
                log.info(
                    "wifi recovery worked: the network answers again "
                    "(rx=%s Mbit/s)",
                    (link2 or {}).get("rx_mbits"),
                )
                # Degraded clears once the WS is actually back (step 5).
            else:
                log.warning(
                    "wifi recovery did not restore the path "
                    "(rx=%s Mbit/s); arming degraded mode until next try "
                    "after cooldown",
                    (link2 or {}).get("rx_mbits"),
                )
                self._network_degraded.set()

    def _play_canned_mp3(self, mp3_path: Path, label: str) -> None:
        """Blocking play of a pre-rendered MP3 via mpg123 → ALSA.

        Used for the network-issues canned message — fires when the
        Pi has been disconnected long enough OR the watcher gave up
        on a reassociate. Keeps the user in the loop with a real
        explanation instead of silent failure.

        Held synchronously because the caller (`_wait_for_wake`) needs
        to know when the message has finished playing before going
        back to listen — otherwise wake-word predict could fire on
        the canned MP3's own audio bleeding into the mic.
        """
        if not mp3_path.exists():
            log.warning(
                "canned %s MP3 missing at %s — skipping playback. "
                "Has the Domovoi server regenerated canned sounds and "
                "synced satellite/sounds to this Pi?",
                label, mp3_path,
            )
            return
        self._leds.set_state("error")
        try:
            result = subprocess.run(
                self._platform.audio_out.mp3_argv(
                    self.cfg.music_alsa_device, str(mp3_path), self.cfg.tts_playback_gain
                ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=15.0,
            )
            if result.returncode != 0:
                log.warning(
                    "mpg123 canned playback rc=%d stderr=%s",
                    result.returncode,
                    (result.stderr or b"").decode(errors="replace")[:200],
                )
        except FileNotFoundError:
            log.warning("mpg123 not installed on this Pi; canned %s skipped", label)
        except subprocess.TimeoutExpired:
            log.warning("mpg123 canned playback timed out (15s)")
        finally:
            # Drop back to the appropriate idle state — _wait_for_wake
            # caller will set "listening" again on the next attempt.
            self._settle_ring()

    def _note_barge(self) -> None:
        """A barge-in is cutting the reply playing here."""
        self._reply_open = self._reply_given_up = False
        self._barge_count = getattr(self, "_barge_count", 0) + 1

    def _deferred_pi_action(
        self, action: str, arg: str | None = None, barges_at: int | None = None,
    ) -> None:
        """Wait for TTS playback to drain, then run the requested
        Pi-local action. Called from the receiver loop's response_end
        handler in a daemon thread so the asyncio loop isn't blocked.

        ``barges_at``: the barge-in count when the reply's response_end
        arrived. A short reply's response_end (and its action) comes
        before its first word plays; a barge-in over it after that drains
        the speaker just the same, so the action is dropped when the
        count has moved by then — the person never heard "OK, reconnecting
        now" (TURN-18).
        """
        if not self._playback_idle.wait(timeout=10.0):
            log.warning(
                "pi_action=%s: playback didn't drain within 10s; "
                "running action anyway",
                action,
            )
        if barges_at is not None and getattr(self, "_barge_count", 0) != barges_at:
            log.info("pi_action=%s: the reply was talked over; not running it", action)
            return
        if action == "reassociate_wifi":
            log.info("pi_action: voice-triggered wifi reassociate")
            self._reassociate_wifi()
        elif action == "set_voice":
            self._apply_voice_switch(arg)
        elif action == "restart":
            log.info("pi_action: restarting satellite service to apply config")
            self._restart_service()
        else:
            log.warning("pi_action: ignoring unknown action %r", action)

    def _apply_upgrade(self, payload: dict[str, Any]) -> None:
        """Self-upgrade this satellite (Feature 10): mirror the server's
        `satellite/` tree, then restart into the new code. Runs on a daemon
        worker thread (blocking HTTP + tarball backup + service restart).

        Order is failure-safe:
          1. Capture the PRE-upgrade version label + manifest (the watchdog
             needs them to revert exactly), then tarball the whole tree.
          2. Sync the code — on ANY error (network, sha256 mismatch, disk),
             restore the partial writes from the backup and DO NOT restart:
             the old code stays running and the on-disk tree stays consistent.
          3. On success: persist the new version label + manifest.
          4. Drop the pending marker (timeout DURATION + backup + the exact
             revert data) so the post-restart watchdog can roll back if the
             new code never reaches a `ready` frame, then restart the service.
          5. If the restart command itself fails, roll everything back now so
             stale new code can never boot later with no watchdog armed.

        The http_base is derived from our own live WS URL exactly as
        `_sync_sounds` does — the upgrade frame carries PATHS, never absolute
        URLs. Every filesystem op is OSError-guarded so a sidecar write hiccup
        can't crash the worker mid-upgrade.

        Refused on a device that holds no server fingerprint (round 7
        R7-SAT-4): its code and payload lists would come unsigned from
        whoever answers at the server's address, on a frame anyone on the
        socket can send. A device pins the first server identity it meets
        before it opens a socket (``_verify_server_identity``), so this only
        stops a device whose every identity check was stripped or failed;
        writing ``server_fingerprint`` into config.toml
        (satellite/PROVISIONING.md) lets it upgrade again."""
        if not _upgrade_is_pinned(self.cfg):
            log.error(
                "upgrade: refused. This device holds no server fingerprint, so "
                "nothing proves the new code comes from your Domovoi server. It "
                "records one the next time the server proves its identity, or "
                "write server_fingerprint into config.toml (satellite/PROVISIONING.md)"
            )
            return
        http_base = sound_sync.http_base_from_ws(self.cfg.domovoi_url)
        expected_sha = payload.get("expected_sha")
        timeout = float(payload.get("reconnect_timeout_sec", 90))

        # (1) Snapshot the pre-upgrade label + manifest BEFORE anything is
        # overwritten — the rollback path replays these to revert exactly.
        prev_sha = _read_synced_sha()
        prev_manifest_text = ""
        prev_manifest: dict[str, str] = {}
        try:
            if SYNCED_MANIFEST_SIDECAR.is_file():
                prev_manifest_text = SYNCED_MANIFEST_SIDECAR.read_text(encoding="utf-8")
                prev_manifest = json.loads(prev_manifest_text)
        except (OSError, ValueError) as e:
            log.warning("upgrade: previous manifest unreadable (%s); pruning nothing", e)

        # Atomic backup before any write.
        try:
            code_sync.backup_tree(SATELLITE_ROOT, UPGRADE_BACKUP)
        except Exception as e:
            log.error("upgrade: backup failed, aborting (no changes made): %s", e)
            return

        # (2) Sync — on ANY failure restore the partial writes from the backup
        # (a mid-batch sha mismatch may already have overwritten earlier files)
        # and DO NOT restart: the old code in memory + the on-disk tree both
        # stay consistent.
        try:
            result = code_sync.sync_code(
                http_base, SATELLITE_ROOT, CODE_EXT_ALLOW, prev_manifest,
                expected_fingerprint=_pinned_fingerprint(self.cfg)[0],
            )
        except Exception as e:
            log.error("upgrade: code sync failed; restoring tree, not restarting: %s", e)
            try:
                code_sync.restore_tree(UPGRADE_BACKUP, SATELLITE_ROOT)
            except Exception as re:
                log.error("upgrade: post-failure restore FAILED (%s); manual SSH restore may be needed", re)
            return
        log.info(
            "upgrade: synced sha=%s (%d downloaded, %d pruned)",
            expected_sha, result["downloaded"], len(result["pruned"]),
        )

        # (2b) IMPORT SELF-CHECK before restarting. The synced tree can still be
        # un-runnable even on a clean 0-downloaded sync — e.g. the on-disk
        # client.py references a sibling module the manifest never carried (an
        # inconsistent earlier hand-deploy, a transient). Restarting into that
        # crash-loops the service, and because it dies ON IMPORT the reconnect
        # watchdog never even arms to roll back. So dry-run the import in a fresh
        # subprocess (no audio device is grabbed at import time); on ANY failure,
        # restore the backup and DON'T restart — the old in-memory process keeps
        # serving and the room stays online instead of bricking on a bounce.
        try:
            check = subprocess.run(
                [sys.executable, "-c", "import satellite.client"],
                cwd=str(SATELLITE_ROOT.parent),
                capture_output=True,
                text=True,
                timeout=120,
            )
        except Exception as e:  # noqa: BLE001 — timeout / OSError → treat as failure
            log.error("upgrade: import self-check could not run (%s); aborting to be safe", e)
            check = None
        if check is None or check.returncode != 0:
            tail = (check.stderr or "")[-600:] if check is not None else "self-check did not run"
            log.error(
                "upgrade: synced code fails to import; restoring + NOT restarting: %s", tail
            )
            try:
                code_sync.restore_tree(UPGRADE_BACKUP, SATELLITE_ROOT)
            except Exception as re:  # noqa: BLE001
                log.error("upgrade: post-failure restore FAILED (%s); manual SSH restore may be needed", re)
            return

        # Files this upgrade ADDED (present in the new manifest, absent from the
        # old) — the watchdog unlinks these before restoring so a rollback is
        # byte-exact (tarfile.extractall alone never deletes added files).
        added_files = sorted(set(result["manifest"]) - set(prev_manifest))

        # (2c) Plugin satellite payloads — mirror enabled plugins' declared
        # files and stage any root work (apt/post-install) via the sudoers
        # helper. STRICTLY best-effort: a payload failure never blocks the
        # code upgrade (plugins degrade; the satellite runs).
        # A device whose hello did not list `plugin_payloads` (a spare
        # computer: no root helper) is sent `"plugin_payloads": false`, and
        # applies none: the payloads run as root on a Pi.
        skip_payloads = payload.get("plugin_payloads") is False or pc_engine.is_pc(self.cfg)
        if skip_payloads:
            log.info("upgrade: plugin payloads not applied on this device (none declared)")
        try:
            if skip_payloads:
                raise _SkipPayloads()
            from satellite import plugin_sync

            psync = plugin_sync.sync_plugin_payloads(
                http_base,
                expected_fingerprint=_pinned_fingerprint(self.cfg)[0],
            )
            if psync["root_work"]:
                plugin_sync.request_root_apply(psync["meta"], psync["root_work"])
        except _SkipPayloads:
            pass
        except Exception as e:  # noqa: BLE001 — degrade, never block the upgrade
            log.warning("upgrade: plugin payload sync failed (continuing): %s", e)

        # (3) Persist the new version label + manifest for the next prune base.
        try:
            SYNCED_SHA_SIDECAR.write_text((expected_sha or "") + "\n", encoding="utf-8")
        except OSError as e:
            log.warning("upgrade: failed to write synced_sha sidecar: %s", e)
        try:
            SYNCED_MANIFEST_SIDECAR.write_text(json.dumps(result["manifest"]), encoding="utf-8")
        except OSError as e:
            log.warning("upgrade: failed to write synced_manifest sidecar: %s", e)

        # (4) Arm the rollback watchdog (via marker) then restart into new code.
        # The marker stores the timeout DURATION (not an absolute deadline) so
        # the watchdog measures from new-process boot — a slow reboot doesn't
        # eat into the window. It also carries the exact revert data.
        try:
            UPGRADE_PENDING_MARKER.write_text(json.dumps({
                "timeout": timeout,
                "backup": str(UPGRADE_BACKUP),
                "prev_sha": prev_sha,
                "prev_manifest": prev_manifest_text,
                "added_files": added_files,
            }), encoding="utf-8")
        except OSError as e:
            log.warning("upgrade: failed to write pending marker (no auto-rollback): %s", e)

        # (5) Restart into the new code. We deliberately DO NOT roll back on a
        # falsey return: `systemctl --no-block restart` is fire-and-forget, and
        # systemd SIGTERMs THIS process (and the `systemctl` child it just
        # spawned) as it tears the unit down — so the call routinely reports
        # non-zero even though the restart absolutely happens. Treating that as
        # "restart failed → roll back" deleted the freshly-written version
        # sidecar and reverted perfectly good code on a healthy bounce.
        #
        # The real safety nets live elsewhere and cover both outcomes:
        #   • restart fired (the normal case) → new code boots → the reconnect
        #     watchdog, armed from the marker above, rolls back iff it never
        #     reconnects/handshakes within the window;
        #   • restart genuinely never fired (e.g. missing sudoers) → the old
        #     in-memory process keeps serving (room stays online), the new code
        #     + sidecar sit staged on disk, and the next restart boots them and
        #     arms the watchdog. Nothing is lost; nothing crash-loops.
        # So here we only fire-and-log.
        if not self._restart_service():
            log.warning(
                "upgrade: restart command returned non-zero — it was almost "
                "certainly still queued via --no-block (systemd SIGTERMs this "
                "process mid-call). New code + version sidecar are staged and "
                "the watchdog will arm on the next boot; not rolling back."
            )

    def _rollback_upgrade(
        self,
        backup: Path,
        prev_sha: str | None,
        prev_manifest_text: str,
        added_files: list[str],
    ) -> None:
        """Revert an upgrade EXACTLY: unlink files the upgrade added, restore
        the pre-upgrade tarball over the tree, and revert the version-label +
        manifest sidecars so the dashboard stops reporting the new SHA the
        satellite no longer runs (and the next prune baseline is the real prior
        manifest, not the failed one). Best-effort; every step is guarded."""
        for rel in added_files or []:
            added = code_sync.safe_dest(SATELLITE_ROOT, rel)
            if added is None or Path(rel).suffix not in CODE_EXT_ALLOW:
                continue
            try:
                added.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            code_sync.restore_tree(backup, SATELLITE_ROOT)
        except Exception as e:
            log.error("upgrade rollback: tarball restore FAILED (%s); manual SSH restore from %s needed", e, backup)
        try:
            if prev_sha:
                SYNCED_SHA_SIDECAR.write_text(prev_sha + "\n", encoding="utf-8")
            else:
                SYNCED_SHA_SIDECAR.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            if prev_manifest_text:
                SYNCED_MANIFEST_SIDECAR.write_text(prev_manifest_text, encoding="utf-8")
            else:
                SYNCED_MANIFEST_SIDECAR.unlink(missing_ok=True)
        except OSError:
            pass

    def _arm_upgrade_watchdog(self) -> None:
        """On startup, check for a pending self-upgrade (Feature 10) and arm a
        best-effort rollback. The marker carries the timeout DURATION, so the
        deadline is measured from THIS boot (a slow reboot can't eat the
        window). Spawn a daemon thread that waits out the deadline and — unless
        a `ready` frame has by then set `_upgrade_confirmed` — rolls the tree +
        version back and restarts onto the old code.

        No restart loop: the watchdog clears the marker as part of rolling
        back, so the rolled-back old code boots with no marker. A healthy boot
        that finds a stale marker also clears it on the `ready` frame.

        Caveat (documented v1 limitation): a crash ON IMPORT of the new code
        means this process never reaches here, so it cannot self-rollback —
        systemd just loops. That case needs a manual SSH restore from
        `satellite_backup.tar`. This watchdog only covers code that imports +
        starts but never reaches a clean server handshake.

        UNTESTED — Pi-only path."""
        try:
            if not UPGRADE_PENDING_MARKER.is_file():
                return
            marker = json.loads(UPGRADE_PENDING_MARKER.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.warning("upgrade watchdog: unreadable marker (%s); ignoring", e)
            return

        # Deadline measured from THIS boot — the marker stores a duration, not
        # an absolute time, so the reboot itself can't consume the window.
        timeout = float(marker.get("timeout", 90.0))
        deadline = time.time() + timeout
        log.info("upgrade watchdog: armed, rolling back in %.0fs unless confirmed", timeout)
        threading.Thread(
            target=self._upgrade_watchdog_run,
            args=(deadline, marker),
            daemon=True,
            name="upgrade-watchdog",
        ).start()

    def _upgrade_watchdog_run(self, deadline: float, marker: dict[str, Any]) -> None:
        """Wait out the upgrade deadline; if the new code never confirmed
        (no `ready` frame), roll back exactly to the pre-upgrade tree + version
        and restart onto the old code. Interruptible by shutdown."""
        remaining = max(0.0, deadline - time.time())
        # shutdown_event.wait returns True if shutdown fired first → bail.
        if self.shutdown_event.wait(remaining):
            return
        if self._upgrade_confirmed:
            return
        log.error("upgrade watchdog: new code never handshook within the deadline; rolling back")
        self._rollback_upgrade(
            Path(marker.get("backup", str(UPGRADE_BACKUP))),
            marker.get("prev_sha"),
            marker.get("prev_manifest", ""),
            marker.get("added_files", []),
        )
        try:
            UPGRADE_PENDING_MARKER.unlink(missing_ok=True)
        except OSError:
            pass
        self._restart_service()

    def _apply_voice_switch(self, name: str | None) -> None:
        """Persist a voice switch ("switch to <name>") so it survives
        restarts, then re-report it and re-sync this voice's clips. The
        switch confirmation the user just heard was already synthesized in
        the new voice by the server (voice_override); from here on the
        room's normal responses + greetings use it too."""
        if not name:
            log.warning("pi_action set_voice: no voice name provided; ignoring")
            return
        try:
            VOICE_SIDECAR.parent.mkdir(parents=True, exist_ok=True)
            VOICE_SIDECAR.write_text(name.strip() + "\n", encoding="utf-8")
            log.info("pi_action set_voice: now speaking as %r", name)
        except OSError as e:
            log.warning("pi_action set_voice: could not persist %r: %s", name, e)
            return
        # Re-report the new voice so the server's room cache flips for
        # subsequent turns, and pull the new voice's clips into the cache.
        self._emit_voice_status()
        if self.loop is not None:
            asyncio.run_coroutine_threadsafe(self._sync_sounds(), self.loop)

    # ── Wake / capture / barge state machine ──────────────────────────

    def _load_wake_model(self):  # -> openwakeword.model.Model
        """The wake model for this room's words. When a word pushed from the
        dashboard (the sidecar) fails to load, for any reason, the push is
        dropped and the configured word is loaded instead, once, with a
        warning: a pushed word must never stop the room at every start
        (R7F-SAT-1). A configured word that fails still fails."""
        try:
            return self._load_wake_words_model()
        except Exception as e:  # noqa: BLE001 - any load failure of a pushed word
            pushed = _sidecar_wake_slug()
            try:
                extras = WAKE_WORDS_SIDECAR.is_file()
            except OSError:
                extras = False
            if (not pushed or pushed == self.cfg.wake_word) and not extras:
                raise
            # A pushed main word, or a pushed extra word whose model is
            # there but broken (the main word unchanged): either way the
            # pushed words go, and the configured word loads alone.
            log.warning("wake words pushed to this room (%s) failed to load (%s); dropping "
                        "them and listening for the configured wake word %r alone",
                        ", ".join(repr(w) for w in ([pushed] if pushed else []) + (
                            ["the extra words"] if extras else [])), e,
                        self.cfg.wake_word)
            for side in (WAKE_SIDECAR, WAKE_WORDS_SIDECAR):
                try:
                    side.unlink(missing_ok=True)
                except OSError as err:
                    log.warning("wake word: couldn't remove %s: %s", side, err)
            return self._load_wake_words_model()

    def _load_wake_words_model(self):  # -> openwakeword.model.Model
        from openwakeword.model import Model as WakeWordModel

        # Resolve the EFFECTIVE wake words + models, honoring the runtime
        # sidecars (words pushed from the dashboard) over the [wake] config.
        # The openWakeWord prediction dict is keyed by each loaded model's
        # STEM, which each slug MUST match — they derive from the same
        # sidecar slug (or both from cfg) so they can't disagree. Cached
        # once at load: every `pred.get(...)` site reads
        # `self._wake_thresholds`, not the raw cfg value. The words share
        # one audio front end (satellite/wake_words.py); each extra one is a
        # small classifier with its own threshold.
        words = _effective_wake_words(self.cfg)
        self._wake_word = words[0]["slug"]
        self._wake_threshold = words[0]["threshold"]
        self._wake_thresholds = {w["slug"]: float(w["threshold"]) for w in words[1:]}
        model_path = words[0]["path"]

        # Custom-trained model (e.g. "Hey Domovoi") if a path resolved — the
        # openWakeWord prediction key is the model file's stem, which the
        # slug must match. Otherwise the named pre-bundled model, downloaded
        # on first use.
        if model_path:
            log.info(
                "loading custom wake model from %s (wake word %r)",
                model_path, self._wake_word,
            )
        if len(words) > 1:
            log.info("loading %d wake words: %s", len(words),
                     ", ".join(f"{w['slug']} (threshold {w['threshold']:.2f})" for w in words))
        oww = WakeWordModel(
            wakeword_models=[w["path"] or w["slug"] for w in words],
            inference_framework="onnx",
        )
        # What the health sample reports as this room's wake word: the model
        # that loaded, by the name openWakeWord keys it on (the file's stem,
        # or the built-in's name). Set only once the load succeeded.
        self._wake_model_loaded = Path(model_path).stem if model_path else self._wake_word
        # Every reset from here on reuses the noise features this load just
        # computed (see _WAKE_RESET_NOISE_SAMPLES) — one of them runs
        # between the wake acknowledgement and the capture.
        if not _lighten_wake_streaming(oww):
            log.warning(
                "wake model: this openWakeWord is not shaped as expected, so it "
                "keeps copying its whole 10 s audio buffer on every 80 ms chunk "
                "(a quarter or more of its CPU on a Pi Zero 2 W)"
            )
        if not _prime_wake_reset(oww):
            log.warning(
                "wake model: this openWakeWord is not shaped as expected, so "
                "every reset recomputes its noise features (over a second on "
                "a Pi Zero 2 W, spent before each capture opens)"
            )
        return oww

    def _wait_for_wake(self, oww) -> bool:
        """Block until wake word is heard. Returns False on shutdown.

        While we're here doing nothing useful with the wake predictor's
        cycles, we also keep a rolling buffer of recent frame dBFS so
        the noise-gate threshold can be re-derived periodically without
        a separate sampling pass — cheap continuous adaptation to
        seasonal HVAC, evening TV, etc.
        """
        # No wake is pending: nothing of an earlier one is carried over.
        self._woke_mute_count = None
        # The loop is alive and about to listen: stamp the heartbeat BEFORE
        # the turn is marked over. Otherwise the health monitor could read
        # "idle, heartbeat as old as the whole turn" in the second or so
        # the drain and the model reset below take (self-check 2).
        self._wake_heartbeat = time.monotonic()
        # Back to listening for the wake word: whatever turn there was is
        # over, and a music_start held for it may play now
        # (`_music_hold_reason`).
        self._turn_open = False
        self._drain_mic()
        # Safety: the acknowledgement is waited out before every capture, so
        # nothing should still be playing; a player that is, is stopped.
        self._stop_ack()
        _reset_wake_model(oww)
        # Patience and cooldown (satellite/wake_gate.py): the score must stay
        # up for `patience_frames` chunks in a row and reach the threshold;
        # and after a turn that went wrong (ignored as background talk, cut
        # off at the recording cap, an error or no reply) nothing wakes the
        # room for `cooldown_sec`. After an ordinary turn, no cooldown.
        # One gate per word, each at its own threshold (1.4.0: a room may
        # have several words; satellite/wake_words.py). The patience and the
        # cooldown are the room's, the same for every word.
        thresholds = self._wake_word_thresholds()
        many = len(thresholds) > 1
        gates = {
            slug: wake_gate.WakeGate(
                threshold,
                getattr(self.cfg, "wake_patience_frames", wake_gate.PATIENCE_DEFAULT),
                getattr(self.cfg, "wake_cooldown_sec", wake_gate.COOLDOWN_SEC_DEFAULT),
            )
            for slug, threshold in thresholds.items()
        }
        gate = next(iter(gates.values()))
        # The last few chunk scores and the near-miss tracker, per word, for
        # the log: what a real wake word looks like around its peak (one
        # chunk or several), and how often a real attempt falls just short
        # of the threshold, are what the threshold and the patience are
        # tuned with (2026-11-10: a real far-field wake scored 0.90 on ONE
        # chunk).
        recents: dict[str, deque[float]] = {
            slug: deque(maxlen=wake_gate.SCORE_WINDOW) for slug in gates}
        nears = {slug: wake_gate.NearMiss(g.threshold) for slug, g in gates.items()}
        quiet, self._quiet_next_wake = self._quiet_next_wake, False
        for g in gates.values():
            g.quiet_for(time.monotonic(), None if quiet else 0.0)
        cooldown_logged = not quiet or gate.cooldown_sec <= 0
        if many:
            log.info("listening for wake words %s in room %r",
                     ", ".join(repr(w) for w in gates), self.cfg.room_id)
        else:
            log.info("listening for wake word %r in room %r", self._wake_word, self.cfg.room_id)
        # openwakeword's predict() requires chunks that are multiples of 80 ms
        # (1280 samples at 16 kHz). Mic frames are 30 ms (480 samples), so we
        # batch them into a remainder buffer and call predict() once per
        # 1280-sample slice. Sub-minimum chunks make the model silently
        # return zero-prediction every call.
        OWW_CHUNK = 1280  # 80 ms @ 16 kHz
        pending = np.empty(0, dtype=np.int16)
        mutes = getattr(self, "_mute_count", 0)

        # Rolling ambient — capped at ~30 s of frames so the per-cycle
        # derivation runs over a meaningful window without unbounded
        # memory growth. Cap on int math to dodge floating-point creep.
        ambient_samples: list[float] = []
        max_ambient = int(30 * 1000 / FRAME_MS)
        last_recalibrate = time.monotonic()
        # What the wake model made of the room, logged every
        # WAKE_STATS_EVERY_SEC (office satellite, 2026-12-02: after a socket
        # drop mid-turn it ran the model for 26 minutes, heard the room
        # getting louder, and never logged a single near miss while its
        # wake word was said. One line like this would have said whether
        # the scores were zero or just under the bar).
        stats_since = time.monotonic()
        stats_chunks = 0
        stats_best = 0.0
        stats_best_word = self._wake_word

        while not self.shutdown_event.is_set():
            # A drop-in started while we were idle — bail so the mic thread's
            # outer loop can switch into the open-mic relay loop. The caller
            # re-checks dropin_active before treating this as shutdown.
            if self.dropin_active.is_set():
                return False
            # Conversational chat mode started while we were idle (Feature #8) —
            # bail so the outer loop can switch into `_chat_loop`. The caller
            # re-checks `chat_active` before treating this as shutdown, exactly
            # like the drop-in case.
            if self.chat_active.is_set():
                return False
            # A wake-clip recording started while we were idle (Feature #5) —
            # bail so the outer loop can switch into `_wake_recording_loop`.
            # The caller re-checks `wake_recording` before treating this as
            # shutdown, exactly like the drop-in case.
            if self.wake_recording.is_set():
                return False
            # The wake loop's heartbeat (self-check 2): stamped every pass,
            # frames or not, so a loop that is alive but starved of audio
            # is told apart from one that is stuck.
            self._wake_heartbeat = time.monotonic()
            try:
                frame = self.raw_q.get(timeout=0.1)
            except queue.Empty:
                continue

            # Track ambient before doing wake prediction; the latter is
            # CPU-heavy on the Pi Zero 2 W and we don't want a
            # cancellation point between "got frame" and "added to
            # ambient" causing a sample drop.
            ambient_samples.append(_frame_dbfs(frame))
            if len(ambient_samples) > max_ambient:
                ambient_samples = ambient_samples[-max_ambient:]
            now = time.monotonic()
            if now - last_recalibrate > self.cfg.noise_gate_recalibrate_interval_sec:
                self._maybe_recalibrate(ambient_samples)
                last_recalibrate = now
            if now - stats_since >= WAKE_STATS_EVERY_SEC:
                loud = _percentile_dbfs(ambient_samples, 0.95)
                log.info(
                    "wake loop: %d chunks scored in %.0fs, best %.3f (%r, threshold %.2f); "
                    "room p95 %s dBFS",
                    stats_chunks, now - stats_since, stats_best, stats_best_word,
                    thresholds.get(stats_best_word, self._wake_threshold),
                    "-" if loud is None else f"{loud:.1f}",
                )
                stats_since, stats_chunks, stats_best = now, 0, 0.0

            if getattr(self, "_mute_count", 0) != mutes:
                # Muted since the last frame: nothing heard before it counts.
                mutes = getattr(self, "_mute_count", 0)
                pending = np.empty(0, dtype=np.int16)
                _reset_wake_model(oww)
                for g in gates.values():
                    g.reset()
            pending = np.concatenate([pending, np.frombuffer(frame, dtype=np.int16)])
            while pending.size >= OWW_CHUNK:
                chunk, pending = pending[:OWW_CHUNK], pending[OWW_CHUNK:]
                try:
                    pred = oww.predict(chunk)
                except Exception as e:
                    log.warning("wake-word predict failed: %s", e)
                    # A gap in the scores: a run across it is not "in a row".
                    for g in gates.values():
                        g.reset()
                    continue
                chunk_at = time.monotonic()
                stats_chunks += 1
                for slug in gates:
                    try:
                        sc = float(pred.get(slug, 0.0))
                    except (TypeError, ValueError):
                        continue
                    if sc > stats_best:
                        stats_best, stats_best_word = sc, slug
                fired = False
                fired_slug = self._wake_word
                recent_scores = recents[fired_slug] if fired_slug in recents else deque()
                for slug, word_gate in gates.items():
                    scores = recents[slug]
                    score = pred.get(slug, 0.0)
                    try:
                        scores.append(float(score))
                    except (TypeError, ValueError):
                        scores.append(0.0)
                    which = f" {slug!r}" if many else ""
                    if word_gate.feed(score, chunk_at) and not fired:
                        fired, fired_slug = True, slug
                        gate, recent_scores = word_gate, scores
                    missed = nears[slug].feed(scores[-1], chunk_at)
                    if missed is not None and not fired:
                        log.info(
                            "wake%s score peaked %.3f, under the threshold %.2f: not a wake "
                            "(scores %s)",
                            which, missed, word_gate.threshold, wake_gate.format_scores(scores),
                        )
                    short = word_gate.take_short_run()
                    if short is not None:
                        log.info(
                            "wake%s score %.3f for %d chunk(s), %d needed in a row: not a wake "
                            "(scores %s)",
                            which, short[0], short[1], word_gate.patience,
                            wake_gate.format_scores(scores),
                        )
                if not cooldown_logged and not any(g.in_cooldown(chunk_at) for g in gates.values()):
                    cooldown_logged = True
                    for slug, word_gate in gates.items():
                        swallowed = word_gate.take_cooldown_peak()
                        if swallowed is not None:
                            log.info(
                                "wake word%s ignored in the %.1fs after the last turn "
                                "(peak score %.3f, threshold %.2f)",
                                f" {slug!r}" if many else "",
                                word_gate.cooldown_sec, swallowed, word_gate.threshold,
                            )
                if fired:
                    woke_at = chunk_at
                    # For the capture's `utterance_start` (`wake_ms`,
                    # `wake_score`, `wake_word`).
                    self._woke_at = woke_at
                    self._woke_mute_count = getattr(self, "_mute_count", 0)
                    self._wake_score = gate.last_peak
                    self._wake_fired = fired_slug
                    # The other words' runs don't carry into the next listen.
                    for g in gates.values():
                        if g is not gate:
                            g.reset()
                    # A turn is open from here until this thread is back at
                    # the top of this method: no music starts in it. Marked
                    # BEFORE the `_stop_music` below, which is what makes the
                    # hold race-free (see `_music_hold_reason`).
                    self._turn_open = True
                    # The peak score, in the log ring: what a false wake from
                    # the TV scored is the number a threshold is tuned with.
                    log.info(
                        "wake word%s detected (peak score %.3f over %d chunk(s); "
                        "threshold %.2f, %d in a row needed; scores %s)",
                        f" {fired_slug!r}" if many else "", gate.last_peak or 0.0, gate.last_run, gate.threshold,
                        gate.patience, wake_gate.format_scores(recent_scores),
                    )
                    for n in nears.values():
                        n.reset()
                    # Network-degraded short-circuit — when the WS is
                    # genuinely down OR the watcher gave up on a
                    # reassociate, the server round-trip will
                    # fail. Play the canned local MP3 instead of
                    # streaming into the void.
                    #
                    # CRITICAL: re-verify the WS state at the moment
                    # of decision instead of trusting a possibly-stale
                    # `_network_degraded` flag. The flag's set/clear
                    # cadence is loose (60 s wifi poll + async WS
                    # reconnect), so a successful reconnect can leave
                    # the flag set for up to a minute after WS is back.
                    # We were burning users with the canned message
                    # well after the server was reachable again
                    # — see 2026-05-07 user report. The
                    # _ws_disconnected_since timestamp is the
                    # source-of-truth: None == currently connected.
                    if self._network_degraded.is_set():
                        if self._ws_disconnected_since is None:
                            log.info(
                                "network_degraded flag was set but WS "
                                "is currently connected; clearing "
                                "stale flag and proceeding normally"
                            )
                            self._network_degraded.clear()
                        else:
                            log.warning(
                                "wake fired, WS down for %.0fs; "
                                "playing canned MP3 instead of streaming",
                                time.monotonic() - self._ws_disconnected_since,
                            )
                            self._stop_music()
                            self._drain_mic()
                            _note_problem(self, "unreachable_at_wake")
                            # A room whose server changed says THAT (no
                            # network advice), every time it is asked.
                            if not (self._server_changed_fp and self._say_server_changed()):
                                self._play_canned_mp3(
                                    _resolve_sound("network_issues.mp3"), "network-issues"
                                )
                            # Reset the wake model so its internal state
                            # doesn't carry forward the canned playback's
                            # echo as primed wake context.
                            _reset_wake_model(oww)
                            self._drain_mic()
                            self._turn_open = False
                            # No server: a turn that went wrong.
                            for g in gates.values():
                                g.quiet_for(time.monotonic())
                            cooldown_logged = gate.cooldown_sec <= 0
                            continue  # back to listening
                    # The room just before the wake phrase (and the phrase):
                    # the claim's floor and this capture's gate.
                    pre_wake = list(ambient_samples[-_PRE_WAKE_FRAMES:])
                    self._pre_wake_dbfs = pre_wake
                    # A room with several satellites (1.5.0): one turn per
                    # wake word. Claim it and wait for the core's answer
                    # (at most 150 ms), holding the chime and the music
                    # stop. Only the owner goes on to the acknowledgement
                    # and the capture.
                    if self._claims_active():
                        claim, decision = self._claim_wake(
                            fired_slug, gate.last_peak, pre_wake,
                            barge_in=self._reply_playing_here(),
                        )
                        if decision.role != wake_claim.OWNER:
                            self._pre_wake_dbfs = None
                            self._woke_at = self._wake_score = self._wake_fired = None
                            self._quiet_listen(claim, decision, pre_wake)
                            if self.shutdown_event.is_set():
                                return False
                            # Back to listening after a second (owner Q5).
                            self._turn_open = False
                            _reset_wake_model(oww)
                            pending = np.empty(0, dtype=np.int16)
                            for g in gates.values():
                                g.quiet_for(time.monotonic(), wake_claim.COOLDOWN_SEC)
                            cooldown_logged = True
                            continue
                    # Flip the LED to "listening" immediately so the
                    # user gets feedback the moment we detect them —
                    # before the housekeeping below, which can take
                    # hundreds of ms (and up to 3 s if `_stop_music`
                    # has to terminate an actively-streaming mpg123).
                    # The redundant set at the top of `_stream_capture`
                    # is a no-op when state is already "listening".
                    self._leds.set_state("listening")
                    # Note whether music was playing BEFORE stopping it — if
                    # so a spoken greeting is skipped (a line on top of
                    # just-stopped music is an abrupt interruption).
                    music_was_playing = self._is_music_playing()
                    # Kill any running music so the mic captures the user's
                    # next command cleanly (Pi OS Lite has no software mixer
                    # — music + mic on the same card = garbled transcript).
                    self._stop_music()
                    # What the mic heard since the wake word: looked at for
                    # the talk-through check when a sound is about to play
                    # (it becomes the capture's start if they are still
                    # talking), dropped otherwise, as it always was.
                    post_wake: list[bytes] | None = None
                    sound_heard = False
                    if self._ack_would_sound(music_was_playing):
                        if music_was_playing:
                            # Queued while the music played (and while it
                            # was being stopped): dropped, never judged.
                            self._drain_mic()
                        sound_heard = self._sound_playing_here()
                        if sound_heard:
                            # Its echo is no evidence: no window to wait
                            # for, dropped as before.
                            self._drain_mic()
                        else:
                            post_wake = self._post_wake_window()
                    else:
                        self._drain_mic()
                    # Acknowledge ([wake] ack_mode), then listen: the
                    # greeting or chime plays to its end and what the mic
                    # heard under it is dropped, so the capture that follows
                    # holds only what was said after it. Done after
                    # _stop_music so its player doesn't race the music one
                    # for the output device.
                    try:
                        self._acknowledge_wake(
                            music_was_playing, woke_at, post_wake, sound_heard=sound_heard,
                        )
                    except Exception:
                        # Best-effort, like the sound itself: whatever went
                        # wrong in it, the wake still gets its capture. Left
                        # to propagate, it would end the mic thread — a
                        # satellite that stays online and never hears
                        # another word.
                        log.exception("wake ack failed; listening without it")
                        self._stop_ack()
                        self._greeting_played_this_turn = False
                        self._greeting_clip_name = None
                        self._ack_before_capture = False
                        self._wake_prefix = []
                        self._ack_report = {}
                    if self.shutdown_event.is_set():
                        return False
                    # Cheap (see _WAKE_RESET_NOISE_SAMPLES): whatever this
                    # costs is spent with the person already talking, and
                    # the capture starts that far behind them.
                    _reset_wake_model(oww)
                    return True
        return False

    # ── One turn per wake word (1.5.0, satellite/wake_claim.py) ────────

    def _claim_book(self) -> "wake_claim.ClaimBook":
        book = getattr(self, "_claims", None)
        if book is None:
            book = self._claims = wake_claim.ClaimBook()
        return book

    def _claims_active(self) -> bool:
        """This wake is claimed: the core lists `wake_claim` in `ready` and
        the room says `claim: true`. Otherwise the wake goes exactly as it
        always did, with no added delay."""
        return bool(getattr(self, "_room_claim", False)) and (
            wake_claim.ABILITY in getattr(self, "_core_features", frozenset())
        )

    def _cancel_owned_claim(self) -> None:
        """A call, chat or recording took the microphone before the owned
        wake's capture: the core frees the turn at once."""
        self._woke_mute_count = None
        claim, self._owner_claim = getattr(self, "_owner_claim", None), None
        if (claim is None or self._claim_book().revoked(claim)
                or "capture_cancel" not in getattr(self, "_core_features", frozenset())):
            return
        self._emit_text({"type": "capture_cancel", "claim": claim, "reason": "call"})

    def _reply_playing_here(self) -> bool:
        """This device's speaker is playing (or draining) a reply, or the
        room's synced playout is speaking (1.5.0: an answer, a timer or an
        announcement from every speaker): a wake word now is a barge-in."""
        return (self.playback_active.is_set() or not self._playback_idle.is_set()
                or self._room_speech_playing())

    def _room_speech_playing(self) -> bool:
        """The room player has a spoken sound playing or queued
        (`speech` spans on /v1/room-audio)."""
        rp = getattr(self, "_room_player", None)
        if rp is None:
            return False
        try:
            return bool(rp.speech_playing())
        except Exception:  # noqa: BLE001 — a hint for the barge-in flag only
            return False

    def _claim_wake(
        self, word: str, score: float | None, pre_wake: list[float], *, barge_in: bool = False,
    ) -> "tuple[int, wake_claim.Decision]":
        """Send `wake_claim` and wait for its `wake_grant`, at most
        `wake_claim.FAIL_OPEN_SEC`; no answer is owning the turn (fail
        open). The mic keeps filling `raw_q` meanwhile, so nothing said is
        lost. An owner's claim goes on its `utterance_start`."""
        book = self._claim_book()
        claim = book.open()
        floor = adaptive_gate.pre_wake_floor(pre_wake)
        sent = self._emit_text(
            wake_claim.claim_frame(claim, word, score, floor, barge_in=barge_in)
        )
        decision = wake_claim.decide(book.wait(claim) if sent else None)
        if decision.role == wake_claim.OWNER:
            book.own(claim)
            self._owner_claim = claim
        log.info(
            "wake claim %d%s: %s%s (floor %s dBFS)",
            claim, " (barge-in)" if barge_in else "", decision.role,
            " — no answer in time, failing open" if decision.failed_open and sent else "",
            "-" if floor is None else f"{floor:.1f}",
        )
        return claim, decision

    def _drop_revoked_wake(self) -> bool:
        """A `quiet` grant that came after the fail-open, before this
        wake's `utterance_start`: another device owns the turn, so nothing
        is captured. The core holds a quiet stream for this device, which
        only `quiet_end` closes. False when the claim still stands."""
        claim = getattr(self, "_owner_claim", None)
        if not self._claim_book().revoked(claim):
            return False
        self._owner_claim = None
        self._emit_text({"type": "quiet_end", "claim": claim, "frames": 0,
                         "reason": wake_claim.STOPPED})
        log.info("wake claim %s answered quiet after failing open; not capturing", claim)
        return True

    def _capture_gate(self, pre_wake: list[float] | None) -> "adaptive_gate.CaptureGate | None":
        """This capture's speech gate (noisy rooms, stage 1): the pre-wake
        floor + 6 dB, then the speaker's own level - 15 dB
        (satellite/adaptive_gate.py). None when `[listen] adaptive_gate`
        is off: the fixed `[noise_gate] dbfs`, as before. A capture with no
        pre-wake window (a follow-up, a barge-in) has no floor: only the
        speaker's level applies."""
        if not getattr(self.cfg, "adaptive_gate", False):
            return None
        return adaptive_gate.CaptureGate.from_pre_wake(pre_wake or [], self.cfg.noise_gate_dbfs)

    def _quiet_listen(self, claim: int, decision: "wake_claim.Decision",
                      pre_wake: list[float] | None) -> None:
        """A claim answered `quiet`: no chime, no greeting, no music stop;
        the LED only fades. Stream the command as heard, at most
        `stream_ms` of it, or on to this device's own end of speech once
        the core keeps it (`capture_keep`); `end_capture {claim}` stops it.
        Then `quiet_end`. `stream_ms: 0` is a stand-down: nothing streamed,
        nothing sent. The caller holds the wake word off for
        `wake_claim.COOLDOWN_SEC` afterwards."""
        self._leds.set_state("quiet")
        if decision.role != wake_claim.QUIET:
            return
        book = self._claim_book()
        book.start_quiet(claim)
        # A mute after this stream has ended must still reach the server.
        self._last_quiet = (claim, time.monotonic())
        gate = self._capture_gate(pre_wake)
        vad = webrtcvad.Vad(self.cfg.vad_aggressiveness)
        limit = decision.stream_frames
        max_frames = int(self.cfg.max_record_seconds * 1000 / FRAME_MS)
        silence_limit = int(self.cfg.silence_timeout * 1000 / FRAME_MS)
        frames = silent = 0
        speaking = False
        reason = wake_claim.LIMIT
        mutes, self._woke_mute_count = getattr(self, "_woke_mute_count", None), None
        if mutes is None:
            mutes = getattr(self, "_mute_count", 0)
        try:
            while True:
                if getattr(self, "_muted", False) or getattr(self, "_mute_count", 0) != mutes:
                    reason = wake_claim.MUTED  # what it heard is not to be used
                    break
                if (getattr(self, "dropin_active", None) is not None
                        and self.dropin_active.is_set()):
                    reason = wake_claim.CALL  # as with mute: not to be used
                    break
                if self.shutdown_event.is_set() or book.stopped:
                    reason = wake_claim.STOPPED
                    break
                kept = book.kept
                if not kept and frames >= limit:
                    reason = wake_claim.LIMIT
                    break
                if kept and frames >= max_frames:
                    reason = "max_record_seconds"
                    break
                try:
                    frame = self.raw_q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if not self._emit_audio(frame):
                    reason = (wake_claim.MUTED if getattr(self, "_muted", False)
                              else wake_claim.STOPPED)
                    break
                frames += 1
                d = _frame_dbfs(frame)
                threshold = gate.threshold() if gate is not None else self.cfg.noise_gate_dbfs
                is_speech = d >= threshold and vad.is_speech(frame, SAMPLE_RATE)
                if gate is not None and is_speech:
                    gate.observe(d, True)
                if is_speech:
                    speaking, silent = True, 0
                elif speaking:
                    silent += 1
                    if kept and silent >= silence_limit:
                        reason = "vad_silence_after_speech"
                        break
        finally:
            book.end_quiet()
        self._emit_text({"type": "quiet_end", "claim": claim, "frames": frames, "reason": reason})
        log.info("quiet stream %d ended (%s) after %d frames", claim, reason, frames)

    def _stream_capture(
        self,
        prefix_frames: list[bytes],
        pre_speech_timeout_sec: float | None = None,
        *,
        wake_no_speech_sec: float | None = None,
    ) -> bool:
        """Stream PCM until VAD silence-timeout. Emits utterance_end on exit.

        Returns False if shutdown was triggered, OR if ``pre_speech_timeout_sec``
        is set and the user didn't start speaking within that window —
        used by the follow-up flow so a "did I get that right?" prompt
        that gets ignored doesn't hold the mic open for the full 30 s
        ``max_record_seconds`` — OR if the closing control frame could not
        be handed to a live session. In every case False means "no reply is
        coming; do not wait for one." The last case matters when the wake
        fires during a reconnect backoff: the frames are dropped at the
        source, and `_on_session_ended` (which normally releases
        `response_done`) has already run, so a caller that waited anyway
        would sit in `_await_response_with_barge` until the NEXT session
        ended — hours, if the reconnect right after the wake succeeds.

        Tracks frame dBFS during capture and, if the median ends up
        meaningfully above the calibrated noise gate, emits a
        ``noisy_capture`` control frame instead of ``utterance_end``.
        That tells the server the audio is unlikely to transcribe
        cleanly — the server responds with a stock apology TTS
        and the satellite re-derives its noise gate against the new
        ambient on the way back to wake-word listen.

        The core can also end the capture (early commit): an
        `end_capture` naming this capture sets `_end_capture`, checked
        before every frame, and the capture ends there — exit reason
        `server_endpoint`, no noisy-capture check (the core is already
        answering; an apology would cancel that answer), and an
        `utterance_end` all the same, which the core reads only to record
        whether speech came after it stopped listening. For that the mic
        is read on, sending nothing, for as long as this satellite would
        still have been listening (`_listen_after_end`).
        """
        with self._capture_lock:
            self._capture_utt = self._utt_seq
            self._end_capture.clear()
            # A late `quiet` between `utterance_start` and here found no
            # capture to end. Asked only now: a later one sees the capture.
            claim = getattr(self, "_capture_claim", None)
            if claim is not None and self._claim_book().revoked(claim):
                self._end_capture.set()
        try:
            return self._capture(
                prefix_frames, pre_speech_timeout_sec, wake_no_speech_sec=wake_no_speech_sec,
            )
        finally:
            self._turn_capturing = False
            with self._capture_lock:
                self._capture_utt = None

    def _stop_own_music_under_capture(self, utt: int) -> bool:
        """The bound on a capture this satellite itself is filling with
        sound: if its music player is running while a capture is open, stop
        it now, loudly. Checked before every frame of a capture.

        Nothing should start music during a capture — a music_start is held
        until the turn is over (`_music_hold_reason`) and every path that
        opens a capture stops the music first — so this firing is a bug. But
        what it guards against is a capture that hears the music as one
        long sentence: it never finds the silence that ends it and runs to
        `max_record_seconds` (30 s), and the lyrics are transcribed and
        answered. Stopped here (with whatever the player forked, see
        `_signal_player`), the room goes quiet and the capture ends on its
        own silence. Returns whether it stopped anything."""
        proc = getattr(self, "_music_proc", None)
        if proc is None or proc.poll() is not None:
            return False
        log.error(
            "capture %s: this satellite's own music player is running while "
            "the microphone is open — it would hear the music as speech until "
            "max_record_seconds. Stopping it. This should not happen (a "
            "music_start is held until the turn is over); please report it "
            "with this log.", utt,
        )
        self._stop_music()
        return True

    def _reply_may_be_playing(self, since: int) -> bool:
        """Whether a reply that started after `since` (a `_response_starts`
        count) may already be coming out of the speaker: some of its audio
        has arrived, and it is not being held in the receiver's prebuffer
        (flushed, or no prebuffer at all). The count keeps the previous
        reply out of it: its flags stand until the next `response_start`."""
        if getattr(self, "_response_starts", 0) == since:
            return False
        received = getattr(self, "_response_audio_received", None)
        if received is None or not received.is_set():
            return False
        return not getattr(self, "_prebuffer_active", False)

    def _listen_after_end(
        self, vad: Any, silent_frames: int, silence_limit: int, frames_left: int,
        reply_mark: int = 0,
    ) -> tuple[int, int]:
        """After the core ended the capture (`end_capture`), go on reading
        the mic — sending nothing — for as long as this satellite's own
        endpointing would still have been listening: until its silence
        timeout would have ended the capture (`silent_frames` of it have
        gone by), or until the person speaks again. Returns
        `(voiced_after_ms, listened_ms)`: when speech came back, in ms
        after the capture's last frame (0 when it didn't), and how long
        the mic was read.

        This is what makes an early commit's cut-in visible. The core
        stopped listening at a pause its hold judged final; if the person
        was only pausing ("set a timer for ten minutes ... for the pasta"),
        the rest of the sentence comes after the capture — and the frames
        already on their way when the capture ended hold only its first
        30-90 ms. Stops early (a shorter `listened_ms`) when the reply may
        already be playing — its sound would come back through the mic —
        when the mic stalls, or on shutdown. `reply_mark`: the
        `_response_starts` count when the capture began."""
        wanted = max(0, min(silence_limit - silent_frames, frames_left))
        deadline = time.monotonic() + wanted * FRAME_MS / 1000 + 0.5
        listened = 0
        while listened < wanted and not self.shutdown_event.is_set():
            if self._reply_may_be_playing(reply_mark) or time.monotonic() > deadline:
                break
            try:
                frame = self.raw_q.get(timeout=0.1)
            except queue.Empty:
                continue
            listened += 1
            if _frame_dbfs(frame) >= self.cfg.noise_gate_dbfs and vad.is_speech(frame, SAMPLE_RATE):
                return listened * FRAME_MS, listened * FRAME_MS
        return 0, listened * FRAME_MS

    def _capture(
        self,
        prefix_frames: list[bytes],
        pre_speech_timeout_sec: float | None,
        *,
        wake_no_speech_sec: float | None = None,
    ) -> bool:
        """The capture loop itself; see `_stream_capture`.

        ``wake_no_speech_sec`` (a capture after a wake word, SAT-23): no
        speech at all within that many seconds ends the capture as a false
        wake (`exit_reason` "no_speech_after_wake"), with an utterance_end
        all the same so the core ends the turn and restores the music."""
        if _muted_under_capture(self):
            return self._cancel_capture(0, "muted")
        if _call_opened_under_capture(self):
            return self._cancel_capture(0, "call")
        self._leds.set_state("listening")
        vad = webrtcvad.Vad(self.cfg.vad_aggressiveness)
        # Talking through the wake word (`_acknowledge_wake`): the frames
        # heard after it open this capture, taken once like the ack fields.
        # They were taken off the mic queue, so the loop below reads on from
        # the frame after them: none is sent twice or skipped. Unlike a
        # barge-in prefix they are NOT taken as proof of speech: each is
        # judged like a loop frame (counts, first/last voiced, the gate),
        # but `speaking` waits for a voiced frame in the loop, and SAT-23's
        # false-wake limit still applies - a false wake whose window caught
        # a cough or a TV word still ends as no_speech_after_wake.
        talk_prefix = getattr(self, "_wake_prefix", None) or []
        ack_report = getattr(self, "_ack_report", None) or {}
        self._wake_prefix, self._ack_report = [], {}
        talk = bool(talk_prefix) and not prefix_frames
        if talk:
            prefix_frames = talk_prefix
        # With SAT-23 off ([listen] wake_pre_speech_timeout = 0) there is no
        # false-wake limit to keep, and a capture that waited for more
        # speech after a command said wholly inside the window would run
        # to max_record_seconds: the prefix counts as speech there, as
        # before.
        # Otherwise it is proof only when clearly speech (see
        # _TALK_PROVEN_VOICED), decided once the prefix is judged below.
        talk_unproven = talk and bool(wake_no_speech_sec)
        speaking = bool(prefix_frames) and not talk_unproven
        silent_frames = 0
        silence_limit = int(self.cfg.silence_timeout * 1000 / FRAME_MS)
        max_frames = int(self.cfg.max_record_seconds * 1000 / FRAME_MS)
        pre_speech_limit = (
            int(pre_speech_timeout_sec * 1000 / FRAME_MS)
            if pre_speech_timeout_sec is not None
            else None
        )
        pre_speech_silent = 0
        wake_no_speech_limit = (
            int(wake_no_speech_sec * 1000 / FRAME_MS)
            if wake_no_speech_sec and (talk or not prefix_frames)
            else None
        )
        sent = 0
        # What this turn's wake acknowledgement tells the core, taken once:
        # only this capture reports it, however it ends (a follow-up or a
        # barge-in capture after it had no acknowledgement of its own).
        ack = self._ack_fields()
        self._greeting_played_this_turn = False
        self._greeting_clip_name = None
        self._ack_before_capture = False

        # Per-frame loudness — used after the loop for noisy-capture
        # detection and for the stats log so we can debug "why did
        # this capture take 15 seconds" without a packet capture.
        capture_dbfs: list[float] = []
        # How many frames passed the gate (loud=True) and how many of
        # *those* VAD called speech. Difference = "loud enough but VAD
        # rejected it" (background noise the gate let through but VAD
        # didn't classify as voice). Both counts surface in the stats
        # log on capture exit.
        gate_pass_count = 0
        voiced_count = 0

        # For the core (see SPEECH_PAUSE_FRAMES): this capture's number, the
        # last frame the detector called speech (a barge-in prefix counts as
        # speech, as `speaking` above already assumes), and whether the
        # current silence run has been reported. Hints go only to a core
        # that listed them in `ready` — checked at each hint, not once per
        # capture: a session that drops mid-capture may come back to an
        # older core, which answers an unknown type with `error`.
        utt = self._utt_seq
        started = self._utt_started
        # Replies that start after this are this capture's (`_listen_after_end`).
        reply_mark = getattr(self, "_response_starts", 0)
        last_voiced = -1 if talk else len(prefix_frames) - 1
        pause_reported = False
        pause_frames = self._speech_pause_frames()

        # Noisy rooms, stage 1 (satellite/adaptive_gate.py): this capture's
        # own gate, from the room's level just before the wake word and
        # then the speaker's own level. None: the fixed gate, as before.
        pre_wake, self._pre_wake_dbfs = getattr(self, "_pre_wake_dbfs", None), None
        gate = self._capture_gate(pre_wake)
        # The first frame the detector called speech: where a capped
        # capture's command began (the log, and `utterance_end`).
        first_voiced: int | None = 0 if prefix_frames and not talk else None

        talk_judged: list[tuple[bool, float]] = []
        for f in prefix_frames:
            self._emit_audio(f)
            sent += 1
            d = _frame_dbfs(f)
            capture_dbfs.append(d)
            if not talk:
                continue
            # A talk-through prefix is judged like any loop frame.
            loud = d >= (gate.threshold() if gate is not None else self.cfg.noise_gate_dbfs)
            if loud:
                gate_pass_count += 1
            voiced = loud and bool(vad.is_speech(f, SAMPLE_RATE))
            talk_judged.append((voiced, d))
            if voiced:
                if gate is not None:
                    gate.observe(d, True)
                voiced_count += 1
                last_voiced = sent - 1
                if first_voiced is None:
                    first_voiced = last_voiced
        if talk_unproven:
            deciding = talk_judged[_TALK_GUARD_FRAMES:][-_TALK_WINDOW_FRAMES:]
            levels = sorted(d for v, d in deciding if v)
            floor = adaptive_gate.pre_wake_floor(pre_wake or [])
            if (
                len(levels) >= _TALK_PROVEN_VOICED
                and floor is not None
                and levels[len(levels) // 2] >= floor + _TALK_PROVEN_DB
            ):
                speaking = True

        # Tracks why the capture loop ended; surfaced in the stats log.
        # Default carries through if we exit via the `while` condition
        # going false (max_frames or shutdown_event without speech).
        exit_reason = "max_record_seconds"
        while sent < max_frames and not self.shutdown_event.is_set():
            if _muted_under_capture(self) and not self._end_capture.is_set():
                return self._cancel_capture(sent, "muted")
            if _call_opened_under_capture(self) and not self._end_capture.is_set():
                return self._cancel_capture(sent, "call")
            if self._end_capture.is_set():
                # The core has heard a whole command and is answering it.
                exit_reason = "server_endpoint"
                break
            try:
                frame = self.raw_q.get(timeout=0.1)
            except queue.Empty:
                continue
            self._stop_own_music_under_capture(utt)
            d = _frame_dbfs(frame)
            capture_dbfs.append(d)
            loud = d >= (gate.threshold() if gate is not None else self.cfg.noise_gate_dbfs)
            if loud:
                gate_pass_count += 1
            is_speech = loud and vad.is_speech(frame, SAMPLE_RATE)
            if is_speech and gate is not None:
                gate.observe(d, True)
            if is_speech and pause_reported:
                # BEFORE this frame's audio: the core counts every frame
                # that reaches it while a reported pause stands as silence
                # toward its early-commit hold, so the one that ends the
                # pause must not get there first. `frame` is what the core
                # holds when this arrives, as in `speech_pause`.
                pause_reported = False
                if "speech_pause" in self._core_features:
                    self._emit_text({
                        "type": "speech_resume", "utt": utt, "frame": sent,
                        **self._capture_clock(started),
                    })
            self._emit_audio(frame)
            sent += 1
            if is_speech:
                speaking = True
                silent_frames = 0
                pre_speech_silent = 0
                voiced_count += 1
                last_voiced = sent - 1
                if first_voiced is None:
                    first_voiced = last_voiced
            elif speaking:
                silent_frames += 1
                if (
                    silent_frames == pause_frames
                    and "speech_pause" in self._core_features
                ):
                    # Once per silence run: `frame` is what the core has
                    # buffered when this arrives (one ordered queue).
                    pause_reported = True
                    # As in utterance_end: the core screens the copy it may
                    # end the capture on the way the turn will screen it.
                    # `sat_ms` / `backlog_ms`: see `_capture_clock`.
                    self._emit_text({
                        "type": "speech_pause",
                        "utt": utt,
                        "frame": sent,
                        "last_voiced_frame": last_voiced,
                        **ack,
                        **self._capture_clock(started),
                    })
                if silent_frames >= silence_limit:
                    exit_reason = "vad_silence_after_speech"
                    break
            elif pre_speech_limit is not None:
                # Follow-up flow: counting up *before* any speech ever
                # arrived. If the bar is reached, the user didn't reply —
                # bail without emitting an utterance_end so the server
                # doesn't try to transcribe pure silence.
                pre_speech_silent += 1
                if pre_speech_silent >= pre_speech_limit:
                    log.info(
                        "follow-up: no reply within timeout, returning "
                        "to wake-word listen (%s)",
                        _capture_stats_str(
                            sent, gate_pass_count, voiced_count,
                            capture_dbfs, self.cfg.noise_gate_dbfs,
                        ),
                    )
                    self._rest_ring()
                    return False
            elif wake_no_speech_limit is not None and sent >= wake_no_speech_limit:
                # A false wake (SAT-23): the wake word fired and nobody has
                # said anything since. End here rather than at
                # max_record_seconds — the room's music is off meanwhile.
                exit_reason = "no_speech_after_wake"
                log.info(
                    "false wake: no speech within %.1f s of the wake word; "
                    "ending the capture", wake_no_speech_sec,
                )
                break
        if self.shutdown_event.is_set():
            exit_reason = "shutdown"
        if exit_reason == "max_record_seconds":
            # Speech that never paused: media, most likely. The next wake
            # waits out [wake] cooldown_sec (satellite/wake_gate.py).
            self._quiet_next_wake = True

        if self.shutdown_event.is_set() and not speaking:
            return False

        # The core ended the capture: listen on, silently, to learn whether
        # the person was still talking (see `_listen_after_end`).
        after_end: dict[str, int] = {}
        # A revoked turn (a late `quiet`) goes idle: no listening on.
        book = getattr(self, "_claims", None)
        revoked = book is not None and book.revoked(getattr(self, "_capture_claim", None))
        if exit_reason == "server_endpoint" and speaking and not revoked:
            self._leds.set_state("thinking")
            voiced_after, listened = self._listen_after_end(
                vad, silent_frames, silence_limit, max_frames - sent, reply_mark,
            )
            after_end = {"voiced_after_end_ms": voiced_after, "listened_after_end_ms": listened}
            if voiced_after:
                log.info(
                    "early commit: speech came back %d ms after the core stopped "
                    "listening (this satellite would have kept listening)", voiced_after,
                )

        stats = _capture_stats_str(
            sent, gate_pass_count, voiced_count,
            capture_dbfs, self.cfg.noise_gate_dbfs,
        )
        if gate is not None:
            g = gate.report()
            stats += (
                f"; capture gate {g['gate_dbfs']} dBFS (floor {g['floor_dbfs']}, "
                f"speech {g['speech_dbfs']}), first voiced frame {first_voiced}"
            )
        if ack_report.get("ack_skipped_talking"):
            stats += f"; talked through the wake ack ({len(talk_prefix)}-frame start)"
        elif "ack_voiced_frames" in ack_report:
            stats += f"; ack_voiced={ack_report['ack_voiced_frames']} (dropped under the wake ack)"

        # Hit max without VAD ever finding silence — the most common
        # symptom of a misconfigured noise gate or wrong VAD level.
        # Bump to WARNING so it stands out in the journal.
        if exit_reason == "max_record_seconds":
            log.warning(
                "capture: hit max_record_seconds (%ds) without VAD ever "
                "finding silence — endpointing failed. %s. Likely cause: "
                "gate too tight (no frames pass) or VAD aggressiveness "
                "too low (background noise scoring as speech).",
                int(self.cfg.max_record_seconds), stats,
            )
        else:
            log.info("capture ended (%s): %s", exit_reason, stats)

        # Noisy-capture detection: only fire when the audio is genuinely
        # saturated (clipping-adjacent), not whenever speech happens to
        # be louder than the noise gate. An earlier draft compared
        # median against `gate + N dB` and false-positived on every
        # successful capture, because speech naturally sits 20+ dB
        # above the gate. The absolute-floor signal triggers only when
        # the audio is so loud Whisper genuinely can't transcribe it —
        # rare in practice, exactly the case the user-facing apology
        # is meant for.
        if (
            exit_reason != "server_endpoint"
            and not _muted_under_capture(self)
            and self.cfg.noise_gate_auto_calibrate
            and len(capture_dbfs) >= 30  # ~1 s, otherwise too small a sample
        ):
            finite = [d for d in capture_dbfs if d != float("-inf")]
            if finite:
                finite.sort()
                median = finite[len(finite) // 2]
                if median > self.cfg.noise_gate_noisy_capture_dbfs:
                    log.info(
                        "noisy capture detected: median %.1f dBFS exceeds "
                        "saturation floor %.1f dBFS; asking user to retry "
                        "and recalibrating",
                        median,
                        self.cfg.noise_gate_noisy_capture_dbfs,
                    )
                    self._maybe_recalibrate(capture_dbfs)
                    self._leds.set_state("error")
                    self._turn_capturing = False
                    # Successful exit, just via the noisy path — unless the
                    # frame went nowhere, in which case the apology TTS the
                    # caller would wait for is not coming either. The wait
                    # for that apology has the same reply deadline.
                    self._arm_reply_deadline()
                    sent_noisy = self._emit_text({"type": "noisy_capture"})
                    if not sent_noisy:
                        # A house that got the frame records this itself.
                        _note_problem(self, "too_loud")
                        self._reply_wait_since = None
                    return sent_noisy

        # A capture the server ended is being answered, muted or not.
        if exit_reason != "server_endpoint" and _muted_under_capture(self):
            return self._cancel_capture(sent, "muted")
        if exit_reason != "server_endpoint" and _call_opened_under_capture(self):
            return self._cancel_capture(sent, "call")
        self._leds.set_state("thinking")
        # From here a response_end with no response_start is this turn's
        # (the core ends a blank capture that way).
        self._turn_capturing = False
        # Armed BEFORE the frame goes out: the receiver may hear the reply
        # before this thread runs again.
        self._arm_reply_deadline()
        delivered = self._emit_text({
            "type": "utterance_end",
            # greeting_played / greeting_clip / ack_before_capture: see
            # `_ack_fields`. Exact frame accounting for the core: with the
            # rest it knows whether a transcript it started at a pause
            # covers every voiced frame. The same numbers (why the capture
            # ended, and its voiced / trailing-silent / silence-limit frame
            # counts) go into an opted-in room's command recording
            # (end-of-turn tuning). An older core reads greeting_played
            # alone. New FIELDS on an existing frame are safe both ways —
            # unlike a new frame type, which an old core answers with
            # `error`.
            **ack,
            # The acknowledgement's counts (`_acknowledge_wake`):
            # `ack_voiced_frames`, voiced frames dropped under it and its
            # tail; `ack_skipped_talking`, it was skipped because the person
            # talked straight through the wake word. Optional, as above.
            **ack_report,
            "utt": utt,
            "frames": sent,
            "last_voiced_frame": last_voiced if last_voiced >= 0 else None,
            # 1.5.0, noisy rooms: where speech began (0-based, null when the
            # detector never heard any). For a capture cut off at its cap the
            # core transcribes a few seconds from here: the command is said
            # first, the room's chatter follows (domovoi/loud_room.py).
            "first_voiced_frame": first_voiced,
            "exit_reason": exit_reason,
            "voiced_frames": voiced_count,
            "trailing_silent_frames": silent_frames,
            "silence_limit_frames": silence_limit,
            # A capture the core ended: whether speech came back before this
            # satellite's own silence timeout would have ended it, and how
            # long it listened to find out (`_listen_after_end`).
            **after_end,
            # When this was sent, by this side's clock (`_capture_clock`).
            **self._capture_clock(started),
        })
        if not delivered:
            self._reply_wait_since = None
            log.info(
                "capture ended with no session up; the utterance was dropped "
                "at the source, returning to wake-word listen without "
                "waiting for a reply"
            )
            self._rest_ring()
        return delivered

    def _cancel_capture(self, sent: int, reason: str) -> bool:
        """Mute, or a call that opened under it (``reason``): this capture is
        never answered or kept. Returns False, as for any capture no reply is coming for."""
        self._turn_capturing = False
        self._ack_fields()
        self._greeting_played_this_turn = False
        self._greeting_clip_name = None
        self._ack_before_capture = False
        self._wake_prefix, self._ack_report = [], {}
        self._pre_wake_dbfs = None
        claim = getattr(self, "_capture_claim", None)
        cancels = "capture_cancel" in getattr(self, "_core_features", frozenset())
        # A server without the frame is sent nothing: it drops the unfinished
        # capture at the next `utterance_start`, and never transcribes it.
        msg: dict[str, Any] = {}
        started = getattr(self, "_utt_start_sent", True)
        if not started and claim is not None and self._claim_book().revoked(claim):
            msg = {"type": "quiet_end", "claim": claim, "frames": 0,
                   "reason": wake_claim.STOPPED}
        elif cancels:
            msg = {"type": "capture_cancel", "reason": reason}
            if started:
                msg["utt"] = self._utt_seq
            if claim is not None:
                msg["claim"] = claim
        if msg:
            self._emit_text(msg)
        log.info("capture cancelled (%s)", reason)
        if reason == "call":
            self._leds.set_state("dropin")  # the call's solid red stays
        else:
            self._rest_ring()
        return False

    # ── The reply deadline ([listen] response_deadline_sec) ──────────────

    def _arm_reply_deadline(self) -> None:
        """The capture's closing frame is about to go out: the deadline for
        the core's first answer to it counts from now (monotonic)."""
        now = time.monotonic()
        self._reply_wait_since = now
        self._reply_activity_at = now
        self._turn_progress_at = now

    def _note_reply_frame(self, kind: str) -> None:
        """Receiver side: a frame of `kind` arrived that answers a capture.
        A transcript is always this capture's (the core cancels the previous
        turn when a capture opens, and an early commit can send one before
        the utterance_end). Anything else counts only once the capture is
        closed: while it is still open, a response or its audio is an
        announcement or the reply this capture talked over."""
        now = time.monotonic()
        self._turn_progress_at = now
        if kind in ("transcript", "working") or not getattr(self, "_turn_capturing", False):
            self._reply_heard = True
            # Every frame of the turn starts the backstop's count again.
            self._reply_activity_at = now

    def _reply_deadline_due(self) -> bool:
        """Whether the wait for this capture's reply has run out: armed,
        nothing heard yet, and `[listen] response_deadline_sec` (not 0)
        gone by since the closing frame went out."""
        limit = getattr(self.cfg, "response_deadline_sec", RESPONSE_DEADLINE_SEC_DEFAULT)
        since = self._reply_wait_since
        if not limit or since is None or self._reply_heard:
            return False
        return time.monotonic() - since >= limit

    def _reply_wait_busy(self) -> bool:
        """Whether the wait is legitimately long right now: a reply playing
        or still draining out of the speaker, music, a call, a chat or a
        wake recording. The backstop does not count such time."""
        if self.playback_active.is_set():
            return True
        idle_out = getattr(self, "_playback_idle", None)
        if idle_out is not None and not idle_out.is_set():
            return True
        if (
            self.chat_active.is_set()
            or self.dropin_active.is_set()
            or self.wake_recording.is_set()
        ):
            return True
        try:
            return self._is_music_playing()
        except AttributeError:
            # A satellite built without the music player (tests).
            return False

    def _reply_backstop_due(self) -> bool:
        """Whether the backstop has run out: the core has answered
        something for this turn, the wait is still on, nothing in the room
        is legitimately busy, and `[listen] response_backstop_sec` (not 0)
        has gone by since the later of the turn's last frame and the last
        busy moment."""
        limit = getattr(self.cfg, "response_backstop_sec", RESPONSE_BACKSTOP_SEC_DEFAULT)
        if not limit or self._reply_wait_since is None or not self._reply_heard:
            return False
        now = time.monotonic()
        if self._reply_wait_busy():
            self._reply_activity_at = now
            return False
        last = self._reply_activity_at
        if last is None:
            self._reply_activity_at = now
            return False
        return now - last >= limit

    def _awaiting_response_s(self, now: float) -> float:
        """For the health sample: seconds since the closing frame of a
        capture whose reply has not started yet; 0 at every other time
        (no turn waiting, or the core has answered)."""
        since = self._reply_wait_since
        if since is None or self._reply_heard:
            return 0.0
        return round(max(0.0, now - since), 1)

    def _take_reply_dropped(self) -> bool:
        """Whether the session ended while this capture's reply was still
        to start (`_on_session_ended`), cleared as it is read. TURN-28: a
        core that stops running (suspended, wedged) answers no keepalive
        ping either, so `websockets` closes the session (1011) 20-40 s in,
        and with `[listen] response_deadline_sec` above that the deadline
        never fired: the person heard nothing. A dropped session is as
        sure a sign as the deadline that no answer is coming."""
        dropped = bool(getattr(self, "_reply_dropped", False))
        self._reply_dropped = False
        return dropped

    def _reply_deadline_expired(self, oww, *, backstop: bool = False,
                                dropped: bool = False) -> str:
        """The core never answered this capture (or, `backstop`, stopped
        part-way through answering it): give the turn up, say so, and go
        back to listening for the wake word. Mic thread only; returns
        the wait's outcome ('done', or 'shutdown').

        Leaves the state as the receiver's `error` branch does: playback
        stopped and drained, nothing deferred, the ring back to idle,
        `response_done` set. And marks the turn abandoned: a response_end
        the core sends for it later (no transcript or response_start since)
        is ignored instead of ending the next turn's wait. A late reply that does
        start (`response_start` and its audio) still plays — the person
        asked for it, and hearing it late is less surprising than having it
        vanish — and its own response_end then ends it as usual."""
        since = self._reply_wait_since
        now = time.monotonic()
        waited = now - since if since is not None else 0.0
        if dropped:
            log.warning(
                "the session with the server ended %.0fs after the end of the "
                "request, before any reply: giving up on this turn and "
                "listening for the wake word again", waited,
            )
        elif backstop:
            last = self._reply_activity_at
            log.warning(
                "the server stopped part-way through a turn: nothing more from "
                "it for %.0fs after its last frame (backstop [listen] "
                "response_backstop_sec = %.0fs; %.0fs since the end of the "
                "request); giving up on this turn and listening for the wake "
                "word again",
                now - last if last is not None else 0.0,
                getattr(self.cfg, "response_backstop_sec", RESPONSE_BACKSTOP_SEC_DEFAULT),
                waited,
            )
        else:
            log.warning(
                "no reply from the server %.0fs after the end of the request: the "
                "server never answered (no transcript, reply or error within "
                "[listen] response_deadline_sec = %.0fs); giving up on this turn "
                "and listening for the wake word again",
                waited, getattr(self.cfg, "response_deadline_sec", RESPONSE_DEADLINE_SEC_DEFAULT),
            )
        self._reply_wait_since = None
        # No reply: the next wake waits out the cooldown.
        self._quiet_next_wake = True
        if not dropped:
            # A late response_end for this turn will be ignored. Not after a
            # dropped session: nothing of the old session can arrive on the
            # next, whose reply counters restarted (`_on_session_ended`) —
            # a mark taken from them would swallow that session's first
            # bare response_end (a blank capture, a false wake).
            self._abandoned_mark = getattr(self, "_response_starts", 0)
        self.stop_playback.set()
        self._drain_playback_q()
        self.playback_active.clear()
        self._post_playback_state = None
        _note_problem(self, "no_reply")
        clip = _resolve_sound(NO_ANSWER_CLIP)
        if clip.is_file():
            # Shows the error ring while it plays, then idle.
            self._play_canned_mp3(clip, "no-answer")
        else:
            self._leds.set_state("error")
            self.shutdown_event.wait(REPLY_DEADLINE_ERROR_HOLD_SEC)
        self._settle_ring()
        self.response_done.set()
        # Whatever the mic heard meanwhile (the clip's own sound most of
        # all) must not prime the wake word.
        self._drain_mic()
        if oww is not None:
            _reset_wake_model(oww)
        return "shutdown" if self.shutdown_event.is_set() else "done"

    def _await_response_with_barge(self, oww) -> str:
        """Wait for response_end, monitoring for barge-in during playback.

        Returns: 'done' | 'barge' | 'shutdown'.
        On 'barge', `_barge_prefix` holds the recent voiced frames to carry
        into the next capture (empty in wake-word mode — user said the wake
        word, not the actual command, so there's nothing to carry).
        """
        try:
            if self.cfg.barge_in_require_wake_word:
                return self._await_response_with_wake_barge(oww)
            return self._await_response_with_vad_barge(oww)
        finally:
            # However the wait ended, no reply is awaited any more (the
            # health sample's `awaiting_response_s` reads this).
            self._reply_wait_since = None

    def _await_response_with_vad_barge(self, oww) -> str:
        """`_await_response_with_barge` for VAD barge-in (any speech)."""
        vad = webrtcvad.Vad(self.cfg.vad_aggressiveness_during_tts)
        required = max(1, self.cfg.barge_in_min_speech_ms // FRAME_MS)
        recent: deque[bytes] = deque(maxlen=required + 5)
        voiced = 0
        mutes = getattr(self, "_mute_count", 0)

        while not self.shutdown_event.is_set():
            if self.response_done.is_set():
                if self._take_reply_dropped():
                    return self._reply_deadline_expired(oww, dropped=True)
                log.debug("response_done set; returning to wake-word listen")
                return "done"
            if self._reply_deadline_due():
                return self._reply_deadline_expired(oww)
            if self._reply_backstop_due():
                return self._reply_deadline_expired(oww, backstop=True)
            try:
                frame = self.raw_q.get(timeout=0.1)
            except queue.Empty:
                continue

            # Only barge while audio is actually playing — barging during STT
            # would cancel a response the user is about to hear.
            #
            # Stay armed through the deferred-drain tail: response_end clears
            # playback_active the instant the audio bytes are queued, but a
            # short single-sentence reply is still audibly draining out the
            # speaker after that. _playback_idle is set only once the speaker
            # has actually drained (close_stream → out_stream.stop()), so gate
            # on both — otherwise short responses play entirely in the disarmed
            # window and can't be interrupted at all.
            if not self.cfg.barge_in or (
                not self.playback_active.is_set() and self._playback_idle.is_set()
            ):
                # Reset the rolling state so we don't trigger on stale frames
                # the moment playback starts.
                voiced = 0
                recent.clear()
                continue

            if getattr(self, "_mute_count", 0) != mutes or _muted_under_capture(self):
                # Muted during this turn: talk alone no longer interrupts its
                # reply, also after an unmute.
                mutes = getattr(self, "_mute_count", 0)
                voiced = 0
                recent.clear()
                continue
            recent.append(frame)
            loud = _frame_dbfs(frame) >= self.cfg.noise_gate_dbfs
            if loud and vad.is_speech(frame, SAMPLE_RATE):
                voiced += 1
                if voiced >= required:
                    log.info("barge-in detected")
                    self._emit_text({"type": "barge_in"})
                    self._note_barge()
                    self.stop_playback.set()
                    self._drain_playback_q()
                    # A music_start that came with the reply is waiting for
                    # the speaker, which the drain above just freed: without
                    # this it would spawn mpg123 over the barge capture. No
                    # mpg123 runs during TTS, so this only cancels that
                    # start; the next turn's auto-resume brings music back.
                    self._stop_music()
                    self._begin_utterance("barge_in")
                    self._barge_prefix = list(recent)
                    return "barge"
            else:
                voiced = max(0, voiced - 1)

        return "shutdown"

    def _wake_word_thresholds(self) -> dict[str, float]:
        """Every word this room listens for and its threshold, main word
        first: the main word at ``self._wake_threshold`` (what the room's
        Wake sensitivity is), the extras `_load_wake_model` loaded
        (``self._wake_thresholds``) at their own."""
        out = {self._wake_word: self._wake_threshold}
        for slug, threshold in (getattr(self, "_wake_thresholds", None) or {}).items():
            out.setdefault(slug, threshold)
        return out

    def _wake_hit(self, pred: dict[str, Any]) -> str | None:
        """The first of the room's words whose score in ``pred`` is over its
        own threshold (one chunk: barge-in and the drop-in watch don't use
        the patience), else None."""
        for slug, threshold in self._wake_word_thresholds().items():
            try:
                if float(pred.get(slug, 0.0)) > threshold:
                    return slug
            except (TypeError, ValueError):
                continue
        return None

    def _await_response_with_wake_barge(self, oww) -> str:
        """Wake-word-gated barge: only the wake word interrupts playback.

        Immune to speaker echo and arbitrary background speech, at the cost
        of a slightly less natural interruption flow (user must say "hey
        jarvis stop" rather than just speak over the response).
        """
        OWW_CHUNK = 1280  # 80 ms @ 16 kHz — see _wait_for_wake
        pending = np.empty(0, dtype=np.int16)
        primed = False
        mutes = getattr(self, "_mute_count", 0)
        # What the mic heard under the reply: a barge-in claim's floor.
        levels: deque[float] = deque(maxlen=_PRE_WAKE_FRAMES)

        while not self.shutdown_event.is_set():
            if self.response_done.is_set():
                if self._take_reply_dropped():
                    return self._reply_deadline_expired(oww, dropped=True)
                return "done"
            if self._reply_deadline_due():
                return self._reply_deadline_expired(oww)
            if self._reply_backstop_due():
                return self._reply_deadline_expired(oww, backstop=True)
            try:
                frame = self.raw_q.get(timeout=0.1)
            except queue.Empty:
                continue

            # Stay armed through the deferred-drain tail (see the VAD-barge
            # monitor above) — short replies finish playing after response_end
            # clears playback_active, so also accept "audio still draining".
            # 1.5.0: armed too while the answer plays on the room's synced
            # playout (no PCM comes down this socket for it). Only the wake
            # word barges in over it: the other speakers' sound is not in
            # this device's echo reference, so the VAD barge stays off.
            if not self.cfg.barge_in or (
                not self.playback_active.is_set() and self._playback_idle.is_set()
                and not self._room_speech_playing()
            ):
                pending = np.empty(0, dtype=np.int16)
                primed = False
                continue

            # Reset the wake model the first time playback starts so we
            # don't carry residual state from the previous detection into
            # the new monitoring window.
            if not primed:
                _reset_wake_model(oww)
                primed = True

            if getattr(self, "_mute_count", 0) != mutes:
                # Muted since the last frame: nothing heard before it counts.
                mutes = getattr(self, "_mute_count", 0)
                pending = np.empty(0, dtype=np.int16)
                levels.clear()
                _reset_wake_model(oww)
                continue

            levels.append(_frame_dbfs(frame))
            pending = np.concatenate([pending, np.frombuffer(frame, dtype=np.int16)])
            while pending.size >= OWW_CHUNK:
                chunk, pending = pending[:OWW_CHUNK], pending[OWW_CHUNK:]
                try:
                    pred = oww.predict(chunk)
                except Exception as e:
                    log.warning("wake-barge predict failed: %s", e)
                    continue
                hit = self._wake_hit(pred)
                if hit is not None:
                    log.info("barge-in detected (wake word)")
                    if self._claims_active():
                        # A room with several satellites (1.5.0): the barge-in
                        # is a claim (`barge_in: true`), never a `barge_in`
                        # frame; the core stops the answer on every speaker.
                        return self._claim_barge(hit, pred, list(levels))
                    self._emit_text({"type": "barge_in"})
                    self._note_barge()
                    self.stop_playback.set()
                    self._drain_playback_q()
                    # Cancels a music_start waiting for the speaker (see the
                    # VAD barge above).
                    self._stop_music()
                    self._begin_utterance("barge_in")
                    self._barge_prefix = []
                    return "barge"

        return "shutdown"

    def _claim_barge(self, word: str, pred: dict[str, Any], levels: list[float]) -> str:
        """A wake word over the room's answer, in a room that claims: send
        `wake_claim {barge_in: true}`. As owner (or failing open) stop the
        reply here and capture the new command (`trigger: "barge_in"`, with
        the claim); answered quiet, stream as a quiet listener and go back
        to listening. Returns what `_await_response_with_barge` returns."""
        try:
            score: float | None = float(pred.get(word, 0.0))
        except (TypeError, ValueError):
            score = None
        claim, decision = self._claim_wake(word, score, levels, barge_in=True)
        self._note_barge()
        self.stop_playback.set()
        self._drain_playback_q()
        self._stop_music()
        if decision.role != wake_claim.OWNER:
            self._owner_claim = None
            # The answer this wake cut is not this device's to follow up.
            self.expect_followup.clear()
            self._quiet_listen(claim, decision, None)
            return "shutdown" if self.shutdown_event.is_set() else "done"
        self._begin_utterance("barge_in")
        self._barge_prefix = []
        return "barge"

    def _followup_wanted(self) -> bool:
        """The reply asked a question and its answer may be heard with no
        wake word: not when the microphone was muted at any point since the
        words that led to it."""
        if self.expect_followup.is_set() and _muted_under_capture(self):
            self.expect_followup.clear()
        return self.expect_followup.is_set()

    # ── Two-way drop-in / open-mic (Feature 4) ────────────────────────────
    # NOTE: this whole path is UNTESTED on the dev host — it needs real
    # PortAudio/ALSA + an XVF3800 (on-chip AEC) satellite; verify it on
    # hardware after changes.

    def _enter_dropin(self, payload: dict[str, Any]) -> None:
        """Receiver-side: handle a `dropin_start` frame — enter open-mic mode.

        Runs on the asyncio receiver thread; it only flips flags + stops
        music. The mic thread (which watches `dropin_active`) does the actual
        continuous streaming in `_dropin_loop`.
        """
        peer = payload.get("peer_room")
        rate = int(payload.get("audio_sample_rate") or 16_000)
        full_duplex = bool(payload.get("full_duplex", False))
        # Defence in depth: the server already gates on AEC, but never
        # open the mic-while-playing on a board that would howl.
        if not full_duplex or not pc_engine.full_duplex(self.cfg):
            log.warning("dropin_start refused: room lacks full-duplex AEC")
            self._emit_text({"type": "dropin_end"})
            return
        log.info("drop-in started with %r (inbound rate=%d Hz)", peer, rate)
        if payload.get("listen_in"):
            # A kids' room listen-in (1.6.0): a line in this satellite's own
            # journal too, beside the house's listen log. The light is the
            # call's solid red, held for the whole session (below, and
            # after every command said during it).
            log.info("kids' room listen-in started from %r; the light stays on until it ends", peer)
        # The call owns the output device — stop music + any wake acknowledgement.
        self._stop_music()
        self._stop_ack()
        # Inbound relay PCM is 16 kHz, NOT the last TTS rate. Pin it so the
        # playback thread doesn't pitch it wrong, and disarm the TTS
        # prebuffer (relay audio plays through immediately).
        self._dropin_rate = rate
        self.audio_sample_rate = rate
        self._prebuffer_active = False
        self.stop_playback.clear()
        self._playback_idle.clear()
        self.dropin_active.set()
        # A reply given up before the call does not come back over it.
        self._reply_given_up = False
        # Cancel any deferred post-playback LED transition left by the
        # initiator's own "dropping in…" TTS. Without this, close_stream()
        # fires the stashed "idle" once that audio finishes draining and
        # clobbers the red on the caller side (the target never spoke a turn,
        # so it isn't affected — which is why only the caller lost the red).
        # Release response_done directly too, so the initiator's mic thread
        # leaves _await_response_with_barge and enters the open-mic loop
        # without waiting on that same drain.
        self._post_playback_state = None
        self.response_done.set()
        # Solid red while the call is live.
        self._leds.set_state("dropin")

    # How long a call waits for the reply still playing when its
    # dropin_start came (the core's backstop is DROPIN_READY_WAIT_SEC, 10 s).
    DROPIN_REPLY_WAIT_SEC = 8.0
    DROPIN_REPLY_POLL_SEC = 0.05

    def _reply_still_playing(self) -> bool:
        """A reply is still coming out of the speaker: in flight
        (response_start .. response_end), held in the prebuffer, queued, or
        draining through an output stream that hasn't closed yet."""
        return (
            self.playback_active.is_set()
            or self._prebuffer_active
            or self._post_playback_state is not None
            or not self.playback_q.empty()
            or not self._playback_idle.is_set()
        )

    def _dropin_start_after_reply(self, payload: dict[str, Any]) -> None:
        """Receiver-side: a `dropin_start` with `await_ready` (a core from
        2026-11-12, to a satellite whose hello said `dropin_ready`).

        Entering the call at once cut off the reply that announced it: the
        call's audio (the start chime, then the peer's mic) goes into the
        same playback queue, and the drop-in backlog bound
        (`_DROPIN_MAX_PLAYBACK_FRAMES`) drops the OLDEST queued audio, which
        was the rest of "Dropping in on the kitchen." So the call opens once
        that reply has played out (at most DROPIN_REPLY_WAIT_SEC), and
        `dropin_ready` tells the core to start sending the call's audio."""
        self._dropin_seq += 1
        seq = self._dropin_seq
        self._dropin_pending = seq
        if not self._reply_still_playing():
            self._open_dropin(seq, payload)
            return
        log.info("drop-in: finishing the reply before opening the call")
        threading.Thread(
            target=self._wait_reply_then_dropin,
            args=(seq, payload),
            daemon=True,
            name="dropin-after-reply",
        ).start()

    def _wait_reply_then_dropin(self, seq: int, payload: dict[str, Any]) -> None:
        """Worker thread: wait for the reply to play out (capped), then
        open the call back on the receiver's loop."""
        deadline = time.monotonic() + self.DROPIN_REPLY_WAIT_SEC
        while self._reply_still_playing():
            if self._dropin_pending != seq or self.shutdown_event.is_set():
                return
            if time.monotonic() >= deadline:
                log.warning(
                    "drop-in: the reply is still playing after %.0fs; "
                    "opening the call anyway", self.DROPIN_REPLY_WAIT_SEC,
                )
                break
            time.sleep(self.DROPIN_REPLY_POLL_SEC)
        loop = self.loop
        if loop is None:
            self._open_dropin(seq, payload)
            return
        try:
            loop.call_soon_threadsafe(self._open_dropin, seq, payload)
        except RuntimeError:
            pass  # the loop is closed: the session is gone, and the call with it

    def _open_dropin(self, seq: int, payload: dict[str, Any]) -> None:
        """Enter the call that waited for the reply, unless a dropin_end,
        a newer dropin_start or a disconnect dropped it meanwhile; then say
        `dropin_ready` so the core sends the call's audio."""
        if self._dropin_pending != seq:
            return
        self._dropin_pending = None
        self._enter_dropin(payload)
        if self.dropin_active.is_set():
            self._emit_text({"type": "dropin_ready"})

    def _exit_dropin(self, payload: dict[str, Any]) -> None:
        """Receiver-side: handle a `dropin_end` frame — leave open-mic mode."""
        if self._dropin_pending is not None:
            # The call ended before the reply announcing it had finished.
            log.info("drop-in ended before it opened (reason=%s)", payload.get("reason"))
            self._dropin_pending = None
        if not self.dropin_active.is_set():
            return
        log.info("drop-in ended (reason=%s)", payload.get("reason"))
        self.dropin_active.clear()
        # Do NOT force-drain: the server streams a short "disconnected"
        # chime just before this frame, and we want it to play out as the call
        # closes. With dropin_active now clear, the playback thread releases
        # the ALSA card once the queue empties (the chime + any sub-100 ms
        # relay tail). The server sends a fresh music_start after this if
        # the room had music suppressed, so we don't resume it here.
        self._rest_ring()

    # ── Conversational chat mode (Feature #8) ─────────────────────────────

    def _enter_chat(self, payload: dict[str, Any]) -> None:
        """Receiver-side: handle a `chat_start` frame — enter conversational
        chat mode.

        Runs on the asyncio receiver thread; it only flips the `chat_active`
        Event + stops music and any wake acknowledgement (the call owns the
        output device). The mic
        thread, which watches `chat_active` in its outer loop, runs the actual
        turn loop in `_chat_loop`. This mirrors `_enter_dropin` exactly — same
        receiver→mic hand-off — but for an STT→Letta→TTS conversation rather
        than a peer relay.

        Defence in depth on AEC: the server already gates chat mode on
        settings.chat_mode_enabled AND this room's full-duplex flag (sent in the
        hello frame), but we re-check `supports_full_duplex` here so we never
        open the mic-while-the-speaker-plays on a board without on-chip AEC —
        on a half-duplex board Domovoi's own spoken reply would leak into the
        next open-mic capture and the conversation would talk to itself. On a
        refusal we send `chat_end` straight back so the server tears the mode
        down on its side too, exactly as `_enter_dropin` does.
        """
        if self.dropin_active.is_set() or self.wake_recording.is_set():
            # The three open-mic sub-modes share one mic thread and are mutually
            # exclusive. An out-of-order chat_start while a drop-in or wake
            # recording is live is refused so the sub-mode state can't desync.
            log.warning("chat_start refused: another open-mic mode is already active")
            self._emit_text({"type": "chat_end", "reason": "busy"})
            return
        if not pc_engine.full_duplex(self.cfg):
            log.warning(
                "chat_start refused: this board lacks full-duplex AEC; "
                "an open-mic conversation would capture its own TTS"
            )
            self._emit_text({"type": "chat_end", "reason": "no_aec"})
            return
        if _muted_under_capture(self):
            # Muted now, or since the words that asked for the chat: an
            # unmute must not start streaming with no wake word.
            log.info("chat_start refused: the microphone was muted")
            self._emit_text({"type": "chat_end", "reason": "muted"})
            return
        log.info("conversational chat mode started")
        # The conversation owns the output device — stop any music + a wake
        # acknowledgement so the first turn captures clean speech.
        self._stop_music()
        self._stop_ack()
        # Arm the mode. The mic thread switches into `_chat_loop` on its next
        # outer-loop tick (and `_wait_for_wake` bails immediately if it's idle
        # there). The normal turn machinery inside `_chat_loop` manages
        # audio_sample_rate / the TTS prebuffer per turn via the usual
        # response_start/response_end frames, so we don't pin a relay rate the
        # way drop-in does.
        self.stop_playback.clear()
        if not self._arm_unless_muted(self.chat_active, lambda: _muted_under_capture(self)):
            self._emit_text({"type": "chat_end", "reason": "muted"})
            return
        # Blue "listening" while we wait for the user to speak the first turn.
        # There's no dedicated chat LED state in leds.py (which this agent does
        # not own); "listening" is the honest existing state for "open mic, your
        # turn", and the per-turn machinery already drives
        # listening→thinking→speaking through the normal capture/response LED
        # transitions, so the ring tracks each turn just like a wake-gated one.
        self._leds.set_state("listening")

    def _exit_chat(self, payload: dict[str, Any]) -> None:
        """Receiver-side: handle a `chat_end` frame — leave conversational
        chat mode.

        Idempotent like `_exit_dropin`. Clears `chat_active`, which breaks the
        mic thread out of `_chat_loop` on its next check; the loop falls back to
        wake-word listening. We do NOT force-drain — the server speaks a short
        goodbye ("talk to you later") just before this frame and we want it to
        play out; the playback thread releases the card once its queue empties.
        """
        if not self.chat_active.is_set():
            return
        log.info("conversational chat mode ended (reason=%s)", payload.get("reason"))
        self.chat_active.clear()
        self._rest_ring()

    def _chat_loop(self, oww) -> None:
        """Mic-thread loop for a conversational chat session (Feature #8).

        The KEY difference from `_dropin_loop`: chat audio is a NORMAL turn —
        STT → Letta → TTS — NOT a peer relay. So instead of streaming every
        frame raw, each iteration runs ONE capture+respond turn using the exact
        methods the wake-gated loop uses (`_stream_capture` to VAD-segment the
        user's utterance into utterance_start/PCM/utterance_end, then
        `_await_response_with_barge` to play the TTS reply with barge-in) — just
        WITHOUT the wake-word gate in front. The user can keep talking turn
        after turn; only an exit phrase ends it.

        Mode teardown is SERVER-driven: the server routes each
        conversational utterance to Letta, and on an exit phrase ("that's all",
        "stop", "never mind", "thanks goodbye") it clears conversational_mode,
        speaks a goodbye, and sends a `chat_end` frame. `_exit_chat` clears
        `chat_active`, which is what breaks this loop. So this loop never
        decides on its own to end — it just keeps running turns until the flag
        clears (chat_end, or shutdown).

        Reuse rationale: a chat turn is structurally identical to a wake-gated
        turn minus the wake word, so we reuse the inner-loop body of
        `_mic_thread_run` verbatim (the same response_done/playback_active/
        stop_playback/expect_followup reset, the same `_stream_capture` +
        `_await_response_with_barge` pair, the same barge-prefix carry). Unlike
        `_dropin_loop` we DON'T offload wake detection to a side thread: there's
        no always-on relay competing for `oww`, and `_await_response_with_barge`
        can use `oww` for wake-gated barge-in normally if the config asks for it.

        UNTESTED on the dev host — Pi-only (no PortAudio / no AEC array here).
        """
        log.info("entering conversational chat loop")
        self._drain_mic()
        try:
            # `prefix` carries barge-in audio between turns; `pre_speech_timeout`
            # caps how long an idle open mic waits before re-prompting — reuse
            # the follow-up timeout so a silent user doesn't hold the mic open
            # for the full max_record_seconds every turn. The server ends the
            # session on an exit phrase, not on silence, so a timed-out turn
            # just loops back to another open-mic capture (still no wake word).
            prefix: list[bytes] = []
            pre_speech_timeout: float | None = self.cfg.followup_pre_speech_timeout
            while (
                self.chat_active.is_set()
                and not self.shutdown_event.is_set()
                # A call: back to the mic loop, which runs it first. Chat
                # goes on afterwards if it is still on.
                and not (getattr(self, "dropin_active", None) is not None
                         and self.dropin_active.is_set())
            ):
                if getattr(self, "_muted", False):
                    self.shutdown_event.wait(0.2)
                    continue
                self.response_done.clear()
                self.playback_active.clear()
                self.stop_playback.clear()
                self.expect_followup.clear()
                self._barge_prefix = []
                # Open mic, no wake gate — the whole point of chat mode. LED
                # back to blue so each new turn reads as "your turn".
                self._leds.set_state("listening")
                self._begin_utterance("chat")

                if not self._stream_capture(prefix, pre_speech_timeout_sec=pre_speech_timeout):
                    if self.shutdown_event.is_set():
                        return
                    # Pre-speech timeout (user went quiet) — _stream_capture
                    # already returned without emitting utterance_end, so the
                    # server has nothing to transcribe. Loop back to another
                    # open-mic capture; the session ends only via chat_end.
                    prefix = []
                    pre_speech_timeout = self.cfg.followup_pre_speech_timeout
                    continue

                outcome = self._await_response_with_barge(oww)
                if outcome == "shutdown":
                    return
                if outcome == "barge":
                    # User talked over the reply — carry the barge audio into the
                    # next capture and use the normal post-speech VAD logic
                    # (no pre-speech timeout, the user is mid-utterance).
                    prefix = self._barge_prefix
                    pre_speech_timeout = None
                    continue
                # outcome == "done": the reply finished. If chat_active is still
                # set, the turn wasn't an exit phrase (the server didn't send
                # chat_end), so loop into the next open-mic turn.
                prefix = []
                pre_speech_timeout = self.cfg.followup_pre_speech_timeout
        finally:
            self._drain_mic()
        log.info("exiting conversational chat loop")

    def _dropin_loop(self, oww) -> None:
        """Mic-thread open-mic loop for a live drop-in.

        The hot path does ONLY ``raw_q.get → _emit_audio`` so the peer hears
        us live. Wake detection runs on a SEPARATE thread
        (``_dropin_wake_watch``) fed by a small drop-oldest queue, because
        ``oww.predict()`` can't keep up with realtime on a Pi Zero 2 W —
        running it inline backs up the bounded mic queue and the relay reads
        seconds-stale audio (the latency bug from first testing). predict
        releases the GIL during inference, so it runs concurrently without
        blocking this loop, and it's best-effort: it drops frames rather than
        ever delaying the relay.

        On a wake-word hit (for "hang up") we hand the next utterance to the
        normal VAD capture/route path: the server stops relaying for that
        utterance, transcribes it, and DropInHandler ends the call on "hang
        up". We deliberately do NOT call ``_await_response_with_barge`` during
        the command turn — that uses ``oww``, which the watcher thread owns
        for the duration of the call.

        UNTESTED — Pi-only (see the class comment above).
        """
        log.info("entering drop-in open-mic loop")
        self._drain_mic()
        # Re-assert solid red: on the initiator, the just-drained "dropping
        # in…" TTS may have run close_stream() and reset the LED after
        # _enter_dropin set it. (We also null _post_playback_state in
        # _enter_dropin; this is belt-and-suspenders so the call is always red.)
        self._leds.set_state("dropin")
        wake_q: queue.Queue[bytes] = queue.Queue(maxsize=max(8, int(1000 / FRAME_MS)))
        wake_detected = threading.Event()
        self._call_wake_detected = wake_detected  # Mute clears it
        stop_wake = threading.Event()
        watcher = threading.Thread(
            target=self._dropin_wake_watch,
            args=(oww, wake_q, wake_detected, stop_wake),
            daemon=True, name="dropin-wake",
        )
        watcher.start()
        last_diag = time.monotonic()
        try:
            while self.dropin_active.is_set() and not self.shutdown_event.is_set():
                try:
                    frame = self.raw_q.get(timeout=0.1)
                except queue.Empty:
                    continue

                # Realtime relay — the ONLY work on the hot path.
                self._emit_audio(frame)

                # Diagnostic: which queue (if any) backs up tells us where the
                # latency lives — raw_q (our send side) vs playback_q (peer
                # audio consume side). Logged every ~2 s during a call.
                now = time.monotonic()
                if now - last_diag >= 2.0:
                    last_diag = now
                    sq = self.send_q.qsize() if self.send_q is not None else -1
                    # DEBUG: this confirmed the latency was playback_q growth.
                    # Kept at debug so it's available if lag ever regresses
                    # without spamming the journal every 2 s during normal calls.
                    log.debug(
                        "drop-in queues: raw_q=%d send_q=%d playback_q=%d wake_q=%d",
                        self.raw_q.qsize(), sq, self.playback_q.qsize(), wake_q.qsize(),
                    )

                # Feed the wake detector best-effort; drop oldest if it's behind.
                try:
                    wake_q.put_nowait(frame)
                except queue.Full:
                    try:
                        wake_q.get_nowait()
                        wake_q.put_nowait(frame)
                    except queue.Empty:
                        pass

                if not wake_detected.is_set():
                    continue
                wake_detected.clear()
                if getattr(self, "_call_wake_mutes", 0) != getattr(self, "_mute_count", 0):
                    continue  # muted since it was heard
                log.info("wake word during drop-in — capturing command (e.g. 'hang up')")
                self._woke_mute_count = None  # the call's own wake
                self._begin_utterance("wake_word")
                self._utt_in_call = True
                self.response_done.clear()
                self.stop_playback.clear()
                self.expect_followup.clear()
                self._barge_prefix = []
                answer_coming = self._stream_capture([])
                # Wait for the server's reply ("Hanging up." etc.) or the call
                # to end. A hang-up sends dropin_end → dropin_active clears →
                # this loop exits on the next check. A cancelled or unsent
                # command (Mute) has no reply to wait for.
                while (
                    answer_coming
                    and self.dropin_active.is_set()
                    and not self.response_done.is_set()
                    and not self.shutdown_event.is_set()
                ):
                    time.sleep(0.05)
                if self.dropin_active.is_set():
                    # Call continues (command wasn't a hang-up). The command's
                    # response_start moved audio_sample_rate to the TTS rate —
                    # restore the 16 kHz relay rate, disarm the prebuffer, and
                    # clear the residual wake feed so the just-said wake word
                    # doesn't immediately re-trigger.
                    self.audio_sample_rate = self._dropin_rate
                    self._prebuffer_active = False
                    # And the call's solid red again: the command's reply
                    # moved the ring through "speaking" (and its end, from
                    # an older core, to idle).
                    self._leds.set_state("dropin")
                    self._drain_mic()
                    try:
                        while True:
                            wake_q.get_nowait()
                    except queue.Empty:
                        pass
                    wake_detected.clear()
        finally:
            stop_wake.set()
            watcher.join(timeout=1.0)
        log.info("exiting drop-in open-mic loop")

    def _dropin_wake_watch(self, oww, wake_q, detected, stop) -> None:
        """Best-effort wake-word detection during a drop-in, on its own thread.

        Consumes the relay loop's drop-oldest feed and runs ``oww.predict`` on
        1280-sample chunks. Bounds its own backlog so a slow predict never
        builds latency here — missing a few chunks only slightly lowers wake
        sensitivity; it NEVER affects the realtime relay. Sets ``detected`` on
        a hit. Owns ``oww`` exclusively for the call (no other thread touches
        it while a drop-in is live). UNTESTED — Pi-only."""
        OWW_CHUNK = 1280  # 80 ms @ 16 kHz — see _wait_for_wake
        MAX_PENDING = OWW_CHUNK * 8  # ~0.64 s — bound the backlog
        pending = np.empty(0, dtype=np.int16)
        mutes = getattr(self, "_mute_count", 0)
        try:
            _reset_wake_model(oww)
        except Exception:
            pass
        while not stop.is_set() and not self.shutdown_event.is_set():
            try:
                frame = wake_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if getattr(self, "_mute_count", 0) != mutes:
                # Muted since the last frame: nothing heard before it counts.
                mutes = getattr(self, "_mute_count", 0)
                pending = np.empty(0, dtype=np.int16)
                while not wake_q.empty():
                    try:
                        wake_q.get_nowait()
                    except queue.Empty:
                        break
                detected.clear()
                try:
                    _reset_wake_model(oww)
                except Exception:
                    pass
            pending = np.concatenate([pending, np.frombuffer(frame, dtype=np.int16)])
            if pending.size > MAX_PENDING:
                pending = pending[-MAX_PENDING:]
            while pending.size >= OWW_CHUNK:
                chunk, pending = pending[:OWW_CHUNK], pending[OWW_CHUNK:]
                try:
                    pred = oww.predict(chunk)
                except Exception as e:
                    log.warning("drop-in wake predict failed: %s", e)
                    continue
                hit = self._wake_hit(pred)
                if hit is not None and getattr(self, "_mute_count", 0) == mutes:
                    self._call_wake_mutes = mutes
                    self._woke_at = time.monotonic()   # the capture's wake_ms
                    self._wake_fired = hit
                    detected.set()
                    # Keep watching (a second command, "hang up"): forget
                    # what made this hit so it can't fire twice.
                    pending = np.empty(0, dtype=np.int16)
                    try:
                        _reset_wake_model(oww)
                    except Exception:
                        pass
                    break

    # ── Wake-word training: clip recording + model switch (Feature #5) ──

    def _arm_unless_muted(self, event: threading.Event, muted: Callable[[], bool]) -> bool:
        """Set an open-mic mode's flag unless muted, under the lock Mute
        takes: a Mute either is seen here or comes after and clears it."""
        lock = getattr(self, "_voice_input_lock", None)
        with lock if lock is not None else contextlib.nullcontext():
            if muted():
                return False
            event.set()
            return True

    def _say_recording_refused(self) -> None:
        log.info("start_wake_recording refused: the microphone is muted")
        if "capture_cancel" in getattr(self, "_core_features", frozenset()):
            self._emit_text({"type": "capture_cancel", "reason": "muted"})

    def _enter_wake_recording(self, payload: dict[str, Any]) -> None:
        """Receiver-side: handle a `start_wake_recording` frame.

        Runs on the asyncio receiver thread; it only stashes the params + sets
        the `wake_recording` Event. The mic thread (which watches the Event in
        its outer loop) does the actual capture in `_wake_recording_loop`,
        exactly as `_enter_dropin` hands the streaming off to `_dropin_loop`.
        Recording SUSPENDS the wake loop — `_wait_for_wake` bails when the
        Event is set so the mic thread can switch modes without a second
        raw_q consumer.
        """
        slug = payload.get("slug")
        if not slug:
            log.warning("start_wake_recording: no slug in payload; ignoring")
            return
        if getattr(self, "_muted", False):
            # Never armed: the clips would start by themselves at the unmute.
            # The server is told, so it doesn't show a recording going on.
            self._say_recording_refused()
            return
        self._wake_rec_params = {
            "slug": str(slug),
            "clip_seconds": float(payload.get("clip_seconds") or 2.0),
            "target_count": int(payload.get("target_count") or 30),
            "wake_word_id": payload.get("wake_word_id"),
        }
        log.info(
            "wake recording requested: slug=%r %d clips x %.1fs",
            self._wake_rec_params["slug"],
            self._wake_rec_params["target_count"],
            self._wake_rec_params["clip_seconds"],
        )
        # Stop music / any acknowledgement so the clips capture clean speech, then arm.
        mutes = getattr(self, "_mute_count", 0)
        self._stop_music()
        self._stop_ack()
        if not self._arm_unless_muted(
            # Also a mute already undone since this was asked for.
            self.wake_recording, lambda: bool(getattr(self, "_muted", False))
            or getattr(self, "_mute_count", 0) != mutes,
        ):
            self._say_recording_refused()

    def _wake_recording_loop(self) -> None:
        """Mic-thread loop that records N positive wake-word clips.

        Captures `target_count` clips of `clip_seconds` each from raw_q and
        streams each to the server as
        ``utterance_start(trigger='wake_clip')`` → PCM frames → ``utterance_end``.
        The server-side branch on the `wake_clip` trigger writes a 16 kHz mono
        int16 WAV per clip and bumps the clip count INSTEAD of transcribing /
        routing — so this loop deliberately reuses the normal
        `_emit_audio`/control-frame path but never waits on a response.

        Single mic consumer: this DISPLACES the wake loop while
        `wake_recording` is set (set/cleared by the receiver thread), so raw_q
        is never read by two consumers at once. A `stop_wake_recording` frame
        clears the Event; we also stop after `target_count` clips. UNTESTED —
        Pi-only (no PortAudio on the dev host)."""
        params = self._wake_rec_params or {}
        slug = params.get("slug", "")
        clip_seconds = float(params.get("clip_seconds") or 2.0)
        target = int(params.get("target_count") or 30)
        # 480-sample (30 ms) frames; round up so a clip is at least clip_seconds.
        frames_per_clip = max(1, int(round(clip_seconds * 1000 / FRAME_MS)))
        log.info(
            "entering wake-recording loop: slug=%r %d clips x %d frames",
            slug, target, frames_per_clip,
        )
        self._drain_mic()
        recorded = 0
        try:
            # Until `target` clips are SENT: one that mute cut into doesn't count.
            while recorded < target:
                if not self.wake_recording.is_set() or self.shutdown_event.is_set():
                    break
                # Visual cue: steady white while THIS clip records, off in the
                # gap, so each clip is visible (the sound-following listening
                # look hid where clips start and stop).
                self._leds.set_state("recording")
                buf: list[bytes] = []
                mutes = getattr(self, "_mute_count", 0)
                while (
                    len(buf) < frames_per_clip
                    and self.wake_recording.is_set()
                    and not self.shutdown_event.is_set()
                ):
                    if getattr(self, "_muted", False):
                        buf.clear()  # never send a clip mute cut into
                        self.shutdown_event.wait(0.1)
                        continue
                    try:
                        frame = self.raw_q.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    buf.append(frame)
                if buf and getattr(self, "_mute_count", 0) != mutes:
                    continue  # mute cut into this clip: not sent
                if not buf or not self.wake_recording.is_set():
                    # Stopped mid-clip (or shutdown) — don't emit a partial.
                    break
                # Stream the clip: start marker (trigger flags it as a training
                # clip server-side), the PCM frames, then the end marker. The
                # server writes a WAV per clip; we never wait on a response.
                self._begin_utterance("wake_clip")
                for frame in buf:
                    self._emit_audio(frame)
                self._emit_text({"type": "utterance_end", "greeting_played": False})
                recorded += 1
                log.info("wake clip %d/%d sent (slug=%r)", recorded, target, slug)
                # Brief pause between clips so the user can reset / vary tone,
                # and so the server's per-clip WAV write settles. Interruptible
                # via shutdown so a stop doesn't hang here.
                self._leds.set_state("idle")
                if self.shutdown_event.wait(0.6):
                    break
        finally:
            self.wake_recording.clear()
            self._wake_rec_params = None
            self._drain_mic()
            # Unconditionally idle: a Stop lands mid-clip, while the ring shows
            # the clip's light, and "idle unless listening" left the ring stuck
            # in the capture look after the take ended (2026-11-10). Nothing
            # else drives the ring while this loop owns the mic.
            self._leds.set_state("idle")
        log.info("exiting wake-recording loop: %d/%d clips sent", recorded, target)

    def _apply_wake_switch(self, slug: str | None, threshold: float | None = None,
                           words: list[dict[str, Any]] | None = None) -> None:
        """Persist a wake-model switch (a model pushed from the dashboard) so
        it survives restarts, mirror the model into the local cache, then
        restart the service to load it. ``threshold`` (the registry word's
        detection threshold), when the push carries one, is written into
        ``[wake] threshold`` itself, so the room's Settings tab shows the
        sensitivity the device uses (one number; the old separate threshold
        file overrode the setting unseen, 2026-11-11). No threshold → the
        [wake] setting stays as it is.

        ``words`` (1.4.0): the room's whole list, ``slug`` first, each with
        its own threshold; kept in WAKE_WORDS_SIDECAR. Without it (an older
        core, or one word) the room runs ``slug`` alone.

        Writing the slug to WAKE_SIDECAR makes `_effective_wake_word` /
        `_effective_wake_model_path` resolve to ``<slug>`` + ``<slug>.onnx`` on
        the next boot. We RESTART rather than hot-reload the wake model:
        swapping the openWakeWord model mid-run while the mic thread is inside
        `_wait_for_wake`/`_dropin_loop` (which hold the model handle) is racy.
        A clean restart re-runs `_load_wake_model` with the new sidecar. (A
        safe hot-reload is a deferred enhancement.) Mirrors
        `_apply_voice_switch`, which persists + re-reports without a restart
        because a voice change needs no model reload."""
        if not slug:
            log.warning("set_wake_word: no slug provided; ignoring")
            return
        # Pull the matching <slug>.onnx into the cache FIRST, and keep the
        # word only when this device can load it (R7F-SAT-1): a word with no
        # model saved as the room's main word failed the model load at
        # every start, so one push (an injected frame, or a real one whose
        # model download failed) took the room off the house for good.
        self._sync_wake_models()
        if not _wake_slug_loadable(slug.strip()):
            log.warning("set_wake_word: no model for %r in %s (the download failed, or the "
                        "house has none); keeping the current wake word", slug, WAKE_MODELS_DIR)
            return
        value = None
        if threshold is not None:
            value = _wake_threshold_value(threshold)
            if value is None:
                log.warning("set_wake_word: ignoring threshold %r (not a 0-1 value); "
                            "the [wake] threshold stays", threshold)
        try:
            WAKE_SIDECAR.parent.mkdir(parents=True, exist_ok=True)
            WAKE_SIDECAR.write_text(slug.strip() + "\n", encoding="utf-8")
            log.info("set_wake_word: switching to %r (restart to apply)", slug)
        except (OSError, ValueError) as e:
            log.warning("set_wake_word: could not persist %r: %s", slug, e)
            return
        listed = [w for w in (words or []) if isinstance(w, dict) and w.get("slug")]
        if not listed or listed[0]["slug"] != slug.strip():
            listed = [{"slug": slug.strip(), "threshold": None}]
        try:
            wake_words.write_list(WAKE_WORDS_SIDECAR, listed)
            if len(listed) > 1:
                log.info("set_wake_word: also listening for %s (restart to apply)",
                         ", ".join(repr(w["slug"]) for w in listed[1:]))
        except (OSError, ValueError) as e:
            # The main word still switches; the extras wait for the next push.
            log.warning("set_wake_word: could not keep the extra wake words: %s", e)
        if value is None:
            # A word pushed without a threshold of its own uses the [wake]
            # setting, not one an earlier word left behind.
            _clear_wake_threshold_sidecar("the new wake word has no threshold of its own")
        elif not _store_wake_threshold(value, getattr(self, "cfg", None),
                                       f"pushed with wake word {slug.strip()!r}"):
            # The config couldn't take it: keep the pushed value in effect
            # the old way rather than drop it. The health report then shows
            # it beside the setting (the dashboard's override pill), and the
            # next start tries to move it into the config again.
            try:
                WAKE_THRESHOLD_SIDECAR.write_text(f"{value}\n", encoding="utf-8")
                log.warning("set_wake_word: [wake] threshold could not be written; "
                            "%s kept in %s instead", value, WAKE_THRESHOLD_SIDECAR)
            except OSError as e:
                log.warning("set_wake_word: could not keep threshold %s: %s", value, e)
        # The model was mirrored above, before anything was written, so the
        # freshly-booted process finds it.
        self._restart_service()

    def _sync_wake_models(self) -> None:
        """Mirror the server's trained wake models into the local cache.
        Best-effort and non-fatal — on any failure we keep whatever models are
        already cached. Called when a `set_wake_word` push lands (so the new
        model is present before the restart) and on a `wake_models_changed`
        frame (a model was re-trained / removed). Blocking HTTP; callers run it
        on a worker thread (the switch path) or accept the brief stall (the
        changed-frame path is rare and small)."""
        try:
            n = wake_model_sync.sync(
                sound_sync.http_base_from_ws(self.cfg.domovoi_url),
                WAKE_MODELS_DIR,
                expected_fingerprint=_pinned_fingerprint(self.cfg)[0],
            )
            if n:
                log.info("wake-model sync: %d model file(s) updated", n)
        except Exception as e:
            log.warning("wake-model sync failed (using cached models): %s", e)

    def _mic_thread_run(self) -> None:
        try:
            oww = self._load_wake_model()
        except Exception as e:
            log.error("failed to load wake-word model %r: %s", self._wake_word, e)
            # Exit NON-ZERO for this, via fatal_error below. Returning 0 here
            # meant `Restart=on-failure` saw a clean exit and never restarted:
            # the satellite died once, permanently and silently, holding
            # whatever colour the setup indicator last wrote. A device that
            # crash-loops is annoying; one that quietly stops existing is
            # undiagnosable without a keyboard it has no port for.
            self.fatal_error = f"wake-word model {self._wake_word!r}: {e}"
            _setup_status("startup-failed")
            _note_problem(self, "startup_failed")
            self.shutdown_event.set()
            # And poke the ASYNCIO side, which is the half that is asleep.
            # `shutdown_event` is a threading.Event; the only thing waiting
            # on it is the worker threads. `run()` is parked in
            # `asyncio.wait({sender, receiver, shutdown_watch})`, and
            # `shutdown_watch` waits on `_async_shutdown` — see the signal
            # handler, which carries the same comment for the same reason.
            # This used to be harmless: the mic thread started at BOOT, so
            # a model that will not load failed before `run()` ever entered
            # its session loop, `main()` returned non-zero and
            # `Restart=on-failure` brought the satellite back. Now the
            # thread can only start from the `ready` frame, so the failure
            # lands inside a live, healthy session that nothing ends — and
            # without this line `run()` never returns, systemd never
            # restarts, and the room sits ONLINE on the dashboard holding
            # the startup-failed colour and never hearing another word. A
            # satellite that exits gets restarted; one that hangs is a
            # brick with no keyboard port.
            self._request_async_shutdown()
            return

        # Boot-time calibration. Mic gain (hardware ALSA PGA) runs
        # FIRST so the noise-gate calibration that follows sees properly-
        # leveled ambient instead of bailing on a contaminated sample.
        # Sounddevice has been buffering frames into raw_q since
        # `_start_mic` ran (well before the wake-word model finished
        # loading), so we have plenty of material; mic-gain explicitly
        # drains and re-samples between PGA changes so its measurements
        # reflect the new setting rather than stale buffered frames.
        self._calibrate_mic_gain_initial()
        self._calibrate_noise_gate_initial()

        # The first moment this device can answer. Since approval gates the
        # microphone, everything above — the ONNX load most of all — now
        # happens AFTER the core accepts the session rather than during
        # boot, so this is also the moment the ring may stop saying
        # "waiting for approval". `_note_session_accepted` deliberately
        # does not resync when it is the call that opened the mic; this
        # does it instead, so the colour changes when the wake word works
        # and not a quarter of a minute earlier.
        #
        # ONLY for that handoff, though. `resync()` re-renders the
        # controller's CACHED state, and the setup indicator writes some
        # colours STRAIGHT to the hardware where the controller cannot see
        # them: `no-server`, `no-microphone`, `startup-failed`. On the BOOT
        # path — an already-approved satellite coming up while its core is
        # down, which is the case this whole gate exists to keep working —
        # `run()` says `no-server` once at about t+3 s and then relies on
        # the ring holding it. An unconditional resync here landed ten
        # seconds later and painted the cached `idle` (i.e. off) over the
        # no-server light, and nothing ever said it again: the device listened
        # through the whole outage looking exactly like a healthy one, on
        # the only surface left when the network is what is broken.
        self._wake_armed.set()
        log.info("wake word armed (listening for %r)", self._wake_word)
        if self._ring_handoff_pending:
            self._ring_handoff_pending = False
            self._repaint_ring()

        while not self.shutdown_event.is_set():
            self._wake_heartbeat = time.monotonic()
            # Wake-clip recording (Feature #5): the dashboard asked this
            # satellite to record positive training clips. It SUSPENDS the
            # normal wake→capture cycle — a single mic thread owns raw_q, so
            # recording runs INSTEAD OF wake listening, not alongside it.
            # Checked before the drop-in branch since both are mutually
            # exclusive open-mic sub-modes and the server never starts both.
            if self.wake_recording.is_set():
                self._wake_recording_loop()
                continue
            # Drop-in (Feature 4): a live call supersedes the wake→capture
            # cycle. Run the open-mic relay loop until the call ends, then
            # fall back to wake-word listening.
            if self.dropin_active.is_set():
                self._dropin_loop(oww)
                continue
            # Conversational chat mode (Feature #8): a Letta-backed open-mic
            # conversation. Like drop-in it suspends the wake→capture cycle, but
            # each iteration is a NORMAL STT→Letta→TTS turn minus the wake word
            # (not a peer relay). Runs until the server sends `chat_end` on an
            # exit phrase, then falls back to wake-word listening.
            if self.chat_active.is_set():
                self._chat_loop(oww)
                continue
            woke = self._wait_for_wake(oww)
            # _wait_for_wake returns False on BOTH shutdown and "a drop-in /
            # chat / wake-recording just started". Distinguish: if any mode is
            # now active, loop back to its branch above rather than exiting.
            if (
                self.dropin_active.is_set()
                or self.chat_active.is_set()
                or self.wake_recording.is_set()
            ):
                # A mode that began during the acknowledgement takes over;
                # this wake's capture never happens, so neither does its
                # report of the acknowledgement.
                self._drop_revoked_wake()
                self._greeting_played_this_turn = False
                self._greeting_clip_name = None
                self._ack_before_capture = False
                self._wake_prefix = []
                self._ack_report = {}
                self._cancel_owned_claim()
                continue
            if not woke:
                return
            if self._drop_revoked_wake():
                # Failed open, then the core's answer came after all: quiet.
                # Another device owns the turn; this one goes idle.
                self._pre_wake_dbfs = None
                self._wake_prefix = []
                self._ack_report = {}
                self._rest_ring()
                continue
            self._begin_utterance("wake_word")
            prefix: list[bytes] = []
            # Set when this iteration is following up on the bot's own
            # question (e.g., "did I get that right?"). Caps the
            # pre-speech wait so a non-replying user drops back to
            # wake-word listen quickly instead of holding the mic open
            # for the full max_record_seconds.
            pre_speech_timeout: float | None = None

            while not self.shutdown_event.is_set():
                self.response_done.clear()
                self.playback_active.clear()
                self.stop_playback.clear()
                # Cleared here so a stale set from a previous iteration
                # doesn't leak in. The receiver re-sets on response_end
                # if the next response is also expectant.
                self.expect_followup.clear()
                self._barge_prefix = []

                if not self._stream_capture(
                    prefix, pre_speech_timeout_sec=pre_speech_timeout,
                    # A capture the wake word opened (not a follow-up,
                    # which has its own wait): a false wake ends early.
                    wake_no_speech_sec=(
                        getattr(self.cfg, "wake_pre_speech_timeout", WAKE_PRE_SPEECH_SEC_DEFAULT)
                        if pre_speech_timeout is None else None
                    ),
                ):
                    if self.shutdown_event.is_set():
                        return
                    # Follow-up timeout (user didn't reply), or the core was
                    # unreachable and the utterance was dropped at the source.
                    # Either way no reply is coming: drop back to wake-word
                    # listen instead of exiting the thread.
                    break

                outcome = self._await_response_with_barge(oww)
                if outcome == "done":
                    if self._followup_wanted():
                        # Bot asked a question; capture the user's
                        # answer without requiring a fresh wake word.
                        log.info(
                            "expect_followup: capturing reply without "
                            "wake-word gate (pre_speech_timeout=%.1fs)",
                            self.cfg.followup_pre_speech_timeout,
                        )
                        self.expect_followup.clear()
                        self._begin_utterance("followup")
                        prefix = []
                        pre_speech_timeout = self.cfg.followup_pre_speech_timeout
                        continue
                    break
                if outcome == "shutdown":
                    return
                # outcome == "barge": _barge_prefix holds the recent frames;
                # the inner loop runs again to capture the new utterance.
                # Barge-in is *not* a follow-up — clear the timeout so
                # the next capture uses the normal post-speech VAD logic.
                # If expect_followup was armed at the same time, the
                # server suppressed it (interrupted=true → flag dropped)
                # but the user's barge audio still routes — pending
                # confirmations parked in session context still resolve.
                if self.expect_followup.is_set():
                    log.info(
                        "barge-in fired while expect_followup was armed; "
                        "treating user's audio as a barge instead of a "
                        "wake-word-free reply. (Likely cause: speaker echo "
                        "during the bot's question. Raise "
                        "[barge_in] min_speech_ms or set "
                        "require_wake_word=true in config.)"
                    )
                prefix = self._barge_prefix
                pre_speech_timeout = None

    # ── WebSocket I/O ─────────────────────────────────────────────────

    async def _sender_loop(self) -> None:
        assert self.ws is not None and self.send_q is not None
        # Bind the queue once: this task drains the queue of the session it
        # was started for, and `_on_session_ended` nulls the attribute while
        # the cancel is still in flight.
        q = self.send_q
        while True:
            kind, data = await q.get()
            try:
                if kind == "text":
                    await self.ws.send(data)
                else:
                    await self.ws.send(data)
            except ConnectionClosed:
                return

    async def _receiver_loop(self) -> None:
        assert self.ws is not None
        try:
            async for msg in self.ws:
                if isinstance(msg, str):
                    try:
                        payload = json.loads(msg)
                    except json.JSONDecodeError:
                        log.warning("non-JSON text frame: %r", msg[:200])
                        continue
                    try:
                        self._handle_text_frame(payload)
                    except ConnectionClosed:
                        raise
                    except Exception:
                        # One frame the handler cannot digest must not take
                        # the whole receiver with it. Without this the task
                        # dies, `asyncio.wait` returns, `_run_session`
                        # returns NORMALLY — so the backoff resets and
                        # `fatal_error` is never set — and the client
                        # reconnects about once a second forever, doing
                        # less on each pass than the one before. It cost
                        # the microphone once already (the `ready` branch
                        # below) and there is no frame worth that.
                        log.exception(
                            "could not handle a %r frame; the session "
                            "carries on",
                            payload.get("type")
                            if isinstance(payload, dict)
                            else type(payload).__name__,
                        )
                else:
                    self._handle_binary_frame(msg)
        except ConnectionClosed:
            return

    async def _reply_watch(self) -> None:
        """For as long as the session is up: close a reply the server has
        stopped sending. On the event loop, like the frames themselves."""
        while True:
            await asyncio.sleep(REPLY_WATCH_SEC)
            try:
                self._close_stale_reply()
            except Exception:  # noqa: BLE001 — the watch must outlive one error
                log.exception("reply watch failed")

    def _close_stale_reply(self, now: float | None = None) -> bool:
        """Close the open reply when nothing of it has come for
        `REPLY_STALE_SEC` (`REPLY_STALE_NO_BEAT_SEC` from a server that
        doesn't beat): the speaker is free and the wake word listened for.
        Returns whether it closed one."""
        if not self._reply_open:
            return False
        if now is None:
            now = time.monotonic()
        # Still being heard: the time starts when it has played. (A call
        # keeps the queue busy with the other room, so it is not asked.)
        if not self.dropin_active.is_set() and (
            not self.playback_q.empty() or self._room_speech_playing()
        ):
            self._reply_frame_at = self._reply_audio_at = now
            return False
        limit = REPLY_STALE_SEC if self._core_reply_beat else REPLY_STALE_NO_BEAT_SEC
        if now - self._reply_frame_at < limit and now - self._reply_audio_at < REPLY_NO_AUDIO_MAX_SEC:
            return False
        log.warning(
            "the server stopped part-way through a reply (nothing for %.0fs): "
            "closing it and listening for the wake word again",
            now - self._reply_frame_at,
        )
        # Once a reply, however often late audio reopens it.
        if not self._reply_stall_noted:
            self._reply_stall_noted = True
            _note_problem(self, "reply_stalled")
        self._reply_open = False
        # In a call nothing reopens it (`_handle_binary_frame`), nor after.
        self._reply_given_up = not self.dropin_active.is_set()
        if self._prebuffer_active:
            self._flush_prebuffer()
        # A capture open, or waiting for its own reply: that wait is not
        # this reply's to end (the reply is older than it).
        newer_wait = getattr(self, "_turn_capturing", False) or (
            getattr(self, "_reply_wait_since", None) is not None
            and not getattr(self, "_reply_heard", False)
        )
        # A reply that never got audio has no stream whose closing would
        # free the speaker: free it here.
        if not self._response_audio_received.is_set() and not self.dropin_active.is_set():
            self._playback_idle.set()
        if newer_wait:
            self.playback_active.clear()
            if self.dropin_active.is_set():
                self._leds.set_state("dropin")  # the call's mic is live
        elif self._response_audio_received.is_set() and not self.dropin_active.is_set():
            # (In a call the stream stays open, so nothing would release a
            # deferred wait: a call takes the branch below.)
            # As a response_end: released once what is queued has played.
            self._post_playback_state = "idle"
            self.playback_active.clear()
        else:
            self.playback_active.clear()
            if self.dropin_active.is_set():
                self._leds.set_state("dropin")
            else:
                self._settle_ring()
            self.response_done.set()
        return True

    def _handle_binary_frame(self, msg: bytes) -> None:
        """Receiver side: one binary frame — a reply's audio at the rate
        from response_start, or a call's relayed audio during a drop-in.
        Either counts as the current response's audio (a response_end then
        waits for the drain before it releases the mic thread)."""
        self._note_reply_frame("audio")
        if not self.stop_playback.is_set():
            # Never in a call: this audio is the other room's, and the ring
            # must stay the call's solid red (the mic is live).
            if (
                self._reply_given_up
                and not getattr(self, "_turn_capturing", False)
                and not self.dropin_active.is_set()
            ):
                # Given up too soon after all: it is a reply again.
                self._reply_given_up, self._reply_open = False, True
                self.playback_active.set()
                self._playback_idle.clear()
                self._leds.set_state("speaking")
            if self._reply_open and not self.dropin_active.is_set():
                self._reply_frame_at = self._reply_audio_at = time.monotonic()
            self._response_audio_received.set()
            if self._prebuffer_active:
                # Hold this chunk in the prebuffer until the
                # target accumulates (or response_end forces a
                # flush). Releases all queued chunks at once
                # when the target is met, so the playback
                # thread starts with N seconds of cushion.
                self._prebuffer_buffer.append(msg)
                self._prebuffer_accumulated += len(msg)
                if self._prebuffer_accumulated >= self._prebuffer_target_bytes:
                    self._flush_prebuffer()
            else:
                # During a drop-in, BOUND the playback backlog so
                # call latency can't grow: if the consumer is
                # behind, drop oldest queued audio to catch up
                # (live audio prefers low latency to completeness).
                if self.dropin_active.is_set():
                    while self.playback_q.qsize() > self._DROPIN_MAX_PLAYBACK_FRAMES:
                        try:
                            self.playback_q.get_nowait()
                        except queue.Empty:
                            break
                self.playback_q.put((self.audio_sample_rate, msg))

    # Once per this many seconds per process: a reconnect storm must not
    # become a sudo storm, and a clock does not drift that fast.
    _TIME_SYNC_MIN_INTERVAL_SEC = 6 * 3600
    _time_synced_at: float | None = None

    # What the connected core understands beyond protocol 0.1, from its
    # `ready` frame; empty between sessions and for a core that lists
    # nothing. A new message type goes out only when it is in here.
    _core_features: frozenset[str] = frozenset()
    # The reply that is open here (`response_start` seen, no `response_end`):
    # when the server last sent anything of it, and its last audio.
    # `_reply_given_up`: closed by `_close_stale_reply`; audio that comes
    # after all reopens it. `_core_reply_beat`: this server beats.
    _reply_open: bool = False
    _reply_frame_at: float = 0.0
    _reply_audio_at: float = 0.0
    _reply_given_up: bool = False
    _reply_stall_noted: bool = False
    _core_reply_beat: bool = False
    # This connection's capture counter: each utterance_start carries the
    # next number (`utt`), and so does everything about that capture.
    _utt_seq: int = 0
    # One turn per wake word (1.5.0, satellite/wake_claim.py). Whether this
    # device's room says `claim` (`ready.room`, the `room` frame); false
    # between sessions.
    _room_claim: bool = False
    # The room this device is in, as the core last said (`ready.room`, the
    # `room` frame; satellite/wake_claim.py `room_place`): {room_id, name,
    # shared, claim}, name None when the core sent none. Kept between
    # sessions (the tray shows it); None until a 1.5.0 core says.
    _room_place: dict[str, Any] | None = None
    # The claim this device owns the coming capture by, for its
    # `utterance_start` (taken once), and the claim the running capture was
    # opened by (a late `quiet` grant for it ends the capture).
    _owner_claim: int | None = None
    _capture_claim: int | None = None
    # The room's frame levels (dBFS) over the ~2 s before the latest wake
    # word and the phrase itself, for the claim's floor and the wake
    # capture's gate (satellite/adaptive_gate.py). Taken once.
    _pre_wake_dbfs: list[float] | None = None
    # When the latest utterance_start went out, on this satellite's
    # monotonic clock (the capture's `sat_ms` counts from it), and when the
    # wake word that opened the latest wake capture fired (its `wake_ms`).
    _utt_started: float | None = None
    _woke_at: float | None = None
    # Its peak wake score (`wake_score`, satellite/wake_gate.py).
    _wake_score: float | None = None
    # Which of the room's words fired it (`wake_word` in utterance_start).
    _wake_fired: str | None = None
    # The last turn went wrong (ignored as background talk, cut off at the
    # recording cap, an error, no reply): the next wake waits out
    # [wake] cooldown_sec (satellite/wake_gate.py). Read once.
    _quiet_next_wake: bool = False
    # The capture `_stream_capture` is running, by number, while it runs
    # (None between captures). An `end_capture` for any other number is
    # stale — the capture it meant already ended on its own — and must not
    # end this one. Read by the receiver, written by the mic thread, both
    # under `_capture_lock`.
    _capture_utt: int | None = None
    # The reply deadline (`[listen] response_deadline_sec`). When the latest
    # capture's closing frame (`utterance_end` / `noisy_capture`) went out,
    # on the monotonic clock, while the mic thread waits for its reply
    # (None otherwise; written by the mic thread). `_reply_heard`: the core
    # has sent something for this capture since — a transcript at any point
    # (an early commit can produce one before the utterance_end), reply
    # audio, response_start/_end or an error once the capture is closed —
    # which takes the deadline off for the rest of the turn and hands it to
    # the backstop (`_reply_backstop_due`). Reset by
    # `_begin_utterance`; set by the receiver.
    _reply_wait_since: float | None = None
    _reply_heard: bool = False
    # The backstop's clock (`[listen] response_backstop_sec`): the later of
    # the turn's last frame and the last moment the wait was legitimately
    # busy (a reply playing or draining, music, a call, a chat, a wake
    # recording). Written by both threads; a float store is atomic.
    _reply_activity_at: float | None = None
    # A turn the deadline gave up on: the `_response_starts` count when it
    # did (None when there is none). The core's late response_end for it —
    # one with no transcript or response_start since — is that turn's, and
    # must not end whichever wait is running when it lands (see
    # `_handle_text_frame`).
    _abandoned_mark: int | None = None
    # When a turn last moved (a capture opened or closed, a frame for it
    # arrived), for the wake-stall self-check (`_wake_stall_for`).
    _turn_progress_at: float | None = None

    def _sync_time_with_server(self) -> None:
        """Ask the root helper to copy the server's clock and time zone.

        Runs on a worker thread: it is a sudo plus an HTTP round trip, and
        this is called from the receiver loop. Throttled per process so a
        flapping link re-syncs at most every few hours.
        """
        if pc_engine.is_pc(self.cfg):
            return      # its own clock and zone; no root helper, none declared
        now = time.monotonic()
        last = self._time_synced_at
        if last is not None and now - last < self._TIME_SYNC_MIN_INTERVAL_SEC:
            return
        self._time_synced_at = now
        threading.Thread(
            target=_sync_time_with_server,
            args=(self.cfg.domovoi_url,),
            daemon=True,
            name="time-sync",
        ).start()

    def _handle_text_frame(self, payload: dict[str, Any]) -> None:
        t = payload.get("type")
        if t == "ready":
            log.info(
                "server ready: protocol=%s bot=%s features=%s",
                payload.get("protocol_version"),
                payload.get("bot_name"),
                payload.get("features"),
            )
            # Everything this frame does for the housekeeping sits inside a
            # try/finally whose `finally` opens the microphone. Order is
            # kept — the mic can take a moment to open a USB array and the
            # rest is what the person in the room is watching — but "last"
            # must not mean "only if nothing above went wrong". It did:
            # `_promote_pending_server` catches OSError and nothing else,
            # so a config.toml that is not valid UTF-8, or a half-mirrored
            # tree during a self-upgrade, raises straight past the one call
            # that opens the mic. The receiver task then dies, the session
            # ends as if the link dropped, the backoff resets, and the
            # device reconnects forever — awake, approved, and deaf. This
            # frame is the core accepting the session; opening the
            # microphone is the one thing it may not skip.
            try:
                # What this core understands beyond protocol 0.1. Absent on
                # an older core, and then nothing new is ever sent to it:
                # it answers an unknown message with `error`, which ends
                # the turn here.
                features = payload.get("features")
                self._core_features = (
                    frozenset(f for f in features if isinstance(f, str))
                    if isinstance(features, list)
                    else frozenset()
                )
                self._core_reply_beat = bool(payload.get("reply_beat_sec"))
                self._session_ready_seen = True
                # Whether this room claims its wakes (1.5.0): `ready.room`,
                # updated later by the `room` frame. False on an older core.
                self._room_claim = wake_claim.room_says_claim(payload.get("room"))
                self._resend_pending_mute()
                self._say_mic_state()
                # Which room this device is in and its name (1.5.0; an older
                # core sends none and the last one known stays).
                self._room_place = wake_claim.room_place(
                    payload.get("room"), getattr(self, "_room_place", None))
                # Accepted: the room code's `in=` is asked for no more.
                try:
                    self._forget_requested_room()
                except Exception:  # noqa: BLE001 — never keeps the mic shut
                    log.exception("rooms: could not forget the requested room")
                try:
                    self._start_room_player()
                except Exception:  # noqa: BLE001 — never keeps the mic shut
                    log.exception("room audio: could not start the player")
                # The mic DSP preset again (a reconnect may follow a USB
                # replug or a restart), and its read-back for the dashboard.
                try:
                    self._mic_dsp_reapply("reconnect")
                except Exception:  # noqa: BLE001 — nothing here may keep the mic shut
                    log.exception("mic_dsp: re-apply on ready failed")
                # The last-breath record is delivered, the offline spool
                # goes to a core that lists `log_push`, and live log pushes
                # start. Guarded: nothing here may keep the mic shut.
                try:
                    self._on_core_accepted_health()
                except Exception:  # noqa: BLE001
                    log.exception("health: post-ready handoff failed")
                # A `ready` frame means the (possibly just-upgraded) code
                # connected and handshook cleanly — confirm the upgrade so
                # the rollback watchdog stands down, and clear the pending
                # marker (Feature 10).
                self._upgrade_confirmed = True
                try:
                    UPGRADE_PENDING_MARKER.unlink(missing_ok=True)
                except OSError as e:
                    log.warning("upgrade: failed to clear pending marker: %s", e)
                # Paired means a person approved this device on the
                # dashboard, which is the only thing that turns a
                # discovered address into configuration. No-op on a device
                # that was told its address.
                _promote_pending_server(CONFIG_PATH)
                # The names the core answers to (its `ready` lists them
                # since 2026-10-12): tried first the next time this device
                # looks for its server, e.g. after the core's address moves.
                discovery.remember_names(payload.get("server_names"))
                # The clock and the time zone, from the server we just
                # proved we can reach. A Pi has no battery clock, NTP needs
                # internet the house may not have, and nothing else ever
                # sets the zone.
                self._sync_time_with_server()
            finally:
                self._note_session_accepted()
        elif t == "working":
            # The core is still working the turn out (`turn_progress`): sent
            # every 30 s from the start of the turn until its first reply
            # frame, with a plain-text `stage`. Counts as the core's answer
            # for the reply deadline, like a transcript, and starts the
            # backstop's count again, like every frame of the turn. Quiet on
            # purpose: it comes every 30 s for as long as a turn takes. An
            # older core never sends it.
            log.debug("server still working on the turn: %s", payload.get("stage"))
            self._note_reply_frame("working")
            # As for a transcript: a turn is being answered, so the next
            # response_end is its own.
            self._abandoned_mark = None
        elif t == "reply_beat":
            # The server is still on the open reply.
            if self._reply_open:
                self._reply_frame_at = self._turn_progress_at = time.monotonic()
        elif t == "transcript":
            log.info("heard: %s", payload.get("text"))
            # The core is answering: the reply deadline is off for this turn
            # (anything slow after the transcript is the core's own watchdog's
            # to end).
            self._note_reply_frame("transcript")
            # A turn is being answered, so the next response_end belongs to
            # it, not to a turn the deadline gave up on earlier: keeping the
            # mark would swallow this turn's end (a turn dropped after its
            # transcript ends with a bare one) with the deadline already off.
            # The core cancels a turn when the next capture opens, so a late
            # transcript of the abandoned turn itself lands before that.
            self._abandoned_mark = None
        elif t == "response_start":
            self.audio_sample_rate = int(payload.get("audio_sample_rate") or 16_000)
            # A new response: whatever `stop_playback` was stopping is over.
            # The flag makes this receiver drop binary frames, which is right
            # for the tail of a reply the person just talked over, and it is
            # also set when a session ends and on a server `error`. Until
            # now only the mic thread starting a turn (or the playback
            # thread taking a chunk off the queue, which this receiver
            # never put there while the flag was up) cleared it, so after a
            # reconnect or a failed turn every announcement the core sent
            # an idle room (a reminder, a timer, an intercom broadcast)
            # arrived as start + end with its audio dropped, silently,
            # until somebody said the wake word there. The queue was
            # drained when the flag went up; drain it again so nothing from
            # before this response can play in front of it.
            if self.stop_playback.is_set():
                self._drain_playback_q()
                self.stop_playback.clear()
            # TTS is about to play — kill music (and any still-playing wake
            # acknowledgement) so they don't compete on the output device. Music
            # will only resume if the server sends a fresh music_start
            # after the response.
            self._stop_music()
            self._stop_ack()
            self.playback_active.set()
            # Mark the device as "in use" the instant the response starts,
            # not when the playback thread eventually opens the stream
            # (~10-50 ms later). Otherwise a music_start frame arriving in
            # the same receiver-loop tick races the playback thread and
            # spawns mpg123 before TTS even begins.
            self._playback_idle.clear()
            self._response_audio_received.clear()
            self._response_starts += 1
            self._reply_open, self._reply_given_up = True, False
            self._reply_stall_noted = False
            self._reply_frame_at = self._reply_audio_at = time.monotonic()
            self._note_reply_frame("response_start")
            self._post_playback_state = None
            # Arm the receiver-side prebuffer. Audio chunks for this
            # response will accumulate in `_prebuffer_buffer` until we
            # have ~tts_prebuffer_sec of audio (or response_end forces
            # an early flush for short responses).
            if self.cfg.tts_prebuffer_sec > 0:
                self._prebuffer_active = True
                self._prebuffer_buffer = []
                self._prebuffer_accumulated = 0
                self._prebuffer_target_bytes = int(
                    self.audio_sample_rate * 2 * self.cfg.tts_prebuffer_sec
                )
            self._leds.set_state("speaking")
            log.info(
                "%s [%s/%s]: %s",
                payload.get("matched_handler") or "qa",
                payload.get("matched_path"),
                "online" if payload.get("online") else "offline",
                payload.get("text"),
            )
        elif t == "response_end":
            self._reply_open = self._reply_given_up = False
            # Force-flush any remaining prebuffer first — for short
            # responses the target was never reached, so we need to
            # release whatever's queued before the post-response cleanup
            # tries to wait on a stream that hasn't even started playing.
            if self._prebuffer_active:
                self._flush_prebuffer()
            # A turn the reply deadline gave up on (`_reply_deadline_expired`)
            # may still be ended by the core, late: the first response_end
            # after that, with no transcript or response_start since, is
            # that turn's. It
            # is treated like one from before the capture now open — it ends
            # nothing — in whatever state it lands, so it cannot end the
            # next turn's wait (which would then sit without a deadline, or
            # lose the reply's barge-in and follow-up). One is ignored at
            # most: the mark is spent by the first response_end, so a core
            # that never sends it costs the next blank capture at most one
            # reply deadline, never a wedge.
            abandoned = getattr(self, "_abandoned_mark", None)
            self._abandoned_mark = None
            if abandoned is not None and getattr(self, "_response_starts", 0) == abandoned:
                self.playback_active.clear()
                log.info(
                    "response_end for the turn the reply deadline gave up on "
                    "(interrupted=%s); ignored",
                    bool(payload.get("interrupted")),
                )
                return
            if (
                getattr(self, "_turn_capturing", False)
                and getattr(self, "_response_starts", 0) == getattr(self, "_turn_mark", 0)
            ):
                # The end of something from before the capture now open (see
                # `_turn_mark`): "hey jarvis, stop the timer" said over the
                # timer's announcement. Its audio is over; this turn's wait
                # for its own reply — its barge-in, its follow-up — is not.
                self.playback_active.clear()
                log.info(
                    "response_end for a response from before this capture "
                    "(interrupted=%s); still waiting for this turn's reply",
                    bool(payload.get("interrupted")),
                )
                return
            self._note_reply_frame("response_end")
            if payload.get("ignored"):
                # The core took the capture for background talk: the next
                # wake waits out [wake] cooldown_sec (satellite/wake_gate.py).
                self._quiet_next_wake = True
            # Set expect_followup BEFORE response_done so the mic thread
            # always observes both flags consistently — without this
            # ordering, the mic could wake on response_done, check
            # expect_followup before we set it, and miss the follow-up
            # signal.
            interrupted = bool(payload.get("interrupted"))
            if payload.get("expect_followup"):
                self.expect_followup.set()
                next_state = "listening"
                # Diagnostic: log every time the server asks for a
                # follow-up so we can correlate against the mic-thread
                # log line below ("expect_followup: capturing reply...").
                # If you see this fire but never see the capture log,
                # the response was interrupted (barge-in mid-question)
                # and the followup signal got dropped.
                log.info(
                    "expect_followup armed (response_end interrupted=%s)", interrupted,
                )
            else:
                next_state = "idle"

            # Decide whether to release the LED + response_done now or
            # defer until PortAudio has actually drained. The server
            # sends `response_end` the moment it finishes streaming bytes,
            # which is several hundred ms BEFORE the user hears the last
            # syllable. Releasing immediately makes the green "speaking"
            # LED disappear while audio is still coming out of the speaker.
            #
            # Defer when:
            #   * audio chunks were enqueued this turn (`_response_audio_received`)
            #   * we weren't interrupted (barge-in already drained the queue,
            #     so there's nothing to wait for, and the mic thread has
            #     already flipped to "listening" for the next capture)
            #
            # Stash next_state in `_post_playback_state` BEFORE clearing
            # `playback_active` — the playback thread reads it after
            # observing playback_active=False, and the GIL gives us a
            # happens-before chain through the two attribute writes.
            defer = self._response_audio_received.is_set() and not interrupted
            if defer:
                self._post_playback_state = next_state
                self.playback_active.clear()
                # response_done stays UNSET; close_stream will set it
                # along with the LED transition once the stream drains.
            else:
                self.playback_active.clear()
                if self.dropin_active.is_set():
                    # A reply said during a call (a command after the wake
                    # word): the ring goes back to the call's solid red,
                    # never to idle while the call is still up.
                    self._leds.set_state("dropin")
                elif next_state == "listening":
                    self._leds.set_state("listening")
                else:
                    # If the mic thread already moved us to "listening" via
                    # barge-in, don't downgrade — the next capture is in progress.
                    self._settle_ring()
                self.response_done.set()
            # Pi-local side-effect requested by the server (e.g.
            # WifiHandler asked us to reassociate after speaking
            # "OK, reconnecting now"). Run in a background thread that
            # waits for playback drain so the action only fires after
            # the user actually hears the response. Skipped on
            # interrupted=true: the bot's "OK, reconnecting now" got
            # cut off, so we never gave the user the heads-up and
            # shouldn't silently kick the WS.
            pi_action = payload.get("pi_action")
            if pi_action == "restart" and not interrupted and self._held(
                "restart", "a restart asked for by voice",
                lambda: self._deferred_pi_action("restart", None),
            ):
                pi_action = None
            if pi_action and not interrupted:
                pi_action_arg = payload.get("pi_action_arg")
                threading.Thread(
                    target=self._deferred_pi_action,
                    args=(str(pi_action), pi_action_arg, getattr(self, "_barge_count", 0)),
                    daemon=True,
                    name=f"pi-action-{pi_action}",
                ).start()
            if interrupted:
                log.debug("response ended (interrupted)")
        elif t == "music_start":
            stream_url = payload.get("stream_url")
            if stream_url and not _is_stream_url(stream_url):
                # Only an http(s) URL goes into mpg123's argv: a value that
                # starts with "-" is read as an option (-w <file> writes the
                # decoded audio to a path). Nothing the core sends looks
                # like that; a rogue or tampered-with core could.
                log.warning(
                    "music_start: refusing stream_url %r (not an http(s) URL)",
                    str(stream_url)[:120],
                )
                if "music_failed" in self._core_features:
                    self._emit_text({
                        "type": "music_failed",
                        "stream_url": str(stream_url)[:300],
                        "reason": "bad_url",
                        "attempts": 0,
                    })
            elif stream_url:
                # Defer to a worker thread so we can wait for the turn in
                # progress to end and any in-flight TTS playback to drain
                # (see _start_music_when_idle) without blocking the asyncio
                # receiver loop. The server emits music_start immediately
                # after response_end, but bytes from the last TTS sentence
                # are usually still in playback_q — and a music_start that
                # lands during a capture, a follow-up window or a wake
                # acknowledgement must not play into the microphone.
                # The stop count as of THIS frame goes with it: a stop that
                # lands during that wait cancels the start. Read without the
                # lock (a plain int read) so a stop busy terminating mpg123
                # never stalls the receiver.
                self._music_start_seq += 1
                threading.Thread(
                    target=self._start_music_when_idle,
                    args=(str(stream_url), self._music_stop_gen, self._music_start_seq),
                    daemon=True,
                    name="music-defer",
                ).start()
            else:
                log.warning("music_start missing stream_url")
        elif t == "music_stop":
            self._stop_music(by_core=True)
            # Music ended → drop the ring back to idle, unless a capture is
            # already in progress (don't clobber a "listening" the mic
            # thread just set).
            self._leds.set_state_unless("listening", "idle")
        elif t == "set_volume":
            # Master output volume (TTS + music). Apply on a worker thread
            # so the amixer subprocess doesn't block the asyncio receiver;
            # sent before response_start, so it lands just ahead of the
            # spoken confirmation, which then plays at the new level.
            level = payload.get("level")
            if level is not None:
                # 1.5.0: `at_us` (server playout clock) on a room's volume
                # change, so every speaker of the room changes together.
                delay = self._room_control_delay(payload.get("at_us"))
                threading.Thread(
                    target=self._apply_output_volume_at,
                    args=(int(level), delay),
                    daemon=True,
                    name="set-volume",
                ).start()
        elif t == "sounds_changed":
            # The server re-rendered clips (a greeting was edited) — re-sync
            # the cache. We're on the event loop here (called from the async
            # receiver), so schedule the async sync as a task.
            asyncio.create_task(self._sync_sounds())
        elif t == "restart":
            # The server asked this satellite to restart its own service —
            # e.g. a config edit that only takes effect on a fresh process.
            # Run on a worker thread that drains any in-flight TTS playback
            # first (via _deferred_pi_action), so we don't cut a response
            # off mid-sentence before bouncing.
            log.info("restart requested by server")
            if self._held("restart", "the core asked for a restart",
                          lambda: self._deferred_pi_action("restart", None)):
                return
            threading.Thread(
                target=self._deferred_pi_action,
                args=("restart", None),
                daemon=True,
                name="self-restart",
            ).start()
        elif t == "set_config":
            # The server pushed web-edited config. Merge into config.toml
            # (preserving comments), validate, back up, and restart to apply.
            # Run on a worker thread — it ends in a service restart.
            changes = payload.get("changes")
            if isinstance(changes, dict) and changes:
                changes, refused = remote_config.screen(
                    changes, pc=pc_engine.is_pc(self.cfg), windows=engine_platform.is_windows_pc(self.cfg))
                changes, dark = self._screen_support_leds(changes)
                refused = refused + dark
                if refused:
                    log.warning("set_config: refusing %s (not a setting the dashboard may "
                                "change here)", ", ".join(sorted(refused)))
                if not changes:
                    return
            # "Ask me": held with every change spelled out, so the person
            # reads all of them before allowing any (remote_config caps
            # how many and how long, so the list is always shown whole).
            if isinstance(changes, dict) and changes and self._held(
                "config", f"{len(changes)} setting(s) from the dashboard",
                lambda c=dict(changes): self._apply_config_changes(c),
                details=remote_config.describe(changes),
            ):
                return
            if isinstance(changes, dict) and changes:
                log.info("set_config: %d change(s) from server", len(changes))
                threading.Thread(
                    target=self._apply_config_changes,
                    args=(dict(changes),),
                    daemon=True,
                    name="set-config",
                ).start()
            else:
                log.warning("set_config: no changes in payload; ignoring")
        elif t == "problem_ack":
            problem_ring.remove(PROBLEMS_PATH, payload.get("ids"))
        elif t == "error":
            self._note_reply_frame("error")
            # A turn that went wrong: the next wake waits out the cooldown.
            self._quiet_next_wake = True
            # For the offline diagnosis of a session that ends before
            # `ready`: which refusal it was.
            self._last_server_error = str(
                payload.get("reason") or payload.get("message") or ""
            )[:120]
            # A portal-onboarded satellite is parked here, not failing: the
            # core has it as a pending approval and a human has to match its
            # code on the dashboard. Say the code out loud - it otherwise
            # exists only on a portal page the customer has probably closed,
            # and hearing it FROM the device is what proves the approval on
            # screen belongs to the unit in front of them.
            if payload.get("reason") == "awaiting_approval":
                # Not approved — said by the only party that can know. A
                # marker from an earlier life (a pairing the admin has
                # since reset) must not outlive this answer, or the next
                # boot would open the microphone for a device the core is
                # parking. Nothing here claims a network problem: this
                # branch returns before the degraded flag or the
                # unreachable counter is touched, and both are what the
                # canned network clip and the no-server ring colour are
                # gated on. The socket closes cleanly after this frame, so
                # the reconnect that follows is not counted as a failure
                # either.
                recorded = _forget_approved()
                if self._voice_input_started and recorded:
                    # The gate is a BOOT-time gate, and someone debugging
                    # this deserves to be told so rather than inferring it.
                    # Tearing capture down underneath a running wake loop is
                    # a hazard of its own and buys nothing the closed socket
                    # has not already bought — but until this unit restarts
                    # it does still answer its wake word. Documented in
                    # docs/SECURITY_PRIVACY.md under "Approval gates the
                    # microphone".
                    log.warning(
                        "this device is waiting for approval again, but its "
                        "microphone is already open from earlier in this "
                        "boot and stays open: nothing it hears can be sent "
                        "(the core closed the socket), and it will be deaf "
                        "from the next restart. Restart "
                        "domovoi-satellite to make it deaf now."
                    )
                elif self._voice_input_started:
                    # The refusal did NOT land on disk, so "deaf from the
                    # next restart" is a promise this device cannot keep:
                    # the record still says whatever it said before, and
                    # the next boot would open the microphone again —
                    # either because the record still reads `approved`, or
                    # because a NO nothing could have corrected is not a
                    # verdict and the receipts speak instead. A reset
                    # pairing has to reach the microphone, so when it
                    # cannot reach it through the record it reaches it
                    # directly. `_forget_approved` attempts the write every
                    # time precisely so this branch is reachable on a
                    # device whose record ALREADY says `not-approved`,
                    # which is the shape it was written for.
                    self._close_voice_gate()
                # A device that is NOT listening needs nothing done to it
                # here even when the write failed: it is already shut, and
                # the only frame that can reopen it is a `ready`, which is
                # the core accepting it — i.e. the approval itself. The
                # failed write is logged at ERROR by
                # `_write_approval_record`.
                _setup_status("awaiting-approval")
                # The server sends the code that is ON FILE for this
                # request, which is what the operator will be asked for.
                # It is authoritative over the sidecar: a device that
                # never ran the setup portal has no code of its own, and
                # a retry must not say a code the dashboard has replaced.
                code = _remember_approval_code(payload.get("code"))
                if code:
                    _setup_status("say-code", code)
                if pc_engine.is_pc(self.cfg):
                    # No root helper to say it: the terminal (only a real
                    # one, never the journal), the tray and the CLI show it.
                    self._approval_code = code
                    self._approval_pending = True
                    self._set_conn("awaiting_approval")
                    pc_engine.show_code_on_tty(code, self.cfg.room_name or self.cfg.room_id)
                log.info(
                    "waiting for approval on the dashboard (code %s)",
                    "".join("*" for _ in code) if code else "unknown",
                )
                return
            if payload.get("reason") == "satellite_id_mismatch":
                # 1.5.0: the core read another device's name in this hello
                # than in the address it dialled. This device names itself
                # by the same id it connects as, so something between the
                # two rewrote one of them. Retried like any refusal.
                self._approval_pending = False
                self._set_conn("refused", MISMATCH_TEXT)
                log.error("server refused this device: %s", MISMATCH_TEXT)
            elif payload.get("reason") in pc_engine.REFUSALS:
                self._approval_pending = False
                self._set_conn("refused", str(payload.get("message") or payload.get("reason")))
            self._leds.set_state("error")
            log.error("server error: %s", payload.get("message"))
            # Treat error like a terminal response so the mic thread
            # unblocks and goes back to wake-word listen — without this,
            # the server can emit `error` (e.g. DB unreachable
            # during a turn) and we'd hang forever waiting for a
            # response_end that's never coming. Mirror what response_end
            # does: drain the playback queue, clear playback state, set
            # response_done so `_await_response_with_barge` returns, and
            # park the LED at rest (idle, or music while it plays) rather
            # than leaving it red. The LED
            # transition lets the next wake-word capture flip it back to
            # "listening" cleanly.
            self._reply_open = self._reply_given_up = False
            self.stop_playback.set()
            self._drain_playback_q()
            self.playback_active.clear()
            self._post_playback_state = None
            self._settle_ring()
            self.response_done.set()
        elif t == "upgrade":
            # The server asked this satellite to self-upgrade (Feature 10):
            # mirror its `satellite/` tree, then restart into the new code.
            # Run on a worker thread — it does blocking HTTP + a tarball
            # backup + a service restart and must not stall the event loop.
            log.info("upgrade requested by server")
            if self._held(
                "update",
                f"new room software ({_read_synced_sha() or 'unknown'} → "
                f"{payload.get('expected_sha') or 'latest'})",
                lambda p=dict(payload): self._apply_upgrade(p),
            ):
                return
            threading.Thread(
                target=self._apply_upgrade,
                args=(payload,),
                daemon=True,
                name="self-upgrade",
            ).start()
        elif t == "dropin_start":
            # Enter open-mic mode for a live two-way drop-in (Feature 4).
            # Defensive: a mic-less build has no capture stack — the server
            # gates this on full_duplex/mic already, but refuse loudly rather
            # than enter a mode whose mic thread doesn't exist.
            if not self.cfg.mic_enabled:
                log.warning("ignoring dropin_start: voice input is disabled")
                self._emit_text({"type": "dropin_end"})
                return
            if payload.get("await_ready"):
                # The core holds the call's audio until our dropin_ready:
                # finish the reply that announced the call first.
                self._dropin_start_after_reply(payload)
            else:
                # An older core: it sends the call's audio straight away.
                self._enter_dropin(payload)
        elif t == "dropin_end":
            # Exit open-mic mode; the server sends a music_start after
            # this if the room had music suppressed.
            self._exit_dropin(payload)
        elif t == "chat_start":
            # Enter conversational chat mode (Feature #8): a Letta-backed
            # open-mic conversation. Sets the mic-thread state; the mic thread
            # runs `_chat_loop` on its next outer-loop tick.
            if not self.cfg.mic_enabled:
                log.warning("ignoring chat_start: voice input is disabled")
                self._emit_text({"type": "chat_end"})
                return
            self._enter_chat(payload)
        elif t == "chat_end":
            # Exit conversational chat mode — the server sent this after an exit
            # phrase ("that's all", "stop") and the goodbye TTS. Clears the
            # mic-thread state so the loop drops back to wake-word listening.
            self._exit_chat(payload)
        elif t == "start_wake_recording":
            # Wake-word training (Feature #5): record N positive clips and
            # stream them to the server. Sets the mic-thread state; the
            # mic thread runs `_wake_recording_loop` on its next outer-loop tick.
            if not self.cfg.mic_enabled:
                log.warning(
                    "ignoring start_wake_recording: voice input is disabled"
                )
                return
            self._enter_wake_recording(payload)
        elif t == "stop_wake_recording":
            # Stop recording early. The mic thread's loop checks this Event each
            # frame and exits cleanly without emitting a partial clip.
            self.wake_recording.clear()
        elif t == "set_wake_word":
            # A trained model was pushed to this room — persist the slug,
            # mirror the model, and restart to load it. Run on a worker thread:
            # it does blocking HTTP + a service restart and must not stall the
            # asyncio receiver loop.
            raw_slug = payload.get("slug")
            slug = _safe_wake_slug(raw_slug)
            if raw_slug and slug is None:
                log.warning("set_wake_word: ignoring %r: not a wake-word slug", raw_slug)
                return
            # `words` (1.4.0): the room's whole list, main word first, sent
            # only to a device whose hello gave `wake_words_max`.
            words = wake_words.parse_words(payload.get("words")) or None
            what = (f"the wake words {', '.join(repr(w['slug']) for w in words)} pushed to this room"
                    if words and len(words) > 1 else f"the wake word {slug!r} pushed to this room")
            if self._held(
                "wake_word", what,
                lambda s_=slug, t_=payload.get("threshold"), w_=words:
                    self._apply_wake_switch(s_, t_, words=w_),
            ):
                return
            threading.Thread(
                target=self._apply_wake_switch,
                args=(slug, payload.get("threshold")),
                kwargs={"words": words},
                daemon=True,
                name="set-wake-word",
            ).start()
        elif t == "wake_models_changed":
            # A wake model was (re-)trained or removed — re-mirror the cache so
            # the local copy matches the server. Best-effort; scheduled
            # on the event loop since we're in the async receiver here.
            asyncio.create_task(asyncio.to_thread(self._sync_wake_models))
        elif t == "set_display":
            # Video satellites: drive the panel power or bounce the kiosk
            # browser service, then re-report display_status. Run on a worker
            # thread — wlopm/xset/systemctl are subprocess calls that must
            # not stall the asyncio receiver loop.
            action = str(payload.get("action") or "")
            threading.Thread(
                target=self._apply_set_display,
                args=(action,),
                daemon=True,
                name="set-display",
            ).start()
        elif t == "diag_request":
            # The dashboard runs one read-only probe by NAME
            # (satellite/diagnostics.py): an unknown name is refused there
            # and nothing runs. Off the receiver loop: a probe may wait on
            # a subprocess or a TCP connect.
            # The device's own limit too: a forged or runaway server can't
            # queue probes without end.
            bucket = getattr(self, "_diag_bucket", None)
            if bucket is None:
                bucket = self._diag_bucket = diagnostics.RequestBucket()
            if bucket.take():
                asyncio.create_task(self._answer_diag(payload.get("probe")))
            else:
                log.warning("diagnostics: too many probe requests; dropped one")
        elif t == "set_mic_dsp":
            # An admin picked a mic DSP preset: a NAME from the fixed table
            # in satellite/mic_dsp.py, never parameters. Off the loop:
            # each xvf_host call is a sudo subprocess.
            self._mic_dsp_set(payload.get("preset"))
        elif t == "mic_dsp_mark":
            dsp = getattr(self, "_mic_dsp", None)
            if dsp is not None:
                dsp.mark(payload.get("text"))
        elif t == "get_logs":
            # The dashboard is asking for this satellite's recent log output.
            # Answered on a task, not inline: a multi-MB transfer would
            # otherwise stall the receiver loop — and with it every
            # response_start / music_stop / barge frame — for its duration.
            rid = str(payload.get("request_id") or "")
            try:
                want: int | None = int(payload.get("max_bytes") or 0) or None
            except (TypeError, ValueError):
                want = None
            if rid:
                asyncio.create_task(self._send_logs(rid, want))
            else:
                log.warning("get_logs: no request_id in payload; ignoring")
        elif t == "room":
            # This device's room changed (1.5.0): an admin moved it to
            # another room (it carries on, connected: the core sends that
            # room's wake words, voice and sounds as for any room), or
            # another satellite joined or left its group (`claim`). Only a
            # hello that named `satellite_id` gets this frame.
            before = getattr(self, "_room_place", None)
            place = wake_claim.room_place(payload.get("room"), before)
            if place is not None and (before or {}).get("room_id") != place["room_id"]:
                log.info("room: this device is now in %s",
                         f"the {place['name']}" if place["name"] else "another room")
            self._room_place = place
            claim = wake_claim.room_says_claim(payload.get("room"))
            if claim != self._room_claim:
                log.info("room: wake claims %s", "on" if claim else "off")
            self._room_claim = claim
        elif t == "wake_grant":
            # The answer to a wake_claim (1.5.0). The mic thread is waiting
            # for it; one that comes after the device failed open and says
            # `quiet` ends that capture (the core drops it anyway).
            late = self._claim_book().on_grant(payload)
            if late is not None:
                log.info("wake claim %d answered quiet after failing open: ending its capture", late)
                with self._capture_lock:
                    if self._capture_utt is not None and getattr(self, "_capture_claim", None) == late:
                        self._end_capture.set()
        elif t == "capture_keep":
            # Our quiet stream was picked: go on to this device's own end of
            # speech (`_quiet_listen`).
            if not self._claim_book().on_keep(payload):
                log.debug("ignoring capture_keep for claim %r", payload.get("claim"))
        elif t == "end_capture" and "claim" in payload and "utt" not in payload:
            # A quiet stream not picked (or its turn ended): stop it now.
            if not self._claim_book().on_end_capture(payload):
                log.debug("ignoring end_capture for claim %r", payload.get("claim"))
        elif t == "end_capture":
            # The core has heard a whole command and is answering: stop
            # the capture it names — but only that one. A late end_capture
            # (the capture already ended on its own silence and the next,
            # a follow-up, has started) names an older number and is
            # dropped.
            utt = payload.get("utt")
            with self._capture_lock:
                if utt is not None and utt == self._capture_utt:
                    # The core has this turn from here: a response_end with
                    # no response_start (a turn it drops) is this turn's.
                    self._turn_capturing = False
                    self._end_capture.set()
                    return
            log.debug("ignoring end_capture for utt=%r (capturing %r)", utt, self._capture_utt)
        elif t == "support_open" or t == "support_input" or t == "support_resize":
            # A support session (satellite/support_shell.py): refused unless
            # this device declared it and the server signed it for this
            # satellite and this connection; its own limits hold whatever is
            # asked. Input is only queued here: a worker checks and writes it.
            self._support.handle(payload)
        elif t == "support_close" or t == "support_allow":
            # Hanging up the shell waits for its process group: off the loop.
            threading.Thread(target=self._support.handle, args=(payload,), daemon=True,
                             name="support-close").start()
        elif t == "pong":
            pass
        else:
            log.debug("unknown text frame type=%r", t)

    def _forget_requested_room(self) -> None:
        """The first `ready` (1.5.0): the core accepted this device, so the
        room its enrolment asked to join (`[satellite] requested_room`, the
        payload's `in=`) is sent no more. Cleared in memory at once and in
        config.toml (the same merge + backup as a dashboard set_config). A
        failed write is logged; the next start then sends it once more and
        tries again (harmless: the core reads it only for a device it
        parks)."""
        if not getattr(self.cfg, "requested_room", ""):
            return
        self.cfg.requested_room = ""
        log.info("rooms: approved; the room from the enrolment is no longer asked for")
        threading.Thread(
            target=_merge_into_config,
            args=(CONFIG_PATH, {"satellite.requested_room": ""}, self.cfg, "requested room"),
            daemon=True, name="forget-requested-room",
        ).start()

    def _hello_frame(self) -> dict[str, Any]:
        """The `hello` this device opens every session with."""
        hello: dict[str, Any] = {
            "type": "hello",
            "room_id": self.cfg.room_id,
            # The EFFECTIVE wake word — the sidecar slug a dashboard
            # push installed, else the [wake] config — so the
            # server's per-room view matches what we listen for.
            "wake_word": _effective_wake_word(self.cfg),
            # Every word it listens for (main word first) and how many it
            # can run at once (satellite/wake_words.py): the core never
            # pushes more. An older core ignores both.
            "wake_words": _hello_wake_words(self.cfg),
            "wake_words_max": _wake_words_limit(self.cfg),
            # Version LABEL of the last applied self-upgrade (Feature
            # 10), so the dashboard can show which code this room runs.
            # None until the first upgrade lands. Supersedes the old
            # hard-coded client_version.
            "synced_sha": _read_synced_sha(),
            # Whether this board has on-chip AEC (full duplex), so the
            # server can gate drop-in / open-mic modes per room.
            "supports_full_duplex": self.cfg.device.supports_full_duplex,
            # Per-device pairing token (V002 WS auth). Generated on
            # first boot; the server binds this room to its sha256 on
            # first sight (trust-on-first-use) and refuses a later
            # mismatch. None only if the sidecar couldn't be read/written
            # (degrades to a tokenless older-style hello).
            "pairing_token": _effective_pairing_token(),
            # Never to a server this device has seen prove approvals
            # (SAT-16): that one is asked with the proof, or not at all.
            "approval_code": (
                _legacy_approval_code(self.cfg) if self._legacy_allowed else None
            ),
            # Satellite kind ("voice" | "video") — drives which
            # per-type controls the dashboard offers, and is
            # persisted server-side for offline display.
            "sat_type": self.cfg.sat_type,
            # Whether the voice-input stack is running (false on
            # mic-less builds) — the server refuses wake-recording /
            # drop-in / chat for mic-disabled rooms.
            "mic_enabled": self.cfg.mic_enabled,
            # This client reports its own pauses (`speech_pause` /
            # `speech_resume`) and each capture's last voiced frame
            # whenever the core's `ready` lists the feature, so the
            # core can transcribe at the first pause and know
            # exactly whether that transcript covers everything
            # said. An older core ignores the field.
            "speech_pause": True,
            # This client stops a capture on `end_capture` — the
            # core's early commit. Only a client that says so is
            # ever ended early; [listen] early_commit=false opts
            # this room out.
            "capture_control": self.cfg.early_commit,
            # A response_start ends whatever stop_playback was
            # stopping (see _handle_text_frame), so an announcement
            # after a reconnect or a failed turn plays. The core
            # warns in its journal for a satellite that does not
            # say so: it records such announcements as spoken.
            "announce_after_session_end": True,
            # A dropin_start that comes while a reply is still playing
            # ("Dropping in on the kitchen.") waits for it to finish, and
            # `dropin_ready` says when the call is open here: a core that
            # knows it holds the call's audio until then and marks the
            # dropin_start `await_ready`. An older core ignores the field.
            "dropin_ready": True,
            # It answers `diag_request` (read-only named probes,
            # satellite/diagnostics.py). An older core ignores the field.
            "diagnostics": True,
            # An XVF3800 whose DSP presets can be switched from the
            # dashboard (`set_mic_dsp`). An older core ignores the field.
            "mic_dsp": getattr(self, "_mic_dsp", None) is not None,
            # Support sessions (1.5.0): only a Pi on a prepared card whose
            # account can't use sudo says so. An older core ignores it.
            "support_shell": bool(getattr(self, "_support", None) and self._support.declared),
            # Kids' room listen-in (1.6.0): this device's LEDs really run,
            # so a listen-in's steady light shows. The core tells the
            # kids' room card whether the room has a light (no light is
            # not a refusal). An older core ignores the field.
            "listen_light": bool(getattr(self, "_leds", None) is not None and self._leds.can_show()),
        }
        # The previous life's last-health record, carried until a
        # core acknowledges it with `ready` (an older core ignores
        # the field: it is a new key on an existing message).
        if self._prev_health is not None:
            hello["prev_health"] = self._prev_health
        # A fresh nonce per connection: the core signs it into every
        # support frame, so none can be replayed onto another connection.
        support = getattr(self, "_support", None)
        if support is not None and support.declared:
            hello["support_nonce"] = support.new_connection()
            # The public half of this device's support key: the core pins it
            # when an admin approves this device's pairing (a proof run binds
            # it into the exchange, satellite/house_pairing.py) and checks
            # every support frame this device sends against it.
            hello["support_key"] = support.support_key
        # A spare computer says what it is and what it can do (its board and
        # its `supports` list), so the core never sends it a Pi-only frame.
        # A Pi sends no board. Since 1.5.0 it does send a list: `wake_claim`
        # (one turn per wake word) can only be declared in one, so the Pi
        # names everything a hello without a list was always taken to have
        # (PI_SUPPORTS) and adds it.
        if pc_engine.is_pc(self.cfg):
            hello.update(pc_engine.hello_fields(self.cfg))
        else:
            hello["supports"] = list(PI_SUPPORTS)
        hello["supports"].append(wake_claim.ABILITY)
        # A spare computer has a software Mute: the house is told of it, so
        # nobody's call or listen-in opens it (domovoi/mic_state.py).
        if pc_engine.is_pc(self.cfg):
            hello["supports"].append(pc_engine.MIC_STATE)
        # It plays the room's synced sound from /v1/room-audio (1.5.0): a
        # boolean for a Pi (whose hello has no `supports`), the name in a
        # spare computer's list.
        if self._room_audio_enabled():
            hello["room_audio"] = True
            if isinstance(hello.get("supports"), list):
                hello["supports"].append("room_audio")
        # A stored setting a Pi could not use (it runs on its profile's
        # default instead): the dashboard's row says so from the hello on.
        if getattr(self.cfg, "settings_ignored", ()):
            hello["settings_ignored"] = list(self.cfg.settings_ignored)
        # Rooms (1.5.0): the device names itself, the path's id, as the
        # phones do. A core that knows rooms then moves it with a `room`
        # frame instead of closing it (1001), and re-sends that frame when
        # its room's wake claims change. An older core ignores the key.
        hello["satellite_id"] = self.cfg.room_id
        # The room it was enrolled into (`in=`), until its first `ready`
        # (`_forget_requested_room`): an older core ignores the key. Only a
        # room id the core accepts (satellite/enrolment.py `is_in_room`).
        requested = getattr(self.cfg, "requested_room", "")
        if requested and enrolment.is_in_room(requested):
            hello["requested_room"] = requested
        return hello

    async def _run_session(self) -> None:
        assert self._async_shutdown is not None
        url = self.cfg.domovoi_url.rstrip("/") + f"/v1/stream/{self.cfg.room_id}"
        # Before the socket, not after: this device only talks to the core
        # it belongs to, and "the address we wrote down once" is not proof
        # of that. A refusal here falls through to the caller's reconnect
        # backoff — the same path a server that is merely down takes.
        self._set_conn("connecting")
        if not await asyncio.to_thread(_verify_server_identity, self.cfg):
            failure = _LAST_IDENTITY_FAILURE or "the server could not prove who it is"
            self._set_conn(
                "offline" if failure.startswith("could not reach") else "unpinned", failure
            )
            changed = _LAST_IDENTITY_CHANGED
            if changed:
                await asyncio.to_thread(self._server_changed, changed)
            raise ConnectionError(
                f"{url} did not prove it is this device's Domovoi server"
            )
        log.info("connecting to %s", url)
        # Outer try/finally so `_on_session_ended` runs on EVERY exit
        # path — including when `websockets.connect` itself raises (e.g.,
        # "timed out during opening handshake") before the inner block
        # is reached. An earlier draft only ran the cleanup inside the
        # inner finally, which left the mic thread stuck on
        # response_done if the handshake failed while an utterance was
        # in flight.
        # Read by `run()` after this returns: a session the core closed
        # before `ready` (refused, parked, fail-closed) must not reset the
        # backoff, or the client redials at 1 Hz doing the full connect
        # work each pass (SAT-CRASH D1).
        self._session_ready_seen = False
        self._session_no_ready = False
        self._last_server_error = None
        try:
            async with websockets.connect(url, max_size=2**24) as ws:
                self.ws = ws
                self.send_q = asyncio.Queue()
                self._reconnects += 1
                # A session is up, so the outage is over: re-arm the
                # dropped-capture warning so the first drop of the NEXT
                # outage logs at once instead of waiting out a 30 s window
                # that started during this one.
                self._offline_drops = 0
                self._offline_drop_last_log = 0.0
                hello = self._hello_frame()
                await ws.send(json.dumps(hello))
                # WS is back up. Mark the disconnect window closed and
                # clear the degraded flag — the watcher will re-arm if
                # rate is still bad on its next tick. Also fire one
                # initial wifi_status push so the server's cache
                # has a reading for "how's your wifi?" right away,
                # rather than waiting up to a full poll interval.
                self._ws_disconnected_since = None
                if self._network_degraded.is_set():
                    log.info("WS reconnected; clearing network_degraded flag")
                    self._network_degraded.clear()
                if self.cfg.wifi_enabled:
                    link = self._check_wifi_link()
                    if link is not None:
                        self._emit_wifi_status(link)
                # Report our current hardware output volume so the
                # server's per-room cache seeds correctly and relative
                # "turn it up / down" bumps start from the real level.
                vol = self._read_output_volume()
                if vol is not None:
                    self._emit_volume_status(vol)
                # Report which voice we speak in so the server renders
                # this room's responses + greetings in it.
                self._emit_voice_status()
                # Report current config so the dashboard's per-satellite
                # Settings tab can show + edit real values.
                self._emit_config_status()
                # Video satellites: report the screen/kiosk state so the
                # dashboard's Display block renders real values.
                if self.cfg.sat_type == "video":
                    self._emit_display_status()
                # Pull any updated sound clips (greetings / canned) from the
                # server into the local cache. Best-effort — falls back
                # to cached/bundled clips on any failure. Scoped to our voice
                # so the cache holds this satellite's voice clips.
                await self._sync_sounds()

                sender = asyncio.create_task(self._sender_loop(), name="ws-sender")
                receiver = asyncio.create_task(self._receiver_loop(), name="ws-receiver")
                shutdown_watch = asyncio.create_task(
                    self._async_shutdown.wait(), name="shutdown-watch"
                )
                ready_watch = asyncio.create_task(
                    self._ready_watch(), name="ready-watch"
                )
                reply_watch = asyncio.create_task(
                    self._reply_watch(), name="reply-watch"
                )
                try:
                    done, pending = await asyncio.wait(
                        {sender, receiver, shutdown_watch, ready_watch},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for t in pending:
                        t.cancel()
                finally:
                    reply_watch.cancel()
                    self.ws = None
        finally:
            self._on_session_ended()

    async def _ready_watch(self) -> None:
        """Returns (ending the session) only when the core has not said
        `ready` in time; once it has, waits for the session to end."""
        deadline = float(self._hcfg("ready_deadline_sec", 120.0))
        if deadline > 0:
            await asyncio.sleep(deadline)
            if not self._session_ready_seen:
                self._session_no_ready = True
                log.warning(
                    "the server took the connection but did not finish it in "
                    "%.0fs (no ready): giving up on it and connecting again",
                    deadline,
                )
                return
        await asyncio.get_running_loop().create_future()

    async def _after_no_ready(self) -> None:
        """A session given up for want of `ready`: say so on the ring, and
        after several in a row restart, at most once per budget window (a
        server that stays broken must not restart the unit for ever, nor
        spend the restarts the other self-checks need)."""
        self._no_ready_streak += 1
        self._set_conn("offline", "the server didn't finish connecting")
        await asyncio.to_thread(_setup_status, "no-server")
        if self._no_ready_streak < NO_READY_RESTART_AFTER:
            return
        budget = self._health_budget
        if budget is None or any(
            str(e.get("reason", "")).startswith(NO_READY_EXIT_PREFIX) for e in budget.recent()
        ):
            return
        self._health_exit(
            f"{NO_READY_EXIT_PREFIX} {self._no_ready_streak} times in a row (no ready)"
        )

    def _note_session_accepted(self) -> None:
        """The core accepted a session: remember it, and open the mic.

        `ready` is the only frame the core sends once it has decided this
        device may stream, so it is the approval gate's only opener. It
        also arrives on EVERY reconnect, which is deliberate here: the
        write is a no-op when the marker exists, `_start_voice_input`
        starts the stack at most once, and nothing in `_on_session_ended`
        takes the microphone away again. A satellite that has been
        approved therefore keeps listening through an outage — including
        the genuine network-degraded canned clip, which only exists for
        that case — and only a device that has never been accepted is
        deaf.

        It also owns the LED handoff. Taking the ring back from the setup
        indicator has to happen on this frame — until now the device may
        have been showing a colour written straight to the hardware
        ("awaiting approval" violet, most of all), which the controller
        knows nothing about and would never repaint. But when this is the
        `ready` that OPENS the microphone, the ring must not say idle
        yet: the wake model loads inside the mic thread, ~10-15 s of ONNX
        on a Pi Zero 2 W, and it used to load at boot. Someone clicking
        Approve and watching the ring go idle would say the wake word
        into a device that cannot hear it for another quarter minute.
        So in that one case the resync is handed to the mic thread, which
        does it when the wake loop is genuinely armed. Every other
        `ready` — a reconnect, a mic-less build, a device already
        listening since boot — resyncs right here, exactly as before.
        """
        _remember_approved()
        self._approval_code = None
        self._approval_pending = False
        # Every kind of device: `_conn_state` below is the spare PC's tray
        # state and never moves on a Pi (`_set_conn` returns there), so the
        # session's end reads this instead (`_on_session_ended`).
        self._session_held_ring = True
        self._set_conn("connected")
        self._server_changed_cleared()
        # Before the opener, because this is the frame that says the core
        # accepts this device: if an earlier `awaiting_approval` tore
        # capture down because the refusal could not be recorded, this is
        # what gives it back.
        self._reopen_voice_gate()
        # Hand the ring to the mic thread BEFORE starting it, not after:
        # the thread reaches its repaint as soon as the wake model is
        # loaded, and setting the flag on the way back would be a race the
        # 10-15 s ONNX load only usually wins. Cleared again below when
        # this call was not the one that started the stack — but ONLY when
        # this call is also the one that armed it. A reconnect landing
        # inside the ~10-15 s load (a Wi-Fi hiccup, the core restarting)
        # finds the flag already True with a mic thread waiting on it;
        # clearing it there took the ring to the cached `idle` while the
        # wake word was still a quarter of a minute away AND cancelled the
        # repaint the thread was going to do, which is the exact symptom
        # the deferred handoff exists to prevent.
        armed_here = not self._ring_handoff_pending
        self._ring_handoff_pending = True
        started = self._start_voice_input(fatal=False)
        # The server accepted this device and the microphone is open (or
        # off by config): this run proved its config, which becomes the
        # last good copy now, not at load (security review round 7).
        if self.fatal_error is None:
            _commit_last_good()
        if started:
            log.info(
                "session accepted — microphone open, wake word arming "
                "(the ring stays on the setup colour until it is)"
            )
            return
        if not armed_here:
            return      # a mic thread is still loading; the ring is its job
        self._ring_handoff_pending = False
        if self.fatal_error is None and not self._voice_gate_closed:
            self._repaint_ring()

    def _on_session_ended(self) -> None:
        """Wake any thread waiting on a response that's not coming.

        The mic thread blocks in `_await_response_with_barge` waiting for
        `response_done` to flip — set on `response_end`. If the WS drops
        mid-utterance or mid-response, the server never sends
        `response_end`, so without this signal the mic thread sits
        consuming audio frames without feeding them to the wake-word
        predictor — wake word silently stops working until the process
        restarts. Setting `response_done` here lets the wait return
        "done", the inner loop break, and the outer loop drop back to
        `_wait_for_wake` so the next reconnect resumes normal operation.

        Also drains pending TTS playback (a half-cut response is worse
        than silence) and resets the LED to idle (otherwise it'd stay
        "speaking" or "thinking" indefinitely).

        And it nulls `send_q`, so everything the other threads emit until
        the next session is dropped at the source (see the field's comment
        in `__init__`) rather than piling into a queue nothing drains.
        """
        log.info("session ended; signaling mic thread to drop back to wake-word listen")
        # A capture closed and waiting for its reply, none of which has
        # started (no response_start since the capture opened): the mic
        # thread says sorry as the reply deadline would (TURN-28,
        # `_take_reply_dropped`). Read before the reply counters reset.
        # Kept when already set: a failed reconnect runs this again before
        # the mic thread has read it, and must not clear it.
        self._reply_dropped = bool(getattr(self, "_reply_dropped", False)) or (
            getattr(self, "_reply_wait_since", None) is not None
            # Still waiting: no response_end (or deadline) has released it.
            and not self.response_done.is_set()
            and getattr(self, "_response_starts", 0) == getattr(self, "_turn_mark", 0)
        )
        # Whether a session the core accepted (`ready`) is what ended. Not
        # `_conn_state`: that is the spare PC's tray state, and `_set_conn`
        # does nothing on a Pi, so there it read "connecting" for ever and
        # a Pi whose socket dropped mid-turn kept its yellow "thinking" ring
        # while it listened again (office satellite, 2026-12-02).
        was_connected = bool(getattr(self, "_session_held_ring", False))
        self._session_held_ring = False
        if getattr(self, "_conn_state", None) == "connected":
            self._set_conn("offline", "the session with the core ended")
        # First, so a frame the mic thread emits while the rest of this
        # runs is dropped rather than queued. Idempotent: on a failed
        # reconnect this runs with the queue already gone.
        self.send_q = None
        # The next core may be an older one; it says what it understands
        # in its own `ready`.
        self._core_features = frozenset()
        self._reply_open = self._reply_given_up = self._core_reply_beat = False
        # And whether this room claims its wakes. A claim waiting for its
        # grant fails open now; a quiet stream stops.
        self._room_claim = False
        self._claim_book().abort()
        # Disconnected: every log line from here on also goes to the spool
        # file, for the next core that lists `log_push`.
        LOG_SPOOL_HANDLER.set_mode("offline")
        self.response_done.set()
        self.playback_active.clear()
        self.stop_playback.set()
        self._drain_playback_q()
        # Nothing the old session owed this satellite can arrive on the next
        # one: a turn the reply deadline gave up on will never send its late
        # response_end, so the mark that would swallow it must go, or the
        # next blank capture's bare response_end — its only end — would be
        # ignored. The reply counters restart with the session, both
        # together so "no response_start since the capture opened"
        # (`_turn_mark` == `_response_starts`) still reads true for a turn
        # opened before the first reply of the new session.
        self._abandoned_mark = None
        self._response_starts = 0
        self._turn_mark = 0
        # Best-effort: a wake-clip recording (Feature #5) is server-driven, so
        # a dropped WS means no more frames will be consumed by the server.
        # Clear the state so the mic thread leaves `_wake_recording_loop` and
        # drops back to wake-word listen on reconnect (the dashboard can
        # re-start recording once the room is back).
        if self.wake_recording.is_set():
            self.wake_recording.clear()
            self._wake_rec_params = None
        # A support session ends with its socket and never resumes; the
        # service restarts (satellite/support_shell.py).
        support = getattr(self, "_support", None)
        if support is not None and support.active:
            threading.Thread(target=support.connection_lost, daemon=True,
                             name="support-close").start()
        # A dropped WS ends any open-mic sub-mode. The server re-derives mode on
        # reconnect (a fresh session has no conversational_mode), so a Pi that
        # kept chat_active / dropin_active would be stuck streaming a
        # wake-word-less mic the server now treats as command turns. Drop both
        # so the mic thread falls back to the wake loop on reconnect.
        if self.chat_active.is_set():
            self.chat_active.clear()
        if self.dropin_active.is_set():
            self.dropin_active.clear()
        # A call still waiting for its announcement to finish is gone too.
        self._dropin_pending = None
        # Squash any deferred post-response LED state — we're forcing
        # idle (or music) here, and don't want close_stream to overwrite it back to
        # "listening" once the (now-drained) stream closes.
        self._post_playback_state = None
        # Mark the disconnect for the wifi watcher's degraded-mode
        # decision. Only the *first* disconnect in a streak counts —
        # if _on_session_ended runs again on a subsequent failed
        # reconnect, we want the original timestamp so the elapsed
        # window measures the whole outage, not just the latest leg.
        if self._ws_disconnected_since is None:
            self._ws_disconnected_since = time.monotonic()
        # The room's player plays on through a dropped session (its stream
        # comes from the server's music player, which a core restart leaves
        # running), so the ring goes back to the music look, not idle. On
        # the XVF3800 idle is OFF: a group playing through a core restart
        # came back with a dark ring while the music played (2026-11-28).
        # The reconnect repaints this state (`_leds.resync`) once the
        # no-server indicator lets go of the ring.
        # Only when a session the core accepted ended (it held the ring): a
        # failed attempt (a handshake timeout while the core boots) runs
        # this again, and by then the ring shows the no-server colour,
        # which a repaint here would cover.
        if was_connected:
            try:
                self._leds.set_state("music" if self._music_holds_ring() else "idle")
            except Exception:
                pass

    # A session the core accepted is open (`ready` .. `_on_session_ended`).
    _session_held_ring: bool = False
    # The last session was given up for want of `ready`, and how many in a row.
    _session_no_ready: bool = False
    _no_ready_streak: int = 0
    _house_pairing: Any = None
    _house_status: str | None = None
    _code_said_at: float | None = None
    _legacy_reported: frozenset = frozenset()
    _budget_reported: bool = False
    # SAT-16: the one-server flow is re-decided before EVERY session that
    # would ask the old way, not once per boot.
    _house_mode: str | None = None
    _legacy_allowed: bool = True
    _house_probe_stale: bool = False
    _one_house_said: str | None = None

    async def _start_house_pairing(self) -> None:
        """Decide whether this device asks houses (``_house_pairing_mode``)
        and build the coordinator. A pinned or typed server that PROVED,
        just now, that it cannot prove approvals gets the old way — the
        code in the hello. Anything else that leaves the single-server flow
        in charge (no answer, an answer that did not verify, a server this
        device has seen prove approvals before) gets the session WITHOUT
        the code (``_legacy_allowed`` False): it still connects, so a
        server that moved is found again and an older one hands out its
        own code, but nothing in the hello is worth stripping an advert
        for."""
        mode = _house_pairing_mode(self.cfg)
        self._house_mode = mode
        self._legacy_allowed = True
        self._house_probe_stale = False
        if mode is None:
            return
        anchor = None
        if mode == "one-house":
            status, anchor = await asyncio.to_thread(_probe_one_house, self.cfg)
            if status != "proof":
                self._legacy_allowed = status == "legacy"
                if status != self._one_house_said:
                    if status == "legacy":
                        log.info("the server this device was set up for cannot prove an "
                                 "approval (it signed so): asking it the way older "
                                 "servers are asked")
                    else:
                        log.info("the server this device was set up for did not answer "
                                 "in a way that can be checked: connecting without "
                                 "this device's code, and asking again next time")
                self._one_house_said = status
                return
        try:
            self._house_pairing = _new_house_pairing(self.cfg, mode, anchor,
                                                     hello=self._hello_frame)
        except ValueError as e:
            log.warning("cannot ask for a provable approval: %s", e)
            self._house_pairing = None

    async def _before_legacy_session(self) -> str:
        """SAT-16: before every session of a device that is not approved yet
        and whose ONE server was chosen for it (a typed address, a pinned
        key), ask that server again whether it can prove an approval — not
        once per boot. ``"proof"`` (a coordinator is ready: ask it that
        way) or ``"legacy"``: the session the device always opened, with
        its code in the hello only when the server signed just now that
        it cannot prove an approval (``_legacy_allowed``)."""
        if self._house_mode != "one-house":
            return "legacy"
        if self._house_probe_stale:
            await self._start_house_pairing()
            if self._house_pairing is not None:
                return "proof"
        self._house_probe_stale = True
        return "legacy"

    async def _house_pairing_round(self) -> bool:
        """One round of asking. True once a house has proved this device's
        code and is now this device's server (the caller connects at once)."""
        coord = self._house_pairing
        try:
            rnd = await coord.round()
        except Exception as e:  # noqa: BLE001 — never take the run loop down
            log.warning("asking for approval failed this round: %s", e)
            return False
        if rnd.approved is not None:
            house = rnd.approved
            await asyncio.to_thread(_adopt_approved_house, self.cfg, CONFIG_PATH,
                                    house, coord.token_for(house))
            gone = await coord.withdraw_others(house)
            if coord.asked:
                log.info("withdrew this device's request from %d other server(s)", gone)
            self._house_pairing = None
            self._house_status = None
            return True
        legacy = frozenset(h.url for h in rnd.legacy)
        if legacy and legacy != self._legacy_reported:
            # Only a server that proved an identity bound to its address is
            # named with the "set its address" advice: anything else could
            # be a host answering in its name.
            named = sorted(h.url for h in rnd.legacy if h.identity == "proved")
            if named:
                log.warning(
                    "found Domovoi server(s) at %s that cannot prove an approval (older "
                    "than 1.4.0). This device does not ask them: update that server, "
                    "or set its address in the setup portal to use it as it is",
                    ", ".join(named),
                )
            if len(legacy) > len(named):
                log.warning(
                    "%d other host(s) answer as a Domovoi server without an identity "
                    "for their address; this device does not ask them",
                    len(legacy) - len(named),
                )
        self._legacy_reported = legacy
        if rnd.budget_spent:
            if not self._budget_reported:
                wait = coord.budget.retry_after()
                log.warning(
                    "this device has checked as many typed codes as it may for now "
                    "(%d per %d minutes, %d a day); it keeps its requests alive and "
                    "declines to check another %s — a code typed meanwhile waits",
                    coord.budget.max_attempts, int(coord.budget.window_sec // 60),
                    coord.budget.daily_max,
                    "until it restarts with a working budget file" if wait == float("inf")
                    else f"for {int(wait)} s",
                )
            self._budget_reported = True
        else:
            self._budget_reported = False
        for url, result in rnd.visits.items():
            if result.kind == "mismatch":
                log.warning("a code typed on the dashboard of %s is not this "
                            "device's code — still waiting", url)
        status = "parked" if rnd.parked else "none"
        if status == "parked":
            if self._house_status != "parked":
                await asyncio.to_thread(_setup_status, "awaiting-approval")
                log.info("waiting for approval on %d server(s): %s", len(rnd.parked),
                         ", ".join(f"{h.url} ({h.name})" for h in rnd.parked))
            now = time.monotonic()
            if self._code_said_at is None or now - self._code_said_at >= _SAY_CODE_EVERY_SEC:
                self._code_said_at = now
                await asyncio.to_thread(_setup_status, "say-code", coord.code)
        elif self._house_status != "none" and not rnd.budget_spent:
            await asyncio.to_thread(_setup_status, "no-server")
            log.warning("no Domovoi server that can prove an approval answered "
                        "on this network; looking again")
        self._house_status = status
        return False

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._async_shutdown = asyncio.Event()

        # Self-upgrade rollback (Feature 10): as early as practical, check for a
        # pending upgrade and arm the watchdog so a wedged new build rolls back
        # before we even open the mic / connect.
        self._arm_upgrade_watchdog()

        log.info("device profile: %s (%s)", self.cfg.device.name, self.cfg.device.description)
        if self.cfg.tts_playback_gain != 1.0:
            log.info("TTS playback gain: %.2fx (hard-clipped)", self.cfg.tts_playback_gain)
        # The XVF3800's on-chip AEC needs the playback signal as its echo
        # reference, which only happens if TTS plays back THROUGH the array
        # (its own speaker jack). If output_device is left at the system
        # default it'll likely route elsewhere (HDMI / Pi audio) and AEC has
        # nothing to cancel — barge-in then false-triggers on speaker echo.
        if self.cfg.device.playback_sample_rate is not None and self.cfg.output_device is None:
            log.warning(
                "device profile %r expects playback through the array for "
                "on-chip AEC, but [audio] output_device is unset (system "
                "default). Pin output_device to the XVF3800 (see "
                "--list-devices / PROVISIONING) or barge-in may misfire on "
                "speaker echo.",
                self.cfg.device.name,
            )
        # The same failure by the OTHER door. TTS rides PortAudio
        # ([audio] output_device); music, the wake greeting or chime and the
        # canned clips ride ALSA directly ([music] alsa_device). Pinning only
        # the first leaves all of those leaving through a device the array
        # never sees — so its AEC has no reference for them, and the wake
        # word has to be heard over music the chip could have cancelled.
        # getattr, not attribute access: an upgrade syncs client.py and
        # devices.py as separate files, so a sync interrupted between them
        # would boot new client code against an old profile lacking this
        # field — and a crash here is a wedged satellite. Same defensive
        # read `provisioning_mode._music_alsa_device` uses.
        want_music_dev = getattr(
            self.cfg.device, "provisioned_music_alsa_device", ""
        )
        if want_music_dev and self.cfg.music_alsa_device != want_music_dev:
            log.warning(
                "device profile %r plays music and local clips through the "
                "array for on-chip AEC, but [music] alsa_device is %r, not "
                "%r. Through another device the chip cannot cancel the "
                "music, and the wake word has to be heard over it. Set "
                "[music] alsa_device (PROVISIONING §F); get the card name "
                "from `arecord -L`.",
                self.cfg.device.name, self.cfg.music_alsa_device, want_music_dev,
            )

        self._leds.start()
        # The local control channel (a spare computer's tray and CLI). A
        # Windows engine that can't claim it asks to exit (78): it leaves
        # here, before the microphone opens.
        await self._start_control()
        if self.shutdown_event.is_set():
            return
        # Voice-off seam: a mic-less build ([mic] enabled=false, the video
        # kiosk default) skips capture AND the mic thread — the wake model
        # only ever loads inside _mic_thread_run, so this also skips the
        # openWakeWord/ONNX load entirely. TTS playback, announce, music,
        # volume, config, and upgrade all live on other threads and keep
        # working unchanged.
        #
        # Approval seam: a device no one has ever approved gets no capture
        # stream and no mic thread either — `_start_voice_input` explains
        # why. It is not dark while it waits: every connection attempt
        # announces its approval code through the setup helper, which is
        # the feedback channel, and the ring holds the awaiting-approval
        # colour. The mic opens on the `ready` frame that accepts it.
        if not self.cfg.mic_enabled:
            log.info(
                "voice input disabled ([mic] enabled=false) — wake word/VAD/"
                "capture not started; TTS, announce, and music remain active"
            )
        elif _was_ever_approved():
            self._start_voice_input_at_boot()
        else:
            log.info(
                "microphone held shut until this satellite is approved on "
                "the dashboard — no core has ever accepted a session from "
                "it (%s says so, and none of the receipts a core-accepted "
                "session leaves behind is on disk), so answering a wake "
                "word would be a promise it cannot keep. The approval code "
                "is announced on each attempt; the wake word starts the "
                "moment a session is accepted.",
                APPROVED_MARKER,
            )
        self._playback_thread = threading.Thread(
            target=self._playback_thread_run, daemon=True, name="playback"
        )
        self._playback_thread.start()
        # Video satellites: watch the kiosk browser service and report
        # liveness flips so the dashboard can flag a dead kiosk.
        if self.cfg.sat_type == "video":
            self._kiosk_thread = threading.Thread(
                target=self._kiosk_watcher_thread_run, daemon=True,
                name="kiosk-watcher",
            )
            self._kiosk_thread.start()
        # WiFi self-heal watcher — polls rx bitrate + reassociates when
        # the link wedges. Daemon so a misbehaving iw/wpa_cli can't
        # block process shutdown. See `_wifi_watcher_thread_run`.
        if self.cfg.wifi_enabled:
            self._wifi_thread = threading.Thread(
                target=self._wifi_watcher_thread_run, daemon=True, name="wifi-watcher"
            )
            self._wifi_thread.start()
        # What root did to the network settings at this boot (or that it
        # has not yet, after an upgrade): into the log now, so it reaches
        # the core with the spool. Re-checked on every health/watcher tick,
        # because the boot-time step can finish after this process starts.
        try:
            self._check_net_settings()
        except Exception as e:  # noqa: BLE001
            log.debug("network settings record: %s", e)

        # Health telemetry, the last-breath record and the self-checks
        # (satellite/health.py). The previous life's record is read first,
        # so every hello until a `ready` carries it; then the monitor
        # thread. Disconnected until a session is up, so the spool is on.
        LOG_SPOOL_HANDLER.set_mode("offline")
        if self._hcfg("enabled", False):
            self._last_health = health.LastHealth(LAST_HEALTH_PATH)
            self._health_sampler = health.Sampler(
                battery_reader=health.read_battery_here if sys.platform == "win32" else None,
            )
            try:
                self._prev_health = self._last_health.take_previous()
            except Exception as e:  # noqa: BLE001
                log.warning("health: could not read the previous life's record: %s", e)
            if self._prev_health is not None:
                diag = self._prev_health.get("offline_diag")
                log.warning(
                    "the previous life of this satellite left a health record: "
                    "exit=%r, %d offline diagnosis entries; it goes to the core "
                    "with the next hello",
                    self._prev_health.get("last_exit_reason"),
                    len(diag) if isinstance(diag, list) else 0,
                )
            # "No server for N minutes" counts from here until the first
            # accepted session: a unit that boots into a dead network has
            # no session to lose, and its outage still counts.
            self._health_process_started = time.monotonic()
            # Two observations in a row before any check acts, and at most
            # three self-restarts an hour (one of them a reboot) across
            # process lives: a check that fires wrongly can never loop the
            # unit. The budget's state rides in last-health.json.
            self._health_persistence = health.Persistence(2)
            self._health_budget = health.RestartBudget(SELF_RESTARTS_PATH)
            self._last_health.restart_budget = self._health_budget.summary()
            self._health_thread = threading.Thread(
                target=self._health_monitor_thread_run, daemon=True, name="health-monitor"
            )
            self._health_thread.start()

        try:
            # Not approved yet, and no server chosen (or one that can prove
            # an approval): ask the houses first (satellite/house_pairing.py)
            # and only open a session once one has proved this device's code.
            await self._start_house_pairing()
            backoff = 1.0
            # Consecutive CONNECTION failures. A session that ends normally -
            # including one the core rejects, which has its own colour - means
            # the server was reachable, so it resets this.
            unreachable = 0
            while not self.shutdown_event.is_set():
                if self._house_pairing is not None:
                    if await self._house_pairing_round():
                        continue        # approved: connect to it now
                    try:
                        await asyncio.wait_for(self._async_shutdown.wait(),
                                               timeout=_HOUSE_ASK_EVERY_SEC)
                        break
                    except asyncio.TimeoutError:
                        continue
                    except asyncio.CancelledError:
                        break
                if await self._before_legacy_session() == "proof":
                    continue            # it proves approvals now: ask it that way
                try:
                    await self._run_session()
                    unreachable = 0
                    if self._session_ready_seen:
                        backoff = 1.0
                        self._no_ready_streak = 0
                    else:
                        # The core took the socket and closed it before
                        # `ready` — refused, parked, or the fail-closed
                        # path. Redialling at once would do the whole
                        # connect (identity, handshake, iw, amixer, the
                        # clip hashes, the setup colour) about once a
                        # second for as long as it lasts.
                        log.warning(
                            "the session ended before the core accepted it "
                            "(no ready); backing off %.0fs rather than "
                            "redialling at once", backoff,
                        )
                        await asyncio.to_thread(self._note_session_ended_before_ready)
                        if self._session_no_ready:
                            await self._after_no_ready()
                except (OSError, websockets.WebSocketException) as e:
                    log.warning("connection lost: %s", e)
                    if getattr(self, "_conn_state", None) not in ("unpinned",):
                        self._set_conn("offline", str(e))
                    unreachable += 1
                    # One offline_diag entry per failed connect, on a
                    # worker: the sidecar write must not stall the loop.
                    await asyncio.to_thread(self._note_connect_failure, e)
                    # Exactly at the threshold, not past it: the ring holds
                    # the colour on its own, and every call here is a sudo +
                    # process spawn this board cannot spare during an outage.
                    if unreachable == _UNREACHABLE_AFTER and self._server_changed_fp:
                        # Not "no server": a different one, already shown
                        # (teal) and said by _server_changed.
                        pass
                    elif unreachable == _UNREACHABLE_AFTER:
                        log.error(
                            "cannot reach %s after %d attempts - showing it on "
                            "the ring, which is the only surface left when the "
                            "network is the thing that is broken",
                            self.cfg.domovoi_url, unreachable,
                        )
                        _setup_status("no-server")
                    # Still dark: the core may have moved (a new DHCP lease).
                    # Look for it again — by name first — at most every
                    # _RELOCATE_EVERY_SEC, and never while its machine
                    # refuses at the old address (that is the core down,
                    # not moved).
                    if unreachable >= _RELOCATE_AFTER:
                        now = time.monotonic()
                        if (
                            self._last_relocate_at is None
                            or now - self._last_relocate_at >= _RELOCATE_EVERY_SEC
                        ):
                            self._last_relocate_at = now
                            await asyncio.to_thread(self._relocate_server)
                if self.shutdown_event.is_set():
                    break
                log.info("reconnecting in %.1fs", backoff)
                try:
                    # Wait either for the backoff to elapse or for shutdown
                    # to be requested — whichever comes first.
                    await asyncio.wait_for(self._async_shutdown.wait(), timeout=backoff)
                    break  # shutdown fired during the backoff wait
                except asyncio.TimeoutError:
                    pass  # backoff elapsed, retry the connection
                except asyncio.CancelledError:
                    break
                backoff = min(backoff * 2, _BACKOFF_MAX_SEC)
        finally:
            self.shutdown_event.set()
            self._stop_music()
            self._stop_ack()
            self._stop_mic()
            if self._mic_thread is not None:
                self._mic_thread.join(timeout=2.0)
            if self._playback_thread is not None:
                self._playback_thread.join(timeout=2.0)
            if self._wifi_thread is not None:
                self._wifi_thread.join(timeout=2.0)
            if self._kiosk_thread is not None:
                self._kiosk_thread.join(timeout=2.0)
            if self._health_thread is not None:
                self._health_thread.join(timeout=2.0)
            # The last breath: why this process is ending, for the next
            # hello. A self-check wrote its own reason already; a requested
            # shutdown says so (the core logs that one quietly).
            if self._last_health is not None:
                self._last_health.last_exit_reason = (
                    self.fatal_error
                    or self._last_health.last_exit_reason
                    or "shutdown: requested"
                )
                self._health_write()
            self._leds.stop()
            await self._stop_control()


# ─── CLI ──────────────────────────────────────────────────────────────────

#: What a Pi's hello lists in `supports` (1.5.0): everything the core has
#: always assumed for a hello without the key (domovoi/satellite_abilities.py,
#: ASSUMED_WITHOUT_SUPPORTS), so declaring `wake_claim` takes nothing away.
#: The behaviours negotiated by their own boolean keys (speech_pause,
#: capture_control, full_duplex, dropin_ready, room_audio, diagnostics,
#: mic_dsp) stay booleans. satellite/tests/test_wake_claim.py holds the two
#: lists together.
PI_SUPPORTS: tuple[str, ...] = (
    "restart", "code_sync", "plugin_payloads", "config", "wifi", "mic_gain",
    "leds", "display", "logs", "wake_clips", "wake_models", "sounds", "voice",
    "time_sync", "chat_mode", "announce_after_session_end", "turn_progress",
)

#: Frame levels the wake loop hands a wake's claim and capture: the floor
#: window and the wake phrase itself (satellite/adaptive_gate.py).
_PRE_WAKE_FRAMES = (
    adaptive_gate.GateSettings().floor_window_frames + adaptive_gate.GateSettings().wake_skip_frames
)


def _ensure_config(path: Path) -> bool:
    """If config doesn't exist, write the example next to it. Returns True if the
    config exists (was already there or freshly written; in the latter case we
    still want the user to edit before running)."""
    if path.exists():
        return True
    example = Path(__file__).resolve().parent / "config.toml.example"
    path.parent.mkdir(parents=True, exist_ok=True)
    if example.exists():
        shutil.copy(example, path)
        print(f"Wrote example config to {path}. Edit it (room_id, domovoi_url) then re-run.", file=sys.stderr)
    else:
        print(f"No config at {path} and no template found at {example}.", file=sys.stderr)
    return False


def _list_devices() -> None:
    print(sd.query_devices())


# Connection attempts before the ring admits it cannot reach the server.
# With the 1/2/4s backoff this is ~7 seconds - long enough that a blip during
# a normal reconnect never shows, short enough that someone standing in front
# of a dead satellite is not left guessing.
_UNREACHABLE_AFTER = 3
# The lossy-link allowance (`_wifi_watcher_thread_run`): the core silent
# (timeouts) this long while the gateway answers earns one Wi-Fi recovery,
# at most this often.
LOSSY_LINK_AFTER_SEC = 600.0
LOSSY_LINK_EVERY_SEC = 3600.0
# Consecutive failed connects before the client looks for its server again
# (satellite/discovery.py `locate`), and how often it may while they last.
_RELOCATE_AFTER = 5
_RELOCATE_EVERY_SEC = 600.0
# The reconnect backoff doubles up to this. It also applies to a session
# the core closed before `ready` (refused, parked), which used to reset
# the backoff to 1 s and redial at about 1 Hz for as long as it lasted.
_BACKOFF_MAX_SEC = 60.0
# Every-house approval (satellite/house_pairing.py): how often each house
# is asked again while the device waits.
_HOUSE_ASK_EVERY_SEC = 10.0


def _mb(kb: Any) -> str | None:
    """Kilobytes to a whole-MB string for the health log line."""
    if isinstance(kb, (int, float)):
        return f"{kb / 1024.0:.0f}"
    return None



class CaptureRateCorrector:
    """Detect a mic stream running N× realtime and resample it back down.

    Found on hardware, on both of the Pi Zero 2 Ws we own: the client's
    capture callback fired ~259 times a second where 33 were negotiated -
    the array delivering ~7.8× the audio it should. The mechanism is USB:
    an audio device clocks its ADC off the host's start-of-frame rate,
    which is 1 kHz at full speed and 8 kHz at high speed. Firmware that
    assumes the former, enumerated at the latter, believes a millisecond
    has passed every 125 µs and genuinely samples 8× fast. The result is
    real audio at ~128 kHz - pitch-shifted, not stuttering - which no wake
    model matches at any threshold, and a queue that overflows because
    the consumer is being handed eight seconds of audio per second.

    Every driver-side fix was tried and none held across a restart:
    ``dtoverlay=dwc2,dr_mode=host`` worked on one board and not the next,
    and ``dwc_otg.speed=1`` is a parameter of the driver that is NOT loaded.
    The one thing that is true regardless of driver, batch, or how the
    device happened to enumerate this boot is the callback rate itself -
    so measure that, and correct for what it says.

    Usage: feed every mono int16 block the callback produces; enqueue every
    frame this returns. For the first ``MEASURE_SEC`` it passes blocks
    straight through while it counts. After that it either keeps passing
    through (rate nominal) or resamples from ``sample_rate × ratio`` down
    to ``sample_rate`` and re-frames the output to ``frame_samples``.
    """

    # Ignore the first second entirely. Seen on hardware: the steady state
    # was 259 callbacks/s but the first two seconds measured 205 - buffers
    # filling, the LED controller spawning xvf_host, the socket connecting -
    # which rounded to 6x and resampled from the wrong rate.
    WARMUP_SEC = 1.0
    MEASURE_SEC = 2.0
    # Below this the stream is "nominal with jitter"; above it something is
    # wrong with the clock. 1.5 sits well clear of both.
    CORRECT_ABOVE = 1.5
    MAX_RATIO = 16

    def __init__(
        self,
        sample_rate: int,
        frame_samples: int,
        *,
        now=time.monotonic,
    ) -> None:
        self._sample_rate = sample_rate
        self._frame_bytes = frame_samples * 2      # int16 mono
        self._expected_rate = sample_rate / frame_samples
        self._now = now
        self._t0: float | None = None
        self._measure_t0: float | None = None
        self._count = 0
        self.measured = False
        self.ratio = 1.0
        self.resampler: StreamingResampler | None = None
        self._pending = b""

    def feed(self, mono_int16: bytes) -> list[bytes]:
        if not self.measured:
            now = self._now()
            if self._t0 is None:
                self._t0 = now
            since_start = now - self._t0
            if since_start < self.WARMUP_SEC:
                return [mono_int16]
            if self._measure_t0 is None:
                self._measure_t0 = now
            self._count += 1
            elapsed = now - self._measure_t0
            if elapsed >= self.MEASURE_SEC:
                self._decide(self._count / elapsed)
            # Pass through while measuring: two seconds of possibly-wrong
            # audio at startup is harmless, and the mic thread's boot-time
            # calibration wants frames flowing.
            return [mono_int16]
        if self.resampler is None:
            return [mono_int16]
        self._pending += self.resampler.process(mono_int16)
        out: list[bytes] = []
        while len(self._pending) >= self._frame_bytes:
            out.append(self._pending[: self._frame_bytes])
            self._pending = self._pending[self._frame_bytes :]
        return out

    def _decide(self, rate: float) -> None:
        self.measured = True
        ratio = rate / self._expected_rate
        self.ratio = ratio
        if ratio < self.CORRECT_ABOVE:
            log.info(
                "mic delivery nominal: %.1f callbacks/s (%.2fx expected)",
                rate, ratio,
            )
            return
        # Snap to a power of two. The mechanism is the USB start-of-frame
        # rate - 1 kHz at full speed, 8 kHz at high speed - so the ratios
        # that can physically occur are powers of two, and a measurement
        # of 6.2 or 7.8 both mean 8. Rounding to the nearest integer
        # instead gave 6, and audio five semitones sharp.
        import math

        k = 2 ** int(round(math.log2(ratio)))
        k = max(2, min(self.MAX_RATIO, k))
        src = self._sample_rate * k
        self.resampler = StreamingResampler(src, self._sample_rate)
        log.error(
            "mic delivers %.0f callbacks/s - %.1fx the negotiated rate: the "
            "USB link enumerated at HIGH speed, and at that rate this array's "
            "output is not audio (measured: ~13 distinct values per block, "
            "held in runs of eight). Resampling to %d Hz as %d Hz so the "
            "queue stops overflowing, but the wake word WILL NOT work. Fix "
            "the link: dwc_otg.speed=1 must be on the kernel cmdline, the "
            "array must be behind an OTG adapter, and config.txt must NOT "
            "carry dtoverlay=dwc2 - that overlay replaces the driver the "
            "pin belongs to.",
            rate, ratio, self._sample_rate, src,
        )
        # The ring is the surface a customer will actually see. Solid red:
        # this unit is deaf until its USB link is fixed.
        _setup_status("startup-failed")
        problem_ring.add(PROBLEMS_PATH, "startup_failed")



def _describe_capture_block(raw_stereo_int16: bytes, channels: int, select: int | None) -> str:
    """One line describing the STRUCTURE of a raw capture block, for the
    log. Exists because the corrector assumed an 8x-fast USB clock means
    the array genuinely samples at 128 kHz - but the XMOS DSP runs off its
    own crystal at a fixed rate, so a USB endpoint pulled 8x faster than
    the DSP produces samples must be REPEATING something. Which thing
    decides whether a polyphase resample recovers speech or mush:

      * each sample held for 8 slots  -> mean run length ~8, autocorr at
        lag 1 ~1.0, resampling averages 8 identical samples: fine
      * each 16-sample packet sent 8x -> run length ~1, but autocorr at
        lag 16 ~1.0: resampling averages a stutter, and nothing matches

    Also reports the per-channel level, because the ASR beam being on the
    OTHER channel at this rate would look exactly like silence.
    """
    try:
        import numpy as np

        a = np.frombuffer(raw_stereo_int16, dtype=np.int16)
        if channels > 1:
            a = a[: len(a) - len(a) % channels].reshape(-1, channels)
            levels = []
            for ch in range(channels):
                x = a[:, ch].astype(np.float64)
                rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
                levels.append(f"ch{ch}={20 * np.log10(max(rms, 1.0) / 32768):.0f}dBFS")
            mono = a[:, select if select is not None else 0].astype(np.float64)
        else:
            x = a.astype(np.float64)
            rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
            levels = [f"ch0={20 * np.log10(max(rms, 1.0) / 32768):.0f}dBFS"]
            mono = x
        if len(mono) < 64:
            return "block too short"
        # Runs of identical consecutive samples.
        changes = np.count_nonzero(np.diff(mono))
        run_len = len(mono) / max(changes + 1, 1)
        # Normalised autocorrelation at the lags that distinguish the cases.
        m = mono - mono.mean()
        denom = float(np.dot(m, m)) or 1.0
        def ac(lag: int) -> float:
            return float(np.dot(m[:-lag], m[lag:]) / denom) if lag < len(m) else 0.0
        return (
            f"{' '.join(levels)} | selected ch{select} | run_len={run_len:.1f} "
            f"| autocorr lag1={ac(1):.2f} lag8={ac(8):.2f} lag16={ac(16):.2f} "
            f"lag32={ac(32):.2f} | distinct={len(np.unique(mono))}"
        )
    except Exception as e:  # noqa: BLE001 - diagnostics never break capture
        return f"(could not describe: {e})"

def _log_capture_environment(input_device: object) -> None:
    """Say, once at startup, what the USB audio path actually looks like.

    Exists because of a night spent unable to tell two Zero 2 Ws apart:
    one delivered 33 mic callbacks a second and the other 259 - the array
    running ~8x too fast - and nothing in the log said which USB driver was
    loaded, whether the cmdline pin was even present, or what the array had
    enumerated as. Every one of those is readable from /proc and /sys, and
    a satellite can be reached only through its log. Best-effort; INFO.
    """
    try:
        cmdline = Path("/proc/cmdline").read_text(encoding="utf-8", errors="replace")
        usb_tokens = [t for t in cmdline.split() if "dwc" in t or "otg" in t]
        log.info("usb: cmdline tokens %s", usb_tokens or "(none - no dwc_otg.speed pin)")
    except OSError:
        pass
    try:
        drivers = sorted(
            d.name for d in Path("/sys/bus/usb/drivers").iterdir()
            if d.name.startswith(("dwc", "xhci", "ehci", "ohci"))
        )
        loaded = sorted(
            d.name for d in Path("/sys/bus/platform/drivers").iterdir()
            if d.name.startswith("dwc")
        )
        log.info("usb: host drivers %s; platform dwc drivers %s", drivers, loaded)
    except OSError:
        pass
    try:
        # The enumerated USB SPEED is the fact that matters most. The Zero
        # 2 W's controller mis-clocks isochronous audio at high speed (480)
        # and not at full speed (12), and two arrays from different batches
        # - UAC1 vs UAC2 firmware - can enumerate differently on the same
        # Pi. bcdDevice tells the batches apart.
        for dev in sorted(Path("/sys/bus/usb/devices").iterdir()):
            try:
                product = (dev / "product").read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if not any(k in product.lower() for k in ("xvf", "respeaker", "xmos", "array")):
                continue
            def _r(name: str) -> str:
                try:
                    return (dev / name).read_text(encoding="utf-8").strip()  # noqa: B023 - called inside the iteration, never kept
                except OSError:
                    return "?"
            log.info(
                "usb device %s: %r speed=%s Mbit/s usb=%s bcdDevice=%s "
                "vid:pid=%s:%s serial=%s",
                dev.name, product, _r("speed"), _r("version"), _r("bcdDevice"),
                _r("idVendor"), _r("idProduct"), _r("serial"),
            )
    except OSError:
        pass
    try:
        for card in sorted(Path("/proc/asound").glob("card*")):
            stream = card / "stream0"
            if not stream.is_file():
                continue
            head = stream.read_text(encoding="utf-8", errors="replace").splitlines()
            # The capture altsetting is what matters; keep it short.
            keep = [ln.strip() for ln in head if any(
                k in ln for k in ("Capture", "Rates", "Format", "Channels", "Interface", "Altset")
            )][:12]
            log.info("usb audio %s: %s", card.name, " | ".join(keep) or "(no stream info)")
    except OSError:
        pass
    try:
        # The ALSA card IDs. The setup announcements and music play through
        # `plughw:CARD=<id>`, and the id was taken from a doc that said
        # "usually Array" - this is what it actually is on this unit.
        cards = Path("/proc/asound/cards").read_text(encoding="utf-8", errors="replace")
        ids = [ln.strip() for ln in cards.splitlines() if ln.strip() and ln.strip()[0].isdigit()]
        log.info("alsa cards: %s", " | ".join(ids) or "(none)")
    except OSError:
        pass
    try:
        # Bridge the setup indicator's own log into this one. It records
        # which clip was played on which device, or why it was not - and it
        # is the only record of the announcements, on a device reachable
        # only through THIS log. A customer reporting "it never spoke" has
        # to be answerable from here.
        slog = Path.home() / ".domovoi" / "setup-status.log"
        if slog.is_file():
            tail = slog.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
            log.info("setup-status.log (last %d lines):", len(tail))
            for ln in tail:
                log.info("  %s", ln)
        else:
            log.info("setup-status.log: not present (no announcement was ever attempted)")
    except OSError:
        pass
    try:
        info = sd.query_devices(input_device, "input")
        log.info(
            "portaudio input: %r (hostapi %s, default %s Hz, %s in ch)",
            info.get("name"), info.get("hostapi"),
            info.get("default_samplerate"), info.get("max_input_channels"),
        )
    except Exception as e:  # noqa: BLE001 - diagnostics must never fail startup
        log.info("portaudio input: could not query %r: %s", input_device, e)

# Installed by stage 1 of a prepared card, root-owned, with a sudoers line
# for exactly this path. See satellite/scripts/domovoi-sync-time.
SYNC_TIME_HELPER = "/usr/local/sbin/domovoi-sync-time"


def _sync_time_with_server(server_url: str) -> str | None:
    """Take the clock and the time zone from the server, via the root
    helper. Blocking - call it from a worker thread. Entirely best-effort:
    a hand-built unit has neither the helper nor the sudoers line and must
    connect exactly as it always has. Returns the helper's one-line verdict
    (which is also logged), or None when it did not run."""
    if sys.platform == "win32" or not os.access(SYNC_TIME_HELPER, os.X_OK):
        return None
    try:
        r = subprocess.run(
            ["sudo", "-n", SYNC_TIME_HELPER, server_url],
            capture_output=True, text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("time sync with the server did not run: %s", e)
        return None
    lines = (r.stdout or "").strip().splitlines()
    verdict = lines[-1] if lines else ""
    if r.returncode == 0:
        log.info("time sync: %s", verdict or "ok")
    elif r.returncode == 1:
        # The server answered the WebSocket a moment ago, so this is rare
        # and transient; the next connect tries again.
        log.info("time sync skipped: %s", verdict or "server unreachable")
    else:
        # rc 2: sudo refused (no sudoers line - a hand-built unit that
        # gained the helper by hand) or the helper could not apply.
        log.warning(
            "time sync failed (rc=%d): %s", r.returncode,
            verdict or (r.stderr or "").strip() or "no detail",
        )
    return verdict or None


#: Set by the running satellite (its LED controller); see :func:`_setup_status`.
_paint_no_server = None


def _setup_status(state: str, *args: str) -> None:
    """Drive the setup indicator (LED ring + spoken line).

    The same helper stage 1 and stage 2 call, so the states stay in one
    place. Entirely best-effort — a satellite with no ring must not fail
    because of it, and on a hand-built unit the helper simply isn't there.

    ``no-server`` is drawn on the XVF3800 by the satellite itself; the
    installed helper (root's, written when the card was set up) is used only
    where that can't be done.
    """
    if state == "no-server" and _paint_no_server is not None:
        try:
            if _paint_no_server():
                return
        except Exception as e:  # noqa: BLE001 - fall back to the helper
            log.debug("setup status %r: %s", state, e)
    helper = "/usr/local/sbin/domovoi-status"
    if sys.platform == "win32":
        # No root helper on Windows, and that POSIX path would name a file
        # at the root of the system drive, where any account may create
        # one: never run it (and never hand it the approval code).
        return
    try:
        if not os.access(helper, os.X_OK):
            return
        subprocess.run([helper, state, *args], timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("setup status %r failed: %s", state, e)


def _effective_approval_code() -> str | None:
    """The setup code this device should present until it is approved.
    Absent on USB-adopted units, which are preseeded and never pend."""
    try:
        code = APPROVAL_CODE_SIDECAR.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return code or None


def _remember_approval_code(offered: object) -> str | None:
    """The code to say, given what the server just sent.

    The server's code wins: it is the one on the pending request, and so
    the one the operator will be asked to type. A device that never ran
    the setup portal has no code of its own at all. Persisting it keeps
    the device saying the same code across a reboot, and costs nothing if
    the config dir is read-only — the code still gets said this time."""
    code = offered.strip() if isinstance(offered, str) else ""
    if not code:
        return _effective_approval_code()
    if code != _effective_approval_code():
        try:
            APPROVAL_CODE_SIDECAR.parent.mkdir(parents=True, exist_ok=True)
            APPROVAL_CODE_SIDECAR.write_text(code + "\n", encoding="utf-8")
            APPROVAL_CODE_SIDECAR.chmod(0o600)
        except OSError as e:
            log.debug("could not persist the approval code: %s", e)
    return code


def _read_approval_record() -> str | None:
    """The core's last verdict about this device — one of four answers.

    ``_APPROVAL_YES``      the first line is exactly ``approved``
    ``_APPROVAL_NO``       the first line is exactly ``not-approved``
    ``_APPROVAL_DAMAGED``  there is a file and it says neither
    ``None``               there is no file

    Absent means UNDECIDED, not "no". Every satellite already installed in
    a house restarts into this code having never run the line that writes
    this file, so "absent = not approved" would make three working rooms
    deaf at once; :func:`_approval_decision` settles that case from the
    receipts an older build left behind.

    DAMAGED is the change, and it is a fail-CLOSED one. This used to read
    "anything that is not ``not-approved`` is approved", for compatibility
    with the first build of this gate (995c3cf), which wrote a sentence
    instead of a verdict — a build that ``git merge-base --is-ancestor
    995c3cf main`` says has never been on main, so no device in the field
    can be carrying such a file. The rule cost something real: the write
    truncates before it writes, and a Pi loses power mid-write far more
    often than a server does — which happens exactly when someone
    power-cycles a satellite that "isn't doing anything yet". A torn
    ``not-approv`` therefore read as APPROVED and opened the microphone on
    a device no core had ever accepted, which is F-V013 itself coming back
    through the gate's own memory. A damaged record is now worth what it
    is: no evidence. The device falls through to the receipts, which can
    only ever speak for a unit that was previously in service.
    """
    try:
        text = APPROVED_MARKER.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        # A record we cannot read is not a record that says yes.
        log.warning(
            "the approval record %s exists but cannot be read (%s) — "
            "treating it as no evidence rather than as an acceptance",
            APPROVED_MARKER, e,
        )
        return _APPROVAL_DAMAGED
    stripped = text.strip()
    first = stripped.splitlines()[0].strip() if stripped else ""
    if first == _APPROVAL_YES:
        return _APPROVAL_YES
    if first == _APPROVAL_NO:
        return _APPROVAL_NO
    log.warning(
        "the approval record %s begins %r, which is neither %r nor %r — "
        "treating it as no evidence rather than as an acceptance",
        APPROVED_MARKER, first[:32], _APPROVAL_YES, _APPROVAL_NO,
    )
    return _APPROVAL_DAMAGED


def _prior_acceptance_evidence() -> str | None:
    """Proof, left by code OLDER than this gate, that a core once accepted
    this device — or None. Returns the reason, for the log.

    This is the upgrade bridge, and it is why an in-service satellite does
    not come up deaf the first time it boots into the approval gate. The
    only way that satellite got this code is a self-upgrade (Feature 10),
    and the only way it got the `upgrade` frame is a session the core
    accepted: :meth:`domovoi.streaming.StreamSession._validate_pairing`
    refuses an unpaired room BEFORE the socket carries anything at all, so
    a parked device is never sent a frame it can act on. Each file below
    is written only by code reacting to such a frame, so each one is a
    receipt.

    What is deliberately NOT evidence: a config.toml, a pairing token, a
    recorded server fingerprint or a populated sound cache. A device gets
    all four while it is parked — `_sync_sounds` even runs before `ready`
    is handled — so trusting any of them would hand the microphone back to
    exactly the device F-V013 is about.
    """
    for path, why in (
        (UPGRADE_PENDING_MARKER,
         "an upgrade its core commanded is still waiting to be confirmed"),
        (SYNCED_SHA_SIDECAR,
         "a self-upgrade its core commanded has been applied here"),
        (SYNCED_MANIFEST_SIDECAR,
         "a self-upgrade its core commanded has been applied here"),
        (WAKE_SIDECAR,
         "its dashboard pushed a wake word to this device"),
        (WAKE_THRESHOLD_SIDECAR,
         "its dashboard pushed a wake threshold to this device"),
        (VOICE_SIDECAR,
         "its dashboard pushed a voice to this device"),
    ):
        try:
            if path.is_file():
                return why
        except OSError:
            continue
    return None


def _approval_decision() -> tuple[bool, str]:
    """May the microphone open at BOOT, and why — written out as a table.

    Answered from disk rather than from the session about to be opened,
    because a satellite whose server is unreachable never gets an answer
    from the core at all, and an already-approved one has to keep working
    through exactly that: the network-degraded canned clip is reached
    THROUGH the wake word, so a deaf device cannot even say it is offline.

    | record on disk        | receipts | microphone at boot          |
    |-----------------------|----------|-----------------------------|
    | `approved`            | —        | opens                       |
    | `not-approved`, and   | —        | stays shut (the core said   |
    |   re-recording it     |          | so, and it could have been  |
    |   lands               |          | corrected since)            |
    | `not-approved`, and   | yes      | opens — previously in       |
    |   re-recording it     |          | service, and nothing could  |
    |   FAILS               |          | ever have corrected the no  |
    | `not-approved`, and   | no       | stays shut                  |
    |   re-recording it     |          |                             |
    |   FAILS               |          |                             |
    | damaged (torn,        | yes      | opens, and the record is    |
    |   corrupt, unreadable)|          | repaired                    |
    | damaged               | no       | stays shut — fail CLOSED    |
    | absent (never         | yes      | opens, and the record is    |
    |   decided)            |          | written, once               |
    | absent                | no       | stays shut                  |

    A receipt is a file only a core-ACCEPTED session can have produced
    (:func:`_prior_acceptance_evidence`), so the fail-open half can never
    speak for a device nobody has approved. Returns (open, reason).
    """
    record = _read_approval_record()

    if record == _APPROVAL_YES:
        return True, "its approval record says a core has accepted it"

    if record == _APPROVAL_NO:
        # Is that NO a verdict, or whichever word happened to land before
        # the disk broke? The only honest way to ask is to write the same
        # verdict again and see whether it lands: same sibling name, same
        # bytes, same rename over the same target as the `approved` that
        # would have corrected it. This used to be a zero-byte
        # `approved.probe` created and deleted — a different filename and a
        # different payload from the write it was predicting, which answers
        # YES on a card that is out of data blocks but has inodes free
        # (`printf '' > x` lands, 250 bytes does not) and on anything that
        # blocks only the rename, such as a directory sitting where the
        # record should be. A predictor that does not predict is worse than
        # none: it makes the wrong answer look considered, and the answer
        # decides whether a room stays deaf.
        if _forget_approved():
            return False, (
                "its approval record says no core has accepted it — a "
                "fresh unit, or one whose pairing an admin has reset"
            )
        # The one case where a decided NO is not a decision.
        log.error(
            "the approval record %s says %r and this device cannot rewrite "
            "it, so an acceptance could never have "
            "replaced it. Falling back to the receipts a core-accepted "
            "session leaves behind rather than obeying a word nothing "
            "could have corrected — a satellite pinned at 'not approved' "
            "with no way back is worse than one the core re-parks.",
            APPROVED_MARKER, _APPROVAL_NO,
        )

    # Absent, damaged, or an uncorrectable no: there is no usable verdict.
    # Only a receipt can speak now, and a receipt can only ever say yes.
    evidence = _prior_acceptance_evidence()
    if evidence is None:
        if record is None:
            return False, (
                "no core has ever accepted a session from it, and none of "
                "the receipts a core-accepted session leaves behind is on "
                "disk"
            )
        return False, (
            "its approval record carries no verdict this device can act "
            "on, and none of the receipts a core-accepted session leaves "
            "behind is on disk, so the gate stays shut"
        )
    if _write_approval_record(_APPROVAL_YES):
        return True, f"{evidence} — now recorded, so this is settled once"
    return True, (
        f"{evidence} (it could not be recorded, so this is re-derived at "
        f"every boot)"
    )


def _was_ever_approved() -> bool:
    """Has a core ever accepted a session from this device?

    The question the microphone is gated on at BOOT. The reasoning is in
    :func:`_approval_decision`; this logs the answer, because "why is this
    room deaf" is the question someone will be asking when they read it.
    """
    opened, why = _approval_decision()
    log.info(
        "approval gate: the microphone %s at boot — %s",
        "may open" if opened else "stays shut", why,
    )
    return opened


def _write_approval_record(verdict: str) -> bool:
    """Record the core's verdict, atomically. Returns whether it landed.

    Atomic for two separate reasons, each of which has already cost
    something:

    * ``write_text`` TRUNCATES and then writes. A Pi that loses power in
      that window leaves a first line that is a PREFIX of a verdict, and
      that window is exactly when someone power-cycles a satellite that
      "isn't doing anything yet". Writing a sibling and renaming means the
      record is the old word or the new one, never half of either.
    * A rename needs permission on the DIRECTORY, not on the target file.
      Provisioning writes this record as root and hands it over with a
      best-effort chown; when that chown fails the client can read the file
      and not write it, and ``write_text`` would raise PermissionError for
      the rest of the device's life — pinning a working satellite at
      ``not-approved`` where even the receipts bridge could not reach it.
      ``os.replace`` steps over that.

    A failure is NOT quietly converted into some other verdict. This used
    to unlink the record when it could not write ``not-approved``, which
    left the device UNDECIDED — and the receipts bridge in this same file
    then re-approved it on the next boot, undoing the refusal the write was
    trying to record. Nothing is unlinked now: the caller is told, and the
    two callers do something about it where it matters.
    """
    tmp = APPROVED_MARKER.with_name(APPROVED_MARKER.name + ".tmp")
    try:
        APPROVED_MARKER.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(
            f"{verdict}\n"
            "# Written by satellite/client.py. `approved` lets the "
            "microphone open at boot; `not-approved` keeps it shut until a "
            "core accepts a session. Delete the file to make this device "
            "decide again from scratch.\n",
            encoding="utf-8",
        )
        os.replace(tmp, APPROVED_MARKER)
        return True
    except OSError as e:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        if verdict == _APPROVAL_NO:
            # The one write in this file whose failure WEAKENS the gate,
            # so it is the one that is loudest.
            log.error(
                "could not write %r to the approval record (%s): %s. The "
                "record on disk is unchanged, so a refusal cannot be made "
                "to survive a restart here and a refusal already there is "
                "not a word this device could ever have corrected.",
                _APPROVAL_NO, APPROVED_MARKER, e,
            )
        else:
            log.warning(
                "could not record that the core accepted this device "
                "(%s): %s. The microphone is open for this boot; at the "
                "next one the gate falls back to the receipts an accepted "
                "session leaves behind.",
                APPROVED_MARKER, e,
            )
        return False


def _remember_approved() -> bool:
    """Record that a session was accepted. True when the record says so."""
    if _read_approval_record() == _APPROVAL_YES:
        return True
    return _write_approval_record(_APPROVAL_YES)


def _forget_approved() -> bool:
    """The core says this device is waiting for approval, so it is not
    approved — whatever a record from an earlier life says. Returns
    whether the refusal is now on disk AND will be obeyed at the next
    boot, which is a stronger claim than "the file says the right word"
    and is the one the caller acts on.

    The write is attempted EVERY time, including when the record already
    reads `not-approved`. It used to short-circuit there — "the refusal is
    already recorded, nothing to do" — and that sentence is true about the
    file and false about the outcome, because :func:`_approval_decision`
    overrides a NO that this device could never have corrected. So on the
    one shape the teardown exists for (record `not-approved`, config dir
    refusing writes, a receipt on disk) the caller was told the refusal had
    landed, took the "a restart settles it" branch, and the restart settled
    nothing: every boot re-derived the same YES from the same receipt and
    the room listened through every session its core refused, for ever.
    Writing unconditionally makes the return value mean what the caller
    reads it as. It costs one ~250-byte create-and-rename per
    `awaiting_approval` frame — at most one per reconnect, so at most one
    per 30 s of backoff on a parked device, against the three journald
    lines the same retry already writes.

    Written as an explicit `not-approved` rather than deleted, because
    deleting it would leave the device UNDECIDED and the upgrade bridge in
    :func:`_prior_acceptance_evidence` would cheerfully re-approve it from
    a synced-sha sidecar its old core left behind. The negative is what
    makes an admin's "reset pairing" reach the microphone on the next
    boot, and makes it stay reached. There is no deletion fallback for the
    same reason: a refusal that cannot be written must not silently become
    the one state the receipts are allowed to override.

    A mic already open in THIS process is left alone WHEN the refusal
    landed: tearing capture down underneath a running wake loop is its own
    hazard, the device cannot transmit anyway (the core closed the
    socket), and the restart settles it. When the refusal did NOT land the
    caller stops capture instead — see
    :meth:`Satellite._close_voice_gate` — because there is no restart that
    would settle it. See docs/SECURITY_PRIVACY.md."""
    return _write_approval_record(_APPROVAL_NO)


# Set once per process when an unpinned device meets a core that has no
# identity at all — see _verify_server_identity.
_SERVER_HAS_NO_IDENTITY = False
# Why the last identity check refused (for a spare computer's status), or
# None after one that passed.
_LAST_IDENTITY_FAILURE: str | None = None
# The fingerprint of a DIFFERENT server that proved itself at this room's
# own address in the last check (server_identity.DifferentServer), or None.
# Only ever used to tell the room; never to trust anything.
_LAST_IDENTITY_CHANGED: str | None = None


class _SkipPayloads(Exception):
    """Internal: the upgrade applies no plugin payloads on this device."""


def _pinned_fingerprint(cfg: "Config") -> tuple[str | None, str]:
    """The server fingerprint this device holds its core to, and where it
    came from. Empty on a device that predates server identities and has
    never met a core that carries one."""
    from satellite import server_identity

    return server_identity.pinned_fingerprint(getattr(cfg, "server_fingerprint", ""))


def _upgrade_is_pinned(cfg: "Config") -> bool:
    """Whether a self-upgrade may run: the device holds a server fingerprint
    (root-owned image pin, config.toml, or the one recorded on first
    contact), so the code and payload lists must come signed by it."""
    return bool(_pinned_fingerprint(cfg)[0])


def _verify_server_identity(cfg: "Config", *, opener=None) -> bool:
    """Make the server prove it is ours before we talk to it.

    Called before every connect, not only the first: an address written
    down months ago can be answered by something else today (DHCP moves,
    a device swapped onto the same IP, a host that just decides to listen
    on 6370). The proof is a signature over a nonce made up in this call.

    Verify if KNOWN: with no fingerprint pinned this records the first
    identity it meets and returns True, so a device prepared before
    identities keeps connecting exactly as it did. From then on the
    recorded fingerprint is the pin, and a different one is refused."""
    global _SERVER_HAS_NO_IDENTITY, _LAST_IDENTITY_FAILURE, _LAST_IDENTITY_CHANGED
    from satellite import server_identity, sound_sync

    _LAST_IDENTITY_FAILURE = None
    _LAST_IDENTITY_CHANGED = None

    expected, source = _pinned_fingerprint(cfg)
    if not expected and _SERVER_HAS_NO_IDENTITY:
        # Asked once, this boot, and the core had none. It will not grow
        # one between reconnects, and a round trip in front of every
        # connect attempt is exactly what an outage does not need.
        return True
    http_base = sound_sync.http_base_from_ws(cfg.domovoi_url)
    try:
        actual = server_identity.verify_server(
            http_base, expected_fingerprint=expected, opener=opener
        )
    except server_identity.IdentityUnavailable as e:
        if expected:
            log.error(
                "refusing to connect to %s: %s (pinned from %s)",
                http_base, e, source,
            )
            _LAST_IDENTITY_FAILURE = str(e)
            return False
        # An older core. Refusing here would strand every device in the
        # field the moment this code lands.
        log.info("server identity not available at %s (%s)", http_base, e)
        _SERVER_HAS_NO_IDENTITY = True
        return True
    except server_identity.DifferentServer as e:
        # A complete, valid proof, over our nonce and this very address,
        # for another key. Refused exactly like any other mismatch, nothing
        # recorded and nothing re-pinned; the only difference is that the
        # room can say so.
        log.error(
            "refusing to connect to %s: the server there is a different Domovoi "
            "(%s; this room was set up for %s, pinned from %s). Set this room up "
            "again for the new server; it will not trust it on its own",
            http_base, e.fingerprint, expected, source,
        )
        _LAST_IDENTITY_FAILURE = (
            f"the server changed: {http_base} is a different Domovoi ({e.fingerprint}). "
            "Set this room up again for it"
        )
        _LAST_IDENTITY_CHANGED = e.fingerprint
        return False
    except server_identity.IdentityError as e:
        if expected:
            log.error(
                "refusing to connect to %s: %s (pinned from %s)",
                http_base, e, source,
            )
            _LAST_IDENTITY_FAILURE = str(e)
            return False
        # Unreachable, or an answer we could not make sense of. Nothing to
        # compare against either way, so this is the server's problem to
        # have and the WS attempt below will report it properly.
        log.info("could not check the server identity at %s (%s)", http_base, e)
        return True
    if not expected:
        server_identity.record_fingerprint(actual)
    return True


def _promote_pending_server(config_path: Path) -> None:
    """Write a discovered address into config.toml — but only now.

    "Now" is the moment the server sent ``ready``, which means this device
    is paired: a human approved it on the dashboard. Until then the
    address lives in a sidecar and is used for exactly one thing, asking
    that dashboard for approval. An address nobody has agreed to is not
    configuration, and writing it into config.toml is what used to make a
    wrong answer permanent."""
    from satellite import config_writer, server_identity

    pending, fingerprint = server_identity.read_pending_server()
    if not pending:
        return
    changes: dict[str, object] = {"satellite.domovoi_url": pending}
    if fingerprint:
        changes["satellite.server_fingerprint"] = fingerprint
    try:
        original = config_path.read_text(encoding="utf-8")
        config_path.write_text(
            config_writer.apply_changes(original, changes),
            encoding="utf-8", newline="\n",
        )
    except OSError as e:
        # Usable this boot either way; the sidecar survives for the next.
        log.warning("approved, but could not save %s: %s", pending, e)
        return
    server_identity.clear_pending_server()
    log.info("approved on the dashboard — saved the server address %s", pending)


def _locate_server(cfg: "Config") -> "tuple[Any, bool, str | None]":
    """Run the server search in its order (satellite/discovery.py
    `locate`: the core's name, the last-known address, the subnet sweep)
    for this device. Returns ``(found, is_auto, last_known)``; ``found`` is
    None when nothing proved to be this device's server — or when there is
    nothing to prove it against (no pinned fingerprint and an address
    someone typed: that address is used as it always was)."""
    from satellite import discovery, server_identity

    configured = (cfg.domovoi_url or "").strip()
    is_auto = not configured or configured.lower() == discovery.AUTO
    expected, _source = _pinned_fingerprint(cfg)
    if not is_auto and not expected:
        return None, is_auto, configured
    pending, _pending_fp = server_identity.read_pending_server()
    last_known = pending if is_auto else configured
    # A spare computer may ask for less than the Pi's full order
    # ([pc] server_search): no /24 sweep ("names", windows_pc's default),
    # or only its enrolled address ("address").
    search = pc_engine.server_search(cfg)
    found = discovery.locate(
        names=() if search == "address" else discovery.server_names(),
        scan=search == "sweep",
        last_known=last_known,
        expected_fingerprint=expected,
        # A refusal at the last-known address: its machine is there and not
        # listening (the core restarting). Sweeping a /24 for ~20 s finds
        # nothing then; the names are still asked.
        refused=lambda host, port: health.probe_service(host, port, timeout=2.0) == "refused",
    )
    return found, is_auto, last_known


def _names_a_pc_profile(config_path: Path) -> bool:
    """Whether the config file names a spare-computer profile, even when it
    does not load (a TOML error included)."""
    try:
        text = Path(config_path).read_text(encoding="utf-8")
    except OSError:
        return False
    try:
        profile = str(tomllib.loads(text).get("device", {}).get("profile", ""))
        return profile in engine_platform.PC_PROFILES
    except (ValueError, AttributeError):
        return any(re.search(rf"(?m)^\s*profile\s*=\s*[\"']{re.escape(name)}[\"']", text)
                   for name in engine_platform.PC_PROFILES)


# ─── a Pi's config that doesn't load (security review round 7) ───────────
#
# A Pi has no keyboard and no SSH, so a config.toml it can't load, or one
# holding a value it can't use, must not stop it at every start: one
# unsigned set_config frame with an unknown log level did exactly that
# (R7-SATROOT-2), and a file written before the frame checks existed is
# still on disk. The client keeps a copy of the last config a run proved
# (config.toml.good, beside it; written at the first `ready` with the
# microphone open, see _commit_last_good). When a dashboard setting is broken
# (refused or ignored by the loader), ONLY that setting is replaced, by the
# copy's value or else its default; every other setting stays as
# config.toml has it, so a later dashboard change is never undone, and the
# repaired config becomes the new copy. The copy is used whole only when
# that doesn't load. config.toml itself is left as it is: the log says
# what was replaced, and a dashboard save of the broken setting writes a
# good value over it.

def _last_good_path(config_path: Path) -> Path:
    return Path(config_path).with_name(Path(config_path).name + ".good")


def _read_toml(path: Path) -> dict[str, Any] | None:
    try:
        doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _settings_present(doc: dict[str, Any]) -> list[str]:
    return sorted(k for k in remote_config.SETTABLE
                  if isinstance(doc.get(k.partition(".")[0]), dict)
                  and k.partition(".")[2] in doc[k.partition(".")[0]])


_MISSING = object()


def _value_of(doc: dict[str, Any] | None, dotted: str) -> Any:
    section, _, key = dotted.partition(".")
    sec = doc.get(section) if isinstance(doc, dict) else None
    return sec.get(key, _MISSING) if isinstance(sec, dict) else _MISSING


def _setting_ok(doc: dict[str, Any], dotted: str) -> bool:
    """Whether the setting ``dotted`` of ``doc`` loads on its own, on this
    board's profile, and is used as it is: one the loader refuses (an
    unknown ack mode) or ignores (a mixer card it can't use, an unknown
    log level) is a broken setting."""
    section, _, key = dotted.partition(".")
    device = doc.get("device") if isinstance(doc.get("device"), dict) else {}
    alone: dict[str, Any] = {"device": dict(device)}
    alone.setdefault(section, {})[key] = _value_of(doc, dotted)
    try:
        return not Config.from_toml(alone).settings_ignored
    except Exception:  # noqa: BLE001 - any refusal makes it a broken setting
        return False


def _broken_settings(doc: dict[str, Any]) -> list[str]:
    """The dashboard settings in ``doc`` that are broken on their own."""
    return [k for k in _settings_present(doc) if not _setting_ok(doc, k)]


def _replacements(good: dict[str, Any] | None, keys: list[str]) -> dict[str, Any]:
    """For each broken setting, the last good copy's value when it has a
    usable one, else ``_MISSING`` (the default)."""
    out: dict[str, Any] = {}
    for key in keys:
        value = _value_of(good, key)
        usable = (value is not _MISSING and isinstance(value, (bool, int, float, str))
                  and _setting_ok(good, key))
        out[key] = value if usable else _MISSING
    return out


def _with_replacements(doc: dict[str, Any], repl: dict[str, Any]) -> dict[str, Any]:
    """``doc`` with each setting in ``repl`` set to its value, or removed
    (its default) for ``_MISSING``. Every other setting is kept as it is."""
    out = {name: dict(sec) if isinstance(sec, dict) else sec for name, sec in doc.items()}
    for dotted, value in repl.items():
        section, _, key = dotted.partition(".")
        sec = out.get(section)
        if not isinstance(sec, dict):
            continue
        if value is _MISSING:
            sec.pop(key, None)
        else:
            sec[key] = value
    return out


_SECTION_LINE = re.compile(r"^\s*\[([^\]]+)\]\s*\Z")


def _text_with_replacements(text: str, repl: dict[str, Any]) -> str:
    """``text`` (a config.toml) with the same replacements as
    :func:`_with_replacements`, comments and every other line kept: a value
    is rewritten in place (config_writer), a default is the key's line
    left out."""
    from satellite import config_writer

    values = {k: v for k, v in repl.items() if v is not _MISSING}
    if values:
        text = config_writer.apply_changes(text, values)
    drop = {tuple(k.partition(".")[::2]) for k, v in repl.items() if v is _MISSING}
    if not drop:
        return text
    kept: list[str] = []
    section = None
    for line in text.split("\n"):
        m = _SECTION_LINE.match(line)
        if m:
            section = m.group(1).strip()
        elif section is not None and any(
                s == section and re.match(rf"\s*{re.escape(k)}\s*=", line) for s, k in drop):
            continue
        kept.append(line)
    return "\n".join(kept)


def _repaired(doc: dict[str, Any], good: dict[str, Any] | None,
              broken: list[str]) -> "tuple[Config, dict[str, Any]] | None":
    """``doc`` with only its broken settings replaced (from the last good
    copy, else their defaults), loaded; every other setting stays as
    config.toml has it. ``(config, replacements)``, or None when it doesn't
    load."""
    repl = _replacements(good, broken)
    try:
        cfg = Config.from_toml(_with_replacements(doc, repl))
    except Exception:  # noqa: BLE001 - not repairable this way
        return None
    return cfg, repl


def _describe_repair(repl: dict[str, Any]) -> str:
    return ", ".join(f"{k} ({'the default' if v is _MISSING else 'the last good value'})"
                     for k, v in sorted(repl.items()))


#: What a whole last good copy never brings back: which server this room
#: talks to and which room it is. config.toml's own values stand.
_IDENTITY_KEYS = ("satellite.domovoi_url", "satellite.server_fingerprint",
                  "satellite.room_id", "satellite.room_name")


def _survive_bad_config(config_path: Path,
                        error: Exception) -> "tuple[Config, dict[str, Any] | None]":
    """The config a Pi runs on when ``config_path`` doesn't load: first
    only its broken settings replaced (from the last good copy, else their
    defaults), every other setting as the file has it; failing that, the
    last good copy whole, but with config.toml's server and room. Returns
    ``(config, replacements)``; the replacements are None for the whole
    copy (the file stays broken, so it never becomes the copy). Raises
    ``error`` when nothing loads."""
    doc = _read_toml(config_path)
    good = _read_toml(_last_good_path(config_path))
    if doc is not None:
        broken = _broken_settings(doc)
        fixed = _repaired(doc, good, broken) if broken else None
        if fixed is not None:
            log.error("config: %s doesn't load (%s); running on it with %s, and leaving the "
                      "file as it is", config_path, error, _describe_repair(fixed[1]))
            return fixed
    if good is not None:
        candidates = []
        if doc is not None:
            keep = {k: _value_of(doc, k) for k in _IDENTITY_KEYS}
            candidates.append(_with_replacements(good, keep))
        candidates.append(good)
        for candidate in candidates:
            try:
                cfg = Config.from_toml(candidate)
            except Exception:  # noqa: BLE001 - try the next; nothing left raises below
                continue
            log.error("config: %s doesn't load (%s); running on the last good config, and "
                      "leaving the file as it is", config_path, error)
            return cfg, None
    raise error


def _prefer_last_good(config_path: Path,
                      cfg: "Config") -> "tuple[Config, dict[str, Any]]":
    """A Pi config that loaded. A setting ignored (a value it can't use):
    only the broken settings are replaced, from the last good copy, else
    their defaults; every other setting, a dashboard change since the copy
    included, stays as config.toml has it. Returns ``(config,
    replacements)``."""
    if not cfg.settings_ignored:
        return cfg, {}
    doc = _read_toml(config_path)
    if doc is None:
        return cfg, {}
    broken = _broken_settings(doc)
    if not broken:
        return cfg, {}
    fixed = _repaired(doc, _read_toml(_last_good_path(config_path)), broken)
    if fixed is None:
        return cfg, {}
    log.error("config: %s holds settings this room can't use (%s); running with %s",
              config_path, "; ".join(cfg.settings_ignored), _describe_repair(fixed[1]))
    return fixed


# ─── when a config becomes the last good copy ─────────────────────────────
#
# Not at load: a config can load cleanly and still keep the room off the
# network, a microphone that doesn't exist above all (the stream fails to
# open at every boot, before the client connects, so no frame can undo it;
# security review round 7). The copy is written once this process has had
# its first `ready` from the server with the microphone open: a run that
# proved itself. What it holds is config.toml as the client ran it, with
# the replacements made at load and at the microphone's fallback.

_LAST_GOOD_ARMED: dict[str, Any] = {}


def _arm_last_good(config_path: Path, repl: dict[str, Any] | None) -> None:
    """What :func:`_commit_last_good` writes once the run proves itself:
    ``config_path`` with ``repl`` applied. None: nothing (the file is
    broken and the run is on the whole last good copy)."""
    _LAST_GOOD_ARMED.clear()
    if repl is not None:
        _LAST_GOOD_ARMED.update(path=Path(config_path), repl=dict(repl))


def _add_to_last_good(repl: dict[str, Any]) -> None:
    """Replacements made after load (the microphone's fallback)."""
    if _LAST_GOOD_ARMED:
        _LAST_GOOD_ARMED["repl"].update(repl)


def _commit_last_good() -> bool:
    """Write the armed copy, once, when it loads with nothing ignored. True
    when it was written (or already the same)."""
    if not _LAST_GOOD_ARMED:
        return False
    path, repl = _LAST_GOOD_ARMED["path"], _LAST_GOOD_ARMED["repl"]
    _LAST_GOOD_ARMED.clear()
    try:
        text = _text_with_replacements(path.read_text(encoding="utf-8"), repl)
        if Config.from_toml(tomllib.loads(text)).settings_ignored:
            return False
    except Exception as e:  # noqa: BLE001 - the copy is best-effort
        log.debug("not keeping the config as the last good one: %s", e)
        return False
    return _save_last_good(path, text.encode("utf-8"))


def _mic_fallbacks(config_path: Path) -> "list[tuple[str, dict[str, Any], Config]]":
    """What to open the microphone with when config.toml's settings for it
    fail at boot: the last good copy's ``audio.input_device`` and
    ``mic.enabled``, then their defaults. ``(what, replacements, config)``
    for each that loads and differs from the file."""
    doc = _read_toml(config_path)
    if doc is None:
        return []
    good = _read_toml(_last_good_path(config_path))
    keys = ["audio.input_device", "mic.enabled"]
    out: list[tuple[str, dict[str, Any], Config]] = []
    tries = []
    if good is not None:
        tries.append(("the last good config's microphone", _replacements(good, keys)))
    tries.append(("the default microphone", {k: _MISSING for k in keys}))
    for what, repl in tries:
        if all(_value_of(doc, k) == v for k, v in repl.items()):
            continue        # what already failed
        try:
            cfg = Config.from_toml(_with_replacements(doc, repl))
        except Exception:  # noqa: BLE001 - not this one
            continue
        out.append((what, repl, cfg))
    return out


def _save_last_good(config_path: Path, data: bytes | None = None) -> bool:
    """Keep ``data`` (default: the file at ``config_path``) as the last good
    copy beside it, when they differ. Best-effort: the room runs either
    way. True when the copy holds it."""
    path = Path(config_path)
    good = _last_good_path(path)
    try:
        if data is None:
            data = path.read_bytes()
        try:
            if good.read_bytes() == data:
                return True
        except OSError:
            pass
        tmp = good.with_name(good.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, good)
    except OSError as e:
        log.debug("could not keep the last good config: %s", e)
        return False
    return True


def _adopt_located(cfg: "Config", config_path: Path, found: Any, is_auto: bool) -> None:
    """Use what :func:`_locate_server` found, and persist it: config.toml for
    a device that already has a real address there (it was approved, or
    told one, and the new address proved to be the SAME server: same
    pinned key), the pending sidecar before approval — exactly where the
    address it replaces lived."""
    from satellite import config_writer, server_identity

    previous = (cfg.domovoi_url or "").strip()
    if found.url != previous and pc_engine.is_pc(cfg) and not pc_engine.home_network_url(found.url):
        # A spare computer's server moves only within the home network,
        # like the enrolment code that named it: the pin proves who
        # answers, this keeps where its microphone may stream.
        log.warning("not moving to %s (found by %s): not on the home network", found.url, found.via)
        return
    cfg.domovoi_url = found.url
    if found.url == previous:
        return
    log.info(
        "the Domovoi server is at %s (found by %s: %s)%s",
        found.url, found.via, found.detail,
        f"; it was {previous}" if previous and previous.lower() != "auto" else "",
    )
    expected, _source = _pinned_fingerprint(cfg)
    if is_auto:
        server_identity.write_pending_server(found.url, expected)
        return
    tmp = config_path.with_name(config_path.name + ".tmp")
    try:
        original = config_path.read_text(encoding="utf-8")
        # Atomic: a power cut mid-write must not leave a satellite with half
        # a config.toml and no way back to its server.
        tmp.write_text(
            config_writer.apply_changes(original, {"satellite.domovoi_url": found.url}),
            encoding="utf-8", newline="\n",
        )
        os.replace(tmp, config_path)
    except OSError as e:
        log.warning("could not save the server address %s: %s", found.url, e)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return
    # The kiosk browser on a video satellite read the dashboard address from
    # config.toml when it launched; it follows the move only if relaunched.
    if getattr(cfg, "sat_type", "voice") == "video":
        if kiosk.restart_kiosk():
            log.info("kiosk restarted to follow the server to %s", found.url)
        else:
            log.warning("could not restart the kiosk for the new server address; "
                        "it shows the old one until it is restarted")


# ─── asking every house (1.4.0, satellite/house_pairing.py) ───────────────

# What the device remembers of the challenges it answered (its budget).
APPROVAL_BUDGET_PATH = CONFIG_DIR / "approval-proof-budget.json"
# How often the code is said again while the device waits (the single-server
# flow says it on every retry, which backs off to a minute).
_SAY_CODE_EVERY_SEC = 60.0


def _house_pairing_mode(cfg: "Config") -> str | None:
    """How a device that is not approved yet looks for approval:

    * ``"every-house"`` — no server address (``auto``) and no server key
      from the card or config.toml: ask EVERY Domovoi server it finds,
      and join the one that proves this device's code;
    * ``"one-house"`` — an address typed in the portal, or a pinned key:
      that one server only; the proof is used when the server offers it,
      the old way otherwise (the person or the card already chose it);
    * None — approved already, a spare computer (pinned by its enrolment
      code, its own flow), or no pairing token to derive from: the
      single-server flow, exactly as before."""
    from satellite import discovery

    if pc_engine.is_pc(cfg):
        return None
    try:
        opened, _why = _approval_decision()
    except Exception:  # noqa: BLE001 — undecidable: the flow that always ran
        return None
    if opened:
        return None
    configured = (cfg.domovoi_url or "").strip()
    is_auto = not configured or configured.lower() == discovery.AUTO
    _expected, source = _pinned_fingerprint(cfg)
    # A fingerprint "recorded" on first contact is not a choice anyone
    # made: it is exactly the first-server-wins this replaces.
    if is_auto and source in ("none", "recorded"):
        return "every-house"
    return "one-house"


def _proof_code() -> str:
    """The six-digit code this device proves approvals with: the setup
    portal's, or — on a device that has none, or an older four-digit one —
    a fresh one, kept in the same sidecar and said the same way."""
    from satellite import pairing_proof

    code = _effective_approval_code()
    if pairing_proof.valid_code(code):
        return code
    fresh = f"{secrets.randbelow(10 ** pairing_proof.CODE_DIGITS):0{pairing_proof.CODE_DIGITS}d}"
    return _remember_approval_code(fresh) or fresh


# The servers this device has seen SIGN that they prove approvals (by
# fingerprint). One of them is never asked the old way again, whatever a
# later answer says — an answer can be changed on the way (SAT-16).
APPROVAL_PROOF_SERVERS_PATH = CONFIG_DIR / "approval-proof-servers.json"


def _proof_servers() -> set[str]:
    try:
        doc = json.loads(APPROVAL_PROOF_SERVERS_PATH.read_text(encoding="utf-8"))
        return {str(f) for f in doc.get("fingerprints", []) if isinstance(f, str)}
    except (OSError, ValueError, AttributeError, TypeError):
        return set()


def _remember_proof_server(fingerprint: str | None) -> None:
    if not fingerprint:
        return
    known = _proof_servers()
    if fingerprint in known:
        return
    known.add(fingerprint)
    tmp = APPROVAL_PROOF_SERVERS_PATH.with_name(APPROVAL_PROOF_SERVERS_PATH.name + ".tmp")
    try:
        APPROVAL_PROOF_SERVERS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"fingerprints": sorted(known)}), encoding="utf-8")
        os.replace(tmp, APPROVAL_PROOF_SERVERS_PATH)
    except OSError as e:
        log.warning("could not remember that %s proves approvals: %s", fingerprint, e)


def _proof_server_remembered(*fingerprints: str | None) -> bool:
    known = _proof_servers()
    return any(f and f in known for f in fingerprints)


def _legacy_approval_code(cfg: "Config") -> str | None:
    """The code the old flow puts in the hello — None for a server this
    device has seen prove approvals (its pinned key is remembered)."""
    try:
        expected, _source = _pinned_fingerprint(cfg)
    except Exception:  # noqa: BLE001 — undecidable: the hello it always sent
        expected = None
    if expected and _proof_server_remembered(expected):
        return None
    return _effective_approval_code()


def _probe_one_house(cfg: "Config") -> tuple[str, Any]:
    """Ask the single server a typed address or a pinned key names whether
    it proves approvals, and how far to trust the answer:

    * ``("proof", House)`` — it SIGNED ``pairing_proof >= 1`` for the
      address dialled (and the pinned key, if any): use the proof. It is
      remembered on disk, so it is never asked the old way again;
    * ``("legacy", None)`` — it proved its identity (or, on a device with
      no pin, offered none at all: a server from before identities) and
      signed that it does NOT prove approvals: an older server, which the
      person or the card chose — the old flow, as before;
    * ``("unknown", None)`` — no answer, an answer that did not verify (a
      stripped or changed advert, a relay, another key), or a "no" from a
      server this device has seen say yes: nothing is sent the old way;
      the caller asks again shortly."""
    from satellite import discovery

    expected, _source = _pinned_fingerprint(cfg)
    configured = (cfg.domovoi_url or "").strip()
    url = configured if configured and configured.lower() != discovery.AUTO else None
    if url is None:
        found, _is_auto, _last = _locate_server(cfg)
        url = found.url if found is not None else None
    if not url:
        return "unknown", None
    host, port = discovery.host_port_of(url)
    if not host:
        return "unknown", None
    scheme = "https" if url.lower().startswith("wss://") else "http"
    house = discovery.probe_house(host, port=port, timeout=2.0, scheme=scheme,
                                  expected_fingerprint=expected)
    if house is None:
        return "unknown", None
    if house.proof and house.fingerprint and (not expected or house.fingerprint == expected):
        _remember_proof_server(house.fingerprint)
        return "proof", discovery.House(url=url, fingerprint=house.fingerprint, proof=True,
                                        name=house.name, via="address", identity="proved",
                                        proof_version=house.proof_version)
    if _proof_server_remembered(expected, house.fingerprint):
        log.error(
            "%s has proved before that it can prove an approval, and now says it "
            "cannot (or its answer was changed on the way): not asking it the old way",
            url,
        )
        return "unknown", None
    if house.identity == "proved" or (house.identity in ("absent", "unbound") and not expected):
        return "legacy", None
    return "unknown", None


def _one_house(cfg: "Config") -> Any:
    """The single server a typed address or a pinned key names, as a
    ``discovery.House`` when it proves approvals right now, else None."""
    status, house = _probe_one_house(cfg)
    return house if status == "proof" else None


def _verify_house(house: Any) -> bool:
    """Before each visit: the server at this address still proves the key
    the exchange will be bound to (a signature over a fresh nonce AND the
    address dialled)."""
    from satellite import discovery, server_identity

    try:
        server_identity.verify_server(
            discovery.http_base_of(house.url), expected_fingerprint=house.fingerprint,
        )
    except server_identity.IdentityError as e:
        log.info("%s did not prove its identity this time: %s", house.url, e)
        return False
    return True


def _discover_houses() -> list[Any]:
    from satellite import discovery, server_identity

    pending, _fp = server_identity.read_pending_server()
    # Everything found: the coordinator chooses who is asked
    # (discovery.choose_houses), not the order hosts answered in.
    return discovery.locate_all(names=discovery.server_names(), last_known=pending, cap=None)


def _new_house_pairing(cfg: "Config", mode: str, anchor: Any,
                       hello: Any) -> Any:
    """The coordinator for ``mode`` (every house, or the one ``anchor``).
    ``hello`` builds the hello every visit starts from (the session's, so a
    house sees the same board and kind it always did)."""
    from satellite import house_pairing

    master = _effective_pairing_token()
    if not master:
        return None
    if mode == "one-house":
        if anchor is None:
            return None

        def discover() -> list[Any]:
            again = _one_house(cfg)
            return [again] if again is not None else []
    else:
        discover = _discover_houses
    return house_pairing.Coordinator(
        room_id=cfg.room_id,
        code=_proof_code(),
        master_token=master,
        hello=hello,
        discover=discover,
        connect=lambda url: websockets.connect(url, max_size=2**20, open_timeout=10),
        budget=house_pairing.ProofBudget(APPROVAL_BUDGET_PATH),
        verify=_verify_house,
    )


def _adopt_approved_house(cfg: "Config", config_path: Path, house: Any, token: str) -> None:
    """A house proved this device's code: make it THE server. Its own
    pairing token replaces the device's (the one it was approved with),
    and its address and key go into config.toml — from here on the device
    talks to that key-checked server only, exactly like one approved the
    old way."""
    global _PAIRING_TOKEN_OVERRIDE
    from satellite import config_writer, server_identity

    _PAIRING_TOKEN_OVERRIDE = token
    tmp = PAIRING_TOKEN_SIDECAR.with_name(PAIRING_TOKEN_SIDECAR.name + ".tmp")
    try:
        PAIRING_TOKEN_SIDECAR.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(token + "\n", encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        os.replace(tmp, PAIRING_TOKEN_SIDECAR)
    except OSError as e:
        log.error("approved, but could not save this server's pairing key (%s); it is "
                  "used from memory until the next restart", e)
    cfg.domovoi_url = house.url
    cfg.server_fingerprint = house.fingerprint or ""
    changes: dict[str, object] = {"satellite.domovoi_url": house.url}
    if house.fingerprint:
        changes["satellite.server_fingerprint"] = house.fingerprint
    ctmp = config_path.with_name(config_path.name + ".tmp")
    try:
        original = config_path.read_text(encoding="utf-8")
        ctmp.write_text(config_writer.apply_changes(original, changes),
                        encoding="utf-8", newline="\n")
        os.replace(ctmp, config_path)
    except OSError as e:
        log.warning("approved, but could not save %s to %s: %s", house.url, config_path, e)
    # The proof IS the approval: record it now, not at the first `ready`.
    # A restart in between used to come back asking that one server for a
    # proof the core no longer runs (the room is bound), ignore its plain
    # `ready` as unproven, and stay half-paired until Reset pairing.
    _remember_approved()
    # It just proved an approval, so it is a server that proves them: its
    # hello never carries this device's code from here on (SAT-16).
    _remember_proof_server(house.fingerprint)
    server_identity.clear_pending_server()
    log.info(
        "approved by the Domovoi server at %s (%s%s): it proved it knows this "
        "device's code. Saved; this device talks to that server only from now on",
        house.url, house.fingerprint, f", {house.name}" if house.name else "",
    )


def _resolve_server_url(cfg: "Config", config_path: Path) -> bool:
    """Find this boot's server address.

    Returns False when there is nothing to connect to at all (``auto``, and
    no candidate anywhere) — the caller exits rather than looping against
    an address that cannot work. systemd restarts us, so a server that is
    merely slow to boot gets picked up on the retry.

    The order (since 2026-10-12): the core's name (``domovoi.local`` and
    whatever names it advertised), then the last-known address, then the
    subnet sweep — every candidate held to the pinned server identity
    before it is used, so a name can never hand a paired satellite to an
    impostor. What worked is persisted where the address it replaces lived:
    config.toml for a device with a real address there, the pending
    sidecar for one still waiting for approval (promoted only once the
    server answers ``ready``: :func:`_promote_pending_server`).

    A device with no pinned fingerprint and an address someone typed keeps
    that address untouched: there is no identity to hold a name to.
    """
    if _house_pairing_mode(cfg) == "every-house":
        # Not one server: every one it can find, asked by the run loop
        # (satellite/house_pairing.py). Nothing to pick here, and nothing to
        # write down until one of them proves the code.
        log.info(
            "no server address and no server key: this device asks every "
            "Domovoi server it finds for approval, and joins the one that "
            "proves it knows this device's code"
        )
        return True
    found, is_auto, last_known = _locate_server(cfg)
    if found is not None:
        _adopt_located(cfg, config_path, found, is_auto)
        if is_auto:
            log.info(
                "using the Domovoi server at %s — waiting for approval on the "
                "dashboard before saving it", cfg.domovoi_url,
            )
        return True
    if not is_auto:
        # Nothing answered as this device's server just now (the core is
        # down, or the network is not up yet): keep the address it had.
        # The connect loop retries it, and looks again if it stays dark.
        return True
    if last_known:
        # The pending address, unproven but the best there is: as before.
        cfg.domovoi_url = last_known
        return True
    log.error(
        "no Domovoi server found on this network. Set [satellite] "
        "domovoi_url in %s to the server's address (ws://<ip>:6370).",
        config_path,
    )
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pi satellite client for the Domovoi voice assistant.")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH, help=f"Config file (default: {CONFIG_PATH})")
    parser.add_argument("--list-devices", action="store_true", help="Print sounddevice IDs and exit.")
    parser.add_argument("--input-device", type=int, default=None, help="Override input_device from config.")
    parser.add_argument("--output-device", type=int, default=None, help="Override output_device from config.")
    pc_engine.add_cli_arguments(parser)
    args = parser.parse_args(argv)

    # Talking to the satellite that is already running (a spare computer's
    # tray-less CLI): answered through its control channel, nothing started.
    if pc_engine.wants_cli(args):
        return pc_engine.cli(args)

    if args.list_devices:
        _list_devices()
        return 0

    # USB-adoption park: while provisioning mode owns the box (an
    # unprovisioned device exposing its setup volume), the client exits 0
    # so systemd's Restart=on-failure leaves it parked until the
    # post-provision reboot. Checked BEFORE _ensure_config, which would
    # otherwise write the example config and confuse the provisioned check.
    try:
        from satellite import provisioning_mode

        if provisioning_mode.provisioning_active():
            print(
                "provisioning mode is active (USB adoption in progress) — "
                "satellite client parked until it completes",
                file=sys.stderr,
            )
            return 0
    except ImportError:
        pass

    if not _ensure_config(args.config):
        return 2

    try:
        cfg = Config.load(args.config)
    except ValueError as e:
        # A spare computer whose settings don't load stays stopped (exit 78:
        # its unit does not restart it every few seconds, a Windows one's
        # supervisor leaves it stopped and keeps this line for the tray's
        # notification) and says why to its tray and CLI. A Pi has no
        # keyboard and no SSH: it runs on its last good config, or on the
        # defaults of the settings that broke it (_survive_bad_config), and
        # raises only when neither loads.
        if not _names_a_pc_profile(args.config):
            cfg, repl = _survive_bad_config(args.config, e)
            _arm_last_good(args.config, repl)
        else:
            reason = f"its settings in {args.config} don't load: {e}"
            print(f"domovoi-satellite: not starting: {reason}", file=sys.stderr)
            not_started.note(reason)
            return engine_platform.EXIT_UNPINNED
    else:
        if cfg.device.name not in engine_platform.PC_PROFILES:
            # Becomes the last good copy only once this run proves itself
            # (the first `ready` with the microphone open).
            cfg, repl = _prefer_last_good(args.config, cfg)
            _arm_last_good(args.config, repl)
        else:
            _arm_last_good(args.config, None)
    if args.input_device is not None:
        cfg.input_device = args.input_device
    if args.output_device is not None:
        cfg.output_device = args.output_device

    _start_logging(cfg.log_level)
    # An enrolled spare computer never trusts the first server that
    # answers: no pinned identity, no satellite. Its unit does not restart
    # it for this exit code (RestartPreventExitStatus).
    # On Windows the satellite is always the windows_pc profile (its player,
    # its volume, its pipe, the gates on POSIX paths that would name files
    # anyone can create at the root of the system drive); windows_pc runs
    # nowhere else.
    if engine_platform.is_windows_pc(cfg) != (sys.platform == "win32"):
        want = "windows_pc" if sys.platform == "win32" else "a Pi profile or generic_pc"
        log.error("not starting: [device] profile %r does not run on %s", cfg.device.name, sys.platform)
        print(f"domovoi-satellite: [device] profile = {cfg.device.name!r} does not run on "
              f"{sys.platform}; use {want}", file=sys.stderr)
        if sys.platform != "win32":
            return 2
        not_started.note(f"[device] profile = {cfg.device.name!r} does not run on Windows; use windows_pc")
        return engine_platform.EXIT_CONFIG
    if sys.platform == "win32":
        # The wake word's onnxruntime needs Microsoft's C++ runtime, which
        # Windows does not always have: say so plainly (exit 78, the tray's
        # notification) rather than a "DLL load failed" traceback later.
        problem = engine_platform.windows_runtime_problem(
            Path(sys.executable).resolve().parent,
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32")
        if problem:
            log.error("not starting: %s", problem)
            print(f"domovoi-satellite: not starting: {problem}", file=sys.stderr)
            not_started.note(problem)
            return engine_platform.EXIT_CONFIG
    if pc_engine.is_pc(cfg):
        pinned, detail = pc_engine.require_pin(cfg)
        shared = pc_engine.core_account(CONFIG_DIR)
        if not pinned or shared:
            detail = shared or detail
            log.error("not starting: %s", detail)
            print(f"domovoi-satellite: {detail}", file=sys.stderr)
            not_started.note(detail)
            return engine_platform.EXIT_UNPINNED
        not_started.note(None)
        log.info("spare computer (%s): pinned to %s; updates %s",
                 cfg.device.name, detail, cfg.permissions)
    # Mirror everything into the in-memory ring the dashboard reads. On the
    # ROOT logger, so third-party output lands there too — websockets'
    # connection errors and sounddevice's PortAudio complaints are exactly
    # the lines you want when a satellite is misbehaving, and neither comes
    # from the `satellite` logger.
    _ring_handler = log_buffer.RingLogHandler(LOG_RING)
    _ring_handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger().addHandler(_ring_handler)
    # And into the offline spool while disconnected (satellite/log_spool.py):
    # the ring dies with the process, and a process that dies has usually
    # been disconnected for a while first.
    LOG_SPOOL_HANDLER.setFormatter(logging.Formatter(LOG_FORMAT))
    logging.getLogger().addHandler(LOG_SPOOL_HANDLER)

    # A wake threshold older software kept in its own file (after a
    # wake-word push) moves into [wake] threshold, so the Settings tab shows
    # the sensitivity in effect.
    migrated = _migrate_wake_threshold_sidecar(cfg, args.config)
    if migrated is not None:
        cfg.wake_threshold = migrated

    # Find this boot's server: the core's name, the last-known address,
    # then (only then) a subnet sweep; every candidate proves the pinned
    # identity first. A portal-onboarded satellite ships with the `auto`
    # sentinel, because the core was never a participant in its adoption.
    if not _resolve_server_url(cfg, args.config):
        return 3

    sat = Satellite(cfg)

    def _on_signal(*_: Any) -> None:
        log.info("shutdown requested")
        sat.shutdown_event.set()
        # The threading event is enough for the worker threads, but the
        # asyncio side is sleeping inside `await ws.recv()` / `wait_for(...)`.
        # Poke an asyncio event from the signal-handler thread so those
        # awaits can complete promptly without waiting on a network round-trip.
        if sat.loop is not None and sat._async_shutdown is not None:
            sat.loop.call_soon_threadsafe(sat._async_shutdown.set)

    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(s, _on_signal)
        except (ValueError, OSError):
            pass  # not on the main thread / not supported

    try:
        asyncio.run(sat.run())
    except KeyboardInterrupt:
        sat.shutdown_event.set()
    # A shutdown someone ASKED for exits 0; one forced by a startup failure
    # exits non-zero so systemd retries it. The unit is Restart=on-failure,
    # so this return value is the difference between a satellite that keeps
    # trying and one that is simply gone. A laptop that restarts itself
    # leaves with the code it asked for (engine_platform.EXIT_RESTART),
    # which its unit answers by starting it again.
    exit_code = getattr(sat, "exit_code", None)
    if exit_code is not None:
        log.info("exiting with %d (%s)", exit_code, sat._platform.service.describe())
        return int(exit_code)
    if getattr(sat, "fatal_error", None):
        log.error("exiting non-zero so systemd retries: %s", sat.fatal_error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
