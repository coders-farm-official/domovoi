"""The wake-word test's results: the room's wake gate replayed over the
scores the trainer container wrote, the report that keeps them, and what the
report says at a given wake sensitivity.

The container speaks and scores (``scripts/wake_word/docker/wake_testset.py``);
everything that decides what counts as a wake is here, with the same
:class:`satellite.wake_gate.WakeGate` a room runs, so CI tests it with no
container and no openWakeWord.

A report holds numbers, booleans, a model's SHA-256, a time and fixed words:
no recordings, clip names, phrase, rooms or people. Each test clip is kept
as one number, ``top``: the highest wake sensitivity, in hundredths, at which
the gate still wakes on it (0 = never). The gate only gets harder as the
sensitivity rises, so any sensitivity can be answered later without testing
again.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from satellite.wake_gate import COOLDOWN_SEC_DEFAULT, PATIENCE_DEFAULT, WakeGate

SCHEMA = 1
TRACE_SCHEMA = 1
TEST_SET = 1
CHUNK_SEC = 0.08
#: The trace the container writes is about 300 KB; anything far past that
#: is not one.
TRACE_MAX_BYTES = 8 * 1024 * 1024
MAX_VOICES = 100
MAX_SOUND_ALIKES = 200
MAX_CHUNKS = 250
QUIET_ROOM = 3                    # the first three conditions of every voice

_HEX64 = re.compile(r"^[0-9a-f]{64}\Z")
_NOISES = ("none", "noise", "music", "talk")
_LEVELS = ("normal", "quiet")
_SPEEDS = (0.75, 1.0, 1.25)
_HELD = ("voices", "noise", "rooms")
SPEECH_STATES = ("done", "partial", "no_data", "failed")
MAX_SPEECH_CHUNKS = 5_000_000
#: The sensitivities false wakes are counted at, in hundredths.
FALSE_WAKE_STEPS = tuple(range(30, 100, 5))


# ── reading the trace and the report (both strict) ────────────────────────

def _bad(why: str) -> ValueError:
    return ValueError(f"not a wake-word test result: {why}")


def _int(v: Any, low: int, high: int) -> int:
    if type(v) is not int or not low <= v <= high:
        raise _bad("a number out of range")
    return v


def _bool(v: Any) -> bool:
    if type(v) is not bool:
        raise _bad("not true or false")
    return v


def _list(v: Any, most: int, least: int = 0) -> list:
    if type(v) is not list or not least <= len(v) <= most:
        raise _bad("a list of the wrong size")
    return v


def _keys(v: Any, keys: tuple[str, ...]) -> dict:
    if type(v) is not dict or set(v) != set(keys):
        raise _bad("unknown or missing keys")
    return v


def _condition(c: Any) -> dict:
    c = _keys(c, ("noise", "snr_db", "level", "speed", "echo"))
    if c["noise"] not in _NOISES or c["level"] not in _LEVELS:
        raise _bad("unknown condition")
    if c["snr_db"] is not None:
        _int(c["snr_db"], -20, 60)
    if type(c["speed"]) not in (int, float) or c["speed"] not in _SPEEDS:
        raise _bad("unknown speed")
    _bool(c["echo"])
    return dict(c)


def _scores(v: Any) -> list:
    return [_int(x, 0, 1000) for x in _list(v, MAX_CHUNKS)]


def _common(obj: dict) -> tuple[list[dict], dict]:
    if type(obj["model_sha256"]) is not str or not _HEX64.match(obj["model_sha256"]):
        raise _bad("no model hash")
    if obj["test_set"] != TEST_SET or type(obj["test_set"]) is not int:
        raise _bad("another test set")
    held = _keys(obj["held_out"], _HELD)
    for k in _HELD:
        _bool(held[k])
    conditions = [_condition(c) for c in _list(obj["conditions"], 12, 12)]
    quiet = conditions[:QUIET_ROOM]
    if any(c["noise"] != "none" or c["level"] != "normal" for c in quiet):
        raise _bad("no quiet-room clips")
    return conditions, dict(held)


def _speech(v: Any) -> None:
    v = _keys(v, ("chunks", "runs"))
    chunks = _int(v["chunks"], 1, MAX_SPEECH_CHUNKS)
    end = 0
    for run in _list(v["runs"], chunks):
        run = _list(run, 2, 2)
        start = _int(run[0], end, chunks - 1)
        scores = _list(run[1], chunks - start, 1)
        for s in scores:
            _int(s, 0, 1000)
        end = start + len(scores)


def parse_trace(obj: Any) -> dict:
    """The container's trace.json, checked. Raises ValueError."""
    keys = ("schema", "test_set", "model_sha256", "held_out", "conditions",
            "voices", "sound_alikes")
    if type(obj) is dict and "speech_state" in obj:
        keys += ("speech", "speech_state")
    obj = _keys(obj, keys)
    if "speech_state" in obj:
        if obj["speech_state"] not in SPEECH_STATES:
            raise _bad("unknown speech state")
        if obj["speech"] is not None:
            _speech(obj["speech"])
    if obj["schema"] != TRACE_SCHEMA or type(obj["schema"]) is not int:
        raise _bad("another trace format")
    _common(obj)
    for v in _list(obj["voices"], MAX_VOICES, 1):
        v = _keys(v, ("voice", "type", "echo_flip", "scores"))
        _int(v["voice"], 0, 100_000)
        if v["type"] not in ("f", "m"):
            raise _bad("unknown voice type")
        _bool(v["echo_flip"])
        for clip in _list(v["scores"], 12, 12):
            _scores(clip)
    for clip in _list(obj["sound_alikes"], MAX_SOUND_ALIKES):
        _scores(clip)
    return obj


_REPORT_KEYS = ("schema", "model_sha256", "tested_at", "test_set", "gate", "held_out",
                "conditions", "voices", "sound_alikes", "false_wakes", "complete")


def parse_report(obj: Any) -> dict | None:
    """A stored report, checked; None when it isn't one."""
    try:
        obj = _keys(obj, _REPORT_KEYS)
        if obj["schema"] != SCHEMA or type(obj["schema"]) is not int:
            raise _bad("another report format")
        _common(obj)
        if (type(obj["tested_at"]) is not str or len(obj["tested_at"]) > 40
                or not obj["tested_at"].isascii()):
            raise _bad("no time")
        datetime.fromisoformat(obj["tested_at"])
        gate = _keys(obj["gate"], ("threshold", "patience", "cooldown_s"))
        for v in gate.values():
            if type(v) not in (int, float) or not math.isfinite(v):
                raise _bad("no gate")
        for v in _list(obj["voices"], MAX_VOICES, 1):
            v = _keys(v, ("voice", "type", "echo_flip", "top"))
            _int(v["voice"], 0, 100_000)
            if v["type"] not in ("f", "m"):
                raise _bad("unknown voice type")
            _bool(v["echo_flip"])
            for top in _list(v["top"], 12, 12):
                _int(top, 0, 99)
        alikes = _keys(obj["sound_alikes"], ("top",))
        for top in _list(alikes["top"], MAX_SOUND_ALIKES):
            _int(top, 0, 99)
        if obj["false_wakes"] is not None:
            fw = _keys(obj["false_wakes"], ("source", "hours", "count"))
            if fw["source"] != "librispeech-test":
                raise _bad("unknown speech set")
            if type(fw["hours"]) not in (int, float) or not 0 < fw["hours"] <= 1000:
                raise _bad("hours out of range")
            if type(fw["count"]) is not dict or len(fw["count"]) > 99:
                raise _bad("no counts")
            for k, n in fw["count"].items():
                if not re.fullmatch(r"0\.[0-9]{2}", k):
                    raise _bad("unknown sensitivity")
                _int(n, 0, 10_000_000)
        _bool(obj["complete"])
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    return obj


# ── the gate ──────────────────────────────────────────────────────────────

def wakes(scores: list[int], threshold: float, patience: int = PATIENCE_DEFAULT) -> bool:
    """Would a room wake on these chunk scores (thousandths)?"""
    gate = WakeGate(threshold, patience, COOLDOWN_SEC_DEFAULT)
    return any(gate.feed(s / 1000, i * CHUNK_SEC) for i, s in enumerate(scores))


def top_sensitivity(scores: list[int], patience: int = PATIENCE_DEFAULT) -> int:
    """The highest sensitivity, in hundredths (1-99), at which the gate
    wakes; 0 when it never does."""
    low, high = 0, 99                     # wakes at low (or low is 0), not above high
    while low < high:
        mid = (low + high + 1) // 2
        if wakes(scores, mid / 100, patience):
            low = mid
        else:
            high = mid - 1
    return low


def percent(sensitivity: float) -> int:
    """A sensitivity (0-1) as the hundredths ``top`` is compared with."""
    try:
        value = float(sensitivity)
    except (TypeError, ValueError):
        value = 0.0
    if not math.isfinite(value):
        value = 0.0
    return min(99, max(1, int(round(value * 100))))


def count_wakes(runs: list, threshold: float) -> int:
    """How often the room's gate wakes over the speech, with its cooldown
    after each wake. ``runs``: the chunks that could matter; everything
    between them is far too low to."""
    gate = WakeGate(threshold, PATIENCE_DEFAULT, COOLDOWN_SEC_DEFAULT)
    woke = 0
    for start, scores in runs:
        for i, s in enumerate(scores):
            now = (start + i) * CHUNK_SEC
            if gate.feed(s / 1000, now):
                woke += 1
                gate.quiet_for(now)
        gate.reset()
    return woke


def false_wakes(speech: dict | None) -> dict | None:
    if not speech:
        return None
    hours = round(speech["chunks"] * CHUNK_SEC / 3600, 1)
    if not 0 < hours <= 1000:
        return None
    return {"source": "librispeech-test", "hours": hours,
            "count": {f"{k / 100:.2f}": count_wakes(speech["runs"], k / 100)
                      for k in FALSE_WAKE_STEPS}}


def build_report(trace: dict, threshold: float, tested_at: datetime | None = None) -> dict:
    """The report of a checked trace (:func:`parse_trace`). ``threshold``:
    the word's sensitivity when it was tested."""
    return {
        "schema": SCHEMA,
        "model_sha256": trace["model_sha256"],
        "tested_at": (tested_at or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "test_set": trace["test_set"],
        "gate": {"threshold": float(threshold), "patience": PATIENCE_DEFAULT,
                 "cooldown_s": COOLDOWN_SEC_DEFAULT},
        "held_out": dict(trace["held_out"]),
        "conditions": [dict(c) for c in trace["conditions"]],
        "voices": [{"voice": v["voice"], "type": v["type"], "echo_flip": v["echo_flip"],
                    "top": [top_sensitivity(s) for s in v["scores"]]}
                   for v in trace["voices"]],
        "sound_alikes": {"top": [top_sensitivity(s) for s in trace["sound_alikes"]]},
        "false_wakes": false_wakes(trace.get("speech")),
        "complete": True,
    }


# ── what a report says ────────────────────────────────────────────────────

def _tally() -> dict:
    return {g: {"woke": 0, "total": 0} for g in ("women", "men", "all")}


def _add(tally: dict, kind: str, woke: bool) -> None:
    for g in ("women" if kind == "f" else "men", "all"):
        tally[g]["total"] += 1
        tally[g]["woke"] += int(woke)


_ROWS = (
    ("quiet_room", "Quiet room", lambda c, echo: c["noise"] == "none" and c["level"] == "normal"),
    ("quiet_speaker", "Quiet speaker", lambda c, echo: c["level"] == "quiet"),
    ("noise_some", "Background noise (some)",
     lambda c, echo: c["noise"] == "noise" and c["snr_db"] == 10),
    ("noise_loud", "Background noise (loud)",
     lambda c, echo: c["noise"] == "noise" and c["snr_db"] == 0),
    ("music_some", "Music (some)", lambda c, echo: c["noise"] == "music" and c["snr_db"] == 10),
    ("music_loud", "Music (loud)", lambda c, echo: c["noise"] == "music" and c["snr_db"] == 0),
    ("talk", "Other talk, like a TV", lambda c, echo: c["noise"] == "talk"),
    # "speed" is the generator's length scale: how long it takes to say.
    ("slow", "Slow speech", lambda c, echo: c["speed"] == 1.25),
    ("normal_speed", "Normal speech", lambda c, echo: c["speed"] == 1.0),
    ("fast", "Fast speech", lambda c, echo: c["speed"] == 0.75),
    ("echo", "Room echo", lambda c, echo: echo),
    ("no_echo", "No echo", lambda c, echo: not echo),
)


def summarize(report: dict, sensitivity: float) -> dict:
    """The figures of a checked report at ``sensitivity``.

    A voice "woke" when at least 2 of its 3 quiet-room clips wake; the
    breakdown rows count clips."""
    k = percent(sensitivity)
    headline = _tally()
    rows = {key: _tally() for key, _label, _f in _ROWS}
    echoes = any(c["echo"] for c in report["conditions"])
    for v in report["voices"]:
        _add(headline, v["type"], sum(t >= k for t in v["top"][:QUIET_ROOM]) >= 2)
        for c, top in zip(report["conditions"], v["top"]):
            echo = echoes and c["echo"] != v["echo_flip"]
            for key, _label, match in _ROWS:
                if match(c, echo):
                    _add(rows[key], v["type"], top >= k)
    alikes = report["sound_alikes"]["top"]
    false_wakes = _false_wakes_at(report["false_wakes"], k)
    return {
        "sensitivity": k / 100,
        "headline": headline,
        "rows": [{"key": key, "label": label, **rows[key]} for key, label, _f in _ROWS
                 if rows[key]["all"]["total"] and (echoes or key not in ("echo", "no_echo"))],
        "sound_alikes": {"woke": sum(t >= k for t in alikes), "total": len(alikes)},
        "false_wakes": false_wakes,
        "verdict": verdict(headline, rows, false_wakes),
    }


def _false_wakes_at(measured: dict | None, k: int) -> dict | None:
    """The stored false-wake count at the step nearest ``k``."""
    if not measured or not measured["count"]:
        return None
    step = min(measured["count"], key=lambda s: (abs(percent(float(s)) - k), s))
    return {"count": measured["count"][step], "hours": measured["hours"],
            "sensitivity": float(step)}


def _share(t: dict) -> float:
    return t["woke"] / t["total"] if t["total"] else 0.0


def verdict(headline: dict, rows: dict, false_wakes: dict | None) -> str:
    """The first rule that matches (cut-offs are starting guesses):
    ``false_wakes``, ``weak_women``, ``weak_men``, ``weak``,
    ``weak_in_noise``, ``works`` or ``most``."""
    rate = None
    if false_wakes and false_wakes["hours"]:
        rate = false_wakes["count"] / false_wakes["hours"]
    if rate is not None and rate > 1:
        return "false_wakes"
    women, men, quiet = (_share(headline[g]) for g in ("women", "men", "all"))
    if women < 0.80 and men - women >= 0.15 - 1e-9:
        return "weak_women"
    if men < 0.80 and women - men >= 0.15 - 1e-9:
        return "weak_men"
    if quiet < 0.75:
        return "weak"
    noisy_total = noisy_woke = 0
    for key in ("noise_some", "noise_loud", "music_some", "music_loud"):
        noisy_total += rows[key]["all"]["total"]
        noisy_woke += rows[key]["all"]["woke"]
    if quiet >= 0.85 and noisy_total and noisy_woke / noisy_total < 0.50:
        return "weak_in_noise"
    if quiet >= 0.90 and women >= 0.85 and men >= 0.85 and (rate is None or rate <= 0.5):
        return "works"
    return "most"


# ── what the Wake words page shows ────────────────────────────────────────

VERDICT_TEXT = {
    "false_wakes": "Wakes by mistake too often. Try a higher wake sensitivity.",
    "weak_women": "Weak for women's voices.",
    "weak_men": "Weak for men's voices.",
    "weak": "Weak: it often misses the word, even in a quiet room.",
    "weak_in_noise": "Good in a quiet room. Weak when there is noise or music.",
    "works": "Works well for the computer voices.",
    "most": "Works for most of the computer voices, not all.",
}
NOT_TESTED = "Not tested."
TRAINING_OFF = "Not tested. Turn on wake-word training above to test it."
TRAINING_REFUSED = "Not tested. Wake-word training can't be turned on here: "
SETTING_UP = "Not tested. The trainer is being set up; you can test when it's done."
UPDATING = "Not tested. The trainer is being updated; you can test when it's done."
NO_DOCKER = "Not tested. Docker isn't answering on this server, so words can't be tested."
NO_TRAINER = "Not tested. The trainer isn't installed on this server."
OLD_TRAINER = "Not tested. The trainer on this server can't test words yet."
OLD_TRAINER_OFFLINE = ("Not tested. The trainer on this server needs an update to test words, "
                       "and internet access is turned off.")
NO_MODEL = "Not tested. This word's model file is missing from the server."
FALSE_WAKES_UNTESTED = "False wakes: not tested."
FALSE_WAKES_PARTIAL = ("False wakes: not tested yet. Getting the speech recordings ready takes "
                       "a while the first time; Test again carries on where it stopped.")
FALSE_WAKES_NO_DATA = ("False wakes: not tested. The speech recordings for it aren't here yet: "
                       "training a word, or Check the GPU and trainer again above, fetches them "
                       "if there is enough free disk (about 4 GB) and openslr.org can be reached.")
FALSE_WAKES_FAILED = ("False wakes: not tested. Measuring them failed on this server; Test again "
                      "has another go.")
FALSE_WAKES_OFFLINE = ("False wakes: not tested. The speech recordings for it need a download, "
                       "and internet access is turned off.")
TESTING = ("Testing the word. This usually takes a few minutes, the first one longer; "
           "you can use it already.")
TESTING_BEFORE_TRAINING = ("The last model is still being tested. Training waits until the "
                           "test ends.")
WAITING = "Waiting to test this word. It starts when the trainer is free; you can use it already."
EARLIER = "The figures shown are from an earlier test."
DID_NOT_FINISH = "The test didn't finish. The word is trained and ready."
NO_IMPORTED = "No test results came with this file."
ADULTS = ("These are computer voices of adults. No children or accents are tested. "
          "Real people in your rooms can differ")
SCORE_CLIPS = "; Score clips shows how it does on your own recordings"
PARTLY_HEARD = ("Some of these voices were partly heard in training, so this may read better "
                "than it is.")
TRAIN_AGAIN = " Train again for a fairer test."


def spelling_note(said: dict) -> str:
    """For a word respelled since: which spelling a test says. A word
    trained before the spelling was recorded only has an earlier one."""
    if said["source"] == "training":
        return f"A test says the word as it was trained: “{said['phrase']}”."
    return f"A test says “{said['phrase']}”, an earlier spelling of it."


def false_wakes_missing(speech_state: str | None, internet_off: bool) -> str:
    """Why a finished test has no false-wake figure."""
    if speech_state == "partial":
        return FALSE_WAKES_PARTIAL
    if speech_state == "failed":
        return FALSE_WAKES_FAILED
    if speech_state == "no_data":
        return FALSE_WAKES_OFFLINE if internet_off else FALSE_WAKES_NO_DATA
    return FALSE_WAKES_UNTESTED


def next_step(verdict_key: str, *, synthetic_only: bool, can_train: bool, can_record: bool,
              selected: int, min_clips: int) -> str | None:
    """What to do about a weak result: only what can be done now.
    ``can_record``: a connected room can record clips. ``selected``: the
    word's clips picked for training."""
    if verdict_key not in ("weak_women", "weak_men", "weak") or not can_train:
        return None
    later = "" if can_record else "No room can record right now. When one can, "
    if synthetic_only:
        step = "make a second word with this phrase and record the people it misses."
        return (later or "To help it, ") + step
    if not can_record:
        return later + "record the people it misses, then train again."
    need = min_clips - selected
    if need > 0:
        return (f"Training needs {need} more selected clips. Record them from the people it "
                "misses, then train again.")
    return "Record a few clips from the people it misses, then train again."


def imported_view(report: dict, *, threshold: float, sensitivity: float | None,
                  can_train: bool) -> dict:
    """A reported result: the same figures, labelled as the sender's, with
    no test of it here."""
    now = summarize(report, threshold)
    notes = [ADULTS + "."]
    if not report["held_out"]["voices"]:
        notes.append(PARTLY_HEARD)
    weak = now["verdict"] in ("weak_women", "weak_men", "weak")
    return {
        **now,
        "reported": REPORTED,
        "false_wakes_missing": None if report["false_wakes"] else FALSE_WAKES_UNTESTED,
        "verdict_text": VERDICT_TEXT[now["verdict"]] if now["verdict"] != "false_wakes"
        or percent(threshold) < 95 else "Wakes by mistake too often.",
        "next_step": None if not weak else (
            IMPORTED_NEXT_STEP if can_train else IMPORTED_NEXT_STEP_NO_TRAINING),
        "notes": notes,
        "held_out_voices": report["held_out"]["voices"],
        "tested_at": report["tested_at"],
        "at": None if sensitivity is None or percent(sensitivity) == percent(threshold)
        else summarize(report, sensitivity),
    }


def result_view(report: dict, *, threshold: float, sensitivity: float | None,
                synthetic_only: bool, can_train: bool, has_score: bool, can_record: bool,
                selected: int, min_clips: int, retrain_holds_out: bool) -> dict:
    """The figures at today's sensitivity, with the words that go with them.
    ``sensitivity``: another one asked about ("At 0.60 it would be").
    ``retrain_holds_out``: training this word again would keep the test
    voices out of it."""
    now = summarize(report, threshold)
    notes = [ADULTS + (SCORE_CLIPS if has_score else "") + "."]
    if not report["held_out"]["voices"]:
        # "Train again" as it stands: enough clips are selected already.
        possible = can_train and (synthetic_only or selected >= min_clips)
        notes.append(PARTLY_HEARD + (TRAIN_AGAIN if possible and retrain_holds_out else ""))
    if percent(report["gate"]["threshold"]) != percent(threshold):
        notes.append(f"Figures shown at today's wake sensitivity, {now['sensitivity']:.2f}.")
    return {
        **now,
        # No "higher" to try at the top of the dial.
        "verdict_text": VERDICT_TEXT[now["verdict"]] if now["verdict"] != "false_wakes"
        or percent(threshold) < 95 else "Wakes by mistake too often.",
        "next_step": next_step(now["verdict"], synthetic_only=synthetic_only,
                               can_train=can_train, can_record=can_record,
                               selected=selected, min_clips=min_clips),
        "notes": notes,
        "held_out_voices": report["held_out"]["voices"],
        "tested_at": report["tested_at"],
        "at": None if sensitivity is None or percent(sensitivity) == percent(threshold)
        else summarize(report, sensitivity),
    }


def why_not_testable(*, trainer_on: bool, refusals: list[str], setting_up: bool,
                     updating: bool, image: str | None, internet_off: bool,
                     has_model: bool) -> str | None:
    """Why this word can't be tested right now, as the sentence to show;
    None when it can. ``image``: "yes", "old" (from before the test),
    "missing" or "no_docker". ``refusals``: the trainer card's reasons it
    has no "Turn on" button."""
    if not has_model:                 # nothing else would help
        return NO_MODEL
    if not trainer_on:
        if setting_up:
            return SETTING_UP
        if refusals:
            return TRAINING_REFUSED + refusals[0]
        return TRAINING_OFF
    if image != "yes":
        if image == "no_docker":
            return NO_DOCKER
        if setting_up:
            return SETTING_UP
        if updating:
            return UPDATING
        if image == "missing":
            return NO_TRAINER
        return OLD_TRAINER_OFFLINE if internet_off else OLD_TRAINER
    return None


def page_view(*, status: str, report: dict | None, run_state: str | None, pending: str | None,
              imported: bool, supported: bool, trainer_on: bool, refusals: list[str],
              setting_up: bool, updating: bool, image: str | None, internet_off: bool,
              has_model: bool, speech_state: str | None = None, data_refreshed: bool = False,
              unreadable: bool = False, **result_args: Any) -> dict:
    """One word's test block: ``shown``; ``message`` (the state's words);
    ``can_test`` / ``can_stop`` (a button only where it can work); ``result``.

    ``supported``: this server can train and test at all. ``pending``:
    "running", "waiting" or None. The rest: :func:`why_not_testable`."""
    view = {"shown": False, "message": None, "can_test": False, "can_stop": False,
            "test_again": False, "poll": False, "result": None}
    # "Train again" while a test runs: the training waits, so Stop stays.
    if status == "training" and pending == "running":
        return {**view, "shown": True, "can_stop": True, "poll": True,
                "message": TESTING_BEFORE_TRAINING}
    if status != "ready":
        return view
    if imported:
        # Figures someone else reports, or that there are none: never a
        # button (its recordings and server aren't here).
        if report is None:
            return {**view, "shown": True,
                    "message": UNREADABLE if unreadable else NO_IMPORTED}
        return {**view, "shown": True, "result": imported_view(
            report, **{k: result_args[k] for k in ("threshold", "sensitivity", "can_train")})}
    if report is not None:
        view["result"] = result_view(report, **result_args)
        # "Test again" and the trainer card's button are named only where
        # they are there to press.
        can_again = supported and why_not_testable(
            trainer_on=trainer_on, refusals=refusals, setting_up=setting_up,
            updating=updating, image=image, internet_off=internet_off,
            has_model=has_model) is None
        view["result"]["false_wakes_missing"] = None if report["false_wakes"] else (
            false_wakes_missing(speech_state, internet_off) if can_again
            else FALSE_WAKES_UNTESTED)
    # A waiting test never starts while training is off.
    if pending == "running" or (pending == "waiting" and trainer_on):
        return {**view, "shown": True, "can_stop": True, "poll": True,
                "message": WAITING if pending == "waiting" else TESTING}
    why = why_not_testable(trainer_on=trainer_on, refusals=refusals, setting_up=setting_up,
                           updating=updating, image=image, internet_off=internet_off,
                           has_model=has_model)
    able = supported and why is None
    # "running" or "waiting" with nothing pending: the server restarted.
    unfinished = run_state in ("running", "waiting", "failed", "timed_out", "stopped")
    if unfinished:
        if view["result"] is not None:
            view["result"]["notes"].append(EARLIER)
        return {**view, "shown": True, "message": DID_NOT_FINISH, "can_test": able,
                "test_again": True, "poll": why in (SETTING_UP, UPDATING)}
    if report is not None:
        # "Test again" only where it can add the false-wake figure: it
        # carries on preparing the speech, or the speech may be here now.
        more = report["false_wakes"] is None and (speech_state != "no_data" or data_refreshed)
        return {**view, "shown": True, "can_test": able and more, "test_again": able and more,
                "poll": report["false_wakes"] is None and why in (SETTING_UP, UPDATING)}
    if not supported:
        return view
    # Nothing announces the end of a setup or a rebuild: the page asks again.
    return {**view, "shown": True, "message": why or NOT_TESTED, "can_test": able,
            "poll": why in (SETTING_UP, UPDATING)}


# ── the clips to listen to, and every test voice ──────────────────────────

SAMPLE_NAME = r"^s(0[1-9]|1[0-2])\.wav$"
SAMPLE_MAX_BYTES = 1024 * 1024
_CANDIDATE = re.compile(r"^c([0-9]{1,6})_([0-9]{1,2})\.wav\Z")
MISSES_PER_TYPE = 4
CATCHES_PER_TYPE = 2


def _plain_file(path: Path) -> bool:
    """A real file of a clip's size: never a link or a pipe."""
    try:
        return (not path.is_symlink() and path.is_file()
                and 44 < path.stat().st_size <= SAMPLE_MAX_BYTES)
    except OSError:
        return False


def pick_samples(report: dict, available: set[tuple[int, int]]) -> list[tuple[int, int]]:
    """Up to 12 (voice, condition): up to 4 misses and 2 catches for each
    voice type, at the sensitivity the word was tested at, different voices
    first."""
    k = percent(report["gate"]["threshold"])
    out: list[tuple[int, int]] = []
    for kind in ("f", "m"):
        clips = [(top, v["voice"], j) for v in report["voices"] if v["type"] == kind
                 for j, top in enumerate(v["top"]) if (v["voice"], j) in available]
        for most, pool in ((MISSES_PER_TYPE, sorted(c for c in clips if c[0] < k)),
                           (CATCHES_PER_TYPE, sorted((c for c in clips if c[0] >= k),
                                                     key=lambda c: (-c[0], c[1], c[2])))):
            seen: set[int] = set()
            chosen = []
            for _top, voice, j in pool:
                if voice not in seen and len(chosen) < most:
                    seen.add(voice)
                    chosen.append((voice, j))
            for _top, voice, j in pool:
                if len(chosen) < most and (voice, j) not in chosen:
                    chosen.append((voice, j))
            out += chosen
    return out


def keep_samples(folder: Path, report: dict) -> list[dict]:
    """Blocking. Turn the run's clips (c<voice>_<condition>.wav) into the
    few that are kept (s01.wav ...) and remove the rest. Returns what each
    is. Raises OSError."""
    found: dict[tuple[int, int], Path] = {}
    for path in folder.glob("c*_*.wav"):
        m = _CANDIDATE.match(path.name)
        if m and _plain_file(path):
            found[(int(m.group(1)), int(m.group(2)))] = path
    picks = pick_samples(report, set(found))
    for old in folder.glob("s[0-9][0-9].wav"):
        old.unlink(missing_ok=True)
    kept = []
    for n, (voice, j) in enumerate(picks, 1):
        name = f"s{n:02d}.wav"
        found[(voice, j)].replace(folder / name)
        kept.append({"name": name, "voice": voice, "cond": j})
    discard_candidates(folder)
    return kept


def discard_candidates(folder: Path) -> None:
    """Blocking. The run's clips that weren't kept."""
    for path in folder.glob("c*_*.wav"):
        try:
            path.unlink()
        except OSError:
            pass


def parse_samples(value: Any) -> list[dict]:
    """The stored list, checked ([] when it isn't one)."""
    out = []
    if type(value) is not list or len(value) > 12:
        return []
    for s in value:
        if not (type(s) is dict and set(s) == {"name", "voice", "cond"}
                and type(s["name"]) is str and re.match(SAMPLE_NAME, s["name"])
                and type(s["voice"]) is int and type(s["cond"]) is int
                and 0 <= s["cond"] < 12):
            return []
        out.append(dict(s))
    return out


def condition_words(c: dict) -> str:
    """One test condition in plain words."""
    noise = c["noise"]
    if noise == "none":
        place = "quiet room"
    elif noise == "talk":
        place = "TV-like talk"
    else:
        amount = "some" if c["snr_db"] == 10 else "loud"
        place = f"{amount} {noise}"
    words = [place]
    if c["level"] == "quiet":
        words.append("quiet voice")
    if c["speed"] != 1.0:             # a length scale: longer is slower
        words.append("slow" if c["speed"] > 1 else "fast")
    return " · ".join(words)


def voices_view(report: dict, samples: list[dict], sensitivity: float) -> dict:
    """Every test clip at ``sensitivity``, for "All test voices"."""
    k = percent(sensitivity)
    echoes = any(c["echo"] for c in report["conditions"])
    return {
        "conditions": [{"noise": c["noise"], "level": c["level"],
                        "words": condition_words(c)} for c in report["conditions"]],
        "voices": [{"voice": v["voice"], "type": v["type"],
                    "echo": [echoes and c["echo"] != v["echo_flip"]
                             for c in report["conditions"]],
                    "woke": [top >= k for top in v["top"]]}
                   for v in report["voices"]],
        "samples": samples,
    }


# ── the results inside a download's model card ────────────────────────────
# One fenced block at the very end of MODEL_CARD.md, not a file of its own:
# a house whose "Add from a file" is from before this refuses a zip with a
# file it doesn't know, and shows the block as text.

CARD_FENCE = "```domovoi-wake-test"
CARD_BLOCK_MAX_BYTES = 32 * 1024


def card_section(report: dict, threshold: float, *, respelled: bool = False) -> str:
    """The "Test results" part of a model card: a table for people, then the
    report for Domovoi. "" when it wouldn't fit. ``respelled``: the test said
    another spelling than the card's phrase. The copy carries the day of the
    test, not the time."""
    now = summarize(report, threshold)
    h = now["headline"]
    fw = now["false_wakes"]
    nearest = fw is not None and percent(fw["sensitivity"]) != percent(threshold)
    false_line = "not tested" if fw is None else (
        f"{fw['count']} in {fw['hours']} hours ({'nearest measured, ' if nearest else ''}"
        f"at sensitivity {fw['sensitivity']:.2f}); TV and music are not covered")
    fresh = "yes" if report["held_out"]["voices"] else (
        "no: some were partly heard in training, so these figures may read better than it is")
    data = json.dumps({**report, "tested_at": report["tested_at"][:10]},
                      separators=(",", ":"), allow_nan=False)
    if len(data.encode("utf-8")) > CARD_BLOCK_MAX_BYTES:
        return ""
    return "\n".join([
        "## Test results",
        "",
        "Computer voices of adults said the phrase. No children or accents are tested, and "
        "real people in a room can differ.",
        *(["", "The test said the phrase as the model was trained on it, under an earlier "
           "spelling than the one above."] if respelled else []),
        "",
        "| | |",
        "|---|---|",
        f"| Women's voices it woke for, quiet room | {h['women']['woke']} of "
        f"{h['women']['total']} |",
        f"| Men's voices it woke for, quiet room | {h['men']['woke']} of "
        f"{h['men']['total']} |",
        f"| False wakes, people reading aloud | {false_line} |",
        f"| Wake sensitivity these figures are for | {now['sensitivity']:.2f} |",
        f"| Test voices kept out of training | {fresh} |",
        "",
        "The same results, for Domovoi to read:",
        "",
        CARD_FENCE,
        data,
        "```",
        "",
    ])


# ── a report that came with someone else's word ──────────────────────────
# A stranger's text: anyone can write a block with the right hash, so the
# figures are shown as their claim, never as ours. The parser's job is that
# nothing in the block can do anything but be a few numbers.

REPORTED = "Reported by the house that made it, not checked here."
UNREADABLE = "The test results in this file couldn't be read."
IMPORTED_NEXT_STEP = "Ask whoever made it, or train your own."
IMPORTED_NEXT_STEP_NO_TRAINING = "Ask whoever made it."
TEST_VOICES_EACH = 50
#: A card carries the day of the test and nothing else.
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
#: More speech than the trainer's set could hold (5,000,000 chunks).
MAX_REPORTED_HOURS = 112.0
#: Test set 1's twelve clips (noise, dB, level, speed, echo), as
#: scripts/wake_word/docker/wake_testset.py makes them; a server with no
#: room files makes them all without echo.
TEST_SET_1 = (
    ("none", None, "normal", 0.75, False), ("none", None, "normal", 1.0, True),
    ("none", None, "normal", 1.25, False), ("noise", 10, "normal", 1.0, False),
    ("noise", 0, "normal", 0.75, True), ("music", 10, "normal", 1.25, True),
    ("music", 0, "normal", 1.0, False), ("talk", 5, "normal", 1.0, True),
    ("none", None, "quiet", 1.0, False), ("noise", 10, "quiet", 1.25, True),
    ("music", 10, "quiet", 0.75, False), ("talk", 5, "quiet", 1.0, True),
)


def _unique_keys(pairs: list) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise _bad("a key twice")
    return out


def _no_constants(name: str) -> None:
    raise _bad(f"{name} is not a number")


def _plausible(report: dict) -> bool:
    """The limits a report made here always meets, past parse_report's
    types and ranges."""
    if not _DAY.match(report["tested_at"]):
        return False
    # The test's own clips: a sender can't leave the noise or music out.
    clips = [(c["noise"], c["snr_db"], c["level"], c["speed"], c["echo"])
             for c in report["conditions"]]
    if clips not in (list(TEST_SET_1), [c[:4] + (False,) for c in TEST_SET_1]):
        return False
    voices = report["voices"]
    if len({v["voice"] for v in voices}) != len(voices):
        return False
    if any(sum(v["type"] == t for v in voices) != TEST_VOICES_EACH for t in ("f", "m")):
        return False
    gate = report["gate"]
    if not (0 <= gate["threshold"] <= 1 and 1 <= gate["patience"] <= 5
            and 0 <= gate["cooldown_s"] <= 10):
        return False
    fw = report["false_wakes"]
    if fw is not None:
        if (not 0.1 <= fw["hours"] <= MAX_REPORTED_HOURS
                or round(fw["hours"], 1) != fw["hours"]) or set(fw["count"]) != {f"{k / 100:.2f}" for k in FALSE_WAKE_STEPS}:
            return False
        # A room can't wake more often than its cooldown allows.
        most = fw["hours"] * 3600 / COOLDOWN_SEC_DEFAULT + 1
        if any(n > most for n in fw["count"].values()):
            return False
    return report["complete"] is True


def parse_card(card: Any, model_sha256: str) -> tuple[dict | None, bool]:
    """(the report in a model card, whether there is one that can't be
    read). (None, False): the card claims nothing. Never raises.

    One block, at the very end of the card, at most
    :data:`CARD_BLOCK_MAX_BYTES`; strict JSON (no key twice, no NaN or
    Infinity, no unknown key); the report of exactly the model in the zip."""
    if type(card) is not str:
        return None, False
    lines = card.replace("\r\n", "\n").rstrip().split("\n")
    fences = sum(1 for line in lines if line.rstrip() == CARD_FENCE)
    if not fences:
        return None, False
    if fences != 1 or len(lines) < 3 or lines[-1] != "```" or lines[-3].rstrip() != CARD_FENCE:
        return None, True
    data = lines[-2]
    try:
        if len(data.encode("utf-8")) > CARD_BLOCK_MAX_BYTES:
            return None, True
        report = parse_report(json.loads(
            data, object_pairs_hook=_unique_keys, parse_constant=_no_constants))
        if report is None or report["model_sha256"] != model_sha256 or not _plausible(report):
            return None, True
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None, True
    return report, False
