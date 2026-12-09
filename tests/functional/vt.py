"""Voice-path functional testing for Domovoi: a throwaway real core.

`up` starts a throwaway core on this machine (127.0.0.1:6392) with REAL
Whisper / TTS (and Ollama when --ollama-url names one), its own Postgres
(127.0.0.1:6434), its own home dir and its own MPD containers - nothing it
does touches a real install. Every turn command talks to that core only.
Run it on demand on a development machine, never against a real house.

    python vt.py up [--whisper-model small] [--whisper-device cpu|cuda]
    python vt.py status
    python vt.py down
    python vt.py say "what time is it" [--room vt-bench] [--session ID] [--synth reply.wav] [--json]
    python vt.py tts "set a timer for five minutes" -o cmd.wav [--voice NAME]
    python vt.py speak cmd.wav [--room vt-sat] [--trigger wake_word]
                    [--greeting-played] [--noisy] [--linger 3] [--token HEX]
                    [--realtime [--silence-timeout 1.2] [--vad-dbfs -45]] [--gap-ms N --gap-at S]
                    [--speech-hints | --capture-control]
      --realtime paces 30 ms frames like a Pi, ends the capture on silence the
      way the Pi does and prints ms from the last voiced frame to: end of
      listening, transcript, response_start, first reply audio byte.
      --speech-hints / --capture-control act like an early-endpointing
      satellite (speech_pause hints; stop on end_capture).
    python vt.py up --whisper-model tiny --whisper-cpu-threads 8
                    [--env SPECULATIVE_STT_ENABLED=false] [--env FASTLANE_MODE=shadow]
                    [--fastlane-model-dir DIR]
    python vt.py listen [--room kitchen] [--seconds 120]   # hold a satellite session open
    python vt.py log [--room vt-bench] [--n 10]
    python vt.py sql "select count(*) from conversation_log"
    python vt.py chat-tool '{"tool": "play_music", "args": {}}'   # with the run's X-Chat-Callback

`say` posts a transcript at /v1/intent - the whole pipeline minus STT, and
it writes the same intents_log + conversation_log rows a spoken turn does.
`speak` impersonates a satellite over WS /v1/stream/{room}: 16 kHz PCM in,
transcript + reply text + TTS PCM back. `tts` renders a phrase with the
repo's own Piper engine (ONNX Runtime, offline), resampled by ffmpeg.

Every turn is appended to voice-runs/turns.jsonl (room, utterance,
handler, path, reply) so a run's evidence survives the throwaway instance.

The core gets OUTBOUND_ALLOW_HOSTS=host.docker.internal:6393: the fixture
radio stations live on that one endpoint, which the product's outbound-URL
check refuses by design (a private address). Only that endpoint is
allowed; `--env OUTBOUND_ALLOW_HOSTS=...` overrides it. Never set this on a
real install.

The internet answer (internet_access) is `never` by default, so the
product's egress gate refuses every outbound path. A vt run never claims
admin, and the admin config API refuses writes before setup, so vt.py
cannot set it the way ft.py does: it pins INTERNET_ACCESS in the core's
environment instead (`up --internet never|always|unset`). Under vt.py the
answer is therefore FIXED for the run - the dashboard and the config API
refuse to change a pinned answer; `down` and `up` again to change it. `up`
reads it back from GET /v1/admin/internet (the pre-setup grace) and fails
when it did not take. An INTERNET_ACCESS inherited from the shell is
dropped; `--env INTERNET_ACCESS=...` still wins.

The core's settings file is <checkout>/domovoi/.env: `up` refuses to boot
over an existing one (naming its keys, never values) unless
--allow-existing-env; `down` warns when the run created it and deletes it
only with `down --clean-env`. One checkout per concurrent throwaway.

Environment:
  DOMOVOI_REPO   the checkout to boot (default: the repo this file is in)
  VT_RUNS_DIR    where run folders, turns.jsonl and evidence go (default: <here>/voice-runs)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _chat_callback  # noqa: E402
import _env_guard  # noqa: E402
import _internet  # noqa: E402
import _plugin_guard  # noqa: E402
import _safety  # noqa: E402
import _sounds_cache  # noqa: E402
from ft import (  # noqa: E402
    CORE_HEALTH_TIMEOUT, FT_VOICE, FT_VOICE_FILES, PIPER_CACHE, REPO, core_boot_progress, docker_ready,
    ensure_ft_voice, http_ok, kill_tree, pid_alive, seed_run_voices, sh, start_detached, wait_for,
)

MIGRATIONS = REPO / "domovoi" / "db" / "migrations"
TOOL = "vt.py"
RUNS = Path(os.environ.get("VT_RUNS_DIR") or (HERE / "voice-runs")).resolve()
CURRENT = RUNS / "current.json"
LAST_LOGS = RUNS / "last-run-logs"
TURNS = RUNS / "turns.jsonl"
EVIDENCE = RUNS / "evidence"

# Captured before anything overrides HOME/USERPROFILE: the model cache we borrow.
REAL_HOME = Path.home()
# The throwaway core gets its OWN voices folder (<run>/home/.domovoi/
# piper_voices), seeded from ft.py's harness cache. Never point it at a real
# ~/.domovoi/piper_voices: the core deletes retired voices from its voices
# folder at boot. PIPER_VOICES is the cache `vt.py tts` reads.
PIPER_VOICES = PIPER_CACHE
HF_HOME = Path(os.environ.get("HF_HOME") or (REAL_HOME / ".cache" / "huggingface"))

PG_CONTAINER = "domovoi-vt-pg"
PG_IMAGE = "postgres:16"
PG_PORT = 6434
PG_DB = "domovoi_vt"
PG_USER = "domovoi"
PG_PASS = "domovoi"          # a throwaway tmpfs database on loopback only
PG_DSN = f"postgresql://{PG_USER}:{PG_PASS}@127.0.0.1:{PG_PORT}/{PG_DB}"
SQLA_URL = f"postgresql+asyncpg://{PG_USER}:{PG_PASS}@127.0.0.1:{PG_PORT}/{PG_DB}"

CORE_HOST = "127.0.0.1"
CORE_PORT = 6392
CORE_URL = f"http://{CORE_HOST}:{CORE_PORT}"
STREAM_PORT = 6393                      # local "radio stations" (fixture mp3s)
MPD_PREFIX = "domovoi-vt-mpd-"          # own containers/volumes, own port range
MPD_CTRL_BASE = 6750
MPD_HTTP_BASE = 8150
DEAD_URL = "http://127.0.0.1:9"         # the discard port: nothing answers

# The loopback relay that holds this run's chat-callback secret in memory
# (_chat_callback.py): never written to current.json.
CHAT_RELAY_PORT = 6395

_safety.check_ports([PG_PORT, CORE_PORT, STREAM_PORT, CHAT_RELAY_PORT], "a vt.py default port")

DEFAULT_ROOM = "vt-bench"               # /v1/intent room (no satellite needed)
DEFAULT_SAT_ROOM = "vt-sat"             # scripted-satellite room

# The household DEVICE TOKEN (domovoi/admin_auth.py). /v1/intent and most
# ordinary core routes take `require_device`: a valid X-Device-Token OR an
# admin Bearer OR the pre-setup LAN grace. A vt run never claims admin, so
# the grace still covers it - but the token is sent anyway so the harness
# stays honest the moment a vt flow gains an admin claim (setup ROTATES the
# token: re-read the file after).
DEVICE_TOKEN_HEADER = "X-Device-Token"
DEVICE_TOKEN_FILE = "device-token.txt"

# Library fixtures: (artist, album, title, hz). Titles are deliberately
# unambiguous so "play ember waltz" has exactly one target.
TRACKS = [
    ("The Hearth Cats", "Cellar Sessions", "Ember Waltz", 220),
    ("The Hearth Cats", "Cellar Sessions", "Kitchen Lights", 262),
    ("The Hearth Cats", "Cellar Sessions", "Garage Door Blues", 294),
    ("Test Tones", "Signals", "Sine Sonata", 330),
    ("Test Tones", "Signals", "Square Root Serenade", 392),
    ("Test Tones", "Signals", "Triangle Trip", 440),
]

# Radio fixtures. MPD runs in Docker, so stream URLs must be reachable from
# inside a container: host.docker.internal, not 127.0.0.1.
STREAM_BASE = f"http://host.docker.internal:{STREAM_PORT}"
STATIONS = [
    # name, source, stream file, call_sign, favorited, freq, city, state
    ("Hearth FM", "online", "hearth-fm.mp3", "HRTH", True, None, None, None),
    ("Cellar Jazz", "online", "cellar-jazz.mp3", "CLRJ", True, None, None, None),
    ("Cellar Jazz Late Night", "online", "cellar-late.mp3", "CLRL", True, None, None, None),
    ("Ghost Station", "online", "ghost.mp3", "GHST", False, None, None, None),
    ("Test Public Radio", "fm", None, "WTST", True, 90.5, "Test City", "MI"),
]

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def say(msg: str) -> None:
    print(f"[vt] {msg}", flush=True)


def load_current() -> dict | None:
    return json.loads(CURRENT.read_text(encoding="utf-8")) if CURRENT.exists() else None


def container_state(name: str) -> str | None:
    r = sh(["docker", "inspect", "-f", "{{.State.Status}}", name], check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def core_base() -> str:
    cur = load_current()
    if not cur:
        raise SystemExit(f"no throwaway core ({CURRENT} missing) - `vt.py up` first")
    return _safety.check_url(cur["core_url"], "the recorded core")


def record_turn(entry: dict) -> None:
    RUNS.mkdir(parents=True, exist_ok=True)
    entry = {"at": datetime.now().isoformat(timespec="seconds"), **entry}
    with open(TURNS, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_device_token(home: Path, timeout: float = 30.0) -> str:
    """The household device token this run's core wrote at boot. Read it
    AFTER any admin claim: POST /api/auth/setup rotates it and rewrites the
    mirror, so a value read earlier is dead."""
    path = Path(home) / ".domovoi" / DEVICE_TOKEN_FILE
    wait_for(lambda: path.exists() and path.read_text(encoding="utf-8").strip(),
             timeout, f"{DEVICE_TOKEN_FILE} from the core boot")
    return path.read_text(encoding="utf-8").strip()


def _device_token() -> str | None:
    cur = load_current()
    if not cur:
        return None
    tok = cur.get("device_token")
    if tok:
        return tok
    try:                                   # a run recorded before the token was kept
        return read_device_token(Path(cur["home"]), timeout=2.0)
    except (SystemExit, KeyError, OSError):
        return None


def device_headers() -> dict:
    tok = _device_token()
    return {DEVICE_TOKEN_HEADER: tok} if tok else {}


def ws_device_kwargs() -> dict:
    """Headers for a WS UPGRADE. websockets >= 14 calls the kwarg
    `additional_headers`; older releases `extra_headers`."""
    headers = device_headers()
    if not headers:
        return {}
    import websockets

    try:
        major = int(str(websockets.__version__).split(".")[0])
    except (AttributeError, ValueError):
        major = 14
    return {"additional_headers": headers} if major >= 14 else {"extra_headers": headers}


def post_json(url: str, body: dict, timeout: float = 180.0, device_token: str | None = None):
    _safety.check_url(url, "a core call")
    headers = {"content-type": "application/json"}
    if device_token:
        headers[DEVICE_TOKEN_HEADER] = device_token
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers=headers, method="POST")
    return urllib.request.urlopen(req, timeout=timeout)


# --- database ---------------------------------------------------------------


async def _connect(retries: int = 60):
    import asyncpg

    last = None
    for _ in range(retries):
        try:
            return await asyncpg.connect(PG_DSN)
        except Exception as e:  # noqa: BLE001 - container still booting
            last = e
            await asyncio.sleep(1)
    raise SystemExit(f"postgres never became reachable at {PG_DSN}: {last}")


async def migrate_and_seed() -> dict:
    import asyncpg

    files = sorted(MIGRATIONS.glob("V*.sql"))
    if not files:
        raise SystemExit(f"no migrations found under {MIGRATIONS}")
    conn = await _connect()
    try:
        for f in files:
            await conn.execute(f.read_text(encoding="utf-8"))
        person_id = await conn.fetchval(
            "INSERT INTO people (name, last_seen_at, notes) VALUES ($1, now(), $2) RETURNING id",
            "Alex Test", "seeded by tests/functional/vt.py")
        # Plugin migrations are applied to BOTH the prod DB and its `<db>_test`
        # sibling (plugins_runtime/migrations.py, "both-or-neither"); without
        # the sibling, plugin discovery fails and no plugin loads.
        await conn.execute(f'CREATE DATABASE "{PG_DB}_test"')
    finally:
        await conn.close()
    test_conn = await asyncpg.connect(PG_DSN.replace(f"/{PG_DB}", f"/{PG_DB}_test"))
    try:
        for f in files:
            await test_conn.execute(f.read_text(encoding="utf-8"))
    finally:
        await test_conn.close()
    return {"migrations": len(files), "person_id": person_id}


async def seed_stations() -> int:
    """Insert the radio fixtures. Runs AFTER core boot because the bundled
    radio plugin owns the plugin_radio schema and creates it on load."""
    conn = await _connect(retries=5)
    try:
        if not await conn.fetchval("SELECT to_regclass('plugin_radio.radio_stations')"):
            say("plugin_radio.radio_stations missing - radio plugin did not load; skipping station seed")
            return 0
        n = 0
        for name, source, fname, call, fav, freq, city, state in STATIONS:
            url = f"{STREAM_BASE}/{fname}" if fname else None
            await conn.execute(
                "INSERT INTO plugin_radio.radio_stations "
                "(name, source, stream_url, call_sign, favorited, frequency_mhz, market_city, market_state, external_id, country_code) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'US')",
                name, source, url, call, fav, freq, city, state, f"vt-{call.lower()}")
            n += 1
        return n
    finally:
        await conn.close()


async def library_count() -> int:
    conn = await _connect(retries=3)
    try:
        return await conn.fetchval("SELECT count(*) FROM library_tracks")
    finally:
        await conn.close()


async def audiobook_count() -> int:
    conn = await _connect(retries=3)
    try:
        return await conn.fetchval("SELECT count(*) FROM audiobooks")
    finally:
        await conn.close()


def build_audiobook_fixtures(home: Path) -> dict:
    """ft.py's two audiobooks (a chaptered .m4b and a folder book;
    fixtures/build_fixtures.py) in the run home's AUDIOBOOKS_DIR, built
    before the core boots: its startup index picks them up."""
    from build_fixtures import build_audiobooks  # fixtures/ is on sys.path (ft.py)

    return build_audiobooks(home / ".domovoi" / "audiobooks")


async def run_sql(query: str) -> None:
    conn = await _connect(retries=3)
    try:
        rows = await conn.fetch(query)
        if not rows:
            print("(no rows)")
            return
        cols = list(rows[0].keys())
        print(" | ".join(cols))
        for r in rows:
            print(" | ".join("" if r[c] is None else str(r[c]) for c in cols))
    finally:
        await conn.close()


# --- fixtures ---------------------------------------------------------------


def _ffmpeg(args: list[str]) -> None:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"ffmpeg failed: {' '.join(args)}\n{r.stderr[-1500:]}")


def build_music(music_dir: Path) -> int:
    music_dir.mkdir(parents=True, exist_ok=True)
    for artist, album, title, hz in TRACKS:
        _ffmpeg(["-f", "lavfi", "-i", f"sine=frequency={hz}:duration=12",
                 "-metadata", f"title={title}", "-metadata", f"artist={artist}",
                 "-metadata", f"album={album}", "-c:a", "libmp3lame", "-q:a", "6",
                 str(music_dir / f"{artist} - {title}.mp3")])
    return len(TRACKS)


def build_streams(streams_dir: Path) -> int:
    streams_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for i, (_name, _src, fname, _call, _fav, _f, _c, _s) in enumerate(STATIONS):
        if not fname:
            continue
        _ffmpeg(["-f", "lavfi", "-i", f"sine=frequency={330 + 40 * i}:duration=90",
                 "-c:a", "libmp3lame", "-q:a", "7", str(streams_dir / fname)])
        n += 1
    return n


# --- commands: lifecycle ----------------------------------------------------


# Seeds the run's chat-callback secret first (_chat_callback.py).
CORE_BOOT = (
    _chat_callback.boot_prefix()
    + "import uvicorn; from domovoi.config import settings; "
    f"uvicorn.run('domovoi.main:app', host='{CORE_HOST}', port={CORE_PORT}, "
    "log_level=settings.log_level.lower(), ws_ping_interval=settings.ws_ping_interval_sec, "
    "ws_ping_timeout=settings.ws_ping_timeout_sec)"
)


def core_env(home: Path, args) -> dict:
    dom = home / ".domovoi"
    own = {
        **internet_env(args),
        "DATABASE_URL": SQLA_URL,
        "TEST_DATABASE_URL": "",
        "USE_STUBS": "false",
        "USERPROFILE": str(home),
        "HOME": str(home),
        "DOMOVOI_HOME": str(dom),
        # Borrow the model cache read-only style; everything else is disposable.
        "HF_HOME": str(HF_HOME),
        "HF_HUB_OFFLINE": "1",
        "VOICE_MODELS_DIR": str(dom / "piper_voices"),   # this run's own (seed_run_voices)
        "WHISPER_MODEL": args.whisper_model,
        "WHISPER_DEVICE": args.whisper_device,
        "WHISPER_COMPUTE_TYPE": args.whisper_compute_type or (
            "float16" if args.whisper_device == "cuda" else "int8"),
        "TTS_ENGINE": "piper",
        "TTS_PIPER_VOICE": FT_VOICE,               # public domain
        "SEED_VOICE_CATALOG": "false",              # don't render every voice on boot
        "OLLAMA_URL": args.ollama_url,
        "OLLAMA_MODEL": args.ollama_model,
        "OLLAMA_TOOL_MODEL": args.ollama_tool_model,
        "OLLAMA_TOOL_THINK": "false",
        "MPD_HOST": "localhost",
        "MPD_HTTP_BASE": "http://127.0.0.1",
        "MPD_CONTAINER_PREFIX": MPD_PREFIX,
        "MPD_VOLUME_PREFIX": MPD_PREFIX,
        "MPD_PORT_BASE_CONTROL": str(MPD_CTRL_BASE),
        "MPD_PORT_BASE_HTTP": str(MPD_HTTP_BASE),
        "SATELLITE_PAIRING_STRICT": "false",
        "CHAT_MODE_ENABLED": "false",
        "SEARXNG_URL": DEAD_URL,
        # Machine-wide container names stay off (the core would otherwise
        # stop the real `domovoi-searxng` at boot under "never"):
        # _plugin_guard.CORE_FIXED_CONTAINERS, --allow-fixed-containers.
        **_plugin_guard.CORE_FIXED_CONTAINER_DEFAULTS,
        # Untold, the core believes it serves on the live house's core port:
        # the player relay URLs it hands a room's MPD container and the chat
        # tool callback follow these. Name THIS throwaway core instead.
        "CORE_PORT": str(CORE_PORT),
        "LETTA_TOOL_CALLBACK_URL": f"http://host.docker.internal:{CORE_PORT}",
        # vt runs no web. Untold, the core's away-chat relay and setup link
        # aim at the LIVE dashboard's loopback port; name the discard port.
        "WEB_HOST": "127.0.0.1",
        "WEB_PORT": str(_safety.url_port(DEAD_URL)),
        "DOMOVOI_URL": CORE_URL,
        # The radio fixtures stream from host.docker.internal:6393 (MPD runs
        # in Docker), a private address the outbound-URL check refuses by
        # design. The product ships the allowlist EMPTY; a throwaway names its
        # own fixture endpoint and nothing else (same rule as ft.py's feed
        # server). --env OUTBOUND_ALLOW_HOSTS=... wins.
        "OUTBOUND_ALLOW_HOSTS": f"host.docker.internal:{STREAM_PORT}",
        # Whole-house backup and restore `docker exec` into the Postgres
        # container (domovoi/house_backup/pg.py), default the real house's
        # `domovoi-postgres`: name this run's throwaway one.
        "DOMOVOI_PG_CONTAINER": PG_CONTAINER,
        "MUSIC_DIR": str(home / "Music"),
        "DOCUMENTS_DIR": str(home / "Documents"),
        "PICTURES_DIR": str(home / "Pictures"),
        "PODCASTS_DIR": str(dom / "podcasts"),
        "AUDIOBOOKS_DIR": str(dom / "audiobooks"),
        "COVER_ART_DIR": str(dom / "cover_art"),
        "IMAGE_THUMBS_DIR": str(dom / "image_thumbs"),
        "VIDEO_POSTERS_DIR": str(dom / "video_posters"),
        "SOUNDS_DIR": str(dom / "sounds"),
        "WAKE_MODELS_DIR": str(dom / "wake_models"),
        "WAKE_CLIPS_DIR": str(dom / "wake_clips"),
        "LOG_LEVEL": "INFO",
        "PYTHONUNBUFFERED": "1",
    }
    if args.whisper_cpu_threads:
        own["WHISPER_CPU_THREADS"] = str(args.whisper_cpu_threads)
    if args.offline:
        # The router's ctx.online comes from a TCP probe; point it at a dead
        # port and the whole instance believes it is offline.
        own["CONNECTIVITY_PROBE_TARGET"] = "127.0.0.1:9"
        own["CONNECTIVITY_PROBE_INTERVAL_SEC"] = "5"
    # --env KEY=VAL, applied last so it wins (e.g. SPECULATIVE_STT_ENABLED=false,
    # EARLY_COMMIT_TIER_B=false, FASTLANE_MODE=shadow).
    for kv in args.env or []:
        key, sep, val = kv.partition("=")
        if not sep or not key:
            raise SystemExit(f"--env wants KEY=VAL, got {kv!r}")
        own[key] = val
    _safety.check_env(own)
    # Only vt's own INTERNET_ACCESS (or --env) may pin the answer, never
    # one the shell happens to carry.
    env = _internet.without_internet_pin(os.environ)
    env.update(own)
    _safety.require_sandboxed(env, "the core")
    return env


def internet_env(args) -> dict:
    """The core's INTERNET_ACCESS for ``up --internet``: vt has no admin
    bearer, so the answer is pinned in the environment (fixed for the run).
    ``unset`` pins nothing."""
    answer = getattr(args, "internet", None) or _internet.INTERNET_DEFAULT
    if answer not in _internet.INTERNET_CHOICES:
        raise SystemExit(f"--internet accepts {', '.join(_internet.INTERNET_CHOICES)} (got {answer!r})")
    return {} if answer == "unset" else {_internet.INTERNET_ENV_KEY: answer}


def read_internet(answer: str, device_token: str | None) -> dict:
    """``GET /v1/admin/internet`` on the throwaway (pre-setup grace: vt
    never claims admin), refused unless it reports ``answer``."""
    url = f"{CORE_URL}{_internet.INTERNET_PATH}"
    _safety.check_url(url, "a core call")
    headers = {DEVICE_TOKEN_HEADER: device_token} if device_token else {}
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            status, text = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode("utf-8", "replace")
    return _internet.check_internet_readback(status, text, answer)


def cmd_up(args) -> None:
    _safety.check_url(args.ollama_url, "--ollama-url")
    if load_current():
        raise SystemExit(f"a run is already recorded in {CURRENT} - `vt.py down` first")
    # The checkout's domovoi/.env is the core's settings file: refuse to boot
    # over one (keys named, values never read).
    repo_env = _env_guard.check_env_at_up(REPO, bool(getattr(args, "allow_existing_env", False)), TOOL, RUNS)
    if repo_env["existed_at_up"]:
        say(f"WARNING: --allow-existing-env: booting over {repo_env['path']} "
            f"(keys: {', '.join(repo_env['keys_at_up']) or 'none'}); this run's saves land in it")
    if not docker_ready():
        raise SystemExit("docker daemon is not reachable - start Docker first")
    if not MIGRATIONS.is_dir():
        raise SystemExit(f"repo migrations dir missing: {MIGRATIONS} (set DOMOVOI_REPO?)")
    # A core feature that runs a machine-wide container name, before
    # anything starts: refused unless --allow-fixed-containers.
    env_over = {}
    for kv in args.env or []:
        key, sep, val = kv.partition("=")
        if sep and key:
            env_over[key] = val
    for note in _plugin_guard.check_core_fixed_containers(
            _plugin_guard.fixed_container_env(os.environ, env_over,
                                              own={"DOMOVOI_PG_CONTAINER": PG_CONTAINER}),
            bool(getattr(args, "allow_fixed_containers", False)), TOOL):
        say(note)
    ensure_ft_voice()

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = RUNS / stamp
    home = run_dir / "home"
    for sub in (".domovoi/audiobooks", ".domovoi/podcasts", ".domovoi/plugins", ".domovoi/logs",
                ".domovoi/cover_art", ".domovoi/sounds", ".domovoi/wake_models", ".domovoi/wake_clips",
                "Music", "Documents", "Pictures"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    seed_run_voices(home / ".domovoi")
    logs = run_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    say(f"run dir {run_dir}")

    # 1. Throwaway Postgres.
    if container_state(PG_CONTAINER):
        sh(["docker", "rm", "-f", PG_CONTAINER], check=False)
    say(f"starting {PG_IMAGE} as {PG_CONTAINER} on 127.0.0.1:{PG_PORT} (tmpfs, --rm)")
    # Capped: the throwaway shares the PC (and Docker's WSL VM) with a live
    # house, and the tmpfs data dir counts against --memory.
    sh(["docker", "run", "-d", "--rm", "--name", PG_CONTAINER, "--cpus", "1",
        "--memory", "1g", "--memory-swap", "1g",
        "-e", f"POSTGRES_DB={PG_DB}", "-e", f"POSTGRES_USER={PG_USER}", "-e", f"POSTGRES_PASSWORD={PG_PASS}",
        "-p", f"127.0.0.1:{PG_PORT}:5432", "--tmpfs", "/var/lib/postgresql/data", PG_IMAGE])
    info = asyncio.run(migrate_and_seed())
    say(f"applied {info['migrations']} migrations; seeded person id {info['person_id']}")

    # 2. Fixtures: a tiny tagged library + fixture "stations" served over HTTP.
    # The stream server binds every interface because MPD reaches it from a
    # Docker container through host.docker.internal.
    n_tracks = build_music(home / "Music")
    audiobooks = build_audiobook_fixtures(home)
    n_streams = build_streams(run_dir / "streams")
    stream_pid = start_detached(
        [sys.executable, "-m", "http.server", str(STREAM_PORT), "--bind", "0.0.0.0"],
        cwd=run_dir / "streams", env=os.environ.copy(), log_path=logs / "streams.out.log")
    wait_for(lambda: http_ok(f"http://127.0.0.1:{STREAM_PORT}/hearth-fm.mp3")[0], 20, "stream server")
    say(f"fixtures: {n_tracks} library tracks, {audiobooks['count']} audiobooks, "
        f"{n_streams} station streams on :{STREAM_PORT} (pid {stream_pid})")

    # 3. The core, real clients, sandboxed via env.
    env = core_env(home, args)
    # A pre-verified fast-lane model (domovoi/fast_lane.py) copied into the run
    # home, where the core looks (~/.domovoi/models/fastlane/<name>/): the core
    # re-checks every pinned SHA-256 on load, and never downloads when they match.
    if args.fastlane_model_dir:
        src = Path(args.fastlane_model_dir)
        name = env.get("FASTLANE_MODEL") or "nemo-fastconformer-en-80ms-int8"
        dst = home / ".domovoi" / "models" / "fastlane" / name
        shutil.copytree(src, dst)
        say(f"fast-lane model copied from {src} to {dst}")
    # Which checkout the core will import - DOMOVOI_REPO (plus PYTHONPATH) must win
    # over the venv's editable install, or the run measures the wrong code.
    probe = subprocess.run([sys.executable, "-c", "import domovoi; print(domovoi.__file__)"],
                           cwd=REPO, env=env, capture_output=True, text=True)
    say(f"core imports {probe.stdout.strip() or probe.stderr.strip()[-300:]}")
    sounds_dir = home / ".domovoi" / "sounds"
    sounds_key = _sounds_cache.cache_key(REPO, FT_VOICE_FILES, env)
    seeded = _sounds_cache.seed(sounds_dir, sounds_key)
    say(f"sound clips: {seeded} seeded from {_sounds_cache.cache_dir(sounds_key)}" if seeded
        else f"sound clips: no cache yet ({_sounds_cache.cache_dir(sounds_key)}); the first boot "
             "renders them (several minutes)")
    chat_callback = _chat_callback.new_secret()
    core_pid = start_detached([sys.executable, "-c", CORE_BOOT], cwd=REPO,
                              env={**env, _chat_callback.ENV_KEY: chat_callback},
                              log_path=logs / "core.out.log")
    # The secret goes to the relay through its environment only; it is never
    # written to disk (current.json records the relay's URL).
    chat_relay_pid = start_detached(_chat_callback.relay_cmd(CHAT_RELAY_PORT, CORE_URL), cwd=HERE,
                                    env={**os.environ, _chat_callback.ENV_KEY: chat_callback},
                                    log_path=logs / "chat-relay.log")
    chat_callback = None
    say(f"core pid {core_pid}; loading whisper {args.whisper_model} on {env['WHISPER_DEVICE']}/"
        f"{env['WHISPER_COMPUTE_TYPE']} - waiting for {CORE_URL}/v1/health")

    def healthy() -> bool:
        ok, body = http_ok(f"{CORE_URL}/v1/health", timeout=5.0)
        return ok and '"status":"ok"' in body.replace(" ", "")

    try:
        wait_for(healthy, CORE_HEALTH_TIMEOUT, "core health", interval=3.0,
                 progress=core_boot_progress(sounds_dir, logs / "core.out.log"), log=say)
    except SystemExit:
        tail = (logs / "core.out.log").read_text(encoding="utf-8", errors="replace")[-4000:]
        kill_tree(core_pid)
        kill_tree(stream_pid)
        kill_tree(chat_relay_pid)
        sh(["docker", "rm", "-f", PG_CONTAINER], check=False)
        raise SystemExit(f"core never became healthy. Last log:\n{tail}")
    if _sounds_cache.save(sounds_dir, sounds_key):
        say(f"sound clips cached in {_sounds_cache.cache_dir(sounds_key)} for the next run")

    # 4. Index the fixture library and seed radio stations (plugin schema exists now).
    #    The core wrote its household device token at boot; read it now and use
    #    it from here on.
    try:
        dev_token = read_device_token(home, timeout=30.0)
        say(f"device token read from {home / '.domovoi' / DEVICE_TOKEN_FILE} (header {DEVICE_TOKEN_HEADER})")
    except SystemExit:
        dev_token = None
        say(f"WARNING: no {DEVICE_TOKEN_FILE} in the run home - device-tier calls "
            "will rely on the pre-setup grace only")
    post_json(f"{CORE_URL}/v1/admin/library/reindex", {}, timeout=30, device_token=dev_token).close()
    try:
        wait_for(lambda: asyncio.run(library_count()) >= n_tracks, 90, "library index", interval=2.0)
    except SystemExit:
        say("WARNING: library index did not reach the fixture count; music tests may be blocked")
    n_st = asyncio.run(seed_stations())
    say(f"library indexed ({asyncio.run(library_count())} tracks); seeded {n_st} radio stations")
    try:
        wait_for(lambda: asyncio.run(audiobook_count()) >= audiobooks["count"], 60, "audiobook index",
                 interval=2.0)
        say(f"audiobooks indexed ({asyncio.run(audiobook_count())})")
    except SystemExit:
        say("WARNING: the audiobook index did not reach the fixture count; audiobook tests may be blocked")

    state = {
        "stamp": stamp,
        "run_dir": str(run_dir),
        "home": str(home),
        "container": PG_CONTAINER,
        "db_url": SQLA_URL,
        "core_pid": core_pid,
        "core_url": CORE_URL,
        "device_token": dev_token,
        "device_token_header": DEVICE_TOKEN_HEADER,
        "stream_pid": stream_pid,
        "stream_url": STREAM_BASE,
        "audiobooks": audiobooks,
        # POST /v1/admin/chat-tool goes through the loopback relay that
        # holds the per-boot secret (`vt.py chat-tool`).
        "chat_tool_url": _chat_callback.relay_url(CHAT_RELAY_PORT),
        "chat_relay_pid": chat_relay_pid,
        "whisper_model": args.whisper_model,
        "whisper_device": env["WHISPER_DEVICE"],
        "whisper_compute_type": env["WHISPER_COMPUTE_TYPE"],
        "whisper_cpu_threads": env.get("WHISPER_CPU_THREADS"),
        "env_overrides": list(args.env or []),
        "repo": str(REPO),
        "core_imports": probe.stdout.strip(),
        "ollama_url": args.ollama_url,
        "ollama_model": args.ollama_model,
        "ollama_tool_model": args.ollama_tool_model,
        "offline": bool(args.offline),
        "repo_env": repo_env,
        # Pinned in the core's environment: fixed for the run.
        "internet": _internet.internet_record(
            (_internet.pinned_internet(env) or "").strip().lower() or "unset",
            pinned=_internet.pinned_internet(env) is not None, how="core environment (fixed for the run)"),
        "person_id": info["person_id"],
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }
    CURRENT.write_text(json.dumps(state, indent=2), encoding="utf-8")
    # Read back AFTER the run is recorded, so a refusal still leaves
    # `vt.py down` able to clean up.
    doc = read_internet(state["internet"]["requested"], dev_token)
    state["internet"]["answer"] = doc.get("answer") or ""
    CURRENT.write_text(json.dumps(state, indent=2), encoding="utf-8")
    say(f"internet answer: {state['internet']['answer'] or 'unset'} (pinned in the core's environment, "
        f"fixed for the run; read back from {_internet.INTERNET_PATH})")
    if args.warm_room:
        state["warm_room"] = warm_room(args.warm_room)
        CURRENT.write_text(json.dumps(state, indent=2), encoding="utf-8")
    say(f"UP  core {CORE_URL}  (say: python vt.py say \"what time is it\")")


def _mpd_cleanup() -> None:
    ids = sh(["docker", "ps", "-aq", "--filter", f"name={MPD_PREFIX}"], check=False).stdout.split()
    if ids:
        sh(["docker", "rm", "-f", *ids], check=False)
    vols = sh(["docker", "volume", "ls", "-q", "--filter", f"name={MPD_PREFIX}"], check=False).stdout.split()
    if vols:
        sh(["docker", "volume", "rm", "-f", *vols], check=False)
    if ids or vols:
        say(f"removed {len(ids)} MPD container(s), {len(vols)} volume(s) with prefix {MPD_PREFIX}")


def cmd_down(args) -> None:
    cur = load_current()
    if cur:
        say(f"stopping core pid {cur.get('core_pid')} and stream pid {cur.get('stream_pid')}")
        kill_tree(cur.get("core_pid"))
        kill_tree(cur.get("stream_pid"))
        kill_tree(cur.get("chat_relay_pid"))
    _mpd_cleanup()
    if container_state(PG_CONTAINER):
        sh(["docker", "rm", "-f", PG_CONTAINER], check=False)
    # The checkout's domovoi/.env, after the processes are gone (nothing
    # writes it any more). Never touched unless this run created it AND
    # --clean-env was given.
    if not cur or cur.get("repo_env") is not None:
        for note in _env_guard.check_env_at_down(
                cur.get("repo_env") if cur else None, REPO, RUNS,
                bool(getattr(args, "clean_env", False)), TOOL, cur.get("stamp") if cur else None):
            say(note)
    if cur:
        run_dir = Path(cur["run_dir"])
        logs = run_dir / "logs"
        if logs.is_dir():
            shutil.rmtree(LAST_LOGS, ignore_errors=True)
            shutil.copytree(logs, LAST_LOGS)
        for attempt in range(10):
            try:
                shutil.rmtree(run_dir)
                break
            except (PermissionError, OSError):
                time.sleep(0.5 * (attempt + 1))
        else:
            say(f"WARNING: could not fully delete {run_dir}")
        CURRENT.unlink(missing_ok=True)
        say(f"run {cur['stamp']} removed; logs kept at {LAST_LOGS}")
    else:
        say("no recorded run; containers checked anyway")


def cmd_status(_args) -> None:
    print(f"container {PG_CONTAINER}: {container_state(PG_CONTAINER) or 'absent'}")
    mpds = sh(["docker", "ps", "--format", "{{.Names}}", "--filter", f"name={MPD_PREFIX}"], check=False).stdout.split()
    print(f"mpd containers: {', '.join(mpds) or 'none'}")
    cur = load_current()
    if not cur:
        print("no recorded run")
        return
    ok, body = http_ok(f"{cur['core_url']}/v1/health", timeout=5.0)
    print(f"run {cur['stamp']} started {cur['started_at']}  whisper={cur['whisper_model']} "
          f"qa={cur['ollama_model']} tool={cur['ollama_tool_model']}"
          + ("  OFFLINE" if cur.get("offline") else "")
          + f"  internet={(cur.get('internet') or {}).get('answer') or 'unset'}")
    print(f"core pid {cur['core_pid']}: {'alive' if pid_alive(cur['core_pid']) else 'DEAD'}; "
          f"health {'ok' if ok else 'FAIL'} {body.strip()[:120]}")
    print(f"streams pid {cur['stream_pid']}: {'alive' if pid_alive(cur['stream_pid']) else 'DEAD'}")
    tok = cur.get("device_token")
    print(f"device token: {'present' if tok else 'NONE (pre-setup grace only)'} "
          f"(header {cur.get('device_token_header', DEVICE_TOKEN_HEADER)}; sent on say/speak/listen)")
    print(f"core {cur['core_url']}  home {cur['home']}")


# --- commands: turns --------------------------------------------------------


def cmd_say(args) -> None:
    # POST /v1/intent names only a session, so it cannot answer a room's
    # PARKED questions (a voice-profile "was that you?", a drop-in ring /
    # confirm, a "forget me" yes) - they stay parked for the room. Drive
    # those through rs.py (the real satellite path) or `speak`.
    base = core_base()
    body: dict = {"transcript": args.utterance, "room_id": args.room}
    if args.session:
        body["session_id"] = args.session
    if args.synth:
        body["synthesize"] = True
    t0 = time.time()
    try:
        with post_json(f"{base}/v1/intent", body, device_token=_device_token()) as r:
            if args.synth:
                out = Path(args.synth)
                out.write_bytes(r.read())
                h = r.headers
                data = {
                    "text": urllib.parse.unquote(h.get("X-Response-Text", "")),
                    "session_id": h.get("X-Session-Id"),
                    "matched_handler": h.get("X-Matched-Handler"),
                    "matched_path": h.get("X-Matched-Path"),
                    "online": h.get("X-Online"),
                    "wav": str(out),
                }
            else:
                data = json.load(r)
    except urllib.error.HTTPError as e:
        data = {"error": e.code, "body": e.read(500).decode("utf-8", "replace")}
    ms = int((time.time() - t0) * 1000)
    sid = (data.get("session_id") or "")[:8]
    print(f"{data.get('matched_handler')}/{data.get('matched_path')} | \"{data.get('text')}\" "
          f"| session {sid} | {ms} ms"
          + (" | followup" if data.get("expect_followup") else "")
          + (f" | music={data['music_action']}" if data.get("music_action") else "")
          + (f" | announce={data['announce_to_rooms']}" if data.get("announce_to_rooms") else "")
          + (f" | pi_action={data['pi_action']}" if data.get("pi_action") else "")
          + (f" | dropin={data['dropin_action']}" if data.get("dropin_action") else ""))
    if args.json:
        print(json.dumps(data, indent=1, ensure_ascii=False))
    record_turn({"via": "intent", "room": args.room, "utterance": args.utterance,
                 "session_in": args.session, "session": data.get("session_id"),
                 "handler": data.get("matched_handler"), "path": data.get("matched_path"),
                 "text": data.get("text"), "ms": ms,
                 "extras": {k: v for k, v in data.items() if k in (
                     "music_action", "expect_followup", "announce_to_rooms", "pi_action",
                     "pi_action_arg", "voice_override", "satellite_volume", "dropin_action",
                     "dropin_room", "online", "error")} if isinstance(data, dict) else None})


def _to_pcm16k(src: Path, dst: Path) -> None:
    """Whatever the engine produced -> 16 kHz mono s16 WAV with 300 ms of
    silence either side so the transcript boundaries are clean."""
    _ffmpeg(["-i", str(src), "-af", "adelay=300|300,apad=pad_dur=0.4",
             "-ac", "1", "-ar", "16000", "-sample_fmt", "s16", str(dst)])


# Renders one phrase with the repo's own Piper engine (domovoi/clients/tts.py:
# ONNX Runtime + domovoi/phonemizer), offline, into a WAV file. argv: text,
# voice name, output path. VOICE_MODELS_DIR names the folder holding the voice.
_TTS_SNIPPET = (
    "import sys, pathlib; from domovoi.clients import tts; "
    "wav = tts._synth_piper_sync(sys.argv[1], sys.argv[2], 1.0); "
    "sys.exit('the repo Piper engine rendered nothing (onnxruntime installed?)') if not wav else "
    "pathlib.Path(sys.argv[3]).write_bytes(wav)"
)


def synth_wav(text: str, out: Path, voice: str | None = None) -> Path:
    """`text` as a 16 kHz mono s16 WAV at `out`, spoken by a Piper voice from
    the harness cache (default: the pinned public-domain Norman voice)."""
    ensure_ft_voice()
    out = out.resolve()  # the engine runs with cwd=REPO; a relative path would land there
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".raw-engine.wav")
    env = os.environ.copy()
    env.update({"VOICE_MODELS_DIR": str(PIPER_VOICES), "USE_STUBS": "false", "PYTHONIOENCODING": "utf-8"})
    r = subprocess.run([sys.executable, "-c", _TTS_SNIPPET, text, voice or FT_VOICE, str(tmp)],
                       cwd=REPO, env=env, capture_output=True, text=True)
    if r.returncode != 0 or not tmp.is_file():
        raise SystemExit(f"tts failed: {(r.stderr or r.stdout)[-800:]}")
    _to_pcm16k(tmp, out)
    tmp.unlink(missing_ok=True)
    return out


def cmd_tts(args) -> None:
    out = synth_wav(args.text, Path(args.output), args.voice)
    with wave.open(str(out), "rb") as w:
        dur = w.getnframes() / w.getframerate()
    say(f"wrote {out} ({dur:.2f}s, 16 kHz mono s16) via piper: \"{args.text}\"")


def _hello_frame(room: str, token: str | None, half_duplex: bool = False,
                 speech_pause: bool = False, capture_control: bool = False) -> str:
    frame = {"type": "hello", "room_id": room, "wake_word": "hey_jarvis", "synced_sha": None,
             "supports_full_duplex": not half_duplex, "sat_type": "voice", "mic_enabled": True}
    if token:
        frame["pairing_token"] = token
    # A satellite from the early-endpointing release (satellite/client.py):
    # it reports its own pauses when ready.features lists "speech_pause", and
    # stops a capture on end_capture. Both keys are simply absent on an old Pi.
    if speech_pause or capture_control:
        frame["speech_pause"] = True
        frame["capture_control"] = bool(capture_control)
    return json.dumps(frame)


SIDE_FRAMES = ("music_start", "music_stop", "set_volume", "dropin_start", "dropin_end",
               "chat_start", "chat_end", "sounds_changed", "set_wake_word", "restart", "upgrade")


def _read_pcm16k(wav_path: Path) -> bytes:
    with wave.open(str(wav_path), "rb") as w:
        fmt = (w.getnchannels(), w.getsampwidth(), w.getframerate())
        if fmt != (1, 2, 16000):
            raise SystemExit(f"{wav_path} is {fmt}; need (1 ch, 16-bit, 16000 Hz) - use `vt.py tts`")
        return w.readframes(w.getnframes())


async def _one_turn(ws, pcm: bytes, trigger: str, greeting_played: bool, noisy: bool,
                    linger: float, timeout: float) -> tuple[dict, bytearray]:
    """Send one utterance on an open session and collect frames until
    response_end (+linger). Returns (result, audio)."""
    result: dict = {"frames": [], "transcript": None, "text": None, "handler": None, "path": None,
                    "session_id": None, "response_end": None, "error": None, "audio_bytes": 0, "rate": None,
                    "trigger": trigger}
    await ws.send(json.dumps({"type": "utterance_start", "trigger": trigger}))
    if noisy:
        # The Pi bails before utterance_end when its noise gate trips.
        await ws.send(json.dumps({"type": "noisy_capture"}))
    else:
        for i in range(0, len(pcm), 960):
            await ws.send(pcm[i:i + 960])
        await ws.send(json.dumps({"type": "utterance_end", "greeting_played": greeting_played}))

    audio = bytearray()
    deadline = time.time() + timeout
    ended_at: float | None = None
    while time.time() < deadline:
        if ended_at is not None and time.time() - ended_at > linger:
            break
        try:
            msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
        except asyncio.TimeoutError:
            continue
        if isinstance(msg, bytes):
            audio += msg
            continue
        f = json.loads(msg)
        t = f.get("type")
        result["frames"].append(t)
        if t == "transcript":
            result["transcript"] = f.get("text")
        elif t == "response_start":
            result.update(text=f.get("text"), handler=f.get("matched_handler"),
                          path=f.get("matched_path"), session_id=f.get("session_id"),
                          rate=f.get("audio_sample_rate"))
        elif t == "response_end":
            result["response_end"] = f
            ended_at = time.time()
            if linger <= 0:
                break
        elif t == "error":
            result["error"] = f
            if ended_at is None:
                ended_at = time.time()
            if linger <= 0:
                break
        elif t == "music_start":
            result.setdefault("side_frames", []).append(f)
            await ws.send(json.dumps({"type": "music_ready"}))   # what a Pi does
        elif t in SIDE_FRAMES:
            result.setdefault("side_frames", []).append(f)
    result["audio_bytes"] = len(audio)
    return result, audio


# --- real-time satellite emulation (--realtime) -------------------------------
#
# What a Pi does, frame for frame (satellite/client.py `_capture`): one
# 30 ms frame of 16 kHz int16 every 30 ms, the capture ending after
# `silence_timeout` of continuous non-speech following speech. With
# --speech-hints / --capture-control it also behaves like a satellite from the
# early-endpointing release: `speech_pause` at the 8th silent frame (once per
# silence run, only if ready.features lists it), `speech_resume` BEFORE the
# audio of the frame that resumes speech, `utt` numbers, the frame accounting
# in utterance_end, and it stops on an `end_capture` naming its capture (exit
# reason server_endpoint) - then still sends utterance_end, as the Pi does.
#
# Speech/silence is an energy gate (--vad-dbfs), not webrtcvad: TTS audio is
# clean, and the gate only has to find the last word the same way every run.

FRAME_BYTES = 960          # 30 ms of 16 kHz int16
FRAME_SEC = 0.030
SPEECH_PAUSE_FRAMES = 8    # satellite/client.py SPEECH_PAUSE_FRAMES


def _frame_dbfs(frame: bytes) -> float:
    import array
    import math

    a = array.array("h", frame)
    if not a:
        return float("-inf")
    ms = sum(x * x for x in a) / len(a)
    return 10 * math.log10(ms / (32768.0 ** 2)) if ms > 0 else float("-inf")


def _frames_of(pcm: bytes, gap_ms: int = 0, gap_at: float | None = None) -> list[bytes]:
    """The WAV as 30 ms frames (last one zero-padded), with `gap_ms` of digital
    silence inserted `gap_at` seconds in (a mid-command pause)."""
    if len(pcm) % FRAME_BYTES:
        pcm = pcm + b"\x00" * (FRAME_BYTES - len(pcm) % FRAME_BYTES)
    frames = [pcm[i:i + FRAME_BYTES] for i in range(0, len(pcm), FRAME_BYTES)]
    if gap_ms and gap_at is not None:
        at = max(0, min(len(frames), int(round(gap_at / FRAME_SEC))))
        frames[at:at] = [b"\x00" * FRAME_BYTES] * int(round(gap_ms / 1000 / FRAME_SEC))
    return frames


async def _realtime_turn(ws, pcm: bytes, trigger: str, *, rt: dict, utt: int,
                         features: set, linger: float, timeout: float) -> tuple[dict, bytearray]:
    """One utterance, paced like a Pi, with timestamps. Returns (result, audio).

    result["timing"] (all ms, relative to the moment the LAST VOICED frame
    went out - i.e. the end of the last word as the satellite heard it):
      end_listening  end_capture received (server ended it) or utterance_end sent
      transcript     the transcript frame
      response_start the response_start frame
      first_audio    the first reply audio byte
      response_end   the response_end frame
    plus the frame accounting the satellite would report."""
    loop = asyncio.get_running_loop()
    hints = bool(rt.get("speech_hints") or rt.get("capture_control"))
    capture_control = bool(rt.get("capture_control"))
    hints_on = hints and "speech_pause" in features
    # Exactly the Pi's arithmetic (int(silence_timeout * 1000 / FRAME_MS)): the
    # core works an old satellite's last voiced frame out from the same numbers.
    silence_limit = int(float(rt.get("silence_timeout", 1.2)) * 1000 / 30)
    max_frames = int(float(rt.get("max_record_seconds", 30.0)) / FRAME_SEC)
    vad_dbfs = float(rt.get("vad_dbfs", -45.0))
    frames = _frames_of(pcm, int(rt.get("gap_ms") or 0), rt.get("gap_at"))

    result: dict = {"frames": [], "transcript": None, "text": None, "handler": None, "path": None,
                    "session_id": None, "response_end": None, "error": None, "audio_bytes": 0,
                    "rate": None, "trigger": trigger, "utt": utt, "end_capture": None}
    marks: dict[str, float] = {}
    audio = bytearray()
    end_capture = asyncio.Event()
    done = asyncio.Event()

    async def receiver() -> None:
        ended_at: float | None = None
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            if ended_at is not None and time.perf_counter() - ended_at > linger:
                break
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            now = time.perf_counter()
            if isinstance(msg, bytes):
                if "response_start" in marks:
                    marks.setdefault("first_audio", now)
                audio.extend(msg)
                continue
            f = json.loads(msg)
            t = f.get("type")
            result["frames"].append(t)
            if t == "end_capture":
                result["end_capture"] = f
                if f.get("utt") == utt:
                    marks.setdefault("end_capture", now)
                    end_capture.set()
            elif t == "transcript":
                marks.setdefault("transcript", now)
                result["transcript"] = f.get("text")
            elif t == "response_start":
                marks.setdefault("response_start", now)
                result.update(text=f.get("text"), handler=f.get("matched_handler"),
                              path=f.get("matched_path"), session_id=f.get("session_id"),
                              rate=f.get("audio_sample_rate"))
            elif t == "response_end":
                marks.setdefault("response_end", now)
                result["response_end"] = f
                ended_at = now
                if linger <= 0:
                    break
            elif t == "error":
                result["error"] = f
                ended_at = ended_at or now
                if linger <= 0:
                    break
            elif t == "music_start":
                result.setdefault("side_frames", []).append(f)
                await ws.send(json.dumps({"type": "music_ready"}))
            elif t == "ping":
                await ws.send(json.dumps({"type": "pong"}))
            elif t in SIDE_FRAMES:
                result.setdefault("side_frames", []).append(f)
        done.set()

    rx = asyncio.create_task(receiver())
    start: dict = {"type": "utterance_start", "trigger": trigger}
    if hints:
        start["utt"] = utt
    await ws.send(json.dumps(start))

    send_times: list[float] = []
    sent = 0
    speaking = False
    silent = 0
    last_voiced = -1
    voiced = 0
    pause_reported = False
    exit_reason = "max_record_seconds"
    t0 = loop.time()
    i = 0
    while sent < max_frames:
        # Frame i is captured over [i*30, (i+1)*30) ms and sent when it's whole.
        await asyncio.sleep(max(0.0, t0 + (i + 1) * FRAME_SEC - loop.time()))
        if capture_control and end_capture.is_set():
            exit_reason = "server_endpoint"
            break
        frame = frames[i] if i < len(frames) else b"\x00" * FRAME_BYTES
        i += 1
        is_speech = _frame_dbfs(frame) >= vad_dbfs
        if is_speech and pause_reported:
            pause_reported = False
            if hints_on:
                await ws.send(json.dumps({"type": "speech_resume", "utt": utt, "frame": sent}))
        await ws.send(frame)
        send_times.append(time.perf_counter())
        sent += 1
        if is_speech:
            speaking = True
            silent = 0
            voiced += 1
            last_voiced = sent - 1
        elif speaking:
            silent += 1
            if silent == SPEECH_PAUSE_FRAMES and hints_on:
                pause_reported = True
                await ws.send(json.dumps({
                    "type": "speech_pause", "utt": utt, "frame": sent,
                    "last_voiced_frame": last_voiced, "greeting_played": False,
                }))
            if silent >= silence_limit:
                exit_reason = "vad_silence_after_speech"
                break
    end: dict = {"type": "utterance_end", "greeting_played": False}
    if hints:
        end.update({
            "utt": utt, "frames": sent,
            "last_voiced_frame": last_voiced if last_voiced >= 0 else None,
            "exit_reason": exit_reason, "voiced_frames": voiced,
            "trailing_silent_frames": silent, "silence_limit_frames": silence_limit,
        })
    await ws.send(json.dumps(end))
    marks["utterance_end"] = time.perf_counter()
    await rx
    result["audio_bytes"] = len(audio)

    ref = send_times[last_voiced] if last_voiced >= 0 else None
    end_listen = marks.get("end_capture") if exit_reason == "server_endpoint" else marks["utterance_end"]

    def rel(t: float | None) -> int | None:
        return None if t is None or ref is None else int(round((t - ref) * 1000))

    result["timing"] = {
        "end_listening": rel(end_listen),
        "transcript": rel(marks.get("transcript")),
        "response_start": rel(marks.get("response_start")),
        "first_audio": rel(marks.get("first_audio")),
        "response_end": rel(marks.get("response_end")),
        "exit_reason": exit_reason,
        "frames": sent, "last_voiced_frame": last_voiced, "voiced_frames": voiced,
        "silence_limit_frames": silence_limit, "hints": hints_on,
        "capture_control": capture_control,
        # How late the pacing ran (event-loop jitter): the last frame's actual
        # send time against its schedule.
        "pacing_lag_ms": (int(round((send_times[-1] - send_times[0] - (sent - 1) * FRAME_SEC) * 1000))
                          if len(send_times) > 1 else 0),
    }
    return result, audio


async def _speak(wav_path: Path, room: str, ws_base: str, trigger: str,
                 out_wav: Path | None, timeout: float, greeting_played: bool = False,
                 noisy: bool = False, linger: float = 0.0, token: str | None = None,
                 then: list[tuple[str, Path]] | None = None, half_duplex: bool = False,
                 ws_kwargs: dict | None = None, rt: dict | None = None) -> dict:
    """One satellite session; the first utterance plus any `then` utterances
    (trigger, wav) are sent on the SAME connection so the core keeps one
    session id across them - that is what makes confirmations, barge-in
    echo checks and follow-ups work the way they do on a real Pi.

    `rt` (--realtime) paces every utterance like a Pi and times it; see
    _realtime_turn."""
    import websockets

    pcm = _read_pcm16k(wav_path)
    then_pcm = [(trg, _read_pcm16k(p)) for trg, p in (then or [])]
    result: dict = {"frames": [], "transcript": None, "text": None, "handler": None, "path": None,
                    "session_id": None, "response_end": None, "error": None, "audio_bytes": 0, "rate": None,
                    "closed": None, "turns": []}
    audio = bytearray()
    try:
        async with websockets.connect(f"{ws_base}/v1/stream/{room}", max_size=2**24,
                                      **(ws_kwargs or {})) as ws:
            # The FIRST frame must be hello; `ready` only comes after the
            # pairing check passes. The household token rides on the UPGRADE
            # headers, which is where admin_auth.device_token_from_websocket
            # looks first.
            await ws.send(_hello_frame(room, token, half_duplex,
                                       speech_pause=bool(rt and rt.get("speech_hints")),
                                       capture_control=bool(rt and rt.get("capture_control"))))
            # The core may push a side frame (set_wake_word, from its own task)
            # before `ready`: record it and keep reading.
            for _ in range(8):
                ready = json.loads(await ws.recv())
                result["frames"].append(ready.get("type"))
                if ready.get("type") == "ready":
                    break
            if ready.get("type") != "ready":
                raise SystemExit(f"expected ready, got {ready}")
            features = {f for f in (ready.get("features") or []) if isinstance(f, str)}
            result["features"] = sorted(features)
            if rt is not None:
                # Every Pi (old ones included) reports its editable config on
                # connect; the core reads listen.silence_timeout from it to
                # work out an old satellite's last voiced frame.
                await ws.send(json.dumps({"type": "config_status", "config": {
                    "listen.silence_timeout": float(rt.get("silence_timeout", 1.2)),
                    "listen.vad_aggressiveness": 2,
                    "listen.max_record_seconds": float(rt.get("max_record_seconds", 30.0)),
                }}))
                first, audio = await _realtime_turn(ws, pcm, trigger, rt=rt, utt=1, features=features,
                                                    linger=linger, timeout=timeout)
                result["timing"] = first["timing"]
                result["end_capture"] = first.get("end_capture")
            else:
                first, audio = await _one_turn(ws, pcm, trigger, greeting_played, noisy, linger, timeout)
            result.update({k: first[k] for k in ("transcript", "text", "handler", "path", "session_id",
                                                  "response_end", "error", "audio_bytes", "rate")})
            result["frames"] += first["frames"]
            if first.get("side_frames"):
                result["side_frames"] = first["side_frames"]
            for n, (trg, p) in enumerate(then_pcm, 2):
                if rt is not None:
                    r, _a = await _realtime_turn(ws, p, trg, rt=rt, utt=n, features=features,
                                                 linger=linger, timeout=timeout)
                else:
                    r, _a = await _one_turn(ws, p, trg, False, False, linger, timeout)
                result["turns"].append(r)
    except Exception as e:  # noqa: BLE001 - a 1008 close on pairing_rejected is a valid outcome
        result["closed"] = f"{type(e).__name__}: {e}"
    if out_wav and audio and result["rate"]:
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out_wav), "wb") as o:
            o.setnchannels(1)
            o.setsampwidth(2)
            o.setframerate(result["rate"])
            o.writeframes(bytes(audio))
        result["reply_wav"] = str(out_wav)
    return result


def cmd_speak(args) -> None:
    ws_base = core_base().replace("http://", "ws://", 1)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_wav = EVIDENCE / f"{stamp}-{Path(args.wav).stem}-reply.wav"
    t0 = time.time()
    then: list[tuple[str, Path]] = []
    for spec in args.then or []:
        trg, _, p = spec.partition(":")
        if not p:
            trg, p = "followup", trg
        then.append((trg, Path(p)))
    rt = None
    if args.capture_control or args.speech_hints or args.gap_ms:
        args.realtime = True
    if args.realtime:
        if args.noisy or args.greeting_played:
            raise SystemExit("--realtime does not emulate --noisy / --greeting-played")
        rt = {"speech_hints": args.speech_hints or args.capture_control,
              "capture_control": args.capture_control,
              "silence_timeout": args.silence_timeout, "vad_dbfs": args.vad_dbfs,
              "gap_ms": args.gap_ms, "gap_at": args.gap_at}
    res = asyncio.run(_speak(Path(args.wav), args.room, ws_base, args.trigger, out_wav,
                             args.timeout, greeting_played=args.greeting_played, noisy=args.noisy,
                             linger=args.linger, token=args.token, then=then, half_duplex=args.half_duplex,
                             ws_kwargs=ws_device_kwargs(), rt=rt))
    ms = int((time.time() - t0) * 1000)
    if res.get("closed"):
        print("CLOSED:", res["closed"])
    if res.get("timing"):
        tm = res["timing"]
        print(f"timing (ms after the last voiced frame): end of listening {tm['end_listening']} "
              f"({tm['exit_reason']}) | transcript {tm['transcript']} | response_start "
              f"{tm['response_start']} | first audio {tm['first_audio']}"
              f"  [features {res.get('features')}, hints {tm['hints']}, capture_control {tm['capture_control']}, "
              f"frames {tm['frames']}, last voiced {tm['last_voiced_frame']}, pacing lag {tm['pacing_lag_ms']} ms]")
    for i, r in enumerate(res.get("turns") or [], 2):
        print(f"--- turn {i} ({r['trigger']}) HEARD: {r['transcript']!r} -> {r['handler']}/{r['path']} | "
              f"\"{r['text']}\" | session {(r['session_id'] or '')[:8]} | frames {' -> '.join(r['frames'])}"
              + (f" | end {json.dumps(r['response_end'])}" if r.get("response_end") else "")
              + (f" | ERROR {json.dumps(r['error'])}" if r.get("error") else ""))
    print(f"HEARD: {res['transcript']!r}")
    print(f"{res['handler']}/{res['path']} | \"{res['text']}\" | session {(res['session_id'] or '')[:8]} | {ms} ms")
    print(f"frames: {' -> '.join(res['frames'])}  audio {res['audio_bytes']} bytes @ {res['rate']} Hz"
          + (f"  reply {res.get('reply_wav')}" if res.get("reply_wav") else ""))
    if res.get("side_frames"):
        print("side frames:", json.dumps(res["side_frames"], ensure_ascii=False))
    if res.get("response_end"):
        print("response_end:", json.dumps(res["response_end"], ensure_ascii=False))
    if res.get("error"):
        print("ERROR:", json.dumps(res["error"], ensure_ascii=False))
    record_turn({"via": "stream", "room": args.room, "wav": str(args.wav),
                 "trigger": args.trigger, "transcript": res["transcript"], "session": res["session_id"],
                 "handler": res["handler"], "path": res["path"], "text": res["text"], "ms": ms,
                 "frames": res["frames"], "side_frames": res.get("side_frames"),
                 "response_end": res.get("response_end"), "error": res.get("error"),
                 "reply_wav": res.get("reply_wav"), "closed": res.get("closed"),
                 "greeting_played": args.greeting_played, "noisy": args.noisy,
                 "realtime": rt, "timing": res.get("timing"), "features": res.get("features"),
                 "then": [{k: r.get(k) for k in ("trigger", "transcript", "handler", "path", "text",
                                                  "session_id", "frames", "response_end", "error")}
                          for r in (res.get("turns") or [])]})


#: How long `up` waits for the warmed room's MPD container (a cold
#: `docker run`, plus the image build on a PC that never built it).
WARM_ROOM_TIMEOUT = 600.0


def _queue_status(room: str) -> int | None:
    """GET /v1/admin/music/queue/<room>: the core ensures the room's MPD
    container, then asks it for the queue. 200 = the player answers."""
    url = f"{core_base()}/v1/admin/music/queue/{urllib.parse.quote(room, safe='')}"
    _safety.check_url(url, "a core call")
    req = urllib.request.Request(url, headers=device_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return None


async def _warm_room(room: str, ws_base: str, timeout: float, ws_kwargs: dict | None = None,
                     queue_status=_queue_status, poll_interval: float = 2.0) -> dict:
    """Connect once as ``room``'s satellite (hello without a pairing
    token: strict pairing is off, so nothing is paired and later sessions
    are unaffected). The accepted hello makes the core start the room's MPD
    container; hold the session, answering pings, until the room's queue
    answers 200 or ``timeout`` passes."""
    import websockets

    out: dict = {"room": room, "ready": False, "ok": False, "status": None, "seconds": None}
    t0 = time.time()
    try:
        async with websockets.connect(f"{ws_base}/v1/stream/{room}", max_size=2**24,
                                      **(ws_kwargs or {})) as ws:
            await ws.send(_hello_frame(room, None))
            for _ in range(8):
                frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
                if frame.get("type") == "ready":
                    out["ready"] = True
                    break
            if not out["ready"]:
                out["error"] = "no ready frame"
                return out
            probe = asyncio.create_task(asyncio.to_thread(queue_status, room))
            while time.time() - t0 < timeout:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                    if isinstance(msg, str):
                        f = json.loads(msg)
                        if f.get("type") == "ping":
                            await ws.send(json.dumps({"type": "pong"}))
                        elif f.get("type") == "music_start":
                            await ws.send(json.dumps({"type": "music_ready"}))
                except asyncio.TimeoutError:
                    pass
                if probe.done():
                    out["status"] = probe.result()
                    if out["status"] == 200:
                        out["ok"] = True
                        break
                    await asyncio.sleep(poll_interval)
                    probe = asyncio.create_task(asyncio.to_thread(queue_status, room))
            if not probe.done():
                probe.cancel()
    except Exception as e:  # noqa: BLE001 - a warm-up failure is reported, never fatal
        out["error"] = f"{type(e).__name__}: {e}"
    out["seconds"] = round(time.time() - t0, 1)
    return out


def warm_room(room: str) -> dict:
    """`up`: pre-provision ``room``'s MPD container so the first room play
    doesn't time out on a cold `docker run`. Warns, never fails."""
    ws_base = core_base().replace("http://", "ws://", 1)
    say(f"warming room {room!r}: one satellite hello, then waiting for its MPD container "
        f"(up to {WARM_ROOM_TIMEOUT / 60:.0f} min)")
    res = asyncio.run(_warm_room(room, ws_base, WARM_ROOM_TIMEOUT, ws_device_kwargs()))
    if res["ok"]:
        say(f"room {room!r} player ready in {res['seconds']}s")
    else:
        say(f"WARNING: room {room!r} player not ready (status {res['status']}, "
            f"{res.get('error') or 'timed out'}); the first play may be slow")
    return res


async def _listen(room: str, ws_base: str, seconds: float, token: str | None,
                  half_duplex: bool = False, ws_kwargs: dict | None = None) -> dict:
    """Hold a satellite session open and print every frame that arrives:
    announcements, reminders, music start/stop, drop-in, chat, volume."""
    import websockets

    seen: dict = {"frames": [], "audio_bytes": 0, "closed": None}
    try:
        async with websockets.connect(f"{ws_base}/v1/stream/{room}", max_size=2**24,
                                      **(ws_kwargs or {})) as ws:
            await ws.send(_hello_frame(room, token, half_duplex))   # hello-first
            ready = json.loads(await ws.recv())
            print(f"[{room}] {ready}")
            deadline = time.time() + seconds
            audio = 0
            while time.time() < deadline:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                if isinstance(msg, bytes):
                    audio += len(msg)
                    continue
                f = json.loads(msg)
                t = f.get("type")
                stamp = datetime.now().strftime("%H:%M:%S")
                if t == "response_end" and audio:
                    print(f"[{room} {stamp}] (audio {audio} bytes)")
                    seen["audio_bytes"] += audio
                    audio = 0
                print(f"[{room} {stamp}] {json.dumps(f, ensure_ascii=False)}", flush=True)
                seen["frames"].append(f)
                if t == "music_start":
                    await ws.send(json.dumps({"type": "music_ready"}))
                elif t == "ping":
                    await ws.send(json.dumps({"type": "pong"}))
    except Exception as e:  # noqa: BLE001
        seen["closed"] = f"{type(e).__name__}: {e}"
        print(f"[{room}] CLOSED: {seen['closed']}")
    return seen


def cmd_listen(args) -> None:
    ws_base = core_base().replace("http://", "ws://", 1)
    say(f"listening as room {args.room!r} on {ws_base} for {args.seconds:.0f}s")
    seen = asyncio.run(_listen(args.room, ws_base, args.seconds, args.token, args.half_duplex,
                               ws_kwargs=ws_device_kwargs()))
    record_turn({"via": "listen", "room": args.room, "seconds": args.seconds,
                 "frames": seen["frames"], "audio_bytes": seen["audio_bytes"], "closed": seen["closed"]})


def cmd_log(args) -> None:
    if args.room:
        query = ("SELECT at, room_id, utterance_trigger, matched_handler, matched_path, user_text, "
                 "assistant_text, latency_ms FROM conversation_log WHERE room_id = $1 "
                 f"ORDER BY at DESC LIMIT {int(args.n)}")
        asyncio.run(_run_sql_params(query, args.room))
        return
    asyncio.run(run_sql(
        "SELECT at, room_id, utterance_trigger, matched_handler, matched_path, user_text, assistant_text, latency_ms "
        f"FROM conversation_log ORDER BY at DESC LIMIT {int(args.n)}"))


async def _run_sql_params(query: str, *params) -> None:
    conn = await _connect(retries=3)
    try:
        for r in await conn.fetch(query, *params):
            print(" | ".join("" if v is None else str(v) for v in r.values()))
    finally:
        await conn.close()


def cmd_chat_tool(args) -> None:
    """`vt.py chat-tool JSON`: POST /v1/admin/chat-tool with this boot's
    X-Chat-Callback secret, as the chat agent's proxy tool would."""
    cur = load_current()
    if not cur:
        raise SystemExit(f"no throwaway core ({CURRENT} missing) - `vt.py up` first")
    body = _chat_callback.parse_body(args.body)
    status, text = _chat_callback.post_via_relay(cur.get("chat_tool_url"), body, timeout=args.timeout)
    print(f"{status} {text}")
    if status != 200:
        raise SystemExit(1)


def cmd_sql(args) -> None:
    asyncio.run(run_sql(args.query))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("up")
    p.add_argument("--whisper-model", default="small")
    p.add_argument("--ollama-url", default=DEAD_URL,
                   help="Ollama for the core (default: a dead port, so the Ollama-down path)")
    p.add_argument("--ollama-model", default="llama3.2:3b")
    p.add_argument("--ollama-tool-model", default="qwen2.5:14b")
    p.add_argument("--offline", action="store_true", help="make the core believe it has no internet")
    p.add_argument("--allow-existing-env", action="store_true",
                   help="boot even though the checkout has a domovoi/.env (the core's settings file). "
                        "Default: refuse and name its keys")
    p.add_argument("--internet", choices=_internet.INTERNET_CHOICES, default=_internet.INTERNET_DEFAULT,
                   help="the run's internet answer, pinned in the core's environment and FIXED for the run "
                        "(default never: no internet; unset leaves it unanswered)")
    p.add_argument("--whisper-device", choices=("cpu", "cuda"), default="cpu")
    p.add_argument("--whisper-compute-type", default=None,
                   help="default int8 on cpu, float16 on cuda")
    p.add_argument("--whisper-cpu-threads", type=int, default=None,
                   help="WHISPER_CPU_THREADS for the core")
    p.add_argument("--env", action="append", metavar="KEY=VAL",
                   help="extra core environment, applied last (repeatable), e.g. SPECULATIVE_STT_ENABLED=false")
    p.add_argument("--allow-fixed-containers", action="store_true",
                   help="allow --env FRIEND_HOUSES_ENABLED=true, WAKE_WORD_TRAINER_ENABLED=true or "
                        "DOMOVOI_MANAGE_SEARXNG=1: core features that run machine-wide container names "
                        "(only when no real install runs on this PC). Default: refuse")
    p.add_argument("--warm-room", default=DEFAULT_SAT_ROOM, metavar="ROOM",
                   help=f"connect once as ROOM's satellite at up and wait for its MPD container, so the "
                        f"first room play is not a cold docker run (default {DEFAULT_SAT_ROOM}; '' skips)")
    p.add_argument("--fastlane-model-dir", metavar="DIR",
                   help="a verified fast-lane model directory to copy into the run home (no download)")
    p.set_defaults(fn=cmd_up)
    p = sub.add_parser("down")
    p.add_argument("--clean-env", action=argparse.BooleanOptionalAction, default=True,
                   help="delete the checkout's domovoi/.env, but only if this run created it")
    p.set_defaults(fn=cmd_down)
    sub.add_parser("status").set_defaults(fn=cmd_status)

    p = sub.add_parser("say")
    p.add_argument("utterance")
    p.add_argument("--room", default=DEFAULT_ROOM)
    p.add_argument("--session")
    p.add_argument("--synth", metavar="WAV")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_say)

    p = sub.add_parser("tts", help="render a phrase to a 16 kHz WAV with the repo's Piper engine")
    p.add_argument("text")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--voice", help=f"a Piper voice in the harness cache (default {FT_VOICE})")
    p.set_defaults(fn=cmd_tts)

    p = sub.add_parser("speak")
    p.add_argument("wav")
    p.add_argument("--room", default=DEFAULT_SAT_ROOM)
    p.add_argument("--trigger", default="wake_word",
                   choices=("wake_word", "barge_in", "push_to_talk", "followup", "wake_clip"))
    p.add_argument("--half-duplex", action="store_true", help="hello with supports_full_duplex=false (no AEC board)")
    p.add_argument("--token", help="pairing token to present in hello (64 hex chars)")
    p.add_argument("--greeting-played", action="store_true", help="tell the core a greeting clip bled into the capture")
    p.add_argument("--noisy", action="store_true", help="send noisy_capture instead of audio")
    p.add_argument("--linger", type=float, default=0.0, help="keep reading frames N s after response_end (music_start etc.)")
    p.add_argument("--then", action="append", metavar="[TRIGGER:]WAV",
                   help="send another utterance on the SAME session afterwards (default trigger followup); repeatable")
    p.add_argument("--timeout", type=float, default=180.0)
    p.add_argument("--realtime", action="store_true",
                   help="pace frames like a Pi (30 ms each), keep sending silence until --silence-timeout "
                        "after the last voiced frame, and print timestamps")
    p.add_argument("--silence-timeout", type=float, default=1.2,
                   help="the emulated Pi's listen.silence_timeout (--realtime)")
    p.add_argument("--vad-dbfs", type=float, default=-45.0,
                   help="energy gate for speech frames (--realtime)")
    p.add_argument("--gap-ms", type=int, default=0, help="insert this much silence mid-command (implies --realtime)")
    p.add_argument("--gap-at", type=float, default=None, help="where, in seconds into the WAV (--gap-ms)")
    p.add_argument("--speech-hints", action="store_true",
                   help="act like a new satellite without early commit: hello.speech_pause, speech_pause/"
                        "speech_resume hints and frame accounting (implies --realtime)")
    p.add_argument("--capture-control", action="store_true",
                   help="act like a new satellite with early commit: --speech-hints plus hello.capture_control, "
                        "stop sending on end_capture (implies --realtime)")
    p.set_defaults(fn=cmd_speak)

    p = sub.add_parser("listen")
    p.add_argument("--half-duplex", action="store_true", help="hello with supports_full_duplex=false")
    p.add_argument("--room", default="kitchen")
    p.add_argument("--seconds", type=float, default=120.0)
    p.add_argument("--token")
    p.set_defaults(fn=cmd_listen)

    p = sub.add_parser("log")
    p.add_argument("--room")
    p.add_argument("--n", type=int, default=10)
    p.set_defaults(fn=cmd_log)

    p = sub.add_parser("sql")
    p.add_argument("query")
    p.set_defaults(fn=cmd_sql)

    p = sub.add_parser("chat-tool", help="POST /v1/admin/chat-tool with the run's X-Chat-Callback secret")
    p.add_argument("body", help="""JSON, e.g. '{"tool": "play_music", "args": {"query": "ember waltz"}}'""")
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(fn=cmd_chat_tool)

    return ap


def main() -> None:
    args = build_parser().parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
