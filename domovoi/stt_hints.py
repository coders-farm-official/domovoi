"""The household's names, and a few command words, as a hint to speech-to-text
(1.6.0, calls testing).

Real Whisper dropped or mangled household names in commands: "Call Amber
C." came back "Call and proceed.", a slow "Call Joe J R." came back "Call
dojr.". Whisper can be told words to expect: faster-whisper's ``hotwords``
(1.2.1, pinned; it goes into the decoder's previous-text slot, as its own
``get_prompt`` builds it) and whisper.cpp's ``prompt`` (the remote speech
service, clients/whisper_remote.py). Here:

* :func:`hotwords` — the household's people's full names and room names,
  from what ``handlers/shared/house_names`` last read (refreshed in the
  background once a minute, so a new person or room is in within a
  minute), capped at :data:`MAX_NAMES` names and :data:`MAX_CHARS`
  characters so a decode doesn't grow;
* :func:`for_command` — sets them for the decodes of ONE voice command
  (``clients.whisper.transcribe_with_window`` / ``transcribe_full_window``,
  which only the satellite turn and the phone's voice turn use). Chat-video
  transcription and every other audio never gets them;
* :func:`is_prompt_echo` — Whisper's known failure: on silence or noise a
  prompt comes back as the transcript. A transcript that is the hint list,
  or a run of it, from near-silent audio, is dropped as blank; a lone
  command word is dropped when the audio holds no speech
  (:func:`has_speech_evidence`).

``stt_name_hints_enabled`` (default on) turns it all off. The names are
household data: nothing here logs them (counts only).
"""

from __future__ import annotations

import contextvars
import math
import re
from array import array
from typing import Any

from domovoi.config import settings

#: The command words said most, ahead of the names: "play" was heard as
#: "clay" and "stay" in a real house. Kept short on purpose.
COMMAND_WORDS = ("Play", "Pause", "Skip", "Stop")
#: At most this many names in the hint.
MAX_NAMES = 30
#: And at most this many characters (well under Whisper's 223-token cap).
MAX_CHARS = 240
#: A capture this quiet (RMS, dBFS) is near-silence for the echo rule.
QUIET_DBFS = -50.0
#: Speech evidence (:func:`has_speech_evidence`): at least this many 30 ms
#: frames ...
SPEECH_MIN_FRAMES = 4
#: ... this far above the capture's own quiet level (steady noise varies
#: by a decibel or two; a word stands well clear of it) ...
SPEECH_ABOVE_FLOOR_DB = 6.0
#: ... and not below this, so faint ticks in digital silence don't count.
SPEECH_MIN_DBFS = -65.0
_FRAME_SAMPLES = 480

_HOTWORDS: contextvars.ContextVar[str | None] = contextvars.ContextVar("domovoi_stt_hotwords", default=None)


def enabled() -> bool:
    return bool(getattr(settings, "stt_name_hints_enabled", True))


def hotwords() -> str | None:
    """The hint for a command decode: "Play, Pause, Skip, Stop, Amber B,
    Joe Jr, Kitchen", or None (turned off)."""
    if not enabled():
        return None
    from domovoi.handlers.shared import house_names

    house_names.refresh_soon()
    names: list[str] = list(COMMAND_WORDS)
    seen: set[str] = {w.casefold() for w in names}
    people = [n for _, n in (house_names._NAMES.get("people_all") or [])]
    rooms = list(house_names._NAMES.get("room_names") or [])
    for name in [*people, *rooms]:
        n = " ".join(str(name or "").split()).rstrip(".")
        key = n.casefold()
        if not n or key in seen:
            continue
        candidate = ", ".join([*names, n])
        if len(names) - len(COMMAND_WORDS) >= MAX_NAMES or len(candidate) > MAX_CHARS:
            break
        names.append(n)
        seen.add(key)
    return ", ".join(names) or None


def current() -> str | None:
    """The hint set for this decode, if any (read in the decoding thread:
    ``executors.run`` carries the context there)."""
    return _HOTWORDS.get()


class for_command:
    """``with stt_hints.for_command():`` around the decodes of one voice
    command. Yields the hint used (None when off or empty)."""

    def __init__(self, words: str | None = None) -> None:
        self._words = words
        self._token: contextvars.Token[str | None] | None = None

    def __enter__(self) -> str | None:
        words = self._words if self._words is not None else hotwords()
        self._token = _HOTWORDS.set(words)
        return words

    def __exit__(self, *exc: Any) -> None:
        if self._token is not None:
            _HOTWORDS.reset(self._token)


def _words(text: str) -> list[str]:
    return re.sub(r"[^\w ]+", " ", (text or "").casefold()).split()


def pcm_dbfs(pcm: bytes) -> float:
    """RMS level of 16-bit mono PCM in dBFS (-120 for nothing)."""
    if len(pcm) < 2:
        return -120.0
    samples = array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return -120.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return 20 * math.log10(rms / 32768.0) if rms > 0 else -120.0


def has_speech_evidence(pcm: bytes) -> bool:
    """Whether 16 kHz mono int16 ``pcm`` has something said in it: a few
    frames that rise above the capture's own quiet level. Relative, so a
    quiet far-field word counts; silence and steady noise (a fan, hiss)
    don't. Every capture ends in a pause, which is where the quiet level
    comes from."""
    import numpy as np

    n = len(pcm) // 2 // _FRAME_SAMPLES
    if n == 0:
        return False
    frames = np.frombuffer(pcm, dtype=np.int16, count=n * _FRAME_SAMPLES).astype(np.float64)
    rms = np.sqrt(np.mean(np.square(frames.reshape(n, _FRAME_SAMPLES)), axis=1))
    db = 20 * np.log10(np.maximum(rms, 1.0) / 32768.0)
    floor = float(np.sort(db)[n // 10])
    threshold = max(floor + SPEECH_ABOVE_FLOOR_DB, SPEECH_MIN_DBFS)
    return int(np.count_nonzero(db >= threshold)) >= SPEECH_MIN_FRAMES


def is_prompt_echo(transcript: str, words: str | None, pcm: bytes | None = None) -> bool:
    """Whether ``transcript`` is the hint coming back instead of speech: its
    words are the hint's words, all of them or a run of them in order,
    AND the audio was near-silent (or the transcript is the whole hint, or
    runs across two or more of its names: nobody says that list). A real
    command ("call Amber C") has words the hint doesn't, so it never
    matches; a lone name said out loud ("Amber B", answering "which one?")
    is kept unless the audio was near-silent. A lone command word ("Stop.",
    or the same one repeated) is dropped only when the audio holds no
    speech: said out loud, however quietly, it is kept."""
    if not transcript or not words:
        return False
    said = _words(transcript)
    if not said:
        return False
    # A command word alone is how people say it, so the audio decides.
    if len(set(said)) == 1 and said[0] in {w.casefold() for w in COMMAND_WORDS}:
        hinted = said[0] in _words(words)
        return hinted and pcm is not None and not has_speech_evidence(pcm)
    entries = [_words(e) for e in words.split(",") if _words(e)]
    flat = [w for e in entries for w in e]
    n = len(said)
    starts = [i for i in range(len(flat) - n + 1) if flat[i:i + n] == said]
    if not starts:
        return False
    if said == flat:
        return True
    # Which names the run touches.
    bounds, at = [], 0
    for e in entries:
        bounds.append((at, at + len(e)))
        at += len(e)
    for i in starts:
        touched = [k for k, (a, b) in enumerate(bounds) if a < i + n and i < b]
        if len(touched) >= 2:
            return True
    return pcm is not None and pcm_dbfs(pcm) < QUIET_DBFS
