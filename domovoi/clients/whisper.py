"""Whisper STT client.

Real path: `faster-whisper` (CUDA or CPU), loaded synchronously at startup.
Stub path: deterministic echo for tests.

Input contract: PCM bytes (16 kHz mono 16-bit). The WebSocket ingestion
path produces this format directly; other callers can pass a WAV via the
convenience `transcribe_wav_bytes` entrypoint.

faster-whisper is handed the audio as a float32 array (the 16-bit samples
scaled by 1/32768, what its own decoder made of the temporary WAV this
used to write), so it never decodes a file and PyAV (``av``, which bundles
FFmpeg's libraries) is not needed: since 2026-10-15 faster-whisper is
installed without it (requirements-no-deps.in). faster-whisper still
imports ``av`` when it loads; :func:`import_faster_whisper` stands in a
placeholder module when PyAV is absent, and that placeholder fails loudly
if anything ever reaches for it. A WAV in another format is converted by
the system ``ffmpeg``, run as its own program.

On an English-only (``.en``) model, a capture of up to
:data:`SHORT_WINDOW_MAX_AUDIO_SEC` — every spoken command — is decoded on a
:data:`SHORT_WINDOW_SEC` window by :class:`ShortWindowDecoder`, calling
CTranslate2 directly, instead of the 30 s window faster-whisper pads every
call to. Longer captures, multilingual models, and any short decode that
comes back blank, unsure or failed take faster-whisper's own path exactly
as before (``whisper_short_window_enabled``).

A failed load never takes the core down. :func:`load_whisper_client` walks
a short ladder — the configured model/device/compute type, then
``whisper_cpu_fallback_model`` on cpu at int8 — and when every rung fails
the core boots WITHOUT speech recognition: :func:`get_whisper_client` then
raises :class:`SttUnavailableError`, which the streaming layer turns into
a spoken explanation, and :func:`stt_status` tells the dashboard what
happened. Before this, a CUDA default on a machine with no NVIDIA GPU
stopped the core at boot, before it had written the first-run setup code,
so the dashboard that could have fixed the setting could never be claimed.

Every load is local first (``local_files_only=True``): a model already in
the Hugging Face cache loads with no request to huggingface.co, so the
installed revision holds and a load never waits on the network. A model
that isn't on disk is downloaded once, and only while the internet answer
(``INTERNET_ACCESS``) allows it; under ``never`` the load fails with a hint
that says so.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import logging
import os
import shutil
import subprocess
import sys
import time
import types
import wave
import zlib
from dataclasses import dataclass
from typing import Any, Callable, Protocol

import numpy as np

from domovoi import egress, executors
from domovoi.config import settings

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
SAMPLE_WIDTH_BYTES = 2  # int16

# ─── Short-window decoding ─────────────────────────────────────────────
# faster-whisper pads every call's mel spectrogram to 3000 frames (30 s) —
# its chunk_length option doesn't change that — so the encoder, most of a
# CPU decode, does the same work for "stop" as for 29 s of dictation.
# CTranslate2's Whisper encoder takes a shorter input, so a capture of up
# to SHORT_WINDOW_MAX_AUDIO_SEC is decoded on a SHORT_WINDOW_SEC window:
# the same features, zero-padded to 1000 frames instead of 3000. Measured
# with small.en int8 on 8 threads (oneDNN, the backend an AMD CPU gets):
# ~890 ms -> ~230 ms. Command accuracy was equal on the 333-clip corpus of
# clean TTS clips (221 of 252 tier A/B commands). On the same clips made
# far-field (reverberation and noise, 2026-09-30 review) the 10 s window
# changed about 1 command outcome in 10, net -11 to +5 of 252 depending on
# the noise — almost all between a fast path and the LLM route — which is
# why a transcript that would go to the tool model is heard again on the
# 30 s path (:func:`transcribe_full_window`, streaming's second hearing).
# Shorter windows lose accuracy fast (5 s: 158 of 252 tier A/B commands
# right against 221; a window sized to the clip, 161), hence one fixed
# window, and at least a second of it left as padding.
SHORT_WINDOW_SEC = 10
SHORT_WINDOW_MAX_AUDIO_SEC = 9.0
# The window the 30 s path decodes on, for the per-turn record.
FULL_WINDOW_SEC = 30
# faster-whisper's own transcribe() defaults — what the 30 s path runs
# with, so the short decode judges its result by the same rules.
BEAM_SIZE = 5
NO_SPEECH_THRESHOLD = 0.6
LOG_PROB_THRESHOLD = -1.0
COMPRESSION_RATIO_THRESHOLD = 2.4
# A capture of 9 s holds a few dozen tokens of speech; a decode that runs
# to this cap is looping, and goes to the 30 s path (which has the
# temperature fallback this path leaves out).
SHORT_MAX_NEW_TOKENS = 128

# CTranslate2 compute types by where they can run. Asking a CPU for a GPU
# type fails the load ("target device or backend do not support efficient
# float16 computation"), and int16 exists only on the CPU (Intel MKL).
# "fp16" isn't a CTranslate2 name at all, but it's the spelling people
# reach for, so it gets the same GPU-only explanation.
GPU_ONLY_COMPUTE_TYPES = frozenset(
    {"float16", "fp16", "bfloat16", "int8_float16", "int8_bfloat16"}
)
CPU_ONLY_COMPUTE_TYPES = frozenset({"int16"})

# The rung every fallback lands on, whatever the configured device.
FALLBACK_DEVICE = "cpu"
FALLBACK_COMPUTE_TYPE = "int8"


class WhisperClient(Protocol):
    async def transcribe(self, pcm_bytes: bytes) -> str: ...
    async def transcribe_wav_bytes(self, wav_bytes: bytes) -> str: ...


async def transcribe_with_window(client: Any, pcm_bytes: bytes) -> tuple[str, int | None]:
    """``client.transcribe`` plus the mel window (seconds) the transcript
    was decoded on — :data:`SHORT_WINDOW_SEC` or :data:`FULL_WINDOW_SEC` —
    when the client says (the real one does; a stub or a test double
    doesn't, and gets None).

    A VOICE COMMAND's decode (only the satellite turn and the phone's voice
    turn call this): the household's names go with it as a hint
    (domovoi/stt_hints.py), and a transcript that is only that hint coming
    back with nothing said is dropped as blank."""
    from domovoi import stt_hints

    with stt_hints.for_command() as words:
        detailed = getattr(client, "transcribe_with_window", None)
        if callable(detailed):
            text, window = await detailed(pcm_bytes)
        else:
            text, window = await client.transcribe(pcm_bytes), None
    return _drop_hint_echo(text, words, pcm_bytes), window


def _drop_hint_echo(text: str, words: str | None, pcm_bytes: bytes) -> str:
    from domovoi import stt_hints

    if stt_hints.is_prompt_echo(text, words, pcm_bytes):
        log.info("Whisper: the transcript was the hint coming back with nothing said; heard as blank")
        return ""
    return text


def can_decode_full_window(client: Any) -> bool:
    """Whether ``client`` can be asked for the 30 s path by name
    (:func:`transcribe_full_window`) — only one that decodes short captures
    on the short window has a second path to ask for."""
    return callable(getattr(client, "transcribe_full_window", None))


async def transcribe_full_window(client: Any, pcm_bytes: bytes) -> tuple[str, int]:
    """``pcm_bytes`` on faster-whisper's own 30 s path whatever its length:
    the second hearing of a short-window transcript (``streaming``). Only
    for a client :func:`can_decode_full_window` says can. A voice
    command's decode, with the name hint, as :func:`transcribe_with_window`."""
    from domovoi import stt_hints

    with stt_hints.for_command() as words:
        text, window = await client.transcribe_full_window(pcm_bytes)
    return _drop_hint_echo(text, words, pcm_bytes), window


class SttUnavailableError(RuntimeError):
    """Speech recognition failed to load at boot, and stays off until the
    Whisper settings are fixed and the core restarts. The message is the
    load error, for logs; it is not meant to be spoken."""


class WhisperStubClient:
    """Deterministic stub — real load is skipped entirely when USE_STUBS=true."""

    async def transcribe(self, pcm_bytes: bytes) -> str:
        return f"(stub transcribe) {len(pcm_bytes)} bytes"

    async def transcribe_wav_bytes(self, wav_bytes: bytes) -> str:
        return f"(stub transcribe-wav) {len(wav_bytes)} bytes"


def _norm(value: str | None) -> str:
    return (value or "").strip().lower()


def resolve_compute_type(device: str | None, compute_type: str | None) -> str:
    """The CTranslate2 compute type to actually load with.

    ``auto`` (the default) follows the device — int8 on cpu, float16 on
    cuda — and hands anything else (faster-whisper's own ``device=auto``)
    to CTranslate2's ``auto``, which picks the fastest type that device
    supports. An explicit value is used exactly as written, so an install
    whose .env pins ``int8`` or ``float16`` behaves as it always did.
    """
    ct = _norm(compute_type)
    if ct and ct != "auto":
        return ct
    dev = _norm(device)
    if dev == "cpu":
        return "int8"
    if dev.startswith("cuda"):
        return "float16"
    return "auto"


def compute_pair_problem(device: str | None, compute_type: str | None) -> str | None:
    """Why this device + compute type pair can't load, or None when it can.
    User-facing: it is the message the config write rejects with and the
    reason the boot log gives for falling back."""
    dev = _norm(device)
    ct = resolve_compute_type(device, compute_type)
    if dev == "cpu" and ct in GPU_ONLY_COMPUTE_TYPES:
        return (
            f"{ct} is a GPU compute type — it can't run on cpu. Use int8 "
            "on cpu, or auto (int8 on cpu, float16 on cuda)."
        )
    if dev.startswith("cuda") and ct in CPU_ONLY_COMPUTE_TYPES:
        return (
            f"{ct} only runs on a CPU. On cuda use float16, int8 or auto."
        )
    return None


def _physical_cores() -> int | None:
    """Physical core count, or None when psutil can't say (it returns
    None on some virtualised hosts, and may be missing entirely)."""
    try:
        import psutil

        n = psutil.cpu_count(logical=False)
    except Exception:
        return None
    return int(n) if n else None


def resolve_cpu_threads(configured: int | None = None) -> int:
    """How many threads CTranslate2 gets when Whisper runs on the CPU.

    ``configured`` is ``whisper_cpu_threads`` (read from settings when not
    given). A positive value is used as written. ``0`` (the default) means
    one thread per PHYSICAL core — the encoder is dense matrix work, and a
    second hyperthread on the same core adds little but contention — and
    where that can't be read, half the logical count. Never below 1.

    faster-whisper's own default is 4 threads on any machine, which is what
    every CPU host ran before this setting existed: on the 8-core Domovoi
    server half the cores sat idle while a person waited for a transcript.
    """
    n = settings.whisper_cpu_threads if configured is None else configured
    try:
        n = int(n)
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        return n
    auto = _physical_cores() or (os.cpu_count() or 2) // 2
    return max(1, auto)


_NOT_CACHED_PHRASES = (
    "cannot find the requested files in the local cache",
    "cannot find an appropriate cached snapshot folder",
    "outgoing traffic has been disabled",
)


def model_not_cached(exc: BaseException) -> bool:
    """True when a Whisper load failed only because the model isn't in the
    local Hugging Face cache (a ``local_files_only`` / offline load of a
    model that was never downloaded): ``LocalEntryNotFoundError`` anywhere in
    the cause/context chain, or its message family."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if type(cur).__name__ == "LocalEntryNotFoundError":
            return True
        msg = str(cur).lower()
        if any(p in msg for p in _NOT_CACHED_PHRASES):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def pinned_snapshot_dir(model: str) -> str | None:
    """A cached model that a local-only load by NAME can't find: one pinned
    by commit (``huggingface_hub.snapshot_download(revision=<sha>)``, what
    the Windows installer's pin does) writes ``snapshots/<sha>`` but no
    ``refs/main``, and a load by name looks up ``refs/main``. When the
    model's cache holds exactly ONE snapshot and no ``refs/main``, that
    snapshot's directory — loaded as a local path, with no Hugging Face
    request — is the pinned revision. None otherwise (the normal layout
    loads by name; several snapshots are ambiguous)."""
    from domovoi import whisper_cache

    repo = whisper_cache.repo_dir(model)
    if repo is None:
        return None
    try:
        if (repo / "refs" / "main").is_file():
            return None
    except OSError:
        return None
    dirs = whisper_cache.snapshot_dirs(model)
    if len(dirs) != 1:
        return None
    return str(dirs[0])


def _is_local_model_path(model: str) -> bool:
    """A model given as a directory on disk: faster-whisper loads it as-is,
    so there is nothing to download and nothing to retry."""
    try:
        return os.path.isdir(model)
    except (TypeError, ValueError):
        return False


def _load_hint(model: str, device: str, compute_type: str, exc: Exception) -> str:
    """Turn a Whisper load failure into an actionable message.

    The two failures that actually happen in the field are a CUDA config on
    a machine that can't do CUDA, and a GPU compute type on a CPU device.
    Both surface as opaque library errors, so name the fix here rather than
    making the operator find it in the docs.
    """
    detail = f"{type(exc).__name__}: {exc}"
    base = (
        f"Whisper failed to load (model={model} device={device} "
        f"compute={compute_type}). {detail}"
    )
    if model_not_cached(exc) and not egress.internet_allowed():
        return (
            f"{base}\n"
            f"  The model isn't downloaded, and {egress.TURNED_OFF_REASON}. "
            "Download it while online (docs/INTERNET.md, Before you "
            "disconnect), or pick a model that is already on disk."
        )
    if device == "cuda":
        return (
            f"{base}\n"
            "  If this machine has no NVIDIA GPU, set whisper_device=cpu "
            "(whisper_compute_type=auto then runs int8) in the dashboard "
            "gear -> Advanced, then restart. See docs/CPU_HOST.md.\n"
            "  If it does have one, the CUDA runtime wheels are a separate "
            'extra as of 1.0: pip install -e ".[real-clients,cuda]"'
        )
    if device == "cpu" and compute_type in GPU_ONLY_COMPUTE_TYPES:
        return (
            f"{base}\n"
            f"  {compute_type} is a GPU compute type. On CPU use "
            "whisper_compute_type=int8 or auto. See docs/CPU_HOST.md."
        )
    return base


def compression_ratio(text: str) -> float:
    """faster-whisper's repetition measure: how well the text compresses.
    Above :data:`COMPRESSION_RATIO_THRESHOLD` it is looping."""
    raw = text.encode("utf-8")
    return len(raw) / len(zlib.compress(raw)) if raw else 0.0


#: faster-whisper's cap on hotword tokens (max_length 448 // 2 - 1).
HOTWORD_MAX_TOKENS = 223


@dataclass(frozen=True)
class ShortDecode:
    """One short-window decode, with what faster-whisper would judge it by."""

    text: str
    avg_logprob: float
    no_speech_prob: float
    # Ended on its own end-of-text rather than at SHORT_MAX_NEW_TOKENS.
    complete: bool

    @property
    def verdict(self) -> str:
        """``ok`` (use it), ``blank`` (no speech in it) or ``unsure`` —
        faster-whisper's own thresholds, one of them applied more strictly:

        * no speech when ``no_speech_prob`` is above 0.6 and the average
          log-probability isn't above -1.0 (faster-whisper skips such a
          window, and never retries it at a higher temperature);
        * unsure when ``no_speech_prob`` is above 0.6 at all. faster-whisper
          would keep such a window on a good enough log-probability, but on
          the short window that is how noise with nobody talking comes back
          as "you": every noise-only capture tried did it, while no spoken
          command in the 333-clip corpus got above 0.3. The 30 s window gets
          the say instead, so a noise capture ends as it did before;
        * unsure when the text is repetitive (compression ratio above 2.4)
          or unlikely (average log-probability below -1.0) — where
          faster-whisper would decode again at a higher temperature — or
          when the decode ran to the token cap;
        * and blank when what is left holds no letter or digit.

        Anything but ``ok`` sends the capture to the 30 s path.
        """
        if self.no_speech_prob > NO_SPEECH_THRESHOLD:
            return "blank" if self.avg_logprob <= LOG_PROB_THRESHOLD else "unsure"
        if (
            not self.complete
            or self.avg_logprob < LOG_PROB_THRESHOLD
            or compression_ratio(self.text) > COMPRESSION_RATIO_THRESHOLD
        ):
            return "unsure"
        if not any(ch.isalnum() for ch in self.text):
            return "blank"
        return "ok"


class ShortWindowDecoder:
    """Decode a short capture on a :data:`SHORT_WINDOW_SEC` mel window by
    calling CTranslate2's Whisper directly (see the constants above).
    English-only (``.en``) models only: a multilingual model detects the
    language from the same window, and on a short one that goes wrong
    (multilingual tiny: "Resume the music." came back half in Cyrillic,
    "Stop." as "Ciao!", and commands repeated themselves; tier A/B
    commands right fell from 211 to 175 of 252), so those keep the 30 s
    window (:meth:`for_model` refuses them).

    What faster-whisper's ``transcribe(path, beam_size=5)`` does for the
    first (and, for a command, only) window, and what this keeps:

    * the features: the same extractor, the capture's own frames, then
      zero padding — to 1000 frames here instead of 3000;
    * the decode: English, beam 5, patience 1, no length or repetition
      penalty, blank and non-speech tokens suppressed (faster-whisper's
      own list);
    * the text: every text token decoded, stripped — what joining a
      single window's segments gives.

    And what it leaves out, on purpose:

    * the temperature fallback — a result faster-whisper would decode again
      at a higher temperature is ``unsure`` here, and the caller takes the
      30 s path, fallback and all (:attr:`ShortDecode.verdict`);
    * timestamp tokens — a command is one segment, and decoding without
      them is the ``<|notimestamps|>`` prompt, a few tokens fewer;
    * the temp WAV and PyAV decode — the PCM is converted in memory, the
      same int16 → float32 scaling.

    Built by :meth:`for_model` from a loaded ``faster_whisper.WhisperModel``;
    the parts are injectable so the logic tests without faster-whisper.
    """

    def __init__(
        self,
        *,
        feature_extractor: Callable[[np.ndarray], np.ndarray],
        model: Any,
        encode: Callable[[np.ndarray], Any],
        tokenizer: Any,
        hop_length: int = 160,
        sample_rate: int = SAMPLE_RATE,
    ) -> None:
        self._features = feature_extractor
        self._model = model
        self._encode = encode
        self._tok = tokenizer
        self.hop_length = int(hop_length)
        self.frames = int(SHORT_WINDOW_SEC * sample_rate) // self.hop_length
        self.max_samples = int(SHORT_WINDOW_MAX_AUDIO_SEC * sample_rate)
        self._prompt = [*tokenizer.sot_sequence, tokenizer.no_timestamps]
        # faster-whisper's get_suppressed_tokens for suppress_tokens=[-1].
        ids = set(tokenizer.non_speech_tokens)
        ids.update((tokenizer.transcribe, tokenizer.translate, tokenizer.sot,
                    tokenizer.sot_prev, tokenizer.sot_lm, tokenizer.no_speech))
        self._suppress = sorted(i for i in ids if isinstance(i, int))

    @classmethod
    def for_model(cls, whisper_model: Any) -> "ShortWindowDecoder":
        """The decoder for a loaded ``faster_whisper.WhisperModel``.
        Raises ValueError for a multilingual model (see above)."""
        if whisper_model.model.is_multilingual:
            raise ValueError(
                "short-window decoding is for English-only (.en) models; a "
                "multilingual model keeps the 30 s window"
            )
        import_faster_whisper()
        from faster_whisper.tokenizer import Tokenizer

        fe = whisper_model.feature_extractor
        return cls(
            feature_extractor=fe,
            model=whisper_model.model,
            encode=whisper_model.encode,
            tokenizer=Tokenizer(whisper_model.hf_tokenizer, False),
            hop_length=int(getattr(fe, "hop_length", 160) or 160),
            sample_rate=int(getattr(fe, "sampling_rate", SAMPLE_RATE) or SAMPLE_RATE),
        )

    def prompt_for(self, hotwords: str | None) -> list[int]:
        """The decoder prompt: with ``hotwords``, ``<|startofprev|>`` and
        their tokens (at most 223, faster-whisper's cap) before the usual
        start-of-transcript sequence."""
        if not hotwords or not hotwords.strip():
            return self._prompt
        words = list(self._tok.encode(" " + hotwords.strip()))[: HOTWORD_MAX_TOKENS]
        return [self._tok.sot_prev, *words, *self._prompt]

    def fits(self, pcm_bytes: bytes) -> bool:
        """Whether a capture this long is decoded here."""
        return 0 < len(pcm_bytes) // SAMPLE_WIDTH_BYTES <= self.max_samples

    def window_features(self, audio: np.ndarray) -> np.ndarray:
        """The capture's own mel frames, zero-padded to the window. The
        extractor may return frames past the audio (older faster-whisper
        pads the waveform itself); only the audio's are kept, exactly the
        slice faster-whisper's first window takes."""
        feats = np.asarray(self._features(audio))
        content = min(len(audio) // self.hop_length, feats.shape[-1], self.frames)
        out = np.zeros((feats.shape[0], self.frames), dtype=np.float32)
        out[:, :content] = feats[:, :content]
        return out

    def decode(self, pcm_bytes: bytes, hotwords: str | None = None) -> ShortDecode:
        """Decode one capture (16 kHz mono int16). Raises whatever
        CTranslate2 raises; the caller falls back on any exception.
        ``hotwords``: words to expect, put in the previous-text slot exactly
        as faster-whisper's own ``get_prompt`` does for its ``hotwords``."""
        audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        encoded = self._encode(self.window_features(audio))
        prompt = self.prompt_for(hotwords)
        result = self._model.generate(
            encoded,
            [prompt],
            beam_size=BEAM_SIZE,
            patience=1,
            length_penalty=1,
            repetition_penalty=1,
            no_repeat_ngram_size=0,
            max_length=len(prompt) + SHORT_MAX_NEW_TOKENS,
            return_scores=True,
            return_no_speech_prob=True,
            suppress_blank=True,
            suppress_tokens=self._suppress,
        )[0]
        ids = list(result.sequences_ids[0])
        n = len(ids)
        # faster-whisper's recovery of the average log-probability from
        # CTranslate2's length-normalised score (length_penalty 1).
        avg_logprob = float(result.scores[0]) * n / (n + 1)
        return ShortDecode(
            text=self._tok.decode(ids).strip(),
            avg_logprob=avg_logprob,
            no_speech_prob=float(result.no_speech_prob),
            complete=n < SHORT_MAX_NEW_TOKENS - 1,
        )


def _ctranslate2_version() -> str:
    try:
        import ctranslate2

        return str(ctranslate2.__version__)
    except Exception:
        return "unknown"


def _no_pyav_module() -> types.ModuleType:
    """A stand-in for PyAV: importable, and every use of it raises."""
    mod = types.ModuleType("av")
    mod.__spec__ = importlib.machinery.ModuleSpec("av", None)

    def __getattr__(name: str) -> Any:
        # AttributeError, not ImportError: code that walks sys.modules
        # probes modules with getattr(mod, "__file__", None) and the like.
        raise AttributeError(
            f"av.{name}: PyAV is not installed. Domovoi gives faster-whisper "
            "audio arrays, never files, so nothing should reach for it"
        )

    mod.__getattr__ = __getattr__  # type: ignore[method-assign]
    return mod


def import_faster_whisper() -> Any:
    """``faster_whisper``, imported without PyAV. Its audio module imports
    ``av`` at load time but uses it only to decode a file or a file-like
    object, which Domovoi never passes (:func:`pcm_to_float32`). With PyAV
    installed (an older install keeps it) the real one is used."""
    if importlib.util.find_spec("av") is None:      # absent, or blocked (None in sys.modules)
        sys.modules["av"] = _no_pyav_module()
    import faster_whisper

    return faster_whisper


def pcm_to_float32(pcm_bytes: bytes) -> np.ndarray:
    """16 kHz mono int16 PCM as the float32 array faster-whisper decodes
    audio to: each sample / 32768."""
    return np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0


def wav_to_float32(wav_bytes: bytes) -> np.ndarray:
    """A WAV file's audio as 16 kHz mono float32. A 16 kHz mono 16-bit WAV
    is read directly; anything else is converted to that by ``ffmpeg``
    (channels averaged, resampled, then the same 1/32768 scaling), which
    is what faster-whisper's own decoder did with PyAV."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            if (wf.getframerate(), wf.getnchannels(), wf.getsampwidth()) == (SAMPLE_RATE, 1, SAMPLE_WIDTH_BYTES):
                return pcm_to_float32(wf.readframes(wf.getnframes()))
    except (wave.Error, EOFError):
        pass                               # not plain PCM (float, extensible ...): ffmpeg reads it
    exe = shutil.which("ffmpeg")
    if exe is None:
        raise RuntimeError("this WAV is not 16 kHz mono 16-bit, and converting it needs ffmpeg on PATH")
    proc = subprocess.run(
        [exe, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
         "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"],
        input=wav_bytes, capture_output=True, timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg could not read the WAV: "
                           + (proc.stderr or b"").decode("utf-8", "replace").strip()[-200:])
    return pcm_to_float32(proc.stdout)


# Whisper's timestamp tokens: <|0.00|> to <|30.00|> in 0.02 s steps.
TIMESTAMP_TOKENS = 1501


class FasterWhisperClient:
    """Wraps `faster_whisper.WhisperModel` with an async interface.

    The model load is synchronous (and slow — ~30 s first run for large-v3).
    Transcription runs in a threadpool so it doesn't block the event loop.
    A short capture goes to the :class:`ShortWindowDecoder` first (see the
    module docstring); ``short_window`` is None when this CTranslate2 can't
    run one, and then every capture takes the 30 s path.
    """

    def __init__(self, model: str, device: str, compute_type: str) -> None:
        # Import lazily so USE_STUBS=true doesn't require faster-whisper installed.
        WhisperModel = import_faster_whisper().WhisperModel

        # CPU threads only on a cpu device (whisper_cpu_threads). On cuda
        # the argument is left out, exactly as before, so a GPU host loads
        # the same way it always did.
        kwargs: dict[str, Any] = {"device": device, "compute_type": compute_type}
        self.cpu_threads: int | None = None
        if _norm(device) == "cpu":
            self.cpu_threads = resolve_cpu_threads()
            kwargs["cpu_threads"] = self.cpu_threads
        log.info(
            "loading Whisper model=%s device=%s compute=%s%s", model, device, compute_type,
            f" cpu_threads={self.cpu_threads}" if self.cpu_threads else "",
        )
        # Local cache first, on every answer (B6): a cached model loads with
        # no Hugging Face request at all — not even the revision check
        # faster-whisper otherwise makes on every load — so the installed
        # revision is the one that keeps loading. Only a model that isn't on
        # disk yet is downloaded, once, and only when the internet answer
        # allows it.
        try:
            self._model = WhisperModel(model, local_files_only=True, **kwargs)
        except Exception as e:
            pinned = (
                None if _is_local_model_path(model) or not model_not_cached(e)
                else pinned_snapshot_dir(model)
            )
            if pinned is not None:
                # Cached by commit (no refs/main): load that snapshot as a
                # local path — the pinned revision, no request, any answer.
                log.info("Whisper: loading %s from its pinned snapshot %s", model, pinned)
                try:
                    self._model = WhisperModel(pinned, **kwargs)
                except Exception as e2:
                    raise RuntimeError(_load_hint(model, device, compute_type, e2)) from e2
                log.info("Whisper ready")
                self.short_window = self._load_short_window()
                return
            if (
                _is_local_model_path(model)
                or not model_not_cached(e)
                or not egress.internet_allowed()
            ):
                raise RuntimeError(_load_hint(model, device, compute_type, e)) from e
            log.info(
                "Whisper: model %s isn't in the local cache; downloading it (one time)",
                model,
            )
            try:
                self._model = WhisperModel(model, **kwargs)
            except Exception as e2:
                raise RuntimeError(_load_hint(model, device, compute_type, e2)) from e2
        log.info("Whisper ready")
        self.short_window: ShortWindowDecoder | None = self._load_short_window()

    def _load_short_window(self) -> ShortWindowDecoder | None:
        """Build the short-window decoder and run it once on a second of
        silence: that proves this CTranslate2 takes a window shorter than
        3000 frames (4.x does; the check keeps an older or odd build on the
        30 s path instead of failing turns), and it warms the encoder for
        the window's shape so the first command after a boot doesn't pay
        for it. Built whatever ``whisper_short_window_enabled`` says, so
        the setting applies without a restart."""
        t0 = time.perf_counter()
        if getattr(getattr(self._model, "model", None), "is_multilingual", False) is True:
            log.info(
                "Whisper: multilingual model — every capture decodes on the 30 s "
                "window (short-window decoding is for English-only .en models)"
            )
            return None
        try:
            short = ShortWindowDecoder.for_model(self._model)
        except Exception as e:
            log.warning(
                "Whisper: short-window decoding is unavailable: %s: %s. Every "
                "capture uses the 30 s window.", type(e).__name__, e,
            )
            return None
        try:
            short.decode(bytes(SAMPLE_RATE * SAMPLE_WIDTH_BYTES))
        except Exception as e:
            log.warning(
                "Whisper: short-window decoding is unavailable (ctranslate2 %s): "
                "%s: %s. Every capture uses the 30 s window.",
                _ctranslate2_version(), type(e).__name__, e,
            )
            return None
        log.info(
            "Whisper: short-window decoding ready — captures up to %.0f s decode "
            "on a %d s window (warm-up %d ms)",
            SHORT_WINDOW_MAX_AUDIO_SEC, SHORT_WINDOW_SEC,
            int((time.perf_counter() - t0) * 1000),
        )
        return short

    async def transcribe(self, pcm_bytes: bytes) -> str:
        """Transcribe raw 16 kHz mono int16 PCM bytes."""
        text, _window = await executors.run("speech", self._transcribe_pcm_sync, pcm_bytes)
        return text

    async def transcribe_with_window(self, pcm_bytes: bytes) -> tuple[str, int]:
        """:meth:`transcribe`, plus the window (seconds) the text came from."""
        return await executors.run("speech", self._transcribe_pcm_sync, pcm_bytes)

    async def transcribe_full_window(self, pcm_bytes: bytes) -> tuple[str, int]:
        """The 30 s path, even for a capture the short window would take."""
        text = await executors.run("speech", self._transcribe_full_sync, pcm_bytes)
        return text, FULL_WINDOW_SEC

    async def transcribe_wav_bytes(self, wav_bytes: bytes) -> str:
        """Transcribe a complete WAV file's bytes."""
        return await executors.run("speech", self._transcribe_wav_sync, wav_bytes)

    def _transcribe_pcm_sync(self, pcm_bytes: bytes) -> tuple[str, int]:
        """The short window when it applies and its result is usable,
        else faster-whisper's 30 s path. Returns (text, window seconds)."""
        short = self.short_window
        if short is not None and settings.whisper_short_window_enabled and short.fits(pcm_bytes):
            try:
                from domovoi import stt_hints

                hint = stt_hints.current()
                try:
                    result = short.decode(pcm_bytes, hint) if hint else short.decode(pcm_bytes)
                except TypeError:
                    result = short.decode(pcm_bytes)      # a decoder that takes no hint
            except Exception as e:
                log.warning(
                    "Whisper: short-window decode failed (%s: %s); using the 30 s window",
                    type(e).__name__, e,
                )
            else:
                executors.note_decode()
                verdict = result.verdict
                if verdict == "ok":
                    return result.text, SHORT_WINDOW_SEC
                log.info(
                    "Whisper: short-window decode came back %s (%.1f s of audio, "
                    "avg_logprob %.2f, no_speech %.2f); using the 30 s window",
                    verdict, len(pcm_bytes) / (SAMPLE_RATE * SAMPLE_WIDTH_BYTES),
                    result.avg_logprob, result.no_speech_prob,
                )
        return self._transcribe_full_sync(pcm_bytes), FULL_WINDOW_SEC

    def _transcribe_full_sync(self, pcm_bytes: bytes) -> str:
        return self._run_model(pcm_to_float32(pcm_bytes))

    def _transcribe_wav_sync(self, wav_bytes: bytes) -> str:
        return self._run_model(wav_to_float32(wav_bytes))

    def _run_model(self, audio: np.ndarray) -> str:
        # without_timestamps: with timestamps on, the library moves through
        # the audio by the last timestamp the model wrote. A window that
        # comes back as two "0.00" timestamps (music does it) moves by 0
        # and, at temperature 0, decodes the same window the same way
        # forever: the speech thread never returns and the room's turns all
        # time out until a restart (incident 2026-11-12/13). Without them
        # every window moves on by its full length, so the call ends. Only
        # the text is used here; the short window decodes this way already.
        # The timestamp tokens are also suppressed: the library's splitter
        # treats two in a row as "move by 0" whatever the option says, so
        # the model must not be able to write them at all.
        from domovoi import stt_hints

        extra: dict[str, Any] = {}
        hint = stt_hints.current()
        if hint:
            # Only a voice command's decode carries it (stt_hints.for_command):
            # faster-whisper 1.2.1's hotwords, its previous-text slot.
            extra["hotwords"] = hint
        try:
            segments, _info = self._model.transcribe(
                audio, beam_size=5, without_timestamps=True,
                suppress_tokens=self._suppress_tokens(), **extra,
            )
        except TypeError:
            if not extra:
                raise
            # A faster-whisper without hotwords (before 1.0): no hint.
            segments, _info = self._model.transcribe(
                audio, beam_size=5, without_timestamps=True,
                suppress_tokens=self._suppress_tokens(),
            )
        text = " ".join(seg.text.strip() for seg in segments).strip()
        executors.note_decode()
        return text

    def _suppress_tokens(self) -> list[int]:
        """The library's default suppression (``-1``: its non-speech
        symbols) plus every timestamp token, worked out once from the
        model's own vocabulary. If the vocabulary can't be read, only the
        default (``without_timestamps`` still applies)."""
        cached = getattr(self, "_suppress_cache", None)
        if cached is not None:
            return cached
        ids = [-1]
        try:
            # The tokenizer file stops short of the timestamp tokens (its
            # vocabulary size ends at them), so they are counted, not
            # looked up: 1501 of them (0.00 to 30.00 s in 0.02 s steps)
            # straight after <|notimestamps|>, in every Whisper model.
            first = int(self._model.hf_tokenizer.token_to_id("<|notimestamps|>")) + 1
            ids += list(range(first, first + TIMESTAMP_TOKENS))
        except Exception as e:  # noqa: BLE001 - a missing vocabulary must not stop decoding
            log.warning("Whisper: couldn't list the timestamp tokens (%s: %s)", type(e).__name__, e)
        self._suppress_cache = ids
        return ids


_client: WhisperClient | None = None
# What the last load did — see stt_status(). None until something loads.
_status: dict[str, Any] | None = None

# Error text is shown on the dashboard; a library traceback can run long.
# Room for both rungs' messages (each carries its fix hint).
_MAX_ERROR_CHARS = 1500


def _configured() -> dict[str, Any]:
    return {
        "model": settings.whisper_model,
        "device": settings.whisper_device,
        "compute_type": settings.whisper_compute_type,
        "compute_type_resolved": resolve_compute_type(
            settings.whisper_device, settings.whisper_compute_type
        ),
    }


def _status_doc(
    state: str,
    *,
    loaded: tuple[str, str, str] | None = None,
    fallback_reason: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "state": state,
        "configured": _configured(),
        "loaded": (
            {"model": loaded[0], "device": loaded[1], "compute_type": loaded[2]}
            if loaded else None
        ),
        "fallback_reason": fallback_reason[:_MAX_ERROR_CHARS] if fallback_reason else None,
        "error": error[:_MAX_ERROR_CHARS] if error else None,
    }


def _cuda_device_count() -> int | None:
    """How many CUDA devices CTranslate2 can see, or None when it can't be
    asked (CTranslate2 missing, or the probe itself failed) — in which case
    the load just tries. 0 means CTranslate2 reaches no GPU at all (no
    NVIDIA card, or no driver), and a cuda load would fail the same way."""
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return None


def _load_real_client() -> WhisperClient | None:
    """Walk the load ladder once and record the outcome. Never raises.

    1. The configured model/device/compute type (``auto`` resolved) —
       skipped when it asks for cuda and CTranslate2 sees no CUDA device.
    2. On failure, ``whisper_cpu_fallback_model`` on cpu at int8 — unless
       that is exactly what step 1 just tried, or faster-whisper itself is
       missing (every rung would fail the same way).
    3. Otherwise no STT: the core runs, turns get a spoken explanation.
    """
    global _client, _status

    model = settings.whisper_model
    device = settings.whisper_device
    compute = resolve_compute_type(device, settings.whisper_compute_type)

    # Bootstrap DLLs first on Windows. Safe to call repeatedly (cached).
    from domovoi.bootstrap import register_nvidia_dlls

    register_nvidia_dlls()

    log.info(
        "Whisper: loading the configured model=%s device=%s compute=%s "
        "(whisper_compute_type=%s)",
        model, device, compute, settings.whisper_compute_type,
    )
    problem = compute_pair_problem(device, compute)
    if problem:
        # Tried anyway — CTranslate2 decides, and a version that quietly
        # converts keeps working — but the reason is on record if it fails.
        log.warning("Whisper: the configured pair looks wrong: %s", problem)
    if _norm(device).startswith("cuda") and _cuda_device_count() == 0:
        # faster-whisper downloads the model BEFORE it touches the device,
        # so trying anyway would pull every byte of (by default) large-v3
        # just to fail on a machine with no NVIDIA GPU — minutes of boot
        # with the core's port still closed. Skip straight to the fallback.
        first_error = (
            f"Whisper not loaded (model={model} device={device} "
            f"compute={compute}): CTranslate2 sees no CUDA device, so this "
            "machine has no NVIDIA GPU or its driver isn't installed.\n"
            "  Set whisper_device=cpu (whisper_compute_type=auto then runs "
            "int8) in the dashboard gear -> Advanced, then restart. See "
            "docs/CPU_HOST.md."
        )
        log.error("Whisper: %s", first_error)
    else:
        try:
            _client = FasterWhisperClient(model=model, device=device, compute_type=compute)
            _status = _status_doc("ok", loaded=(model, device, compute))
            return _client
        except ImportError as e:
            reason = (
                f"faster-whisper is not installed ({e}). Install the real clients: "
                'pip install -e ".[real-clients]"'
            )
            log.error("Whisper: %s", reason)
            return _mark_unavailable(reason)
        except Exception as e:
            first_error = str(e)
            log.error("Whisper: the configured model failed to load: %s", first_error)

    fb_model = (settings.whisper_cpu_fallback_model or "").strip()
    rung = (fb_model, FALLBACK_DEVICE, FALLBACK_COMPUTE_TYPE)
    if not fb_model:
        log.error("Whisper: no whisper_cpu_fallback_model set — nothing to fall back to")
        return _mark_unavailable(first_error)
    if (model.strip(), _norm(device), compute) == rung:
        log.error(
            "Whisper: the configured model IS the cpu fallback (%s on cpu, int8) "
            "— nothing left to try", fb_model,
        )
        return _mark_unavailable(first_error)

    log.warning(
        "Whisper: falling back to model=%s device=%s compute=%s "
        "(whisper_cpu_fallback_model)", *rung,
    )
    try:
        _client = FasterWhisperClient(model=rung[0], device=rung[1], compute_type=rung[2])
    except Exception as e:
        log.error("Whisper: the cpu fallback failed to load too: %s", e)
        return _mark_unavailable(f"{first_error}\nFallback {fb_model} on cpu (int8): {e}")
    _status = _status_doc("fallback", loaded=rung, fallback_reason=first_error)
    log.warning(
        "Whisper: running on the cpu fallback (%s, int8). Speech works, but "
        "the configured Whisper (%s on %s, %s) did not load — fix it on the "
        "dashboard (gear -> Advanced -> Speech-to-text) and restart.",
        fb_model, model, device, compute,
    )
    return _client


def _mark_unavailable(error: str) -> None:
    global _client, _status
    _client = None
    _status = _status_doc("unavailable", error=error)
    log.error(
        "Whisper: speech recognition is UNAVAILABLE. The core is up and the "
        "dashboard works, but satellites can't be understood until the "
        "Whisper settings are fixed (gear -> Advanced -> Speech-to-text) "
        "and the core restarts. The Models page shows the error."
    )
    return None


def load_whisper_client() -> WhisperClient | None:
    """Load Whisper (stub under USE_STUBS) and return the client, or None
    when every rung of the ladder failed. Never raises — boot calls this
    and must carry on either way."""
    global _client, _status
    if settings.use_stubs:
        _client = WhisperStubClient()
        _status = _status_doc("stub")
        return _client
    try:
        local = _load_real_client()
    except Exception as e:  # pragma: no cover — the ladder catches its own
        log.exception("Whisper: load raised unexpectedly")
        local = _mark_unavailable(f"{type(e).__name__}: {e}")
    return _with_remote(local)


# The remote speech service in front of the local Whisper, when
# whisper_remote_url names one (clients/whisper_remote.py); else None.
_remote: Any = None
# Why whisper_remote_url was not used (a URL it refuses), for the status.
_remote_error: str | None = None


def _with_remote(local: WhisperClient | None) -> WhisperClient | None:
    """``local`` alone when no remote service is configured — every
    install that doesn't set ``whisper_remote_url`` — else the remote
    service in front of it. The local ladder has already run either way,
    so the local Whisper is loaded and ready to hear a turn the service
    doesn't answer."""
    global _client, _remote, _remote_error
    _remote, _remote_error = None, None
    if not (settings.whisper_remote_url or "").strip():
        return local
    from domovoi.clients import whisper_remote

    try:
        wrapped = whisper_remote.build_from_settings(local)
    except ValueError as e:
        _remote_error = str(e)
        log.error("Whisper: whisper_remote_url is not used: %s. Turns are heard locally.", e)
        return local
    _remote = wrapped
    _client = wrapped
    return wrapped


def for_turn(client: Any) -> Any:
    """``client`` for one voice turn: with a remote speech service in
    front (clients/whisper_remote.py), the engine that hears the turn is
    chosen once, here, and every decode of the turn (the early one, the
    final one, the second hearing) goes to it. Any other client is
    returned as it is."""
    if _remote is not None and client is _remote:
        return _remote.for_turn()
    return client


def get_whisper_client() -> WhisperClient:
    """The loaded client. The core loads it at boot; a first call before
    that loads it here. Raises :class:`SttUnavailableError` once a load
    has failed — without retrying, since a retry is another full model
    load inside somebody's voice turn."""
    if _client is not None:
        return _client
    if _status is None or _status.get("state") != "unavailable":
        client = load_whisper_client()
        if client is not None:
            return client
    raise SttUnavailableError(
        (_status or {}).get("error") or "speech recognition is unavailable"
    )


def stt_status() -> dict[str, Any]:
    """What speech recognition is running on, for the dashboard.

    ``state`` is ``ok`` (the configured model loaded), ``fallback`` (the
    cpu fallback model loaded instead; ``fallback_reason`` says why),
    ``unavailable`` (nothing loaded; ``error`` says why), ``stub`` (tests)
    or ``not_loaded`` (nothing has asked yet). ``configured`` is the
    settings as the core read them at boot; ``loaded`` is what is
    actually transcribing."""
    if _status is None:
        return _status_doc("not_loaded")
    doc = {**_status, "configured": dict(_status["configured"])}
    # Only when a remote service is configured: every other install's
    # status is exactly what it always was. ``state`` stays the LOCAL
    # ladder's; ``engine.active`` says who hears the turns.
    eng = engine_status()
    if eng is not None:
        doc["engine"] = eng
    return doc


def engine_status() -> dict[str, Any] | None:
    """The remote speech service's state (``clients/whisper_remote.py``
    ``FallbackWhisperClient.engine_doc``), or None when none is
    configured. A URL the core refused reports ``active: local`` with the
    reason."""
    if _remote is not None:
        return _remote.engine_doc()
    if _remote_error is not None:
        return {"configured": "host", "active": "local", "host_state": "refused",
                "last_error": _remote_error}
    return None


def short_window_active() -> bool | None:
    """Whether short captures are decoded on the short window right now:
    the setting is on and the loaded model could run one. None when no
    real model is loaded (a stub, or nothing yet)."""
    if not hasattr(_client, "short_window"):
        return None
    return bool(settings.whisper_short_window_enabled and _client.short_window is not None)


def whisper_runtime() -> dict[str, Any]:
    """What is transcribing right now, flat, for the per-turn timing record
    and the latency summary: ``{state, model, device, compute_type,
    cpu_threads, short_window}``. The model fields are None unless
    something loaded (``stub`` included); ``cpu_threads`` is None off the
    cpu, and for a client that doesn't report one; ``short_window`` is
    :func:`short_window_active`."""
    st = stt_status()
    loaded = st.get("loaded") or {}
    threads = getattr(_client, "cpu_threads", None)
    doc = {
        "state": st.get("state"),
        "model": loaded.get("model"),
        "device": loaded.get("device"),
        "compute_type": loaded.get("compute_type"),
        "cpu_threads": threads if isinstance(threads, int) else None,
        "short_window": short_window_active(),
    }
    if _remote is not None:
        # Who heard the latest call (before any: who would hear the next).
        engine = _remote.last_engine or _remote.active
        doc["engine"] = engine
        # Why the latest call was heard locally (gpu_shared_llm_busy: the
        # shared graphics chip was generating), None when the host heard it.
        doc["engine_reason"] = _remote.last_reason if _remote.last_engine else None
        if engine == "host":
            doc.update(model=_remote.remote.model, device="host", compute_type="remote",
                       cpu_threads=None)
    return doc


# Backward-compat alias used by existing code.
whisper_client: WhisperClient = WhisperStubClient()  # replaced at startup in main.py
