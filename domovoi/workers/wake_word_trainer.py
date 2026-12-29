"""Custom wake-word trainer worker (Feature 5).

Drains the ``training`` queue head of the ``wake_words`` table and turns
each one's recorded positive clips into a trained openWakeWord ``<slug>.onnx``.

WHY THIS WORKER NEVER TRAINS IN-PROCESS
=======================================
openWakeWord's *automatic* training pipeline depends on
``piper-sample-generator``, which is **Linux-only**. So this worker does NOT
import openWakeWord and train inside the event loop. Instead it shells out to
the **configured command** (``settings.wake_word_train_command``), which
Settings → Wake words → "Turn on wake-word training" sets to the repo's own
wrapper (``scripts/wake_word/train_wake_word.py``): it runs the training in
a Linux container, on a GPU when Docker can reach one. The command
template's placeholders ``{clips_dir} {phrase} {slug} {out}`` are
substituted, the command is split with :func:`shlex.split`, and it runs in
a worker thread so the blocking shell-out never stalls the event loop. On a
clean exit the worker expects the model to have materialized at
``<wake_models_dir>/<slug>.onnx``.

What the command gets beside its argv (environment):

* the trainer's knobs from the settings (``WAKE_TRAINER_IMAGE``, samples,
  steps, CPUs, memory, …; Settings → Advanced → Wake words) and any
  other ``WAKE_TRAINER_*`` line in ``domovoi/.env``, so none of them needs
  a shell or a systemd drop-in any more;
* ``WAKE_TRAINER_DEADLINE_SEC``, a minute under this worker's own time
  limit, so the wrapper removes its container before the worker gives up;
* ``WAKE_PRONUNCIATIONS``: how the phrase's words are said, from Domovoi's
  own phonemizer (the household's "say it like" list first), for the
  words the dictionary lacks (the near-miss negatives are built from it);
* ``WAKE_SYNTH_IPA``: the same pronunciations as IPA in the voice's
  espeak "en-us" symbols, for every word the household's list (or the
  lexicon's own fixes) covers. The synthetic positives are spoken from it:
  "Domovoi" as DOH-moe-voy, not espeak-ng's DOM-oo-voy.

ONE AT A TIME, AND NOTHING LEFT BEHIND
======================================
Words train one after another (one tick drains the queue serially), never
while Settings is setting training up. When the time limit passes, or the
core stops while a word trains, the command is asked to stop (SIGTERM to
its process group, a kill after a grace period) and, when it is the repo's
wrapper, ``train_wake_word.py --stop`` removes the training container
(``docker run`` alone leaves it running). The first tick after a start
does the same for a container a crashed core left behind. A word cut off
by a shutdown stays queued and trains again after the restart; one that
ran out of time is marked failed with the limit in the message.

GATING (off by default)
=======================
The worker is gated OFF by ``settings.wake_word_trainer_enabled`` (default
``False``): it is not started at boot while that is off, and a tick trains
nothing once it has been switched off. "Turn on wake-word training" starts
it without a restart. Even when started, an EMPTY ``wake_word_train_command``
fails a queued row with a pointer to Settings → Wake words rather than
leaving it in ``training`` forever.

Lifecycle (start/stop/_run/tick) follows the standard core worker
template (see :class:`domovoi.workers.timer_watcher.TimerWatcher`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text

from domovoi import egress, lifecycle, wake_clip_quality
from domovoi.config import settings
from domovoi.db.session import session_scope
from domovoi.models import WAKE_PHRASE_PATTERN
from domovoi.workers.base import Worker

# Compiled once; every queued row is checked against it before its
# phrase becomes an argument to the operator's training command.
_PHRASE_RE = re.compile(WAKE_PHRASE_PATTERN)


def phrase_is_speakable(phrase: str | None) -> bool:
    """Is this a phrase someone could say out loud — letters, digits,
    spaces and the punctuation that appears inside a spoken name?

    The bound exists because the phrase becomes an ARGUMENT to
    ``wake_word_train_command``, which the README suggests writing as a
    ``docker run …`` / ``wsl …`` wrapper.
    """
    return bool(_PHRASE_RE.fullmatch(phrase or ""))


def build_train_argv(cmd_template: str, **values: str) -> list[str]:
    """Turn the operator's command TEMPLATE into an argv list.

    The template is split into tokens FIRST and each placeholder is then
    substituted inside a single token, so a value is always exactly one
    element of argv. Formatting the whole string and splitting afterwards
    — which is what this used to do — let a value containing a quote or a
    space decide how many arguments the command received, and where they
    landed relative to, say, an image name.

    posix=False on Windows so the substituted Windows paths (the clips /
    out dirs live under ~/.domovoi) keep their backslashes: POSIX mode
    treats "\\" as an escape and would mangle "C:\\Users\\…" into
    "C:Usersalex…". In that mode shlex keeps a token's surrounding double
    quotes, so they are taken off here (the template "Turn on" writes
    quotes every path).

    Raises ``ValueError`` for an unparseable template and
    ``KeyError`` / ``IndexError`` / ``ValueError`` for an unknown or
    malformed placeholder — the caller turns those into a failed row.
    """
    tokens = shlex.split(cmd_template, posix=(os.name != "nt"))
    if os.name == "nt":
        tokens = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] == '"' else t for t in tokens]
    return [token.format(**values) for token in tokens]

log = logging.getLogger(__name__)

# How long the command gets to stop after SIGTERM before it is killed (the
# wrapper removes its container in a few seconds).
_STOP_GRACE_SEC = 30.0
# The most output kept for the row's error and the log file's tail.
_OUTPUT_TAIL_LINES = 400

# Stored on a row when training can't proceed because no command is
# configured. Surfaced verbatim on the Wake Words tab.
_NO_COMMAND_MSG = (
    "wake-word training is not turned on: Settings > Wake words > "
    "\"Turn on wake-word training\" (wake_word_train_command is empty; "
    "see scripts/wake_word/README.md)"
)

# Stored on a queued row when the internet answer is ``never``: the training
# recipe downloads its training data (several GB) the first time it runs, so
# the command is not started at all. User-started, so a visible, retryable
# failure is the right outcome (CONTRACT 5.12); queue it again once online.
_INTERNET_OFF_MSG = (
    "training needs the internet the first time it runs (it downloads its "
    "training data); " + egress.TURNED_OFF_REASON
)

# The wake-word test (domovoi/wake_test.py): a run of its own, after a word
# is ready or when the dashboard asks. Words asked for wait here (in memory:
# after a restart the page offers it again).
_TEST_QUEUE: list[int] = []
_TESTING: dict = {"id": None, "slug": None, "cancel": None}

# A training is running in this process (read by the setup job and the
# dashboard's status).
_ACTIVE = threading.Event()
# The word training now, and how to stop it (the dashboard's Stop).
_CURRENT: dict = {"id": None, "cancel": None, "slug": None}
# Words the dashboard asked to stop while they trained.
_STOP_REQUESTED: set[int] = set()
# The wrapper's exit when the trainer was set up for a GPU it can't reach.
_EXIT_NO_GPU = 75
# The orphan sweep runs once per process, at the first tick.
_SWEPT = False


def training_active() -> bool:
    return _ACTIVE.is_set()


def current_training() -> int | None:
    """The id of the word training right now, or None."""
    return _CURRENT["id"] if _ACTIVE.is_set() else None


def request_stop(wake_word_id: int) -> bool:
    """The dashboard's Stop on a word that is training now: stop the run
    (its container, and the copies of the recordings with it); the worker
    then puts the word back to "recording". False when it isn't the one
    training (a queued word is the caller's to put back)."""
    cancel = _CURRENT.get("cancel")
    if _CURRENT.get("id") != wake_word_id or cancel is None or not _ACTIVE.is_set():
        return False
    _STOP_REQUESTED.add(wake_word_id)
    cancel.set()
    return True


def testing_active() -> bool:
    return _TESTING["id"] is not None


def test_pending(wake_word_id: int) -> str | None:
    """"running", "waiting" or None for this word's test."""
    if _TESTING["id"] == wake_word_id:
        return "running"
    return "waiting" if wake_word_id in _TEST_QUEUE else None


def request_test(wake_word_id: int) -> None:
    """The dashboard's "Test this word": queue it (once). The worker takes
    it after the trainings that are waiting."""
    if test_pending(wake_word_id) is None:
        _TEST_QUEUE.append(wake_word_id)


def drop_waiting_tests() -> None:
    """Training was turned off: nothing will run them."""
    _TEST_QUEUE.clear()


def request_stop_test(wake_word_id: int) -> bool:
    """Stop the test of this word, running or waiting."""
    if wake_word_id in _TEST_QUEUE:
        _TEST_QUEUE.remove(wake_word_id)
        return True
    cancel = _TESTING["cancel"]
    if _TESTING["id"] != wake_word_id or cancel is None:
        return False
    cancel.set()
    return True


def _test_dir(slug: str) -> Path:
    return Path(settings.wake_models_dir).parent / "wake_trainer" / "test" / slug


def forget_word(slug: str, wait_sec: float = 120.0) -> bool:
    """A deleted word's training files leave the cache volume (``--forget``).
    When it is the word training right now, that run is stopped first (its
    container goes, the copies of the recordings with it) and this waits
    for it to end. Blocking (a worker thread)."""
    wid = _CURRENT.get("id")
    if wid is not None and _CURRENT.get("slug") == slug and request_stop(wid):
        deadline = time.monotonic() + wait_sec
        while _ACTIVE.is_set() and time.monotonic() < deadline:
            time.sleep(0.5)
    tested = _TESTING["id"]
    if tested is not None and _TESTING["slug"] == slug and request_stop_test(tested):
        deadline = time.monotonic() + wait_sec
        while _TESTING["slug"] == slug and time.monotonic() < deadline:
            time.sleep(0.5)
    if re.fullmatch(r"[a-z0-9_]{1,80}", slug or ""):
        shutil.rmtree(_test_dir(slug), ignore_errors=True)
    return run_wrapper_maintenance("--forget", slug)


def run_wrapper_maintenance(*args: str) -> bool:
    """``train_wake_word.py --stop`` / ``--forget SLUG`` / ``--keep-only
    A,B`` with the trainer's environment, when the configured command is
    the repo's wrapper. Blocking (a worker thread). True when it ran and
    said so."""
    from domovoi import wake_trainer_setup

    stop = wake_trainer_setup.wrapper_stop_argv(settings.wake_word_train_command or "")
    if not stop:
        return False
    argv = [*stop[:-1], *args]
    try:
        r = subprocess.run(argv, env=trainer_env(60), capture_output=True, text=True, timeout=600,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("wake-word trainer: %s failed: %s", " ".join(args), e)
        return False
    if r.returncode != 0:
        log.warning("wake-word trainer: %s exited %s: %s", " ".join(args), r.returncode,
                    (r.stderr or r.stdout or "").strip()[-300:])
    return r.returncode == 0

@dataclass
class TrainRun:
    """What one run of the command came to."""

    returncode: int | None      # None: it was stopped (time limit / shutdown)
    output: str                 # the tail of its stdout+stderr
    timed_out: bool = False
    cancelled: bool = False


def _popen_kwargs() -> dict:
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0)
        return {"creationflags": flags}
    return {"start_new_session": True}


def _ask_to_stop(proc: subprocess.Popen) -> None:
    """SIGTERM to the command's process group (the wrapper removes its
    container on it); CTRL_BREAK on Windows."""
    try:
        if os.name == "nt":
            proc.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    except (OSError, ValueError):
        pass


def _kill(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ValueError):
        pass


def _run_stop(stop_argv: list[str], env: dict[str, str]) -> None:
    """The wrapper's ``--stop``: remove whatever training container is left."""
    try:
        subprocess.run(stop_argv, env=env, capture_output=True, text=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("wake-word trainer: %s failed: %s", " ".join(stop_argv), e)


def run_train_command(argv: list[str], *, env: dict[str, str], timeout: float,
                      cancel: threading.Event, log_path: Path | None = None,
                      stop_argv: list[str] | None = None,
                      on_line=None) -> TrainRun:
    """Run the training command to the end, the time limit, or ``cancel``
    (blocking; the worker runs it in a thread). Its output goes to
    ``log_path`` (whole), ``on_line`` (each line, as it comes) and the
    returned tail. When it has to be stopped: SIGTERM, ``_STOP_GRACE_SEC``,
    a kill, then ``stop_argv`` (the wrapper's ``--stop``) for anything it
    left running."""
    tail: deque[str] = deque(maxlen=_OUTPUT_TAIL_LINES)
    logf = None
    if log_path is not None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            logf = open(log_path, "w", encoding="utf-8", errors="replace")
        except OSError as e:
            log.warning("wake-word trainer: no log file %s (%s)", log_path, e)
    proc = subprocess.Popen(
        argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
        **_popen_kwargs(),
    )

    def pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            tail.append(line.rstrip("\r\n")[-2000:])
            if on_line is not None:
                try:
                    on_line(tail[-1])
                except Exception:  # noqa: BLE001 - a progress hook never stops the run
                    pass
            if logf is not None:
                try:
                    logf.write(line)
                    logf.flush()
                except OSError:
                    pass

    reader = threading.Thread(target=pump, name="wake-train-output", daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    timed_out = cancelled = False
    try:
        while True:
            try:
                proc.wait(timeout=1.0)
                break
            except subprocess.TimeoutExpired:
                pass
            if cancel.is_set():
                cancelled = True
            elif time.monotonic() >= deadline:
                timed_out = True
            if timed_out or cancelled:
                _ask_to_stop(proc)
                if os.name == "nt" and stop_argv:
                    # No signal reaches a console-less child on Windows:
                    # remove the container first, which ends `docker run`.
                    _run_stop(stop_argv, env)
                try:
                    proc.wait(timeout=_STOP_GRACE_SEC)
                except subprocess.TimeoutExpired:
                    _kill(proc)
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                break
        reader.join(timeout=10)
        if (timed_out or cancelled) and stop_argv:
            _run_stop(stop_argv, env)
    finally:
        if logf is not None:
            try:
                logf.close()
            except OSError:
                pass
    return TrainRun(
        returncode=None if (timed_out or cancelled) else proc.returncode,
        output="\n".join(tail),
        timed_out=timed_out,
        cancelled=cancelled,
    )


# Settings → the wrapper's environment (0 / "" = leave the wrapper's default).
_KNOBS = {
    "WAKE_TRAINER_IMAGE": "wake_trainer_image",
    "WAKE_TRAINER_CACHE_VOLUME": "wake_trainer_cache_volume",
    "WAKE_TRAINER_N_SAMPLES": "wake_trainer_n_samples",
    "WAKE_TRAINER_N_SAMPLES_VAL": "wake_trainer_n_samples_val",
    "WAKE_TRAINER_STEPS": "wake_trainer_steps",
    "WAKE_TRAINER_REAL_TARGET_FRACTION": "wake_trainer_real_target_fraction",
    "WAKE_TRAINER_CPUS": "wake_trainer_cpus",
}


def _env_file_trainer_keys() -> dict[str, str]:
    """``WAKE_TRAINER_*`` lines of domovoi/.env that are not settings (the
    wrapper's other knobs: shm size, CPU set, docker binary, …)."""
    try:
        from dotenv import dotenv_values

        from domovoi.config_env_writer import _ENV_FILE

        values = dotenv_values(_ENV_FILE)
    except Exception:  # noqa: BLE001 - no .env, or unreadable: nothing extra
        return {}
    return {k.upper(): str(v) for k, v in values.items()
            if v is not None and k.upper().startswith("WAKE_TRAINER_")}


def trainer_env(timeout: int, pronunciations: str = "", synth_ipa: str = "", *,
                synthetic_only: bool = False, extra_negatives: str = "") -> dict[str, str]:
    """The command's environment: the core's own, the trainer knobs from
    the settings and ``.env``, the wrapper's deadline and the phrase's
    pronunciations. The process environment wins over ``.env`` (as it does
    for the settings themselves), except ``WAKE_SYNTHETIC_ONLY``, which is
    the word's own: "1" for a synthetic-voices-only word, absent otherwise,
    and ``WAKE_EXTRA_NEGATIVES``, the near misses of the published word a
    household copy tunes (absent for any other word)."""
    env = dict(os.environ)
    for key, value in _env_file_trainer_keys().items():
        env.setdefault(key, value)
    for key, field in _KNOBS.items():
        value = getattr(settings, field, None)
        if isinstance(value, bool) or value in (None, "", 0, 0.0):
            env.pop(key, None)
            continue
        env[key] = f"{value:g}" if isinstance(value, float) else str(value)
    mem = int(getattr(settings, "wake_trainer_memory_gb", 0) or 0)
    if mem > 0:
        env["WAKE_TRAINER_MEMORY"] = f"{mem}g"
    env["WAKE_TRAINER_DEADLINE_SEC"] = str(max(60, int(timeout) - 60))
    for key, value in (("WAKE_PRONUNCIATIONS", pronunciations), ("WAKE_SYNTH_IPA", synth_ipa),
                       ("WAKE_SYNTHETIC_ONLY", "1" if synthetic_only else ""),
                       # A household copy of a published word ("Tune Domovoi"):
                       # that word's own near misses (domovoi/wake_tuning.py).
                       ("WAKE_EXTRA_NEGATIVES", extra_negatives)):
        if value:
            env[key] = value
        else:
            env.pop(key, None)
    # This house's training and preview containers (domovoi/docker_names.py):
    # suffixed names and the house label, and the wrapper's clean-up stops
    # only containers with this house's label, never another house's
    # training. A name set by hand (process environment or .env) wins.
    from domovoi import docker_names

    sfx = docker_names.require()      # raises while the running core doesn't know it
    if sfx:
        env.setdefault("WAKE_TRAINER_CONTAINER", docker_names.docker_name("domovoi-wake-train"))
        env.setdefault("WAKE_TRAINER_PREVIEW_CONTAINER", docker_names.docker_name("domovoi-wake-preview"))
        env["WAKE_TRAINER_HOUSE"] = sfx
    return env


def empty_clips_dir() -> Path:
    """An empty folder to hand a synthetic-voices-only training as its
    clips (``~/.domovoi/wake_trainer/no_clips``): the command template
    always names a clips folder, and this one never holds a recording.
    Anything found in it is removed first. Blocking."""
    d = Path(settings.wake_models_dir).parent / "wake_trainer" / "no_clips"
    if d.is_dir():
        for child in d.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
    d.mkdir(parents=True, exist_ok=True)
    return d


def count_wavs(clips_dir: Path) -> int:
    """The recordings a run hands the trainer: the ``*.wav`` files at the
    top of its clips folder (what the container reads; the analysis and
    training subfolders are not looked into)."""
    try:
        return sum(1 for p in Path(clips_dir).glob("*.wav") if p.is_file())
    except OSError:
        return 0


_TOKEN_RE = re.compile(r"^[a-z0-9'.-]+\Z")


def phrase_pronunciations(phrase: str) -> str:
    """``word=PHONES;…`` for the phrase's words that Domovoi's own
    phonemizer (MIT; ``domovoi/phonemizer/``) can say better than the
    trainer's dictionary: every word on the "say it like" list (the
    household's, and the defaults, "Domovoi = DOH-moe-voy" among them),
    and every word its dictionary lacks (its own model's guess). The
    trainer uses these, not espeak-ng's, to build near-miss phrases.
    "" when the phonemizer can't load."""
    try:
        from domovoi.phonemizer import get_phonemizer, pronunciation_key

        ph = get_phonemizer()
        listed = ph.pronunciations()
    except Exception as e:  # noqa: BLE001 - the trainer falls back to espeak-ng
        log.debug("wake-word trainer: no phonemizer (%s)", e)
        return ""
    out: list[str] = []
    for token in dict.fromkeys(w.lower() for w in (phrase or "").split()):
        if not _TOKEN_RE.match(token):
            continue
        phones: list[str] | None = None
        try:
            entry = listed.get(pronunciation_key(token))
        except Exception:  # noqa: BLE001 - not a word the list could hold
            entry = None
        if entry is not None and entry.phones:
            phones = list(entry.phones)
        else:
            try:
                arpa, source = ph.word_arpa(token)
            except Exception:  # noqa: BLE001
                continue
            if source in ("model", "compound", "hyphen"):
                phones = list(arpa)
        if phones:
            out.append(f"{token}={' '.join(phones)}")
    return ";".join(out)


def _lexicon_fixes() -> frozenset[str]:
    """The words domovoi/phonemizer/data/lexicon_corrections.txt fixes."""
    try:
        from domovoi.phonemizer import DATA_DIR

        text = (Path(DATA_DIR) / "lexicon_corrections.txt").read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return frozenset()
    return frozenset(line.split()[0] for line in text.splitlines()
                     if line.strip() and not line.startswith("#"))


def synthesis_ipa(phrase: str) -> str:
    """``word=IPA;…`` for the phrase's words whose pronunciation the
    household gave (the "say it like" list, its shipped defaults
    "Domovoi = DOH-moe-voy" and "Domo = DOH-moe" included) or the lexicon
    fixes, in the "en-us" symbols of the generator's voice. The trainer
    speaks its synthetic clips from these instead of espeak-ng's reading.
    "" when there are none or the phonemizer can't load."""
    try:
        from domovoi.phonemizer import get_phonemizer

        detail = get_phonemizer().phonemize_detailed(phrase or "", dialect="en-us")
    except Exception as e:  # noqa: BLE001 - the trainer falls back to espeak-ng
        log.debug("wake-word trainer: no synthesis pronunciations (%s)", e)
        return ""
    fixes = _lexicon_fixes()
    out: dict[str, str] = {}
    for _sentence, items in detail:
        for it in items:
            word, ipa = it.get("w"), it.get("ipa") or ""
            if (it.get("kind") == "word" and word and _TOKEN_RE.match(word) and ipa
                    and (it.get("src") == "say" or word in fixes)
                    and not any(c.isspace() or c in "=;" for c in ipa)):
                out.setdefault(word, ipa)
    return ";".join(f"{w}={ipa}" for w, ipa in out.items())


def _record_for_card(slug: str, *, synthetic_only: bool, recordings: int,
                     env: dict[str, str], phrase: str = "") -> None:
    """Blocking. Keep the finished run's facts for the model card."""
    from domovoi import wake_model_card, wake_trainer_setup
    from domovoi.git_version import version_label

    wake_model_card.record_training(
        slug, synthetic_only=synthetic_only, recordings=recordings, env=env,
        gpu=wake_trainer_setup.recorded_gpu(),
        trainer_source=wake_trainer_setup.recorded_image_src(),
        domovoi_version=version_label(), phrase=phrase,
    )


def _read_report(trace_file: Path, digest: str,
                 threshold: float) -> tuple[dict, str | None]:
    """Blocking. The container's trace through the room's gate. Raises
    OSError or ValueError."""
    from domovoi import wake_test

    if not trace_file.is_file():        # never open a pipe: it would wait forever
        raise ValueError("there is no trace")
    with open(trace_file, "rb") as f:
        raw = f.read(wake_test.TRACE_MAX_BYTES + 1)
    if len(raw) > wake_test.TRACE_MAX_BYTES:
        raise ValueError("the trace is too large")
    trace = wake_test.parse_trace(json.loads(raw))
    if trace["model_sha256"] != digest:
        raise ValueError("the trace is of another model")
    return wake_test.build_report(trace, threshold), trace.get("speech_state")


def _keep_samples(out_dir: Path, report: dict) -> list[dict]:
    """Blocking. The clips to listen to; a report is kept without them."""
    from domovoi import wake_test

    try:
        return wake_test.keep_samples(out_dir, report)
    except OSError as e:
        log.warning("wake-word test: no clips to listen to (%s)", e)
        return []


def _log_dir() -> Path:
    return Path(settings.wake_models_dir).parent / "wake_trainer" / "logs"


# Exit codes of a command that was stopped from outside (SIGHUP, SIGINT,
# SIGTERM, as the wrapper reports them, or as Python's subprocess does).
_STOPPED_CODES = frozenset({129, 130, 143, -1, -2, -15})


def error_tail(output: str, limit: int = 1000) -> str:
    """What a failed run's row says: the wrapper's and the entrypoint's own
    lines and any error line, else the last plain lines. The generator's
    DEBUG chatter and progress bars are left in the log file."""
    lines = [ln.strip() for ln in (output or "").splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith(("DEBUG:", "INFO:"))
             and "it/s]" not in ln and "s/it]" not in ln]
    own = [ln for ln in lines if ln.startswith(("[wake-trainer]", "[entrypoint]"))
           or "FATAL" in ln or "Error" in ln or "error:" in ln]
    picked = own[-6:] if own else lines[-8:]
    return "\n".join(picked)[-limit:]


class WakeWordTrainer(Worker):
    """Background task that trains queued custom wake words.

    ``tick()`` claims the oldest ``training`` wake word and either marks it
    failed (no command / training error) or ready (model produced). It is safe
    to call even when the trainer is disabled — ``main.py`` gates *starting*
    the worker on ``settings.wake_word_trainer_enabled``, and ``tick`` also
    no-ops cleanly when it is off or there's nothing to train."""

    # Declarative registration (design §4.5): gated by
    # wake_word_trainer_enabled, suppressed under stubs so the suite never
    # shells out (tick() is unit-tested with a patched runner).
    name = "wake_word_trainer"
    enabled_setting = "wake_word_trainer_enabled"
    interval_setting = "wake_word_trainer_loop_sec"
    stub_suppressed = True

    async def tick(self) -> int:
        """Drain the training queue: keep claiming jobs until a pass
        processes nothing (drain-immediately
        behavior under the declarative runner). Returns how many wake
        words were processed this tick."""
        if not settings.wake_word_trainer_enabled:
            return 0
        from domovoi import wake_trainer_setup

        if wake_trainer_setup.job_running():
            return 0   # the image may be rebuilding under us
        await self._sweep_orphans()
        from domovoi import smart_memory

        processed = 0
        # Training borrows the memory while a job runs (Memory use,
        # domovoi/smart_memory.py): from the moment one is claimed (see
        # `_train_one`; never around an idle look at the queue) the loaded
        # voice models get the short keep-alive, so Ollama frees them; the
        # wake preload still works. When the queue is done the file cache is
        # handed back and the models load again if the choice wants them.
        self._in_tick, self._borrowed = True, False
        try:
            while True:
                # Trainings first; then the tests the dashboard asked for.
                n = await self._train_one() or await self._test_requested()
                processed += n
                if not n or not settings.wake_word_trainer_enabled:
                    return processed
        finally:
            self._in_tick = False
            if self._borrowed:
                self._borrowed = False
                smart_memory.borrow_end("wake-word training")

    async def _sweep_orphans(self) -> None:
        """Once per process: remove a training container a previous core
        left running (killed, crashed) before training anything."""
        global _SWEPT
        if _SWEPT:
            return
        _SWEPT = True
        from domovoi import wake_trainer_setup

        stop = wake_trainer_setup.wrapper_stop_argv(settings.wake_word_train_command or "")
        if not stop:
            return
        # A container, or copies of recordings, a killed core left; and the
        # training files of words deleted while the core couldn't be told.
        try:
            async with session_scope() as s:
                rows = (await s.execute(text("SELECT slug FROM wake_words"))).all()
            keep = ",".join(r[0] for r in rows)
        except Exception as e:  # noqa: BLE001 - the sweep is best effort
            log.warning("wake-word trainer: no word list for the sweep (%s)", e)
            keep = None
        args = ["--stop"] + (["--keep-only", keep] if keep is not None else [])
        await asyncio.to_thread(run_wrapper_maintenance, *args)

    async def _begin_borrow(self) -> None:
        """A job was claimed inside :meth:`tick`: the AI models make room
        now (once per tick; :meth:`tick` gives the memory back)."""
        if getattr(self, "_in_tick", False) and not getattr(self, "_borrowed", False):
            from domovoi import smart_memory

            self._borrowed = True
            await smart_memory.borrow_begin("wake-word training")

    async def _train_one(self) -> int:
        """Train (or fail) the oldest queued wake word. Returns 1 if a row was
        processed, 0 if the queue was empty (or the core is stopping)."""
        if lifecycle.shutting_down():
            return 0
        async with session_scope() as s:
            from domovoi.db.repositories import WakeWordsRepository

            repo = WakeWordsRepository(s)
            row = await repo.next_training()
            if row is None:
                return 0

        await self._begin_borrow()

        wake_word_id = int(row["id"])
        slug = row["slug"]
        phrase = row["phrase"]

        # CORE-10. The web route bounds the phrase on the way in; this is
        # the same check where it matters, because a row may predate that
        # bound or have arrived another way, and the next thing that
        # happens to `phrase` is that it becomes an argument to a command
        # the operator configured.
        if not phrase_is_speakable(phrase):
            await self._mark_failed(
                wake_word_id,
                "wake-word phrase must be letters, digits, spaces, "
                "or the punctuation , . ' -",
            )
            return 1

        cmd_template = (settings.wake_word_train_command or "").strip()
        if not cmd_template:
            # Training is gated/unconfigured — fail loudly with the pointer so
            # the row doesn't sit in 'training' forever and the dashboard shows
            # actionable guidance rather than a silent stall.
            await self._mark_failed(wake_word_id, _NO_COMMAND_MSG)
            return 1

        if egress.internet_turned_off():
            # No train command under never: it would fetch its data set.
            await self._mark_failed(wake_word_id, _INTERNET_OFF_MSG)
            log.info("wake-word trainer: slug=%s not trained: internet off", slug)
            return 1

        synthetic_only = bool(row.get("synthetic_only"))
        raw_dir = Path(settings.wake_clips_dir) / slug
        staged_upto = 0
        n_selected = 0
        if synthetic_only:
            # Synthetic voices only: the command gets an EMPTY clips folder
            # (never the word's own, whatever is in it), and the repo's
            # wrapper, told by WAKE_SYNTHETIC_ONLY, mounts none at all.
            try:
                clips_dir = await asyncio.to_thread(empty_clips_dir)
            except OSError as e:
                await self._mark_failed(
                    wake_word_id, f"could not prepare an empty clips folder: {e}")
                return 1
            log.info("wake-word trainer: slug=%s trains on synthetic voices only", slug)
        else:
            # Hand the trainer ONLY the clips the operator selected.
            # stage_selected rebuilds <slug>/.training/ with the selected raw
            # clips (re-indexed); if nothing is selected / sidecars predate
            # this feature (count 0), fall back to the raw slug dir so a
            # queued word still trains on what's there.
            # The highest clip this run trains on, read BEFORE staging: a
            # clip that lands after it (a take running on) is numbered above
            # it and reads as "new since the last training" once this run
            # succeeds.
            try:
                staged_upto = await asyncio.to_thread(wake_clip_quality.max_clip_number, raw_dir)
            except Exception:  # noqa: BLE001 - the marker is best effort
                staged_upto = 0
            try:
                staged, n_selected = await asyncio.to_thread(
                    wake_clip_quality.stage_selected_clips, raw_dir
                )
                clips_dir = staged if n_selected > 0 else raw_dir
                log.info(
                    "wake-word trainer: slug=%s staged %d selected clip(s) → %s",
                    slug, n_selected, clips_dir,
                )
            except Exception as e:
                log.warning(
                    "wake-word trainer: clip staging failed for slug=%s (%s); "
                    "training on the raw clip dir", slug, e,
                )
                clips_dir = raw_dir
        # How many recordings this run hands the trainer: what the model
        # says it was made from ("synthetic + N of your recordings").
        n_used = 0 if synthetic_only else await asyncio.to_thread(count_wavs, clips_dir)
        out_path = Path(settings.wake_models_dir) / f"{slug}.onnx"
        await asyncio.to_thread(out_path.parent.mkdir, parents=True, exist_ok=True)

        try:
            argv = build_train_argv(
                cmd_template,
                clips_dir=str(clips_dir),
                phrase=phrase,
                slug=slug,
                out=str(out_path),
            )
        except (KeyError, IndexError, ValueError) as e:
            await self._mark_failed(
                wake_word_id, f"bad wake_word_train_command template: {e}"
            )
            return 1
        if not argv:
            await self._mark_failed(
                wake_word_id, "wake_word_train_command is empty after splitting"
            )
            return 1

        from domovoi import wake_trainer_setup

        timeout = wake_trainer_setup.train_timeout_sec()
        pron = await asyncio.to_thread(phrase_pronunciations, phrase)
        synth = await asyncio.to_thread(synthesis_ipa, phrase)
        from domovoi import wake_tuning

        env = trainer_env(timeout, pron, synth, synthetic_only=synthetic_only,
                          extra_negatives=wake_tuning.extra_negatives_env(slug))
        if wake_trainer_setup.recorded_gpu():
            # Set up for the GPU: refuse the CPU rather than train for over
            # an hour under a limit sized for the GPU (review, 2026-10-13).
            env["WAKE_TRAINER_REQUIRE_GPU"] = "1"
        else:
            env.pop("WAKE_TRAINER_REQUIRE_GPU", None)
        stop_argv = wake_trainer_setup.wrapper_stop_argv(cmd_template)
        log_path = _log_dir() / f"{slug}.log"
        cancel = threading.Event()

        log.info("wake-word trainer: training slug=%s via %r (limit %d s)", slug, argv, timeout)
        _CURRENT.update(id=wake_word_id, cancel=cancel, slug=slug)
        _ACTIVE.set()
        try:
            fut = asyncio.ensure_future(asyncio.to_thread(
                run_train_command, argv, env=env, timeout=timeout, cancel=cancel,
                log_path=log_path, stop_argv=stop_argv,
            ))
            try:
                result = await asyncio.shield(fut)
            except asyncio.CancelledError:
                # The core is stopping: stop the command and its container
                # (the thread does it; give it what the shutdown allows),
                # and leave the row queued so it trains after the restart.
                cancel.set()
                log.warning("wake-word trainer: stopping the training of slug=%s "
                            "(Domovoi is shutting down); it trains again after the "
                            "restart", slug)
                try:
                    await asyncio.wait_for(fut, timeout=_STOP_GRACE_SEC + 5)
                except BaseException:  # noqa: BLE001 - shutting down regardless
                    pass
                raise
        except (OSError, ValueError) as e:
            await self._mark_failed(wake_word_id, f"train command failed to run: {e}")
            return 1
        finally:
            _ACTIVE.clear()
            _CURRENT.update(id=None, cancel=None, slug=None)

        if wake_word_id in _STOP_REQUESTED:
            # The dashboard's Stop: back to "recording" with its clips, not
            # queued again (the run's container and copies are gone).
            _STOP_REQUESTED.discard(wake_word_id)
            await self._mark_stopped(wake_word_id)
            log.info("wake-word trainer: slug=%s stopped from the dashboard", slug)
            return 1

        if result.returncode == _EXIT_NO_GPU:
            await self._mark_failed(
                wake_word_id,
                "not trained: training was set up for the GPU, and Docker can't reach it "
                "now; it would take over an hour on the CPU under a time limit sized for "
                "the GPU. Settings > Wake words > Check the GPU and trainer again "
                "(Restart Domovoi first if the GPU runtime was lost), or turn training on "
                "again with the CPU. " + error_tail(result.output, 400),
            )
            return 1

        if result.cancelled or result.returncode in _STOPPED_CODES:
            # systemd's SIGTERM reaches the wrapper too (one control group),
            # and it removes its container and exits a moment before the
            # worker's own cancel: a shutdown, not a failure. The word stays
            # queued and trains again after the restart.
            for _ in range(30):
                if lifecycle.shutting_down():
                    break
                await asyncio.sleep(0.1)
            if lifecycle.shutting_down():
                log.warning("wake-word trainer: slug=%s stopped because Domovoi is "
                            "shutting down; it trains again after the restart", slug)
                return 0

        if result.timed_out:
            await self._mark_failed(
                wake_word_id,
                f"train command timed out after {timeout}s and was stopped "
                "(Settings > Advanced > Wake words > Training time limit)",
            )
            log.warning("wake-word trainer: slug=%s timed out after %d s", slug, timeout)
            return 1

        if result.returncode == 0 and await asyncio.to_thread(out_path.is_file):
            # model_ref is the slug — the served <slug>.onnx, the Pi's
            # effective wake word, and the openWakeWord prediction-dict key all
            # equal it (the load-bearing slug invariant).
            # Which clips this model has seen: the row's "N new clips since
            # the last training" counts the ones numbered above it.
            if not synthetic_only:
                try:
                    await asyncio.to_thread(
                        wake_clip_quality.record_trained, raw_dir,
                        last_clip=staged_upto, clips=n_used,
                    )
                except Exception as e:  # noqa: BLE001 - never fails a trained word
                    log.warning("wake-word trainer: no training marker for slug=%s (%s)",
                                slug, e)
            await self._mark_ready(wake_word_id, slug, trained_clips=n_used)
            # What the model card says about this run (Download on the
            # dashboard): when, which Domovoi and trainer build, the knobs.
            try:
                await asyncio.to_thread(
                    _record_for_card, slug, synthetic_only=synthetic_only,
                    recordings=n_used, env=env, phrase=phrase,
                )
            except Exception as e:  # noqa: BLE001 - never fails a trained word
                log.warning("wake-word trainer: no model-card record for slug=%s (%s)", slug, e)
            log.info("wake-word trainer: slug=%s trained → %s", slug, out_path)
            # "Tune Domovoi": the household copy is ready, so the rooms on
            # the published word move to it (domovoi/wake_tuning.py).
            if wake_tuning.is_tuned(slug):
                try:
                    await wake_tuning.after_trained(slug)
                except Exception as e:  # noqa: BLE001 - never fails a trained word
                    log.warning("wake-word trainer: rooms not moved to %s (%s)", slug, e)
            # The word is ready and in use: now its test, which can only
            # ever add a report (never touches the word).
            if wake_word_id in _TEST_QUEUE:
                _TEST_QUEUE.remove(wake_word_id)
            from domovoi import wake_trainer_setup

            if wake_trainer_setup.busy():
                request_test(wake_word_id)   # the image may be rebuilding: later
            else:
                await self._test_word(wake_word_id)
        else:
            # Surface the tail of the output so the dashboard shows
            # something diagnosable without exposing the full multi-MB log
            # (that one is in ~/.domovoi/wake_trainer/logs/<slug>.log).
            tail = error_tail(result.output)
            detail = (
                f"train command exited {result.returncode}"
                + (f": {tail}" if tail else "")
            )
            if result.returncode == 0:
                detail = (
                    f"train command exited 0 but {out_path.name} was not "
                    "produced"
                )
            await self._mark_failed(wake_word_id, detail)
            log.warning("wake-word trainer: slug=%s failed: %s", slug, detail[:300])
        return 1

    async def _test_requested(self) -> int:
        """Run the oldest test the dashboard asked for; 0 when none waits."""
        from domovoi import wake_trainer_setup

        if not _TEST_QUEUE or lifecycle.shutting_down():
            return 0
        if wake_trainer_setup.busy():
            return 0   # the image may be rebuilding under us; the test waits
        wake_word_id = _TEST_QUEUE.pop(0)
        await self._test_word(wake_word_id)
        return 1

    async def _test_word(self, wake_word_id: int) -> None:
        """Test a ready word. Whatever goes wrong stays here: the word, its
        model and the training queue are left as they are."""
        # Claimed before the first await, so Stop, a second "Test this word"
        # and "Turn off" all see it while it is still getting ready.
        cancel = threading.Event()
        _TESTING.update(id=wake_word_id, slug=None, cancel=cancel)
        try:
            await self._run_test(wake_word_id, cancel)
        except Exception as e:  # noqa: BLE001 - a test never fails a word
            log.warning("wake-word test of word %s did not finish: %s", wake_word_id, e)
        finally:
            _TESTING.update(id=None, slug=None, cancel=None)

    async def _run_test(self, wake_word_id: int, cancel: threading.Event) -> None:
        from domovoi import wake_model_card, wake_trainer_setup

        if lifecycle.shutting_down():
            return
        async with session_scope() as s:
            from domovoi.db.repositories import WakeWordsRepository

            row = await WakeWordsRepository(s).get(wake_word_id)
        if row is None or row["status"] != "ready" or not phrase_is_speakable(row["phrase"]):
            return
        slug = row["slug"]
        _TESTING["slug"] = slug
        cmd_template = (settings.wake_word_train_command or "").strip()
        out_dir = _test_dir(slug)
        argv = wake_trainer_setup.test_argv(
            cmd_template, slug=slug, phrase=row["phrase"],
            models=str(Path(settings.wake_models_dir)), out=str(out_dir))
        if argv is None or await asyncio.to_thread(wake_trainer_setup.image_test_state) != "yes":
            return                      # this server can't test: nothing to report
        if await asyncio.to_thread(wake_model_card.imported, slug) is not None:
            return                      # added from a file: never run here
        digest = await asyncio.to_thread(wake_model_card.model_sha256, slug)
        if digest is None:
            return
        await asyncio.to_thread(wake_model_card.record_test_run, slug, "running", digest)
        state = "failed"
        try:
            await self._notify(wake_word_id)
            state = await self._score_word(row, digest, argv, out_dir, cancel)
        except Exception as e:  # noqa: BLE001 - recorded as failed below
            log.warning("wake-word test: slug=%s did not finish: %s", slug, e)
        if state is None:
            return                      # shutting down: stays "running"
        if state != "done":
            await asyncio.to_thread(wake_model_card.record_test_run, slug, state, digest)
        log.info("wake-word test: slug=%s %s", slug, state)
        await self._notify(wake_word_id)

    async def _score_word(self, row: dict, digest: str, argv: list[str], out_dir: Path,
                          cancel: threading.Event) -> str | None:
        """Run the container and keep its report. How it ended: done,
        failed, timed_out, stopped, or None for a shutdown."""
        from domovoi import wake_model_card, wake_trainer_setup, wake_tuning

        slug = row["slug"]
        # Said as the model learned it, even if respelled since.
        spoken = await asyncio.to_thread(wake_model_card.spoken_as, slug)
        phrase = spoken["phrase"] if spoken else row["phrase"]
        if not phrase_is_speakable(phrase):
            return "failed"
        cmd_template = (settings.wake_word_train_command or "").strip()
        await self._begin_borrow()
        trace_file = out_dir / "trace.json"
        await asyncio.to_thread(trace_file.unlink, missing_ok=True)
        timeout = wake_trainer_setup.test_timeout_sec()
        pron = (spoken or {}).get("pronunciations") or await asyncio.to_thread(
            phrase_pronunciations, phrase)
        synth = (spoken or {}).get("synth_ipa") or await asyncio.to_thread(synthesis_ipa, phrase)
        argv = wake_trainer_setup.test_argv(
            cmd_template, slug=slug, phrase=phrase,
            models=str(Path(settings.wake_models_dir)), out=str(out_dir))
        env = trainer_env(timeout, pron, synth,
                          extra_negatives=wake_tuning.extra_negatives_env(slug))
        if cancel.is_set():
            return "stopped"
        log.info("wake-word test: slug=%s (limit %d s)", slug, timeout)
        fut = asyncio.ensure_future(asyncio.to_thread(
            run_train_command, argv, env=env, timeout=timeout, cancel=cancel,
            log_path=_log_dir() / f"{slug}.test.log",
            stop_argv=wake_trainer_setup.wrapper_stop_argv(cmd_template),
        ))
        try:
            result = await asyncio.shield(fut)
        except asyncio.CancelledError:
            # The core is stopping: stop the container.
            cancel.set()
            try:
                await asyncio.wait_for(fut, timeout=_STOP_GRACE_SEC + 5)
            except BaseException:  # noqa: BLE001 - shutting down regardless
                pass
            raise
        try:
            if result.cancelled:
                return "stopped"
            # 124: the wrapper's own deadline, a minute before this limit.
            if result.timed_out or result.returncode == 124:
                return "timed_out"
            if result.returncode in _STOPPED_CODES:
                # systemd's SIGTERM can reach the wrapper before the cancel.
                for _ in range(30):
                    if lifecycle.shutting_down():
                        return None
                    await asyncio.sleep(0.1)
            if result.returncode == 0:
                report, speech_state = await asyncio.to_thread(
                    _read_report, trace_file, digest, float(row["threshold"]))
                samples = await asyncio.to_thread(_keep_samples, out_dir, report)
                if await asyncio.to_thread(wake_model_card.record_test, slug, report, samples,
                                           speech_state):
                    return "done"
                return "failed"
            log.warning("wake-word test: slug=%s: %s", slug, error_tail(result.output, 300))
            return "failed"
        finally:
            await asyncio.to_thread(trace_file.unlink, missing_ok=True)
            from domovoi import wake_test

            await asyncio.to_thread(wake_test.discard_candidates, out_dir)

    async def _notify(self, wake_word_id: int) -> None:
        async with session_scope() as s:
            await s.execute(text("SELECT pg_notify('wake_words_changed', :p)"),
                            {"p": str(wake_word_id)})

    async def _mark_ready(self, wake_word_id: int, model_ref: str,
                          trained_clips: int | None = None) -> None:
        async with session_scope() as s:
            from domovoi.db.repositories import WakeWordsRepository

            await WakeWordsRepository(s).mark_ready(wake_word_id, model_ref, trained_clips)
            # Same session as the status flip so the dashboard's LISTEN task
            # sees 'ready' on the post-COMMIT delivery.
            await s.execute(
                text("SELECT pg_notify('wake_words_changed', :p)"),
                {"p": str(wake_word_id)},
            )

    async def _mark_stopped(self, wake_word_id: int) -> None:
        async with session_scope() as s:
            from domovoi.db.repositories import WakeWordsRepository

            await WakeWordsRepository(s).mark_stopped(wake_word_id)
            await s.execute(
                text("SELECT pg_notify('wake_words_changed', :p)"),
                {"p": str(wake_word_id)},
            )

    async def _mark_failed(self, wake_word_id: int, error: str) -> None:
        async with session_scope() as s:
            from domovoi.db.repositories import WakeWordsRepository

            await WakeWordsRepository(s).mark_failed(wake_word_id, error)
            await s.execute(
                text("SELECT pg_notify('wake_words_changed', :p)"),
                {"p": str(wake_word_id)},
            )
