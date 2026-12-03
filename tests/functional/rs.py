"""rs.py - a REAL satellite (the repo's satellite/client.py: the windows_pc
profile on Windows, generic_pc on Linux) against a vt.py throwaway core, with
no real microphone or speakers.

It uses the satellite's own test-only hooks (satellite/debug_audio.py):
  DOMOVOI_DEBUG_MIC_DIR    - the mic plays each *.wav dropped in that folder
  DOMOVOI_DEBUG_AUDIO_SINK - wav:<dir>: everything the satellite plays is a WAV
and runs the satellite with HOME / USERPROFILE set to a throwaway folder, so
it never reads or writes a real ~/.domovoi on this machine. It connects only
to the vt.py core recorded in vt.py's current.json; a core URL on a
live-house port is refused.

  python rs.py up [--room lab] [--repo PATH] [--greeting/--no-greeting] [--wake-word hey_jarvis]
  python rs.py say "hey jarvis" ["what time is it"]   # TTS each phrase into the mic, in order
  python rs.py wait REGEX [--timeout 30]              # wait for a satellite log line
  python rs.py leds [--since MARK]                    # the LED state changes seen
  python rs.py heard [--since MARK] [--transcribe]    # what it played (WAVs; optional Whisper)
  python rs.py mark                                   # a log/sink position for --since
  python rs.py log [-n 80]
  python rs.py down

Needs `vt.py up` first. Results go in rs-runs/<stamp>/ (RS_RUNS_DIR overrides).

Environment:
  RS_REPO        the checkout whose satellite/ runs (default: the repo this file is in)
  RS_RUNS_DIR    where satellite runs go (default: <here>/rs-runs)
  VT_RUNS_DIR    where vt.py keeps its current.json (default: <here>/voice-runs)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _safety  # noqa: E402

RUNS = Path(os.environ.get("RS_RUNS_DIR") or (HERE / "rs-runs")).resolve()
CURRENT = RUNS / "current.json"
VT_CURRENT = Path(os.environ.get("VT_RUNS_DIR") or (HERE / "voice-runs")).resolve() / "current.json"
DEFAULT_REPO = Path(os.environ.get("RS_REPO") or Path(__file__).resolve().parents[2]).resolve()
LED_RE = re.compile(r"\[leds\] (\S+) -> (\S+)")
RESTART_EXIT = 75


def say(msg: str) -> None:
    print(f"[rs] {msg}", flush=True)


def load() -> dict:
    if not CURRENT.exists():
        raise SystemExit("no satellite run (rs.py up first)")
    return json.loads(CURRENT.read_text(encoding="utf-8"))


def vt_state() -> dict:
    if not VT_CURRENT.exists():
        raise SystemExit(f"no vt.py core ({VT_CURRENT}) - vt.py up first")
    return json.loads(VT_CURRENT.read_text(encoding="utf-8"))


def core_ws(vt: dict) -> str:
    """The vt.py core as the satellite dials it (ws://), checked."""
    url = str(vt.get("core_url") or "")
    if not url.startswith("http://"):
        raise SystemExit(f"vt.py's current.json has no usable core_url ({url!r})")
    return _safety.check_url("ws://" + url[len("http://"):], "the satellite's core")


def core_fingerprint(vt: dict) -> str:
    """The vt.py throwaway core's public SHA256 fingerprint (its own
    server-identity.json in the run home). A spare-computer satellite never
    trusts the first server that answers: it is pinned to this one, the
    way "Add a spare device" pins a real one."""
    ident = Path(vt["home"]) / ".domovoi" / "server-identity.json"
    fp = json.loads(ident.read_text(encoding="utf-8")).get("fingerprint")
    if not fp or not str(fp).startswith("SHA256:"):
        raise SystemExit(f"no SHA256 fingerprint in {ident}")
    return fp


def config_toml(room: str, greeting: bool, fingerprint: str, url: str, wake_word: str) -> str:
    return f"""# rs.py throwaway satellite. Never a real house.
[device]
profile = "{"windows_pc" if sys.platform == "win32" else "generic_pc"}"

[satellite]
room_id = "{room}"
domovoi_url = "{url}"
sat_type = "voice"
server_fingerprint = "{fingerprint}"

[wake]
wake_word = "{wake_word}"
threshold = 0.5

[greeting]
enabled = {"true" if greeting else "false"}
funny_chance = 0.0

[leds]
enabled = true

[wifi]
enabled = false

[health]
enabled = true

[log]
level = "DEBUG"
"""


def cmd_up(a) -> None:
    if CURRENT.exists():
        raise SystemExit("a satellite run is recorded - rs.py down first")
    vt = vt_state()
    url = core_ws(vt)
    repo = Path(a.repo).resolve()
    if not (repo / "satellite" / "client.py").exists():
        raise SystemExit(f"{repo} has no satellite/client.py (set RS_REPO or --repo)")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", a.room):
        raise SystemExit(f"--room must be letters, digits, - or _ (got {a.room!r})")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run = RUNS / stamp
    home, mic, sink, logs = run / "home", run / "mic", run / "sink", run / "logs"
    for d in (home / ".domovoi", mic, sink, logs):
        d.mkdir(parents=True, exist_ok=True)
    # A fresh throwaway home means a new pairing token, so clear this room's
    # binding on the THROWAWAY core first (what "reset pairing" does on the
    # dashboard). vt.py sql only ever reaches the vt.py Postgres.
    r = subprocess.run([sys.executable, str(HERE / "vt.py"), "sql",
                        f"DELETE FROM satellite_pairings WHERE satellite_id = '{a.room}'"],
                       capture_output=True, text=True)
    say(f"reset pairing for {a.room!r} on the throwaway core: {(r.stdout or r.stderr).strip()[-120:]}")
    # A room connecting for the first time is given the household default
    # wake word (domovoi/wake_default.py); a new install's is the published
    # "Domovoi" model, which a synthetic voice may not trigger. Make the
    # THROWAWAY household's default the word this run speaks, and forget the
    # room's earlier assignment, so the core keeps the satellite on it.
    # vt.py sql runs ONE statement per call (a prepared statement).
    wake_sql = (
        "UPDATE household_settings SET value = "
        f"'{{\"slug\": \"{a.wake_word}\", \"set_by\": \"install\"}}' "
        "WHERE key = 'wake_default'",
        f"DELETE FROM room_wake_words WHERE room_id = '{a.room}'",
    )
    outs = []
    for stmt in wake_sql:
        r = subprocess.run([sys.executable, str(HERE / "vt.py"), "sql", stmt],
                           capture_output=True, text=True)
        outs.append((r.stdout or r.stderr).strip()[-80:])
    say(f"household wake default -> {a.wake_word!r} on the throwaway core: {' / '.join(outs)}")
    cfg = home / ".domovoi" / "config.toml"
    cfg.write_text(config_toml(a.room, a.greeting, core_fingerprint(vt), url, a.wake_word),
                   encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env.update({
        "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "AppData"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"),
        "DOMOVOI_DEBUG_MIC_DIR": str(mic), "DOMOVOI_DEBUG_AUDIO_SINK": f"wav:{sink}",
        "PYTHONPATH": str(repo), "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
    })
    log = open(logs / "sat.log", "ab")
    kw: dict = {}
    if os.name == "nt":
        kw["creationflags"] = 0x00000200 | 0x00004000  # new process group | below-normal priority
    else:
        kw["start_new_session"] = True
    # The supervisor (`rs.py _supervise`) stands in for the service manager:
    # the satellite exits 75 to ask for a restart (a pushed wake word, an
    # update), and is started again; any other exit ends the run.
    p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "_supervise", str(repo), str(cfg)],
                         cwd=str(repo), env=env, stdout=log, stderr=subprocess.STDOUT, **kw)
    CURRENT.write_text(json.dumps({"stamp": stamp, "run": str(run), "pid": p.pid, "room": a.room,
                                   "repo": str(repo), "core": url, "n": 0}, indent=1), encoding="utf-8")
    say(f"satellite pid {p.pid} room {a.room!r} -> {url}; run {run}")
    if a.wait:
        _wait(r"hello|connected|ready", 60)


def cmd_supervise(a) -> None:
    """Internal: run the satellite, start it again when it exits 75."""
    starts = 0
    while True:
        starts += 1
        print(f"[rs-supervise] start #{starts}", flush=True)
        rc = subprocess.call([sys.executable, "-m", "satellite.client", "--config", a.cfg], cwd=a.repo)
        print(f"[rs-supervise] satellite exited {rc}", flush=True)
        if rc != RESTART_EXIT or starts >= 20:
            sys.exit(rc)
        time.sleep(1)


def _log_text(cur: dict) -> str:
    f = Path(cur["run"]) / "logs" / "sat.log"
    return f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""


def _wait(pattern: str, timeout: float, since: int = 0) -> str:
    cur = load()
    rx = re.compile(pattern, re.I)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        text = _log_text(cur)[since:]
        m = rx.search(text)
        if m:
            line = text[text.rfind("\n", 0, m.start()) + 1: text.find("\n", m.end()) if "\n" in text[m.end():] else None]
            say(f"seen: {line.strip()[:300]}")
            return line
        time.sleep(0.25)
    raise SystemExit(f"timeout after {timeout}s waiting for /{pattern}/")


def cmd_wait(a) -> None:
    _wait(a.pattern, a.timeout, a.since)


def cmd_mark(_a) -> None:
    cur = load()
    sink = sorted(p.name for p in (Path(cur["run"]) / "sink").glob("*.wav"))
    print(json.dumps({"log": len(_log_text(cur)), "sink": len(sink)}))


def cmd_say(a) -> None:
    cur = load()
    mic = Path(cur["run"]) / "mic"
    stage = Path(cur["run"]) / "tts"      # never the mic folder: it plays every *.wav it sees
    stage.mkdir(exist_ok=True)
    # Synthesize everything first (Piper takes seconds per phrase), then
    # release: a follow-up window is only a few seconds long.
    made = []
    for phrase in a.phrases:
        cur["n"] += 1
        out = stage / f"{cur['n']:04d}.wav"
        # The repo's own Piper engine, offline: test phrases never go to an outside service.
        r = subprocess.run([sys.executable, str(HERE / "vt.py"), "tts", phrase, "-o", str(out)],
                           capture_output=True, text=True)
        if r.returncode != 0 or not out.exists():
            raise SystemExit(f"tts failed: {r.stdout[-400:]}{r.stderr[-400:]}")
        made.append((out, phrase))
    CURRENT.write_text(json.dumps(cur, indent=1), encoding="utf-8")
    when = list(a.when or [])
    for i, (out, phrase) in enumerate(made):
        cue = when[i] if i < len(when) else ""
        if cue:   # wait for the satellite to log this (e.g. the follow-up window opening)
            _wait(cue, a.timeout, since=len(_log_text(cur)) if a.fresh else 0)
        # Into the mic folder in one rename, so it never sees a half-written file.
        out.replace(mic / out.name)
        say(f"mic <- {out.name}: {phrase!r}")
        if a.gap and i < len(made) - 1:
            time.sleep(a.gap)


def cmd_leds(a) -> None:
    for old, new in LED_RE.findall(_log_text(load())[a.since:]):
        print(f"{old} -> {new}")


def _dur(p: Path) -> float:
    with wave.open(str(p), "rb") as w:
        return w.getnframes() / w.getframerate()


def cmd_heard(a) -> None:
    cur = load()
    files = sorted((Path(cur["run"]) / "sink").glob("*.wav"))[a.since:]
    out = []
    for f in files:
        item = {"file": f.name, "seconds": round(_dur(f), 2)}
        if a.transcribe:
            item["text"] = _transcribe(f)
        out.append(item)
    print(json.dumps(out, ensure_ascii=False, indent=1))


_WHISPER: list = []


def _transcribe(f: Path) -> str:
    """Optional: faster-whisper (MIT), imported only when --transcribe asks.
    Imported the way the core does (domovoi.clients.whisper: no PyAV, which
    the repo's install leaves out), with the WAV decoded by the core's own
    helper; plain faster-whisper when the core module is not importable."""
    audio: object = str(f)
    try:
        from domovoi.clients.whisper import import_faster_whisper, wav_to_float32
        WhisperModel = import_faster_whisper().WhisperModel
        audio = wav_to_float32(f.read_bytes())
    except ImportError:
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError:
            return "(faster-whisper not installed)"
    if not _WHISPER:
        _WHISPER.append(WhisperModel("base.en", device="cpu", compute_type="int8"))
    segs, _ = _WHISPER[0].transcribe(audio, language="en")
    return " ".join(s.text.strip() for s in segs)


def cmd_log(a) -> None:
    print("\n".join(_log_text(load()).splitlines()[-a.n:]))


def cmd_down(_a) -> None:
    cur = load()
    pid = cur["pid"]
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            os.killpg(pid, signal.SIGTERM)
    except Exception as e:  # noqa: BLE001
        say(f"stop: {e}")
    CURRENT.unlink()
    say(f"satellite {pid} stopped; run kept at {cur['run']}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(required=True)
    p = sub.add_parser("up")
    p.add_argument("--room", default="lab")
    p.add_argument("--repo", default=str(DEFAULT_REPO), help="checkout whose satellite/ runs (default: this repo)")
    p.add_argument("--wake-word", default="hey_jarvis", help="the satellite's [wake] wake_word")
    p.add_argument("--greeting", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--wait", action=argparse.BooleanOptionalAction, default=True)
    p.set_defaults(fn=cmd_up)
    p = sub.add_parser("say")
    p.add_argument("phrases", nargs="+")
    p.add_argument("--gap", type=float, default=0.0)
    p.add_argument("--when", action="append", metavar="REGEX",
                   help="per phrase, in order: wait for this satellite log line before releasing it ('' = at once)")
    p.add_argument("--timeout", type=float, default=60.0)
    p.add_argument("--fresh", action=argparse.BooleanOptionalAction, default=True,
                   help="--when only matches log lines written after the phrases were synthesized")
    p.set_defaults(fn=cmd_say)
    p = sub.add_parser("wait")
    p.add_argument("pattern")
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--since", type=int, default=0)
    p.set_defaults(fn=cmd_wait)
    p = sub.add_parser("mark")
    p.set_defaults(fn=cmd_mark)
    p = sub.add_parser("leds")
    p.add_argument("--since", type=int, default=0)
    p.set_defaults(fn=cmd_leds)
    p = sub.add_parser("heard")
    p.add_argument("--since", type=int, default=0)
    p.add_argument("--transcribe", action="store_true", help="transcribe each WAV (needs faster-whisper)")
    p.set_defaults(fn=cmd_heard)
    p = sub.add_parser("log")
    p.add_argument("-n", type=int, default=80)
    p.set_defaults(fn=cmd_log)
    p = sub.add_parser("down")
    p.set_defaults(fn=cmd_down)
    p = sub.add_parser("_supervise")
    p.add_argument("repo")
    p.add_argument("cfg")
    p.set_defaults(fn=cmd_supervise)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
