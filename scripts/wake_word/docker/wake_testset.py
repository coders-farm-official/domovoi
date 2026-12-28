#!/usr/bin/env python3
"""The wake-word test's clips and traces: which voices say the word, in what
conditions, how a clip is mixed, and what the model scored on each 80 ms of
it. numpy only; the voice generator, the model and the audio files are
handed in as functions, so CI runs the whole test with fakes.

The trace file it builds holds scores and numbers only. The core replays
each trace through the room's own wake gate (``domovoi/wake_test.py``) and
decides what counted as a wake.
"""

from __future__ import annotations

import numpy as np

#: The number of this test set (conditions, levels, layout). Change it when
#: any of them changes: results of two sets don't compare.
TEST_SET = 1
TRACE_SCHEMA = 1
RATE = 16_000
FRAME = 1280                      # openWakeWord's chunk, 80 ms
#: openWakeWord gives 0 for its first 5 chunks after a reset, and a room has
#: always been listening, so every clip starts with its condition's noise.
LEAD_SEC = 2.0
TAIL_SEC = 1.0
MAX_SPEECH_SEC = 6.0
LEVEL_DBFS = {"normal": -23.0, "quiet": -38.0}
FLOOR_DBFS = -65.0                # a quiet room is not digital silence
#: The generator's length scales: how long a word takes, so 0.75 is FAST
#: speech and 1.25 is slow.
SPEEDS = (0.75, 1.0, 1.25)
SOUND_ALIKE_PHRASES = 20
SOUND_ALIKE_VOICES = 10
TALK_SENTENCES = (
    "The kitchen window was open all afternoon.",
    "I think we should leave a little earlier tomorrow.",
    "She put the books back on the top shelf.",
    "It has been raining since before breakfast.",
    "Can you tell me where the other key went?",
    "They are painting the fence at the end of the road.",
    "We had soup and bread and talked for hours.",
    "The next train leaves in about twenty minutes.",
)


def _cond(noise: str, snr_db: int | None, level: str, speed: float, echo: bool) -> dict:
    return {"noise": noise, "snr_db": snr_db, "level": level, "speed": speed, "echo": echo}


#: Twelve clips a voice. The first three are the quiet room (the headline).
#: ``echo`` is flipped for every other voice, so each row is half and half.
CONDITIONS = (
    _cond("none", None, "normal", 0.75, False),
    _cond("none", None, "normal", 1.0, True),
    _cond("none", None, "normal", 1.25, False),
    _cond("noise", 10, "normal", 1.0, False),
    _cond("noise", 0, "normal", 0.75, True),
    _cond("music", 10, "normal", 1.25, True),
    _cond("music", 0, "normal", 1.0, False),
    _cond("talk", 5, "normal", 1.0, True),
    _cond("none", None, "quiet", 1.0, False),
    _cond("noise", 10, "quiet", 1.25, True),
    _cond("music", 10, "quiet", 0.75, False),
    _cond("talk", 5, "quiet", 1.0, True),
)


def is_music(name: str) -> bool:
    """The trainer's background folder holds both sample packs flat: the
    FMA (music) sample's files are numbered with leading zeros to six
    digits, the FSD50K (everything else) ones never start with a zero."""
    stem = name.rsplit(".", 1)[0]
    return len(stem) == 6 and stem.isdigit() and stem[0] == "0"


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0


def speech_rms(x: np.ndarray) -> float:
    """RMS over the spoken part: 20 ms pieces within 30 dB of the loudest."""
    step = RATE // 50
    pieces = [rms(x[i:i + step]) for i in range(0, len(x), step)]
    if not pieces or max(pieces) <= 0:
        return 0.0
    loud = [p for p in pieces if p >= max(pieces) * 10 ** (-30 / 20)]
    return float(np.sqrt(np.mean(np.square(loud))))


def amplitude(dbfs: float) -> float:
    return float(10 ** (dbfs / 20))


def add_echo(speech: np.ndarray, rir: np.ndarray) -> np.ndarray:
    """``speech`` through a room's impulse response, the direct sound kept
    where it was."""
    if not len(rir) or not np.any(rir):
        return speech
    peak = int(np.argmax(np.abs(rir)))
    rir = rir[peak:peak + RATE] / np.max(np.abs(rir))
    n = len(speech) + len(rir) - 1
    size = 1 << int(np.ceil(np.log2(max(2, n))))
    return np.fft.irfft(np.fft.rfft(speech, size) * np.fft.rfft(rir, size), size)[:n]


def segment(noise: np.ndarray, length: int, rng) -> np.ndarray:
    """``length`` samples of ``noise`` from a random place, looped."""
    if not len(noise):
        return np.zeros(length)
    start = int(rng.integers(len(noise)))
    return np.resize(np.roll(noise, -start), length)


def mix(speech: np.ndarray, noise: np.ndarray | None, snr_db: float | None,
        level: str, rng) -> np.ndarray:
    """One clip as int16: lead, the word, tail. ``speech`` and ``noise`` are
    floats in -1..1. The word's spoken part is set to ``level``; the noise
    runs the whole clip, ``snr_db`` below it."""
    lead, tail = int(LEAD_SEC * RATE), int(TAIL_SEC * RATE)
    speech = speech[:int(MAX_SPEECH_SEC * RATE)]
    target = amplitude(LEVEL_DBFS[level])
    spoken = speech_rms(speech)
    if spoken > 0:
        speech = speech * (target / spoken)
    total = lead + len(speech) + tail
    out = rng.standard_normal(total) * amplitude(FLOOR_DBFS)
    if noise is not None and snr_db is not None:
        bed = segment(noise, total, rng)
        power = rms(bed)
        if power > 1e-6:
            out = out + bed * (target * 10 ** (-snr_db / 20) / power)
    out[lead:lead + len(speech)] += speech
    return (np.clip(out, -1.0, 1.0) * 32767).astype(np.int16)


def trace(predict, reset, pcm: np.ndarray) -> list[int]:
    """The model's score on each chunk of ``pcm`` from a fresh state, as
    whole thousandths."""
    reset()
    out = []
    for i in range(0, len(pcm) - FRAME + 1, FRAME):
        score = float(predict(pcm[i:i + FRAME]))
        out.append(int(round(min(1.0, max(0.0, score)) * 1000)) if score == score else 0)
    return out


#: How many clips of each voice type the core gets to choose its samples
#: from: the weakest (likely misses) and the strongest.
CANDIDATES_WEAK = 40
CANDIDATES_STRONG = 10


def sample_candidates(positives: list[dict]) -> list[tuple[int, int]]:
    """(voice position, condition) of the clips worth keeping to listen to,
    for each voice type. A clip's strength is the best two chunks running,
    close to what the room's gate needs; the core's gate decides."""
    def strength(scores: list[int]) -> int:
        return max((min(a, b) for a, b in zip(scores, scores[1:])), default=0)

    out: list[tuple[int, int]] = []
    for kind in ("f", "m"):
        ranked = sorted((strength(scores), i, j)
                        for i, v in enumerate(positives) if v["type"] == kind
                        for j, scores in enumerate(v["scores"]))
        picked = ranked[:CANDIDATES_WEAK] + ranked[-CANDIDATES_STRONG:]
        out += sorted({(i, j) for _s, i, j in picked})
    return out


def pick_sound_alikes(phrases: list[str], phrase: str) -> list[str]:
    own = " ".join(phrase.lower().split())
    out: list[str] = []
    for p in phrases:
        p = " ".join(p.lower().split())
        if p and p != own and own not in p and p not in out:
            out.append(p)
    step = max(1, len(out) // SOUND_ALIKE_PHRASES)
    return out[::step][:SOUND_ALIKE_PHRASES]


def build_trace(*, phrase: str, voices: list[tuple[int, str]], near_misses: list[str],
                speak, talk_voices: list[int], noises: list, music: list, rirs: list,
                predict, reset, model_sha256: str, held_out: dict,
                say=lambda line: None, seed: int = 1, save=None) -> dict:
    """The whole test. ``speak(voice, text, speed)`` returns that voice
    saying ``text`` as floats in -1..1. ``noises``, ``music`` and ``rirs``
    are zero-argument loaders, one per held-back file. A kind with no file
    at all stops the test: a result without it would read better than it is.
    ``save(voice, condition, pcm)`` keeps a few clips to listen to (the
    test's synthetic voices only).
    """
    if not noises or not music:
        raise ValueError("no background noise or music to test against")
    rng = np.random.default_rng(seed)
    talk = [speak(talk_voices[i % len(talk_voices)], text, 1.0)
            for i, text in enumerate(TALK_SENTENCES)]
    talk_bed = np.concatenate(talk)
    pools = {"noise": noises, "music": music}
    echo_on = bool(rirs)
    total = len(voices) * len(CONDITIONS)
    positives = []
    done = 0
    clips: dict[tuple[int, int], np.ndarray] = {}
    for i, (voice, kind) in enumerate(voices):
        said: dict[float, np.ndarray] = {}
        scores = []
        flip = i % 2 == 1
        for j, c in enumerate(CONDITIONS):
            speed = c["speed"]
            if speed not in said:
                said[speed] = speak(voice, phrase, speed)
            speech = said[speed]
            if echo_on and c["echo"] != flip:
                speech = add_echo(speech, rirs[(i * len(CONDITIONS) + j) % len(rirs)]())
            if c["noise"] == "talk":
                bed = talk_bed
            elif c["noise"] == "none":
                bed = None
            else:
                pool = pools[c["noise"]]
                bed = pool[(i * len(CONDITIONS) + j) % len(pool)]()
            pcm = mix(speech, bed, c["snr_db"], c["level"], rng)
            if save is not None:
                clips[(i, j)] = pcm
            scores.append(trace(predict, reset, pcm))
            done += 1
        positives.append({"voice": voice, "type": kind, "echo_flip": flip and echo_on,
                          "scores": scores})
        if (i + 1) % 10 == 0:
            say(f"test: {done} of {total} clips")
    alikes = []
    speakers = voices[:SOUND_ALIKE_VOICES]
    for text in pick_sound_alikes(near_misses, phrase):
        for voice, _kind in speakers:
            alikes.append(trace(predict, reset,
                                mix(speak(voice, text, 1.0), None, None, "normal", rng)))
    say(f"test: {len(alikes)} sound-alike clips")
    if save is not None:
        for i, j in sample_candidates(positives):
            save(positives[i]["voice"], j, clips[(i, j)])
    conditions = [dict(c, echo=c["echo"] and echo_on) for c in CONDITIONS]
    return {
        "schema": TRACE_SCHEMA,
        "test_set": TEST_SET,
        "model_sha256": model_sha256,
        "held_out": {k: bool(held_out.get(k)) for k in ("voices", "noise", "rooms")},
        "conditions": conditions,
        "voices": positives,
        "sound_alikes": alikes,
    }
