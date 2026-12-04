"""Per-voice pre-rendered MP3s the satellites play locally.

Two kinds of clip live here, both rendered satellite-side-but-authored
domovoi-side:

- **Canned** (``network_issues.mp3``) — played when the core
  isn't reachable. Committing a static file would mean it's in a different
  voice than everything else the bot says; rendering it keeps it in the
  satellite's own voice.
- **Greetings** — short wake-word acknowledgments (bank lives in the
  ``client_greetings`` table, managed from the web dashboard).
- **sample.mp3** — a fixed "this is how I sound" line, used by the
  voice-sampling flow's fallback.
- **Setup clips** (``sounds/setup/*.wav``) — the lines a satellite speaks
  while it is being set up. WAV, not MP3: see ``SETUP_LINES``.

Everything is rendered **per registered voice** (the ``voices`` registry)
into ``<sounds_dir>/voices/<slug>/…`` (``settings.sounds_dir``, a
runtime artifact dir under ``~/.domovoi/`` — NOT the repo's ``satellite/``
tree) so each satellite syncs its own voice's clips and the greeting voice
always matches the response voice. Rendering goes through the engine-aware
TTS client (Piper, per the voice's ``model_ref``), and the resulting
WAV is encoded to MP3 because the Pi plays clips via ``mpg123``. The
encoder is the system's ``ffmpeg`` (its LAME encoder), run as a separate
program, the way the audiobook indexer runs ``ffprobe`` — not the
``lameenc`` Python package (LGPL, carrying LAME), which this used until
2026-10-15. Without ``ffmpeg`` on PATH no clip is rendered and the Pi keeps
the clips it has (its bundled greetings on a fresh install).

How it works:

1. On domovoi startup (and on any web-dashboard mutation),
   ``regenerate_if_needed()`` walks every registered voice.
2. For each clip it checks a sidecar marker next to the MP3; if the
   marker is missing or disagrees with the voice's engine/model or the
   clip text, it re-renders the MP3 + rewrites the marker.
3. Satellites pull their voice's subtree via ``/v1/sounds/manifest?voice=``
   (see ``satellite/sound_sync.py``), so a voice/greeting change reaches
   the Pi with no manual rsync.

The marker written is the voice that ACTUALLY rendered the clip (the
TTS client's ``synthesize_detailed`` reports the rung), not the voice that
was asked for. A clip that a fallback rung rendered — the system voice for
a broken or missing Piper model — therefore never matches its voice's
marker, and is rendered again on the next pass where the voice works,
instead of sticking forever.

A Piper voice whose model isn't on disk while the internet isn't usable
(:func:`internet_usable`) keeps an existing clip whose text is current, so
an offline pass doesn't re-render its system-voice clips every boot.

Failures are non-fatal: a missing dep / network drop / DB hiccup logs and
continues, leaving whatever MP3 the Pi already has — better than silence.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import TYPE_CHECKING

from domovoi import egress
from domovoi.config import settings
from domovoi.db.repositories import ClientGreetingsRepository, VoicesRepository
from domovoi.db.session import session_scope

if TYPE_CHECKING:  # pragma: no cover — typing only
    from domovoi.clients.tts import SynthResult

log = logging.getLogger(__name__)


# Server-private runtime artifact dir (settings.sounds_dir, default
# ~/.domovoi/sounds). The core renders here and serves it over
# /v1/sounds/; satellites pull into their own ~/.domovoi/sounds/ cache. Kept
# out of the repo's satellite/ tree — these are generated, not source.
_SOUNDS_DIR = Path(settings.sounds_dir)
# Per-voice rendered clips live under sounds/voices/<slug>/.
_VOICES_ROOT = _SOUNDS_DIR / "voices"


def voice_slug(name: str) -> str:
    """Filesystem-safe directory name for a voice's spoken ``name``.

    Lowercased, non-alphanumerics collapsed to ``_``. The renderer and the
    HTTP serving endpoints both use this so a satellite asking for
    ``?voice=Ryan`` lands in the same ``voices/ryan/`` subtree the renderer
    wrote."""
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "voice"


#: Windows device names: a file so named (any extension) opens a device on a
#: Windows PC, and every satellite refuses a synced path holding one
#: (satellite/sound_sync.py _DEVICE_NAMES; a test holds the two equal).
WINDOWS_DEVICE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                                  *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))})


def wake_slug(name: str) -> str:
    """A wake word's slug: :func:`voice_slug`, except that one that is a
    Windows device name gets ``_word`` added ("Con" -> ``con_word``), so its
    ``<slug>.onnx`` is a file every satellite takes."""
    slug = voice_slug(name)
    return f"{slug}_word" if slug.upper() in WINDOWS_DEVICE_NAMES else slug


def voice_dir(name: str) -> Path:
    return _VOICES_ROOT / voice_slug(name)


# Each entry: (filename, sidecar_filename, text). Add new canned lines
# here and they'll regenerate alongside on the next voice change.
_CANNED: list[tuple[str, str, str]] = [
    (
        "network_issues.mp3",
        "network_issues.voice",
        (
            "Sorry, I'm having trouble reaching the network. "
            "Try moving me closer to the WiFi router, or have someone "
            "check on me later."
        ),
    ),
    # Played by a satellite that sent a request and heard nothing back from
    # the server within its reply deadline ([listen] response_deadline_sec;
    # incident 2026-11-09, speech recognition wedged on the server).
    (
        "server_no_answer.mp3",
        "server_no_answer.voice",
        (
            "Sorry, I didn't get an answer from the server. "
            "Please try again in a moment."
        ),
    ),
    # Played by a satellite whose server proved a DIFFERENT identity at its
    # address (1.5.0, S3-4: the house was reinstalled without keeping its
    # identity). The room keeps refusing it, so the advice is the only way
    # forward: set it up again. Synced while the old server still served
    # this room, which is why it ships before anyone needs it.
    (
        "server_changed.mp3",
        "server_changed.voice",
        (
            "My Domovoi server has changed, so I can't connect to it. "
            "Please set me up again from the Domovoi dashboard, in Settings, Rooms."
        ),
    ),
]


def _sample_entry() -> tuple[str, str, str]:
    """The per-voice sample clip the voice-sampling flow falls back to.

    Text uses the configured bot name so a BOT_NAME change re-renders it
    (the resolved text is what's hashed into the sidecar)."""
    return (
        "sample.mp3",
        "sample.voice",
        f"Hi, I'm {settings.bot_name}. This is how I sound.",
    )


# Wake-word greetings — short acknowledgments the satellite plays the
# moment the wake word fires, before it listens (see satellite/client.py
# `_acknowledge_wake`, `[wake] ack_mode = "greeting"`).
# The bank lives in the `client_greetings` table; each enabled row renders
# to greetings/greet_<hash>.mp3 (generic) or greet_funny_<hash>.mp3 (the
# prefix is how the Pi weights selection). `{name}` is the configured bot
# name, filled in at render time so it tracks BOT_NAME.
def _greeting_entries(rows: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """Build (mp3_name, sidecar_name, resolved_text) from ``(text, category)``
    greeting rows. ``{name}`` → ``settings.bot_name``; deduped by filename.
    Pure — no DB — so it unit-tests without Postgres. mp3 names are relative
    to a voice's ``greetings/`` subdir."""
    name = settings.bot_name
    seen: set[str] = set()
    entries: list[tuple[str, str, str]] = []
    for template, category in rows:
        prefix = "greet_funny" if category == "funny" else "greet"
        resolved = template.replace("{name}", name)
        stem = f"{prefix}_{_hash(resolved)[:8]}"
        mp3 = f"{stem}.mp3"
        if mp3 in seen:
            continue
        seen.add(mp3)
        entries.append((mp3, f"{stem}.voice", resolved))
    return entries


#: How long one clip's encode may take (a clip is seconds of speech; the
#: encode is a fraction of a second).
_ENCODE_TIMEOUT_SEC = 60.0
_warned_no_ffmpeg = False


def _wav_to_mp3(wav_bytes: bytes, *, bitrate: int = 128) -> bytes | None:
    """Encode int16 WAV bytes (what the TTS client returns) to MP3 with the
    system's ``ffmpeg`` (libmp3lame, LAME quality 2, constant ``bitrate``
    kbps, no ID3 tag or Xing frame: the bare stream mpg123 plays). Blocking
    — the caller runs it in a worker thread. Returns None on empty audio or
    a missing/failing encoder so the caller falls through to the existing
    (possibly stale) clip."""
    global _warned_no_ffmpeg
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            sampwidth = wf.getsampwidth()
            frames = wf.getnframes()
    except (wave.Error, EOFError) as e:
        log.warning("clip WAV could not be read for MP3 encode: %s", e)
        return None
    if not frames or sampwidth != 2:
        return None
    exe = shutil.which("ffmpeg")
    if exe is None:
        if not _warned_no_ffmpeg:
            _warned_no_ffmpeg = True
            log.warning("ffmpeg not found on PATH; cannot encode clips to MP3 "
                        "(the satellites keep the clips they have)")
        return None
    # Files, never pipes (2026-12-04, Testing's board: a first clip at boot
    # sat in an ffmpeg reading pipe:0 for 10+ minutes and the 60 s timeout
    # never came back). With pipes, subprocess.run's timeout kills only the
    # process it started and then waits for the pipes to close; an ffmpeg
    # on PATH that is a launcher (a package manager's shim) leaves the real
    # encoder, its grandchild, holding them, and that wait never ends. Here
    # nothing is inherited but files and DEVNULL, and a timeout kills the
    # whole process tree.
    with tempfile.TemporaryDirectory(prefix="domovoi-clip-") as tmp:
        src, dst = Path(tmp) / "in.wav", Path(tmp) / "out.mp3"
        src.write_bytes(wav_bytes)
        cmd = [exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "wav", "-i", str(src),
               "-vn", "-c:a", "libmp3lame", "-b:a", f"{bitrate}k", "-compression_level", "2",
               "-id3v2_version", "0", "-write_xing", "0", "-f", "mp3", str(dst)]
        rc, err = _run_bounded(cmd, _ENCODE_TIMEOUT_SEC)
        if rc is None:
            log.warning("ffmpeg MP3 encode failed: %s", err)
            return None
        if rc != 0:
            log.warning("ffmpeg MP3 encode failed (exit %s): %s", rc, err)
            return None
        try:
            return dst.read_bytes() or None
        except OSError as e:
            log.warning("ffmpeg MP3 encode wrote nothing: %s", e)
            return None


def _run_bounded(cmd: list[str], timeout: float) -> tuple[int | None, str]:
    """Run ``cmd`` with stdin and stdout from DEVNULL and stderr to a file,
    at most ``timeout`` seconds. Returns ``(exit code, stderr tail)``, or
    ``(None, why)`` when it could not start or ran out of time; then its
    whole process tree is killed and reaped, so no grandchild outlives it."""
    popen_kw: dict = {}
    if sys.platform == "win32":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kw["start_new_session"] = True
    with tempfile.TemporaryFile() as errf:
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=errf, **popen_kw)
        except OSError as e:
            return None, str(e)
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            return None, f"ffmpeg ran past {timeout:.0f}s and was stopped"
        errf.seek(0)
        err = errf.read().decode("utf-8", "replace").strip()[-300:]
        return rc, err


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill ``proc`` and everything it started, then reap it (bounded)."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:  # noqa: BLE001 — fall back to the process itself
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        log.warning("ffmpeg (pid %s) didn't exit after it was killed", proc.pid)


async def _synth_detailed(text: str, engine: str, model_ref: str | None) -> "SynthResult":
    """Render through the engine-aware TTS client and say which rung did it.

    A client without ``synthesize_detailed`` (a test double) can't say, so
    the requested voice is assumed — what every clip assumed before."""
    from domovoi.clients.tts import SynthResult, get_tts_client

    client = get_tts_client()
    detailed = getattr(client, "synthesize_detailed", None)
    if detailed is None:
        wav = await client.synthesize(text, engine=engine, voice=model_ref)
        return SynthResult(wav=wav, engine=engine, voice=model_ref)
    return await detailed(text, engine=engine, voice=model_ref)


def _rendered_marker(result: "SynthResult") -> str:
    """The sidecar marker for what a render ACTUALLY produced."""
    return _marker(result.engine, result.voice or "")


async def _synth_clip_mp3(
    text: str, engine: str, model_ref: str | None
) -> tuple[bytes, str] | None:
    """Render ``text`` in a specific voice to MP3 bytes. Routes through the
    engine-aware TTS client (so the clip voice matches response voice) and
    encodes the returned WAV to MP3. Returns ``(mp3, marker)``, where the
    marker names the voice that actually rendered it. None on any failure."""
    try:
        result = await _synth_detailed(text, engine, model_ref)
    except Exception as e:
        log.warning("clip synth failed (engine=%s voice=%s): %s", engine, model_ref, e)
        return None
    if not result.engine:
        return None  # every rung failed: the WAV is empty
    mp3 = await asyncio.to_thread(_wav_to_mp3, result.wav)
    if mp3 is None:
        return None
    return mp3, _rendered_marker(result)


async def _synth_clip_wav(
    text: str, engine: str, model_ref: str | None
) -> tuple[bytes, str] | None:
    """Render ``text`` in a specific voice as the WAV the TTS client already
    returns — no encode step. Validated as readable 16-bit WAV so a broken
    render never lands on a card as a file `aplay` will refuse. Returns
    ``(wav, marker)`` like :func:`_synth_clip_mp3`. None on any failure."""
    try:
        result = await _synth_detailed(text, engine, model_ref)
    except Exception as e:
        log.warning("clip synth failed (engine=%s voice=%s): %s", engine, model_ref, e)
        return None
    if not result.engine:
        return None
    wav = result.wav
    try:
        with wave.open(io.BytesIO(wav), "rb") as wf:
            if wf.getsampwidth() != 2 or wf.getnframes() == 0:
                return None
    except (wave.Error, EOFError) as e:
        log.warning("clip WAV unreadable (engine=%s): %s", engine, e)
        return None
    return wav, _rendered_marker(result)


def _marker(engine: str, model_ref: str) -> str:
    """First sidecar line — identifies the rendering voice so an engine or
    model change re-renders."""
    return f"{engine}|{model_ref}"


def internet_usable() -> bool:
    """Whether a Piper voice that isn't on disk yet could be fetched right
    now: the internet answer allows it, and the connectivity probe (when the
    core has one running) says online. Without a probe — a CLI render, or
    before the probe starts — only the answer counts."""
    if not egress.internet_allowed():
        return False
    from domovoi import connectivity

    probe = connectivity.current_probe()
    return probe is None or bool(probe.online)


def _recorded_text_hash(sidecar: Path) -> str | None:
    try:
        lines = sidecar.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return lines[1].strip() if len(lines) >= 2 else None


def _voice_can_render(engine: str, model_ref: str, *, net_ok: bool) -> bool:
    """Whether a voice's own engine can render right now, judged without
    trying: a Piper voice needs its model on disk, or the internet usable
    to fetch it, and a phoneme set the converter writes ("en" or "en-us")."""
    eng = (engine or "").strip().lower()
    if eng == "piper":
        from domovoi.clients.tts import piper_voice_on_disk, piper_voice_problem

        return (net_ok or piper_voice_on_disk(model_ref)) and piper_voice_problem(model_ref) is None
    return True


def _render_voice(
    engine: str,
    model_ref: str,
    clip: Path,
    sidecar: Path,
    text: str,
    *,
    net_ok: bool,
) -> tuple[str, str | None] | None:
    """The ``(engine, model_ref)`` to render a clip that needs it with, or
    None to keep the clip that is there.

    A voice whose own engine can render now renders in it. One that can't
    (:func:`_voice_can_render`) KEEPS its clip when the clip exists and its
    text is current — a real render from earlier, or an earlier stand-in —
    so a pass while offline re-renders nothing. A missing or out-of-date
    clip is rendered at once through the router, which falls to the system
    voice; the sidecar names the real renderer, so the first pass where the
    voice works renders it again."""
    if _voice_can_render(engine, model_ref, net_ok=net_ok):
        return engine, model_ref
    if clip.exists() and _recorded_text_hash(sidecar) == _hash(text):
        return None
    return engine, model_ref

def _needs_regen(mp3: Path, sidecar: Path, marker: str, text: str) -> bool:
    """True if the MP3 is missing or the sidecar disagrees with the current
    voice marker or clip text. Sidecar is two lines: voice marker, then a
    short hash of the text."""
    if not mp3.exists() or not sidecar.exists():
        return True
    try:
        recorded = sidecar.read_text(encoding="utf-8").splitlines()
    except OSError:
        return True
    if len(recorded) < 2:
        return True
    return recorded[0].strip() != marker or recorded[1].strip() != _hash(text)


def _spoken_key(text: str, engine: str | None) -> str:
    """What a clip's sidecar hash covers: ``text``, plus for a Piper voice
    the "say it like" entries that change how it is said (domovoi/
    phonemizer), so editing an entry re-renders the clips that use it and
    no others. The bare text when no entry applies (or under stubs, which
    have no converter), so the hash of every other clip stays as it was."""
    if (engine or "").strip().lower() != "piper" or settings.use_stubs:
        return text
    try:
        from domovoi.phonemizer import get_phonemizer

        tag = get_phonemizer().pronunciation_tag(text)
    except Exception as e:  # noqa: BLE001 - a clip still renders without the tag
        log.debug("pronunciation tag for a clip failed: %s", e)
        return text
    return f"{text}\x00say:{tag}" if tag else text


def _hash(text: str) -> str:
    """Short, stable identifier for the text body."""
    import hashlib
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


async def regenerate_if_needed() -> None:
    """Render every registered voice's clips (canned + sample + greetings)
    into its own subtree, idempotently. No-op for clips already up to date.

    Called from ``main.lifespan`` at startup and from the
    ``/v1/admin/sounds/regenerate`` admin endpoint. A DB hiccup loading the
    registry or the greeting bank skips that work without deleting anything.
    """
    _VOICES_ROOT.mkdir(parents=True, exist_ok=True)

    try:
        async with session_scope() as s:
            voices = await VoicesRepository(s).all()
            greeting_rows = await ClientGreetingsRepository(s).all_enabled()
    except Exception as e:
        log.warning("could not load voices/greetings from DB; skipping render: %s", e)
        return

    if not voices:
        log.info("no voices registered; nothing to render")
        return

    greeting_entries = _greeting_entries(greeting_rows)
    keep_slugs: set[str] = set()
    # Judged once per pass, so every clip of a pass agrees.
    net_ok = internet_usable()

    for v in voices:
        slug = voice_slug(v["name"])
        keep_slugs.add(slug)
        vdir = _VOICES_ROOT / slug
        gdir = vdir / "greetings"
        vdir.mkdir(parents=True, exist_ok=True)
        gdir.mkdir(parents=True, exist_ok=True)
        marker = _marker(v["engine"], v["model_ref"])

        # Canned + per-voice sample at the voice root.
        for mp3_name, sidecar_name, text in [*_CANNED, _sample_entry()]:
            await _regen_entry(
                vdir, mp3_name, sidecar_name, text, marker, v, net_ok=net_ok
            )

        # Greetings under the voice's greetings/ subdir.
        for mp3_name, sidecar_name, text in greeting_entries:
            await _regen_entry(
                gdir, mp3_name, sidecar_name, text, marker, v, net_ok=net_ok
            )
        _prune_greetings(gdir, {name for name, _, _ in greeting_entries})

    _prune_voice_dirs(keep_slugs)


async def _regen_entry(
    directory: Path,
    mp3_name: str,
    sidecar_name: str,
    text: str,
    marker: str,
    voice: dict,
    *,
    net_ok: bool = True,
) -> None:
    """Render one (mp3, sidecar, text) entry in ``directory`` for ``voice``
    if its sidecar marker is missing / disagrees. No-op when up to date;
    failures are logged and non-fatal (the Pi keeps its old copy). The
    sidecar records the voice that actually rendered the clip (see the
    module docstring); ``net_ok`` is :func:`internet_usable` for this pass."""
    mp3_path = directory / mp3_name
    sidecar_path = directory / sidecar_name
    key = _spoken_key(text, voice["engine"])
    if not _needs_regen(mp3_path, sidecar_path, marker, key):
        return
    plan = _render_voice(
        voice["engine"], voice["model_ref"], mp3_path, sidecar_path, key,
        net_ok=net_ok,
    )
    if plan is None:
        log.debug(
            "clip %s for voice %r kept until its model can be fetched", mp3_name, voice["name"],
        )
        return
    engine, model_ref = plan
    log.info(
        "clip %s for voice %r (engine=%s) missing or changed; regenerating%s",
        mp3_name, voice["name"], voice["engine"],
        "" if engine == voice["engine"] else f" with a {engine} stand-in",
    )
    rendered = await _synth_clip_mp3(text, engine, model_ref)
    if rendered is None:
        log.warning(
            "clip %s for voice %r could not be regenerated; keeping existing copy",
            mp3_name, voice["name"],
        )
        return
    mp3_bytes, actual = rendered
    if actual != marker:
        log.info(
            "clip %s for voice %r rendered by %s, not %s; it renders again "
            "once that voice works", mp3_name, voice["name"], actual, marker,
        )
    try:
        mp3_path.write_bytes(mp3_bytes)
        sidecar_path.write_text(f"{actual}\n{_hash(key)}\n", encoding="utf-8")
        log.info("clip %s regenerated (%d bytes)", mp3_path, len(mp3_bytes))
    except OSError as e:
        log.warning("failed to write clip %s: %s", mp3_path, e)


def _prune_greetings(gdir: Path, keep_mp3: set[str]) -> None:
    """Delete greeting clips (and sidecars) in ``gdir`` no longer in the
    bank, so editing the list doesn't leave orphan files the Pi plays."""
    keep = set(keep_mp3) | {Path(n).with_suffix(".voice").name for n in keep_mp3}
    try:
        existing = list(gdir.iterdir())
    except OSError:
        return
    for f in existing:
        if f.name.startswith("greet_") and f.name not in keep:
            try:
                f.unlink()
                log.info("pruned stale greeting %s", f)
            except OSError:
                pass


def _prune_voice_dirs(keep_slugs: set[str]) -> None:
    """Remove whole voice subtrees for voices that are no longer registered
    (deleted from the web dashboard), so the manifest can't list them."""
    try:
        existing = [p for p in _VOICES_ROOT.iterdir() if p.is_dir()]
    except OSError:
        return
    for d in existing:
        if d.name not in keep_slugs:
            try:
                import shutil
                shutil.rmtree(d)
                log.info("pruned clips for removed voice dir %s", d.name)
            except OSError:
                pass


def regenerate_blocking() -> None:
    """Sync entry point for one-off CLI use. The lifespan path uses the
    async one directly."""
    asyncio.run(regenerate_if_needed())


# ─── Setup clips — the satellite's voice before it has one ────────────────
#
# Everything above renders PER REGISTERED VOICE, because a satellite knows
# which voice it answers in. During setup it does not: there is no config,
# no pairing, and — until the very last moment — no network to ask over.
#
# So these render once, in the household's default voice, at the moment a
# card is prepared: the configured Piper voice (`settings.tts_piper_voice`).
# They land in
# sounds/setup/, which media prep already copies into the payload and stage 1
# already lands at ~/.domovoi/sounds — so the delivery path needs nothing new.
#
# The phrase list is frozen when the card is written. That is the trade for
# being able to speak with no server: adding a line later means re-prepping.

_SETUP_DIR = _SOUNDS_DIR / "setup"

# Each digit is its own clip, so each is said as a sentence of its own: with
# a full stop. A bare word is not a sentence to a Piper voice, and Kristin
# said the bare ones as a held first sound ("sss" for seven, "nnn" for nine,
# "ffff" for four; "three" heard as "B") — the owner's first card on
# 2026-10-17. The changed text is also what re-renders a card's clips that
# an earlier build wrote bare.
_DIGIT_WORDS = (
    "Zero.", "One.", "Two.", "Three.", "Four.",
    "Five.", "Six.", "Seven.", "Eight.", "Nine.",
)

# (wav, text). Spoken at four moments only — ready, joining, joined, and the
# code — plus the two failures a customer can actually act on. Anything more
# and a device you set up three of becomes tiresome by the second.
#
# WAV, not MP3, on purpose: these play during setup, BEFORE stage 2's
# online apt has run, and the only player a fresh card can be sure of is
# `aplay` from alsa-utils (already there for `amixer`). mpg123's Trixie
# build wants six libraries a stock Pi OS Lite lacks, none of which
# `apt-get download` fetches — found on hardware as a silent portal and
# "no mpg123" on every line of setup-status.log. Sixteen short clips of
# 16-bit mono run to a couple of megabytes on the card; nobody will notice.
SETUP_LINES: list[tuple[str, str]] = [
    ("ready.wav",
     "I'm ready to set up. Connect to the Wi-Fi network named on the box."),
    ("joining.wav",
     "Thanks. Joining your network now."),
    ("join_failed.wav",
     "I couldn't join that network. Connect to my setup network and try again."),
    ("on_network.wav",
     "I'm on your network. One moment while I finish setting up."),
    ("no_microphone.wav",
     "I can't find my microphone. Check that it's plugged in."),
    ("your_code_is.wav", "Your setup code is."),
    *[(f"digit_{d}.wav", word) for d, word in enumerate(_DIGIT_WORDS)],
]


def default_voice() -> tuple[str, str]:
    """The engine and model the household actually speaks in: the
    configured Piper voice."""
    return "piper", settings.tts_piper_voice


async def render_setup_clips() -> tuple[int, list[str]]:
    """Render the setup phrase set in the default voice. (written, problems).

    Idempotent on the same sidecar rule as everything else here, so a
    re-prep with an unchanged voice re-renders nothing. Never raises: a card
    with no clips is a quiet satellite, not a broken one.
    """
    engine, model_ref = default_voice()
    marker = _marker(engine, model_ref)
    problems: list[str] = []
    written = 0
    try:
        _SETUP_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return 0, [f"could not create {_SETUP_DIR}: {e}"]
    net_ok = internet_usable()

    for wav_name, text in SETUP_LINES:
        wav_path = _SETUP_DIR / wav_name
        sidecar = _SETUP_DIR / f"{wav_name.rsplit('.', 1)[0]}.voice"
        key = _spoken_key(text, engine)
        if not _needs_regen(wav_path, sidecar, marker, key):
            continue
        plan = _render_voice(engine, model_ref, wav_path, sidecar, key, net_ok=net_ok)
        if plan is None:
            continue  # kept until the voice's model can be fetched
        rendered = await _synth_clip_wav(text, *plan)
        if rendered is None:
            problems.append(wav_name)
            continue
        wav_bytes, actual = rendered
        try:
            wav_path.write_bytes(wav_bytes)
            sidecar.write_text(f"{actual}\n{_hash(key)}\n", encoding="utf-8")
            written += 1
        except OSError as e:
            problems.append(f"{wav_name}: {e}")
    # An earlier build wrote these as MP3; a stale one next to its WAV
    # would ship both and confuse anyone reading the card.
    for stale in _SETUP_DIR.glob("*.mp3"):
        try:
            stale.unlink()
        except OSError:
            pass
    if written:
        log.info(
            "rendered %d setup clip(s) in the default voice (engine=%s)",
            written, engine,
        )
    return written, problems
