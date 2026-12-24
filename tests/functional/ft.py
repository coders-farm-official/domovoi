"""Throwaway Domovoi web dashboard for browser-driven functional tests.

One command brings up a brand-new, fully isolated dashboard; one command
tears it down and leaves nothing behind. It reads the repo's migrations and
launches the repo's web module (and, with --with-core, its core). Run it on
demand on a development machine, never against a real house.

    python ft.py up        # fresh Postgres + fixtures + web on :6390
    python ft.py status    # what's running, health, urls
    python ft.py down      # kill web + feed server (and anything left listening on this
                           # lane's own ports), drop container, delete run dir
    python ft.py reset     # down then up
    python ft.py logs      # tail the web log
    python ft.py sql "select count(*) from calendar_events"

    python ft.py up --with-core                       # + a REAL core on :6394, web unstubbed
    python ft.py up --with-core --plugin dist/x.zip   # ...and install+enable plugin zips through it

    python ft.py up --env SATELLITE_ADOPTION_SCAN_DIRS=/tmp/usb   # extra env for web AND core
    python ft.py up --skip-fixture videos             # omit a fixture group (empty-state checks)
    python ft.py up --with-core --bind 0.0.0.0        # core reachable from Docker networks
    python ft.py seed all                             # every SQL seed recipe (see `seed --help`)
    python ft.py seed offline-room --room ft-kitchen  # one recipe
    python ft.py seed android [--device-id android-xxxx]   # the Android seeded pack (room 'bench')
    python ft.py room --room ft-bench --seconds 120   # hello-first WS satellite session on :6394
    python ft.py up --with-core --internet always     # internet answer (default never)
    python ft.py internet on|off|status               # change/show it on the current run
    python ft.py chat-tool '{"tool": "...", "args": {}}'   # POST /v1/admin/chat-tool with the run's secret
    python ft.py down --clean-env                     # + delete domovoi/.env if this run created it

Second lane: FT_LANE=mobile runs a separate instance on its own ports,
container names and run folder (web 6690, core 6694, Postgres 6636), so a
phone-app run and a browser run can be up at the same time.

--with-core: the same throwaway Postgres also gets its `<db>_test` sibling,
a real core boots on 127.0.0.1:6394 (Whisper `tiny` by default, the Piper
Norman voice, an Ollama only when --ollama-url names one, its own MPD
containers domovoi-ft-mpd-*), the web runs with USE_STUBS=false and
DOMOVOI_URL pointed at it, admin is claimed through /api/auth/setup (a
password from FT_ADMIN_PASSWORD, else random and never stored; only the
bearer is kept, in runs/current.json)
and every --plugin zip goes through the core's staged install -> confirm ->
enable, exactly like the dashboard flow. `down` removes the core, its
MPD containers and the lane-suffixed plugin containers it recorded
(current.json plugin_containers) too.

Isolation model (nothing here touches a real install):
  * Postgres: throwaway `postgres:16` container on 127.0.0.1:6435 with a
    tmpfs data dir and `--rm`, so stopping it destroys the database.
  * Schema: the repo's Flyway SQL files applied in order over asyncpg.
  * Home dir: HOME/USERPROFILE point at <run>/home, so `~/.domovoi`
    (setup code, audiobooks, podcasts, cover art) and `~/Documents`,
    `~/Music` are all disposable.
  * Ports: web 6390, feed server 6391, core 6394. The four live-house
    ports are refused by _safety.py, on any host.
  * Outbound gate: the product refuses to fetch a URL that resolves into
    loopback/LAN, which is where the fixture feed lives. Both processes get
    OUTBOUND_ALLOW_HOSTS=127.0.0.1:6391 - the product's own allowlist,
    naming ONLY the feed server. Every other loopback port stays refused.
    The key ships empty, so this is a harness setting and must never
    appear in a real install's .env. `--env OUTBOUND_ALLOW_HOSTS=...`
    overrides it.
  * Core: without --with-core, DOMOVOI_URL points at a dead port so the
    web never proxies into some other core.
  * Internet: the run's internet answer (internet_access) is `never` by
    default (--internet never|always|unset), so the product's egress gate
    refuses every outbound path, plugin HTTP clients included. With
    --with-core it is set through the throwaway's own POST /v1/admin/config
    right after the admin claim (before plugins install) and read back from
    GET /v1/admin/internet; `up` fails when it did not take. It is NOT
    pinned in the environment (the dashboard refuses to change a pinned
    answer), so `ft.py internet on|off` and the dashboard can toggle it. An
    INTERNET_ACCESS inherited from the shell is dropped; `--env
    INTERNET_ACCESS=...` pins it on purpose. When the run creates the
    checkout's settings file, the answer is also written there before the
    core boots (not a pin), so a fresh core never fetches anything in the
    minute before the admin claim. Without a core the web's
    environment carries it, fixed for the run.
  * Settings file: the core's Settings env_file is fixed to
    <checkout>/domovoi/.env and every dashboard or admin save writes there
    (the internet answer included), so `up` refuses to boot over an
    existing one and names its keys (never values); --allow-existing-env
    boots anyway. `down` warns when the run created it and deletes it only
    with --clean-env. ft.py never edits or deletes a .env it did not see a
    run create. One checkout per concurrent throwaway.
  * Advertised address: the URL a satellite, a spare laptop's install
    command, a room-mode QR code or a USB-adopted Pi is told to dial is
    SATELLITE_ADOPTION_ADVERTISE_URL. Its product default ("auto") is
    ws://<this PC's LAN IP>:<the core's service port>, which may be a real
    install on the same PC. Both processes get ws://<LAN IP>:6394 (this
    run's core port) instead, so a copied enrolment command or QR code can
    only ever name the throwaway (`--env SATELLITE_ADOPTION_ADVERTISE_URL=...`
    overrides; `status` prints it). The core still binds 127.0.0.1 unless
    --bind.

Environment:
  DOMOVOI_REPO   the checkout to serve (default: the repo this file is in)
  FT_LANE        web (default), mobile, or l3..l9 (parallel board agents):
                 which port/container set to use
  FT_RUNS_DIR    where run folders and current.json go (default: <here>/runs)
  FT_WAKE        the wake word `ft.py room` announces in its hello frame
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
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

# DOMOVOI_REPO lets a run serve another checkout (an integration worktree).
REPO = Path(os.environ.get("DOMOVOI_REPO") or Path(__file__).resolve().parents[2]).resolve()
MIGRATIONS = REPO / "domovoi" / "db" / "migrations"
TOOL = "ft.py"

# Port lanes, so a browser run, a phone-app run and the board agents coexist.
#
#   lane    web  feed core  pg    MPD ctrl/http   plugin ports
#   web     6390 6391 6394  6435  6760 / 8160     7370-7379
#   mobile  6690 6691 6694  6636  6780 / 8180     7380-7389
#   lN      7300+10i .. +5  (i = N-3)  6900+50i / 8300+50i   7390+10i .. +9
#
# "plugin ports" is the lane's band for plugin SERVICE ports (a RomM, a Kiwix
# reader): every plugin --plugin installs has its port settings moved into
# it before the plugin starts (_plugin_guard.py), so a throwaway plugin never
# dials the real service on its default port. The bands (7370-7459) sit
# above every lane's web-side ports (7300-7365) and below every live port.
LANES = {
    "web": {"runs": "runs", "pg_container": "domovoi-ft-pg", "pg_port": 6435, "web_port": 6390,
            "feed_port": 6391, "core_port": 6394, "mpd_prefix": "domovoi-ft-mpd-",
            "mpd_ctrl": 6760, "mpd_http": 8160, "plugin_ports": 7370},
    "mobile": {"runs": "runs-mobile", "pg_container": "domovoi-mob-pg", "pg_port": 6636,
               "web_port": 6690, "feed_port": 6691, "core_port": 6694,
               "mpd_prefix": "domovoi-mob-mpd-", "mpd_ctrl": 6780, "mpd_http": 8180,
               "plugin_ports": 7380},
}
# Numbered lanes l3..l9 for parallel board agents (owner, 2026-12-04): each
# gets 10 web-side ports from 7300, a 50-wide MPD band from 6900 / 8300 and a
# 10-wide plugin-port band from 7390, clear of the web, mobile and vt.py bands
# and of every live port.
for _n in range(3, 10):
    _i = _n - 3
    LANES[f"l{_n}"] = {
        "runs": f"runs-l{_n}", "pg_container": f"domovoi-l{_n}-pg", "pg_port": 7305 + _i * 10,
        "web_port": 7300 + _i * 10, "feed_port": 7301 + _i * 10, "core_port": 7304 + _i * 10,
        "mpd_prefix": f"domovoi-l{_n}-mpd-", "mpd_ctrl": 6900 + _i * 50, "mpd_http": 8300 + _i * 50,
        "plugin_ports": 7390 + _i * 10}
LANE_NAME = os.environ.get("FT_LANE", "web")
if LANE_NAME not in LANES:
    raise SystemExit(f"FT_LANE must be one of {', '.join(LANES)} (got {LANE_NAME!r})")
LANE = LANES[LANE_NAME]

RUNS = Path(os.environ.get("FT_RUNS_DIR") or (HERE / LANE["runs"])).resolve()
CURRENT = RUNS / "current.json"
LAST_LOGS = RUNS / "last-run-logs"

PG_CONTAINER = LANE["pg_container"]
PG_IMAGE = "postgres:16"
PG_PORT = LANE["pg_port"]
PG_DB = "domovoi_ft"
PG_USER = "domovoi"
PG_PASS = "domovoi"          # a throwaway tmpfs database on loopback only
WEB_PORT = LANE["web_port"]
FEED_PORT = LANE["feed_port"]
DEAD_URL = "http://127.0.0.1:9"   # the discard port: nothing answers

PG_DSN = f"postgresql://{PG_USER}:{PG_PASS}@127.0.0.1:{PG_PORT}/{PG_DB}"
SQLA_URL = f"postgresql+asyncpg://{PG_USER}:{PG_PASS}@127.0.0.1:{PG_PORT}/{PG_DB}"
WEB_URL = f"http://127.0.0.1:{WEB_PORT}"
FEED_URL = f"http://127.0.0.1:{FEED_PORT}"

# --with-core: a REAL core on ft's own database so the web is no longer stubbed
# (plugin pages, room playback, chat, satellite actions). Distinct port/prefix
# space from vt.py (6392 / domovoi-vt-mpd-) so both throwaways can coexist.
CORE_PORT = LANE["core_port"]
CORE_URL = f"http://127.0.0.1:{CORE_PORT}"
MPD_PREFIX = LANE["mpd_prefix"]
MPD_CTRL_BASE = LANE["mpd_ctrl"]
MPD_HTTP_BASE = LANE["mpd_http"]

PLUGIN_PORT_BAND = _plugin_guard.lane_band(LANE["plugin_ports"])

# The loopback relay that holds this run's chat-callback secret in memory
# (_chat_callback.py): never written to current.json.
CHAT_RELAY_PORT = LANE.get("chat_relay_port", WEB_PORT + 6)

_safety.check_ports([PG_PORT, WEB_PORT, FEED_PORT, CORE_PORT, CHAT_RELAY_PORT, *PLUGIN_PORT_BAND],
                    "an ft.py default port")


def lan_ipv4() -> str | None:
    """This PC's LAN IPv4 the way the product finds it (domovoi/lan_address.py:
    connect a UDP socket toward TEST-NET and read the source address; nothing
    is sent). None when there is no route or only loopback."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
    except OSError:
        return None
    return None if not ip or ip.startswith("127.") or ip == "0.0.0.0" else ip


def advertised_core_url() -> str:
    """What the throwaway tells devices to dial (SATELLITE_ADOPTION_ADVERTISE_URL):
    THIS run's core port on the LAN address, never the product default,
    which may be a real install on the same PC. With no LAN address it is
    loopback, which the enrolment payload refuses outright."""
    return f"ws://{lan_ipv4() or '127.0.0.1'}:{CORE_PORT}"


CORE_BIND_DEFAULT = "127.0.0.1"            # `up --bind 0.0.0.0` exposes the core to Docker networks
# The household DEVICE TOKEN (domovoi/admin_auth.py). Ordinary household
# routes on BOTH processes take `require_device`: a valid X-Device-Token OR
# an admin Bearer OR the pre-setup LAN grace. `--with-core` runs END that
# grace by claiming admin, so from that moment every un-Beared call needs
# the header. Both processes mirror the token to
# <run home>/.domovoi/device-token.txt at boot, and POST /api/auth/setup
# ROTATES it, so the file is only read AFTER the claim, never before.
DEVICE_TOKEN_HEADER = "X-Device-Token"
DEVICE_TOKEN_FILE = "device-token.txt"
# The web refuses EVERY write under /api/ that arrives without this header
# (web/backend/middleware.py, 403 before routing): a CSRF backstop, not a
# credential. The dashboard and the Android app send it on every call, so
# the harness does too, on everything, including the core (which ignores it).
REQUESTED_WITH_HEADER = "X-Requested-With"
REQUESTED_WITH_VALUE = "ft.py"
# `ft.py seed` defaults: one deterministic room every recipe agrees on, so
# `seed offline-room` + `seed person` give the Satellites drawer AND the
# People page the same seeded activity. Ports sit at the top of ft's MPD
# band (the core allocates MAX+1, so a real room provisioned later is
# still in ft's band and cleaned by _mpd_cleanup).
SEED_ROOM = "ft-kitchen"
SEED_ROOM_CTRL = MPD_CTRL_BASE + 39
SEED_ROOM_HTTP = MPD_HTTP_BASE + 39
# The speaker encoder the product runs (domovoi/clients/speaker_encoder.py
# MODEL_TAG / EMBEDDING_DIM): profiles under any other tag are invisible.
SEED_MODEL = "eres2net-vox-v1"
SEED_EMBED_DIM = 192
SEED_SESSION_A = "a0000000-0000-4000-8000-0000000000a1"
SEED_SESSION_B = "a0000000-0000-4000-8000-0000000000a2"
SEED_TAG = "seeded by ft.py seed"
SEED_PERSON = "Alex Test"
FIXTURE_KINDS = ("pictures", "videos", "documents")
# Captured before HOME/USERPROFILE are overridden: the model cache we borrow.
REAL_HOME = Path.home()
HF_HOME = Path(os.environ.get("HF_HOME") or (REAL_HOME / ".cache" / "huggingface"))
# The throwaway core gets its OWN voices folder (<run>/home/.domovoi/
# piper_voices), seeded from this harness cache. Never point it at a real
# ~/.domovoi/piper_voices: the core deletes retired voices from its voices
# folder at boot.
PIPER_CACHE = HERE / "cache" / "piper_voices"
FT_VOICE = "en_US-norman-medium"   # public domain; works on old and new cores
FT_VOICE_FILES = {
    f"{FT_VOICE}.onnx": "b9739443232a80a59c7d18810dd856899bf16a7964725f5ab81ea49b1351cb71",
    f"{FT_VOICE}.onnx.json": "6c2db7f558a4a8deb9fe822583c1c5105f6c4e834dd0f9de8ad17a888ee9fe1d",
}
FT_VOICE_URL = ("https://huggingface.co/rhasspy/piper-voices/resolve/"
                "c10ece1aade47bb51c153c893d14e5bf8e5b7117/en/en_US/norman/medium/")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_ft_voice() -> None:
    """The pinned Norman voice in the harness cache (downloaded once, hash-checked)."""
    PIPER_CACHE.mkdir(parents=True, exist_ok=True)
    for name, sha in FT_VOICE_FILES.items():
        dest = PIPER_CACHE / name
        if dest.is_file() and _sha256(dest) == sha:
            continue
        tmp = dest.with_suffix(dest.suffix + ".part")
        say(f"downloading {name} into {PIPER_CACHE}")
        urllib.request.urlretrieve(FT_VOICE_URL + name, tmp)
        if _sha256(tmp) != sha:
            tmp.unlink(missing_ok=True)
            raise SystemExit(f"{name}: SHA-256 mismatch from {FT_VOICE_URL}")
        os.replace(tmp, dest)


def seed_run_voices(dom: Path) -> Path:
    """Copy the harness voice into this run's own voices folder."""
    voices = dom / "piper_voices"
    voices.mkdir(parents=True, exist_ok=True)
    for name in FT_VOICE_FILES:
        if not (voices / name).is_file():
            shutil.copy2(PIPER_CACHE / name, voices / name)
    return voices


sys.path.insert(0, str(HERE / "fixtures"))
# Windows consoles default to cp1252; the web log carries UTF-8 arrows etc.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


# --- helpers ----------------------------------------------------------------


def say(msg: str) -> None:
    print(f"[ft] {msg}", flush=True)


def sh(cmd: list[str], check: bool = True, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if check and r.returncode != 0:
        raise SystemExit(f"command failed ({r.returncode}): {' '.join(cmd)}\n{r.stdout}\n{r.stderr}")
    return r


def docker_ready() -> bool:
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def container_state() -> str | None:
    r = sh(["docker", "inspect", "-f", "{{.State.Status}}", PG_CONTAINER], check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        r = sh(["tasklist", "/FI", f"PID eq {pid}", "/NH"], check=False)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def kill_tree(pid: int | None) -> None:
    if not pid_alive(pid):
        return
    if os.name == "nt":
        sh(["taskkill", "/PID", str(pid), "/T", "/F"], check=False)
        return
    try:
        os.killpg(pid, signal.SIGTERM)     # start_detached made it a group leader
    except OSError:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


# The ports this lane's own processes listen on. `down` stops whatever
# listens on them, never anything else: no process is ever chosen by name.
LANE_PROCESS_PORTS = (WEB_PORT, FEED_PORT, CORE_PORT, CHAT_RELAY_PORT)
_NEVER_KILL = {0, 4}          # Windows' idle and System processes


def parse_netstat_listeners(text: str, ports) -> dict[int, set[int]]:
    """``netstat -ano -p TCP`` (Windows) -> {port: {pid, ...}} for the
    LISTENING sockets on ``ports``. A listening socket is the one whose
    foreign address is ``*:0``, which keeps this independent of the
    localised state column."""
    wanted = {int(p) for p in ports}
    out: dict[int, set[int]] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0].upper() != "TCP":
            continue
        local, foreign, pid = parts[1], parts[2], parts[-1]
        if not (foreign.endswith(":0") or foreign.endswith(":*")):
            continue
        try:
            port, number = int(local.rsplit(":", 1)[1]), int(pid)
        except (IndexError, ValueError):
            continue
        if port in wanted and number not in _NEVER_KILL:
            out.setdefault(port, set()).add(number)
    return out


def listening_pids(ports) -> dict[int, set[int]]:
    """{port: pids} for the processes listening on ``ports`` right now."""
    ports = [_safety.check_port(p, "a lane port") for p in ports]
    if os.name == "nt":
        r = sh(["netstat", "-ano", "-p", "TCP"], check=False)
        return parse_netstat_listeners(r.stdout, ports)
    out: dict[int, set[int]] = {}
    if not shutil.which("lsof"):
        return out
    for port in ports:
        r = sh(["lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], check=False)
        pids = {int(x) for x in r.stdout.split() if x.isdigit()} - _NEVER_KILL
        if pids:
            out[port] = pids
    return out


def stop_lane_processes(pids, ports=LANE_PROCESS_PORTS, timeout: float = 15.0) -> list[int]:
    """Stop this run's processes for sure.

    ``pids`` are what start_detached recorded. Under a venv on Windows that
    is the venv's ``Scripts\\python.exe`` launcher, and the real interpreter
    is its child, which can outlive a kill of the launcher. So after the
    recorded trees, whatever still LISTENS on this lane's own ports (and
    only those) is the run's real process: its tree is killed too, until
    the ports are free. Returns the ports still held after ``timeout``."""
    for pid in pids:
        kill_tree(pid)
    me = os.getpid()
    deadline = time.time() + timeout
    while True:
        held = {port: pids_ - {me} for port, pids_ in listening_pids(ports).items() if pids_ - {me}}
        if not held:
            return []
        if time.time() >= deadline:
            for port, owners in sorted(held.items()):
                say(f"WARNING: port {port} still held by pid(s) {sorted(owners)}")
            return sorted(held)
        for port, owners in sorted(held.items()):
            for pid in sorted(owners):
                say(f"stopping pid {pid} still listening on lane port {port}")
                kill_tree(pid)
        time.sleep(0.5)


def http_ok(url: str, timeout: float = 2.0, device: bool = True) -> tuple[bool, str]:
    """True when the server answered at all. A degraded health body (no
    core reachable) is still 'up' for our purposes, so any HTTP status
    counts; only connection failures count as down. Carries the run's
    device token when there is one, so a probe against a device-tier route
    reads the real state rather than a 401."""
    _safety.check_url(url, "an HTTP probe")
    headers = {REQUESTED_WITH_HEADER: REQUESTED_WITH_VALUE}
    headers.update(_device_headers(url) if device else {})
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, f"{r.status} {r.read(300).decode('utf-8', 'replace')}"
    except urllib.error.HTTPError as e:
        return True, f"{e.code} {e.read(300).decode('utf-8', 'replace')}"
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        return False, str(e)


def wait_for(pred, timeout: float, what: str, interval: float = 1.0, progress=None,
             progress_every: float = 60.0, log=None):
    """Poll ``pred`` until it is truthy or ``timeout`` passes. With
    ``progress`` (a callable returning a short status), print a line every
    ``progress_every`` seconds (through ``log``, default :func:`say`) so a
    long wait is visibly alive."""
    t0 = time.time()
    next_note = t0 + progress_every
    while time.time() - t0 < timeout:
        ok = pred()
        if ok:
            return ok
        if progress is not None and time.time() >= next_note:
            next_note += progress_every
            try:
                note = progress()
            except Exception as e:  # noqa: BLE001 - a progress line never stops the wait
                note = f"({type(e).__name__})"
            (log or say)(f"still waiting for {what}: {time.time() - t0:.0f}s of {timeout:.0f}s; {note}")
        time.sleep(interval)
    raise SystemExit(f"timed out after {timeout:.0f}s waiting for {what}")


#: How long `up` waits for the core's /v1/health. A first boot on an empty
#: sounds dir renders ~150 Piper clips before it answers (_sounds_cache.py).
CORE_HEALTH_TIMEOUT = 900.0


def core_boot_progress(sounds_dir: Path, log_path: Path):
    """The progress line for a core health wait: clips rendered so far
    and the core log's last line."""
    def note() -> str:
        last = ""
        try:
            with open(log_path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 4096))
                lines = f.read().decode("utf-8", "replace").strip().splitlines()
            last = lines[-1][:160] if lines else ""
        except OSError:
            pass
        return f"{_sounds_cache.clip_count(sounds_dir)} sound clips rendered; last log: {last}"
    return note


def start_detached(cmd: list[str], cwd: Path, env: dict, log_path: Path) -> int:
    """Start a background process that outlives this one; its output goes to
    log_path. On POSIX it leads its own process group so kill_tree can stop
    everything it started."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = open(log_path, "ab")
    kw: dict = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, close_fds=True, **kw)
    return p.pid


def load_current() -> dict | None:
    if CURRENT.exists():
        return json.loads(CURRENT.read_text(encoding="utf-8"))
    return None


# --- the household device token ---------------------------------------------

_DEVICE_TOKEN: str | None = None
_DEVICE_TOKEN_LOADED = False


def read_device_token(home: Path, timeout: float = 30.0) -> str:
    """The household device token for this run, off the run home's mirror.

    MUST be read AFTER `claim_admin()` on a run that claims admin:
    `POST /api/auth/setup` rotates the household token and rewrites the
    file, so a value read at boot is dead the moment admin is claimed.
    Never cache it across a `reset`."""
    path = home / ".domovoi" / DEVICE_TOKEN_FILE
    wait_for(lambda: path.exists() and path.read_text(encoding="utf-8").strip(),
             timeout, f"{DEVICE_TOKEN_FILE} from the core/web boot")
    return path.read_text(encoding="utf-8").strip()


def set_device_token(token: str | None) -> None:
    """Remember the token for the rest of THIS process (cmd_up writes it
    into current.json a moment later, but the calls in between - plugin
    installs, the registration probes - already need the header)."""
    global _DEVICE_TOKEN, _DEVICE_TOKEN_LOADED
    _DEVICE_TOKEN = token
    _DEVICE_TOKEN_LOADED = True


def device_token() -> str | None:
    """The current run's device token, from this process or current.json."""
    global _DEVICE_TOKEN, _DEVICE_TOKEN_LOADED
    if not _DEVICE_TOKEN_LOADED:
        _DEVICE_TOKEN = (load_current() or {}).get("device_token")
        _DEVICE_TOKEN_LOADED = True
    return _DEVICE_TOKEN


_RUN_BASES: tuple[str, ...] | None = None


def _run_bases() -> tuple[str, ...]:
    """The origins this run's OWN token is valid for. vt.py imports
    `http_ok` from here and points it at its own core on :6392, which is
    not this household, and a STALE token is worse than none (a gate
    answers 401 where no credential at all falls back to the pre-setup
    grace). So the header is scoped by origin."""
    global _RUN_BASES
    if _RUN_BASES is None:
        cur = load_current() or {}
        bases = {WEB_URL, CORE_URL, cur.get("web_url") or "", cur.get("core_url") or "",
                 cur.get("core_ws_url") or "", f"ws://127.0.0.1:{WEB_PORT}"}
        _RUN_BASES = tuple(sorted(b.rstrip("/") for b in bases if b))
    return _RUN_BASES


def _is_run_url(url: str) -> bool:
    u = (url or "").rstrip("/")
    return any(u == b or u.startswith(b + "/") or u.startswith(b + "?") for b in _run_bases())


def _device_headers(url: str | None = None) -> dict:
    """`X-Device-Token` for a call against THIS run's web or core; nothing
    for anything else (see :func:`_run_bases`)."""
    tok = device_token()
    if not tok or (url is not None and not _is_run_url(url)):
        return {}
    return {DEVICE_TOKEN_HEADER: tok}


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


async def migrate_and_seed(with_test_db: bool = False) -> dict:
    import asyncpg

    conn = await _connect()
    try:
        files = sorted(MIGRATIONS.glob("V*.sql"))
        if not files:
            raise SystemExit(f"no migrations found under {MIGRATIONS}")
        for f in files:
            await conn.execute(f.read_text(encoding="utf-8"))
        person_id = await conn.fetchval(
            "INSERT INTO people (name, last_seen_at, notes) VALUES ($1, now(), $2) RETURNING id",
            SEED_PERSON, "seeded by tests/functional/ft.py")
        tables = await conn.fetchval(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
        if with_test_db:
            # Plugin migrations are applied to BOTH the prod DB and its `<db>_test`
            # sibling ("both-or-neither"); without the sibling, plugin discovery
            # fails and no plugin loads (same rule as vt.py).
            await conn.execute(f'CREATE DATABASE "{PG_DB}_test"')
    finally:
        await conn.close()
    if with_test_db:
        test_conn = await asyncpg.connect(PG_DSN.replace(f"/{PG_DB}", f"/{PG_DB}_test"))
        try:
            for f in files:
                await test_conn.execute(f.read_text(encoding="utf-8"))
        finally:
            await test_conn.close()
    return {"migrations": len(files), "tables": tables, "person_id": person_id}


# --- --with-core: a real core on ft's database -------------------------------


def core_boot(bind: str) -> str:
    """The `python -c` body that boots the core. `bind` is the uvicorn host:
    127.0.0.1 by default; 0.0.0.0 when a Docker-network client must reach
    ws://host.docker.internal:<core port>. It seeds the run's chat-callback
    secret first (_chat_callback.py)."""
    return (
        _chat_callback.boot_prefix()
        + "import uvicorn; from domovoi.config import settings; "
        f"uvicorn.run('domovoi.main:app', host='{bind}', port={CORE_PORT}, "
        "log_level=settings.log_level.lower(), ws_ping_interval=settings.ws_ping_interval_sec, "
        "ws_ping_timeout=settings.ws_ping_timeout_sec)"
    )


def parse_env_overrides(specs: list[str] | None) -> dict[str, str]:
    """`--env KEY=VAL` (repeatable) -> dict. Applied to BOTH the web and the
    core process environments AFTER ft's own sandbox values, so a run can
    flip a product setting (SATELLITE_ADOPTION_SCAN_DIRS, CHAT_MODE_ENABLED,
    OLLAMA_URL...) without editing this file. Keys are upper-cased; an empty
    value is allowed (it blanks the variable for the child). A value that
    names a live-house port is refused."""
    out: dict[str, str] = {}
    for spec in specs or []:
        key, sep, val = spec.partition("=")
        key = key.strip()
        if not sep or not key or not key.replace("_", "").isalnum():
            raise SystemExit(f"--env expects KEY=VAL (got {spec!r})")
        out[key.upper()] = val
    _safety.check_env(out)
    return out


def _whisper_compute_type(args) -> str:
    explicit = getattr(args, "whisper_compute_type", None)
    if explicit:
        return explicit
    return "float16" if getattr(args, "whisper_device", "cpu") == "cuda" else "int8"


def core_env(home: Path, args, overrides: dict[str, str] | None = None) -> dict:
    dom = home / ".domovoi"
    own = {
        "DATABASE_URL": SQLA_URL,
        "TEST_DATABASE_URL": "",
        "USE_STUBS": "false",
        "USERPROFILE": str(home),
        "HOME": str(home),
        "DOMOVOI_HOME": str(dom),
        "HF_HOME": str(HF_HOME),
        "HF_HUB_OFFLINE": "1",
        "VOICE_MODELS_DIR": str(seed_run_voices(dom)),
        "WHISPER_MODEL": args.whisper_model,
        "WHISPER_DEVICE": args.whisper_device,
        "WHISPER_COMPUTE_TYPE": _whisper_compute_type(args),
        "TTS_ENGINE": "piper",
        "TTS_PIPER_VOICE": FT_VOICE,
        "SEED_VOICE_CATALOG": "false",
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
        # Spare-device commands, room-mode QR codes and USB adoption name
        # THIS core (see advertised_core_url).
        "SATELLITE_ADOPTION_ADVERTISE_URL": advertised_core_url(),
        "CHAT_MODE_ENABLED": "false",
        "SEARXNG_URL": DEAD_URL,
        # The connectivity probe's product default is a public address
        # (1.1.1.1:443); as soon as a run flips the internet answer off
        # "never" the core would open real TCP connects to it. The discard
        # port keeps a throwaway's probe on loopback ("offline"); a card that
        # needs the online state passes --env CONNECTIVITY_PROBE_TARGET=...
        "CONNECTIVITY_PROBE_TARGET": "127.0.0.1:9",
        # Machine-wide container names stay off (the core would otherwise
        # stop the real `domovoi-searxng` at boot under "never"):
        # _plugin_guard.CORE_FIXED_CONTAINERS, --allow-fixed-containers.
        **_plugin_guard.CORE_FIXED_CONTAINER_DEFAULTS,
        # Untold, the core believes it serves on the live house's core port:
        # the player relay URLs it hands a room's MPD container and the chat
        # tool callback follow these. Name THIS throwaway core instead.
        "CORE_PORT": str(CORE_PORT),
        "LETTA_TOOL_CALLBACK_URL": f"http://host.docker.internal:{CORE_PORT}",
        # The core relays a phone's away chat to the web (domovoi/away/
        # bridge.web_url) and prints the setup link (setup_qr.web_port) from
        # these; untold, both mean the LIVE dashboard's loopback port.
        "WEB_HOST": "127.0.0.1",
        "WEB_PORT": str(WEB_PORT),
        "DOMOVOI_URL": CORE_URL,
        # The fixture feed server is on loopback, which the product's
        # outbound-URL gate refuses by design (domovoi/net_safety.py). The
        # product ships this allowlist EMPTY; a throwaway run names its own
        # feed server and nothing else. Never set this on a real install.
        "OUTBOUND_ALLOW_HOSTS": f"127.0.0.1:{FEED_PORT}",
        # Whole-house backup runs pg_dump inside the Postgres container
        # (domovoi/house_backup/pg.py); name this run's throwaway one.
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
    extra = overrides if overrides is not None else parse_env_overrides(getattr(args, "env", None))
    own.update(extra)
    _safety.check_env(own)
    # An INTERNET_ACCESS the shell happens to carry would pin the answer and
    # lock it against the admin API; only --env may pin it.
    env = _internet.without_internet_pin(os.environ)
    env.update(own)
    _safety.require_sandboxed(env, "the core")
    return env


def _mpd_cleanup() -> None:
    ids = sh(["docker", "ps", "-aq", "--filter", f"name={MPD_PREFIX}"], check=False).stdout.split()
    if ids:
        sh(["docker", "rm", "-f", *ids], check=False)
    vols = sh(["docker", "volume", "ls", "-q", "--filter", f"name={MPD_PREFIX}"], check=False).stdout.split()
    if vols:
        sh(["docker", "volume", "rm", "-f", *vols], check=False)
    if ids or vols:
        say(f"removed {len(ids)} MPD container(s), {len(vols)} volume(s) with prefix {MPD_PREFIX}")


def _request(method: str, url: str, body: bytes | None = None, headers: dict | None = None,
             timeout: float = 120.0, device: bool = True) -> tuple[int, str]:
    """The single choke point for every HTTP call ft makes against the web
    or the core. The household device token rides on all of them (device=False
    for the deliberately-unauthenticated probes)."""
    _safety.check_url(url, "an HTTP call")
    headers = dict(headers or {})
    headers.setdefault(REQUESTED_WITH_HEADER, REQUESTED_WITH_VALUE)
    if device:
        for k, v in _device_headers(url).items():
            headers.setdefault(k, v)
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _post_json(url: str, obj: dict, token: str | None = None, timeout: float = 120.0) -> tuple[int, str]:
    headers = {"content-type": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"
    return _request("POST", url, json.dumps(obj).encode("utf-8"), headers, timeout)


def _post_multipart_file(url: str, field: str, path: Path, token: str) -> tuple[int, str]:
    boundary = "----ftpy" + os.urandom(8).hex()
    data = path.read_bytes()
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{path.name}\"\r\n"
        f"Content-Type: application/zip\r\n\r\n").encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
    headers = {"content-type": f"multipart/form-data; boundary={boundary}",
               "authorization": f"Bearer {token}"}
    return _request("POST", url, body, headers, timeout=600.0)


def claim_admin(home: Path, password: str) -> str:
    """First-run admin claim through the WEB (the same flow a person uses):
    the core wrote its setup code into the run home on boot; exchanging it
    for a password mints a bearer session that BOTH processes accept."""
    code_path = home / ".domovoi" / "setup-code.txt"
    wait_for(lambda: code_path.exists(), 30, "setup-code.txt from the core")
    code = code_path.read_text(encoding="utf-8").strip()
    status, text = _post_json(f"{WEB_URL}/api/auth/setup", {"setup_code": code, "password": password})
    if status != 200:
        raise SystemExit(f"admin setup failed ({status}): {text[:300]}")
    token = json.loads(text).get("token")
    if not token:
        raise SystemExit(f"admin setup returned no token: {text[:300]}")
    return token


def _admin_headers(token: str) -> dict:
    return {"authorization": f"Bearer {token}"}


def read_internet(core_url: str, token: str, answer: str) -> dict:
    """``GET /v1/admin/internet``, refused unless it reports ``answer``
    (``unset``: whatever the core found)."""
    status, text = _request("GET", f"{core_url}{_internet.INTERNET_PATH}",
                            headers=_admin_headers(token), timeout=30.0)
    return _internet.check_internet_readback(status, text, answer)


def plan_internet(answer: str, pin: str | None, with_core: bool) -> dict:
    """The run's ``internet`` record before anything is sent: an
    ``--env INTERNET_ACCESS=...`` pin wins (fixed for the run); a run with no
    core carries ``answer`` in the web's environment (fixed too); a
    --with-core run sets it through the admin API after the admin claim."""
    if pin is not None:
        return _internet.internet_record(pin.strip().lower(), pinned=True,
                                         how="--env INTERNET_ACCESS (fixed for the run)")
    if not with_core:
        return _internet.internet_record(answer, pinned=answer != "unset",
                                         how="web environment (no core: fixed for the run)")
    return _internet.internet_record(answer, pinned=False, how="admin config API (pending the admin claim)")


def apply_internet(core_url: str, token: str, answer: str) -> dict:
    """Set the run's internet answer through the throwaway's own admin
    config API (never the process environment: the dashboard refuses to
    change an answer pinned there, and some cards toggle it), read it back,
    and return the current.json record. ``unset`` sends nothing."""
    body = _internet.internet_config_body(answer)
    if body is not None:
        status, text = _post_json(f"{core_url}{_internet.CONFIG_PATH}", body, token=token, timeout=60.0)
        _internet.check_config_response(status, text)
    doc = read_internet(core_url, token, answer)
    return _internet.internet_record(answer, pinned=bool(doc.get("answer_locked")),
                                     how="admin config API", read_back=doc.get("answer") or "")


def install_plugin(zip_path: Path, token: str) -> dict:
    """Stage -> confirm -> enable through the core's admin API, exactly as the
    dashboard's staged-upgrade flow does it."""
    status, text = _post_multipart_file(f"{CORE_URL}/v1/plugins/install", "file", zip_path, token)
    if status != 200:
        raise SystemExit(f"install stage failed for {zip_path.name} ({status}): {text[:500]}")
    staged = json.loads(text)
    staged_id = staged["staged_id"]
    slug = (staged.get("preview") or {}).get("slug") or (staged.get("preview") or {}).get("manifest", {}).get("slug")
    status, text = _post_json(f"{CORE_URL}/v1/plugins/install/{staged_id}/confirm", {}, token, timeout=900.0)
    if status != 200:
        raise SystemExit(f"install confirm failed for {zip_path.name} ({status}): {text[:500]}")
    confirmed = json.loads(text)
    slug = slug or confirmed.get("slug")
    # The confirm answers {installed, loaded, status: ok|load_error, ...}: a
    # plugin it loaded is already enabled, and enabling it again re-registers
    # it, which runs its startup hooks a second time. Enable only what the
    # confirm left unloaded.
    if slug and not confirmed.get("loaded"):
        status, text = _post_json(f"{CORE_URL}/v1/plugins/{slug}/enable", {}, token, timeout=300.0)
        if status != 200:
            say(f"WARNING: enable {slug} returned {status}: {text[:300]}")
    return {"zip": str(zip_path), "slug": slug, "staged_id": staged_id, "confirm": confirmed}


def guard_plugin_ports(zips: list[Path], home: Path, pins: dict[str, str], ollama_url: str,
                       alloc: "_plugin_guard.PortAllocator") -> dict[str, dict]:
    """Before any plugin is installed (its install confirm loads and starts
    it): move every plugin service-port setting into this lane's band by
    seeding <home>/.domovoi/plugins/<slug>.env, the file the core's config
    bridge reads when the plugin registers its settings. Refuses (SystemExit,
    naming plugin, setting and port) a plugin whose port can't be moved
    while something answers on it. ``pins`` is the environment the core will
    see (OS env shadows the .env file)."""
    plans: dict[str, dict] = {}
    for z in zips:
        found = _plugin_guard.scan_zip(z)
        p = _plugin_guard.plan(found, alloc, pins, DEAD_URL, ollama_url, LANE_NAME)
        env_file = home / ".domovoi" / "plugins" / f"{found.slug}.env"
        _plugin_guard.write_env_file(env_file, p.env_file_values)
        for name, (old, new) in p.moved.items():
            say(f"plugin guard: {found.slug}.{name} {old!r} -> {new!r}")
        if not found.ports():
            say(f"plugin guard: {found.slug} declares no service-port settings")
        plans[found.slug] = {"ports": dict(p.ports), "moved": {k: list(v) for k, v in p.moved.items()},
                             "containers": list(p.containers)}
    return plans


def plugin_containers(plans: dict[str, dict]) -> list[str]:
    """Every lane container name the guard gave a plugin (current.json
    ``plugin_containers``: what `down` removes)."""
    names: list[str] = []
    for plan_ in plans.values():
        for name in plan_.get("containers") or []:
            if name not in names:
                names.append(name)
    return names


def remove_plugin_containers(cur: dict | None) -> None:
    """`down`: remove the plugin containers this run recorded, each by its
    exact name, and only names that carry this run's lane suffix
    (_plugin_guard.containers_to_remove). Never matched by pattern."""
    if not cur:
        return
    lane = cur.get("lane") or LANE_NAME
    remove, refused = _plugin_guard.containers_to_remove(cur.get("plugin_containers") or [], lane)
    for name in refused:
        say(f"WARNING: not removing recorded container {name!r}: it lacks this lane's suffix "
            f"{_plugin_guard.lane_container_suffix(lane)!r}")
    for name in remove:
        r = sh(["docker", "inspect", "-f", "{{.Name}}", name], check=False)
        if r.returncode != 0:
            continue                                  # never started, or already gone
        if r.stdout.strip().lstrip("/") != name:
            say(f"WARNING: docker answered {r.stdout.strip()!r} for {name!r}; left alone")
            continue
        sh(["docker", "rm", "-f", name], check=False)
        say(f"removed plugin container {name}")


def backstop_plugin_ports(slug: str, token: str, planned: dict[str, int],
                          alloc: "_plugin_guard.PortAllocator") -> dict[str, int]:
    """After install: read the plugin's rows from /v1/admin/config and
    re-point (POST /v1/admin/config) any port setting the zip scan missed.
    One that can't be re-pointed while its port answers is refused: the
    plugin is disabled and ft.py exits non-zero."""
    headers = {"authorization": f"Bearer {token}"}
    status, text = _request("GET", f"{CORE_URL}/v1/admin/config", headers=headers)
    if status != 200:
        say(f"WARNING: plugin guard could not read /v1/admin/config ({status}); zip scan only")
        return {}
    rows = [r for r in (json.loads(text).get("plugin_fields") or []) if r.get("plugin") == slug]

    def repoint(name: str, port: int) -> bool:
        st, body = _post_json(f"{CORE_URL}/v1/admin/config",
                              {"plugin": slug, "changes": {name: port}}, token)
        ok = st == 200 and name in (json.loads(body).get("applied") or [])
        if not ok and st == 200 and name in (json.loads(body).get("restart_required") or []):
            ok = True
        say(f"plugin guard: {slug}.{name} re-pointed to {port} through /v1/admin/config"
            if ok else f"plugin guard: {slug}.{name} -> {port} rejected ({st}): {body[:200]}")
        return ok

    try:
        return _plugin_guard.check_rows(slug, rows, planned, PLUGIN_PORT_BAND, repoint, alloc)
    except _plugin_guard.PluginPortRefused:
        _post_json(f"{CORE_URL}/v1/plugins/{slug}/disable", {}, token, timeout=300.0)
        say(f"plugin guard: {slug} disabled")
        raise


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


# --- commands ---------------------------------------------------------------


def cmd_up(args) -> None:
    with_core = bool(getattr(args, "with_core", False))
    plugin_zips = [Path(p).resolve() for p in (getattr(args, "plugin", None) or [])]
    if plugin_zips and not with_core:
        raise SystemExit("--plugin needs --with-core (plugins are installed through the core)")
    for z in plugin_zips:
        if not z.is_file():
            raise SystemExit(f"plugin zip not found: {z}")
    _safety.check_url(args.ollama_url, "--ollama-url")
    if load_current():
        raise SystemExit(f"a run is already recorded in {CURRENT} - run `ft.py down` (or `reset`) first")
    # The checkout's domovoi/.env is the core's AND the web's settings file:
    # refuse to boot over one (keys named, values never read).
    repo_env = _env_guard.check_env_at_up(REPO, bool(getattr(args, "allow_existing_env", False)), TOOL, RUNS)
    if repo_env["existed_at_up"]:
        say(f"WARNING: --allow-existing-env: booting over {repo_env['path']} "
            f"(keys: {', '.join(repo_env['keys_at_up']) or 'none'}); this run's saves land in it")
    if not docker_ready():
        raise SystemExit("docker daemon is not reachable - start Docker first")
    if not MIGRATIONS.is_dir():
        raise SystemExit(f"repo migrations dir missing: {MIGRATIONS} (set DOMOVOI_REPO?)")
    if with_core:
        ensure_ft_voice()
    env_overrides = parse_env_overrides(getattr(args, "env", None))
    internet = getattr(args, "internet", None) or _internet.INTERNET_DEFAULT
    if internet not in _internet.INTERNET_CHOICES:
        raise SystemExit(f"--internet accepts {', '.join(_internet.INTERNET_CHOICES)} (got {internet!r})")
    internet_pin = _internet.pinned_internet(env_overrides)
    skip_fixtures = set(getattr(args, "skip_fixture", None) or [])
    bad = skip_fixtures - set(FIXTURE_KINDS)
    if bad:
        raise SystemExit(f"--skip-fixture accepts {', '.join(FIXTURE_KINDS)} (got {', '.join(sorted(bad))})")
    bind = getattr(args, "bind", None) or CORE_BIND_DEFAULT
    if bind != CORE_BIND_DEFAULT and not with_core:
        raise SystemExit("--bind only applies to the core (add --with-core)")
    # Machine-wide container names (a plugin's fixed ones, a core feature's),
    # before anything starts: refused unless --allow-fixed-containers.
    allow_fixed = bool(getattr(args, "allow_fixed_containers", False))
    if with_core:
        for note in (_plugin_guard.check_plugin_fixed_containers(plugin_zips, allow_fixed)
                     + _plugin_guard.check_core_fixed_containers(
                         _plugin_guard.fixed_container_env(
                             os.environ, env_overrides, own={"DOMOVOI_PG_CONTAINER": PG_CONTAINER}),
                         allow_fixed, TOOL)):
            say(note)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = RUNS / stamp
    home = run_dir / "home"
    for sub in (".domovoi/audiobooks", ".domovoi/podcasts", ".domovoi/plugins", ".domovoi/logs",
                ".domovoi/cover_art", ".domovoi/sounds", ".domovoi/wake_models", ".domovoi/wake_clips",
                "Music", "Documents", "Pictures"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    logs = run_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    # Plugin service ports, before anything starts: a refusal leaves nothing behind.
    port_alloc = _plugin_guard.PortAllocator(PLUGIN_PORT_BAND)
    plugin_guard: dict[str, dict] = {}
    if plugin_zips:
        pins = {k.upper(): v for k, v in os.environ.items()}
        pins.update(env_overrides)
        try:
            plugin_guard = guard_plugin_ports(plugin_zips, home, pins, args.ollama_url, port_alloc)
        except SystemExit:
            shutil.rmtree(run_dir, ignore_errors=True)
            raise
    say(f"run dir {run_dir} (lane {LANE_NAME})" + ("  (--with-core)" if with_core else "")
        + (f"  bind {bind}" if bind != CORE_BIND_DEFAULT else "")
        + (f"  env overrides {sorted(env_overrides)}" if env_overrides else "")
        + (f"  skipping fixtures {sorted(skip_fixtures)}" if skip_fixtures else ""))

    # 1. Throwaway Postgres.
    if container_state():
        say("removing leftover container")
        sh(["docker", "rm", "-f", PG_CONTAINER], check=False)
    if with_core:
        _mpd_cleanup()
    say(f"starting {PG_IMAGE} as {PG_CONTAINER} on 127.0.0.1:{PG_PORT} (tmpfs, --rm)")
    # Capped: the throwaway shares the PC (and Docker's WSL VM) with a live
    # house, and the tmpfs data dir counts against --memory.
    sh(["docker", "run", "-d", "--rm", "--name", PG_CONTAINER, "--cpus", "1",
        "--memory", "1g", "--memory-swap", "1g",
        "-e", f"POSTGRES_DB={PG_DB}", "-e", f"POSTGRES_USER={PG_USER}", "-e", f"POSTGRES_PASSWORD={PG_PASS}",
        "-p", f"127.0.0.1:{PG_PORT}:5432", "--tmpfs", "/var/lib/postgresql/data", PG_IMAGE])

    # 2. Schema + seed (+ the `<db>_test` sibling the plugin runtime insists on).
    info = asyncio.run(migrate_and_seed(with_test_db=with_core))
    say(f"applied {info['migrations']} migrations -> {info['tables']} tables; seeded person id {info['person_id']}")

    # 3. Fixtures.
    from build_fixtures import build_all  # fixtures/ is on sys.path

    manifest = build_all(run_dir, FEED_PORT, skip=skip_fixtures)
    if getattr(args, "usb_gadget", False):
        # A folder that scans as a USB adoption volume. Only the WEB scans
        # (satellite_adoption.py); the same env reaches the core too,
        # harmlessly. An explicit --env SATELLITE_ADOPTION_SCAN_DIRS wins.
        from build_fixtures import build_usb_gadget

        manifest["usb_gadget"] = build_usb_gadget(run_dir / "usb-gadget")
        env_overrides.setdefault("SATELLITE_ADOPTION_SCAN_DIRS", manifest["usb_gadget"]["dir"])
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        say(f"usb gadget fixture at {manifest['usb_gadget']['dir']} (nonce {manifest['usb_gadget']['nonce']})")
    say(f"fixtures: {manifest['audiobooks']['count']} audiobooks, "
        f"{len(manifest['podcast']['episodes'])} podcast episodes, {len(manifest['news'])} news feeds, "
        f"{len(manifest.get('pictures') or [])} pictures, {len(manifest.get('videos') or [])} videos, "
        f"{len(manifest.get('documents') or [])} documents")

    # 4. Local feed server (podcast + news RSS, enclosures, article pages).
    feed_pid = start_detached(
        [sys.executable, "-m", "http.server", str(FEED_PORT), "--bind", "127.0.0.1"],
        cwd=run_dir / "feeds", env=os.environ.copy(), log_path=logs / "feed.out.log")
    wait_for(lambda: http_ok(f"{FEED_URL}/podcast/feed.xml")[0], 20, "feed server")
    say(f"feed server pid {feed_pid} at {FEED_URL}")

    # 4b. --with-core: a real core on the same database, booted BEFORE the
    # web so the dashboard's first /api/health already sees it.
    core_pid = None
    chat_callback = _chat_callback.new_secret() if with_core else None
    if with_core:
        cenv = core_env(home, args, env_overrides)
        cenv[_chat_callback.ENV_KEY] = chat_callback
        sounds_dir = home / ".domovoi" / "sounds"
        sounds_key = _sounds_cache.cache_key(REPO, FT_VOICE_FILES, cenv)
        seeded = _sounds_cache.seed(sounds_dir, sounds_key)
        say(f"sound clips: {seeded} seeded from {_sounds_cache.cache_dir(sounds_key)}" if seeded
            else f"sound clips: no cache yet ({_sounds_cache.cache_dir(sounds_key)}); the first boot "
                 "renders them (several minutes)")
        if _internet.seed_env_file(Path(repo_env["path"]), internet, internet_pin,
                                   bool(repo_env["existed_at_up"])):
            say(f"internet answer {internet} written to {repo_env['path']} before boot "
                "(set again and read back through the admin API after the claim)")
        core_pid = start_detached([sys.executable, "-c", core_boot(bind)], cwd=REPO,
                                  env=cenv, log_path=logs / "core.out.log")
        # The secret goes to the relay through its environment only; it is
        # never written to disk (current.json records the relay's URL).
        chat_relay_pid = start_detached(_chat_callback.relay_cmd(CHAT_RELAY_PORT, CORE_URL), cwd=HERE,
                                        env={**os.environ, _chat_callback.ENV_KEY: chat_callback},
                                        log_path=logs / "chat-relay.log")
        chat_callback = None
        say(f"core pid {core_pid} (bind {bind}); loading whisper {args.whisper_model} - waiting for {CORE_URL}/v1/health")

        def core_healthy() -> bool:
            ok, body = http_ok(f"{CORE_URL}/v1/health", timeout=5.0)
            return ok and '"status":"ok"' in body.replace(" ", "")

        try:
            wait_for(core_healthy, CORE_HEALTH_TIMEOUT, "core health", interval=3.0,
                     progress=core_boot_progress(sounds_dir, logs / "core.out.log"))
        except SystemExit:
            tail = (logs / "core.out.log").read_text(encoding="utf-8", errors="replace")[-4000:]
            stop_lane_processes([core_pid, feed_pid])
            _mpd_cleanup()
            sh(["docker", "rm", "-f", PG_CONTAINER], check=False)
            raise SystemExit(f"core never became healthy. Last log:\n{tail}")
        if _sounds_cache.save(sounds_dir, sounds_key):
            say(f"sound clips cached in {_sounds_cache.cache_dir(sounds_key)} for the next run")

    # 5. The web backend, fully sandboxed via env.
    dom = home / ".domovoi"
    web_own = {
        "DATABASE_URL": SQLA_URL,
        "TEST_DATABASE_URL": "",
        "WEB_HOST": "127.0.0.1",
        "WEB_PORT": str(WEB_PORT),
        "USE_STUBS": "false" if with_core else "true",
        "USERPROFILE": str(home),
        "HOME": str(home),
        "DOMOVOI_HOME": str(dom),
        "DOMOVOI_URL": CORE_URL if with_core else DEAD_URL,
        # Untold, the web's plugin manifest and player links assume the
        # live core's port (plugin_host.browser_core_port).
        "CORE_PORT": str(CORE_PORT),
        "LETTA_TOOL_CALLBACK_URL": f"http://host.docker.internal:{CORE_PORT}",
        # The web talks to Ollama too (model lists, chat); same URL as the
        # core: a dead port unless --ollama-url names a throwaway one. The
        # web reads the model names too (chat, memory use's keep_alive), so
        # it gets the core's: a real install shares one config between them.
        "OLLAMA_URL": args.ollama_url,
        "OLLAMA_MODEL": args.ollama_model,
        "OLLAMA_TOOL_MODEL": args.ollama_tool_model,
        "PODCASTS_DIR": str(dom / "podcasts"),
        "AUDIOBOOKS_DIR": str(dom / "audiobooks"),
        "MUSIC_DIR": str(home / "Music"),
        "DOCUMENTS_DIR": str(home / "Documents"),
        # Pictures is the third core Files library (core:pictures); the
        # Videos page walks every library for video files, so the video
        # fixtures live under Pictures/ and Documents/.
        "PICTURES_DIR": str(home / "Pictures"),
        "COVER_ART_DIR": str(dom / "cover_art"),
        "IMAGE_THUMBS_DIR": str(dom / "image_thumbs"),
        "VIDEO_POSTERS_DIR": str(dom / "video_posters"),
        "SOUNDS_DIR": str(dom / "sounds"),
        "VOICE_MODELS_DIR": str(dom / "piper_voices"),
        "WAKE_MODELS_DIR": str(dom / "wake_models"),
        "WAKE_CLIPS_DIR": str(dom / "wake_clips"),
        # Same one endpoint as the core (see core_env).
        "OUTBOUND_ALLOW_HOSTS": f"127.0.0.1:{FEED_PORT}",
        # Whole-house backup runs pg_dump inside the Postgres container
        # (domovoi/house_backup/pg.py); name this run's throwaway one.
        "DOMOVOI_PG_CONTAINER": PG_CONTAINER,
        # The web builds the spare-device install command, the room-mode QR
        # code and the USB adoption config from this: the throwaway's own
        # core port.
        "SATELLITE_ADOPTION_ADVERTISE_URL": advertised_core_url(),
        "LOG_LEVEL": "INFO",
        "PYTHONUNBUFFERED": "1",
    }
    if not with_core and internet_pin is None and internet != "unset":
        # No core, so no admin API to set it through: the web's own
        # environment carries the answer, fixed for the run.
        web_own[_internet.INTERNET_ENV_KEY] = internet
    web_own.update(env_overrides)
    _safety.check_env(web_own)
    env = _internet.without_internet_pin(os.environ)
    env.update(web_own)
    _safety.require_sandboxed(env, "the web")
    web_pid = start_detached([sys.executable, "-m", "web.backend.main"], cwd=REPO, env=env,
                             log_path=logs / "web.out.log")
    say(f"web pid {web_pid}, waiting for {WEB_URL}/ to answer")
    try:
        # Readiness = the static shell answers. /api/health also pings the
        # (possibly dead) core and can exceed a short timeout, so it is
        # reported by `status`, not used as the readiness gate.
        wait_for(lambda: http_ok(f"{WEB_URL}/", timeout=5.0)[0], 90, "web index")
    except SystemExit:
        tail = (logs / "web.out.log").read_text(encoding="utf-8", errors="replace")[-3000:]
        stop_lane_processes([web_pid, feed_pid, core_pid])
        if with_core:
            _mpd_cleanup()
        sh(["docker", "rm", "-f", PG_CONTAINER], check=False)
        raise SystemExit(f"web backend never became healthy. Last log:\n{tail}")

    # 5b. The household device token. BOTH processes mirror it to the run
    # home at boot, so on a stub run (no core, no admin claim) the value the
    # web wrote is the live one and can be read now. On a --with-core run it
    # is re-read AFTER claim_admin below, which ROTATES it.
    try:
        dev_token = read_device_token(home, timeout=30.0)
        set_device_token(dev_token)
        say(f"device token read from {home / '.domovoi' / DEVICE_TOKEN_FILE} (header {DEVICE_TOKEN_HEADER})")
    except SystemExit:
        dev_token = None
        set_device_token(None)
        say(f"WARNING: no {DEVICE_TOKEN_FILE} in the run home - device-tier calls "
            "will rely on the pre-setup grace only")

    state = {
        "stamp": stamp,
        "lane": LANE_NAME,
        "run_dir": str(run_dir),
        "home": str(home),
        "device_token": dev_token,
        "device_token_header": DEVICE_TOKEN_HEADER,
        "container": PG_CONTAINER,
        "db_url": SQLA_URL,
        "web_pid": web_pid,
        "web_url": WEB_URL,
        "feed_pid": feed_pid,
        "feed_url": FEED_URL,
        "person_id": info["person_id"],
        "started_at": datetime.now().isoformat(timespec="seconds"),
        # The processes really listening on the lane's ports (under a venv on
        # Windows these are the launchers' children, not web_pid/core_pid).
        "listen_pids": {str(port): sorted(owners)
                        for port, owners in listening_pids(LANE_PROCESS_PORTS).items()},
        "env_overrides": env_overrides,
        # The checkout's domovoi/.env as `up` found it (`down` compares).
        "repo_env": repo_env,
        # The internet answer: `ft.py internet on|off|status` (--with-core runs).
        "internet": plan_internet(internet, internet_pin, with_core),
        # What enrolment commands / QR codes / USB adoption tell a device to dial.
        "advertised_core_url": env.get("SATELLITE_ADOPTION_ADVERTISE_URL"),
        "skipped_fixtures": sorted(skip_fixtures),
        "fixtures": {k: manifest.get(k) for k in ("pictures", "videos", "documents")},
        # Lane-suffixed container names the plugin guard gave plugins; `down`
        # removes exactly these.
        "plugin_containers": plugin_containers(plugin_guard),
    }
    if with_core:
        state.update({"core_pid": core_pid, "core_url": CORE_URL, "core_bind": bind,
                      "core_ws_url": f"ws://127.0.0.1:{CORE_PORT}", "mpd_prefix": MPD_PREFIX,
                      # POST /v1/admin/chat-tool goes through the loopback
                      # relay that holds the per-boot secret (`ft.py chat-tool`).
                      "chat_tool_url": _chat_callback.relay_url(CHAT_RELAY_PORT),
                      "chat_relay_pid": chat_relay_pid})
        if bind != CORE_BIND_DEFAULT:
            # What a Docker-network client should dial.
            state["core_url_from_docker"] = f"http://host.docker.internal:{CORE_PORT}"
    RUNS.mkdir(parents=True, exist_ok=True)
    CURRENT.write_text(json.dumps(state, indent=2), encoding="utf-8")

    # 6. --with-core: claim admin (the dashboard's own first-run flow) and
    # install the requested plugin zips through the core's staged flow.
    if with_core:
        # The password is never written anywhere: only the bearer it mints is
        # kept. To sign in to the throwaway dashboard by hand, set
        # FT_ADMIN_PASSWORD before `up`; otherwise it is random and forgotten.
        password = os.environ.get("FT_ADMIN_PASSWORD") or secrets.token_urlsafe(18)
        token = claim_admin(home, password)
        del password
        state["admin_token"] = token
        say(f"admin claimed via /api/auth/setup (bearer in {CURRENT}; "
            "the password is not stored - set FT_ADMIN_PASSWORD before `up` to sign in by hand)")
        # /api/auth/setup rotates the household token and rewrites the
        # mirror. Whatever was read at boot is dead; re-read it now.
        dev_token = read_device_token(home, timeout=30.0)
        set_device_token(dev_token)
        state["device_token"] = dev_token
        CURRENT.write_text(json.dumps(state, indent=2), encoding="utf-8")
        say("device token re-read after the admin claim (rotated by setup)")
        # The internet answer, BEFORE any plugin is installed (a plugin may
        # reach out the moment it is enabled). A failure leaves the run
        # recorded, so `ft.py down` still cleans up.
        if internet_pin is None:
            state["internet"] = apply_internet(CORE_URL, token, internet)
        else:
            doc = read_internet(CORE_URL, token, "unset")
            state["internet"]["answer"] = doc.get("answer") or ""
        CURRENT.write_text(json.dumps(state, indent=2), encoding="utf-8")
        say(f"internet answer: {state['internet']['answer'] or 'unset'} "
            f"(asked for {state['internet']['requested']}; {state['internet']['how']}; read back from "
            f"{_internet.INTERNET_PATH})")
        installed = []
        state["plugin_ports"] = plugin_guard
        for z in plugin_zips:
            say(f"installing plugin {z.name} ...")
            rec = install_plugin(z, token)
            installed.append(rec)
            say(f"  {rec['slug']}: {rec['confirm'].get('status')}  (staged {rec['staged_id']})")
            if rec["slug"]:
                guard = plugin_guard.setdefault(rec["slug"], {"ports": {}, "moved": {}})
                try:
                    guard["ports"].update(
                        backstop_plugin_ports(rec["slug"], token, guard["ports"], port_alloc))
                finally:
                    state["plugins"] = installed
                    CURRENT.write_text(json.dumps(state, indent=2), encoding="utf-8")
        state["plugins"] = installed
        CURRENT.write_text(json.dumps(state, indent=2), encoding="utf-8")
        if installed:
            # Registration proof: handler on the core, page in the web manifest.
            _, hs = _request("GET", f"{CORE_URL}/v1/handlers")
            origins = sorted({h.get("origin") for h in json.loads(hs) if h.get("origin") != "core"})
            _, ms = _request("GET", f"{WEB_URL}/api/plugins/manifest")
            manifest = json.loads(ms)
            pages = manifest.get("pages") or manifest.get("plugins") or manifest
            say(f"plugin handlers registered on the core: {origins or 'none'}")
            say(f"web manifest: {json.dumps(pages)[:300]}")
    say(f"UP  dashboard {WEB_URL}/  (calendar {WEB_URL}/#calendar, news {WEB_URL}/#news, "
        f"podcasts {WEB_URL}/#podcasts, audiobooks {WEB_URL}/#audiobooks, files {WEB_URL}/#files, "
        f"videos {WEB_URL}/#videos)"
        + (f"  core {CORE_URL}" if with_core else "")
        + (f"  (from Docker: http://host.docker.internal:{CORE_PORT})" if with_core and bind != CORE_BIND_DEFAULT else ""))
    say(f"devices are told to dial {env.get('SATELLITE_ADOPTION_ADVERTISE_URL')} "
        "(SATELLITE_ADOPTION_ADVERTISE_URL: spare-device commands, room QR codes, USB adoption) "
        "- this run's core")


def cmd_down(args) -> None:
    cur = load_current()
    if cur:
        say(f"stopping web pid {cur.get('web_pid')} and feed pid {cur.get('feed_pid')}"
            + (f" and core pid {cur.get('core_pid')}" if cur.get("core_pid") else ""))
    # Recorded pids first, then whatever still listens on this lane's ports
    # (the venv launcher's real child, an orphan from a crashed `up`).
    held = stop_lane_processes([cur.get("web_pid"), cur.get("feed_pid"), cur.get("core_pid"),
                                cur.get("chat_relay_pid")]
                               if cur else [])
    if held:
        say(f"WARNING: lane port(s) {held} are still held; stop those processes by hand")
    _mpd_cleanup()
    remove_plugin_containers(cur)
    if container_state():
        say(f"removing container {PG_CONTAINER} (tmpfs data dies with it)")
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
            say(f"WARNING: could not fully delete {run_dir} (file still locked?)")
        CURRENT.unlink(missing_ok=True)
        say(f"run {cur['stamp']} removed; logs kept at {LAST_LOGS}")
    else:
        say("no recorded run; container/pids checked anyway")


def cmd_status(_args) -> None:
    cur = load_current()
    st = container_state()
    print(f"lane {LANE_NAME}; container {PG_CONTAINER}: {st or 'absent'}")
    if not cur:
        print(f"no recorded run ({CURRENT} missing)")
        return
    web_alive = pid_alive(cur["web_pid"])
    feed_alive = pid_alive(cur["feed_pid"])
    ok, body = http_ok(f"{cur['web_url']}/api/health", timeout=15.0)
    print(f"run {cur['stamp']} started {cur['started_at']}")
    print(f"web  pid {cur['web_pid']}: {'alive' if web_alive else 'DEAD'}; health {'ok' if ok else 'FAIL'} {body.strip()[:200]}")
    print(f"feed pid {cur['feed_pid']}: {'alive' if feed_alive else 'DEAD'} at {cur['feed_url']}")
    if cur.get("core_pid"):
        cok, cbody = http_ok(f"{cur['core_url']}/v1/health", timeout=5.0)
        print(f"core pid {cur['core_pid']}: {'alive' if pid_alive(cur['core_pid']) else 'DEAD'}; "
              f"health {'ok' if cok else 'FAIL'} {cbody.strip()[:120]}")
        print(f"plugins {[p.get('slug') for p in cur.get('plugins', [])]}; admin token in current.json")
        print(f"core bind {cur.get('core_bind', CORE_BIND_DEFAULT)}"
              + (f"; from Docker {cur['core_url_from_docker']}" if cur.get("core_url_from_docker") else ""))
    tok = cur.get("device_token")
    print(f"device token: {'present' if tok else 'NONE (pre-setup grace only)'} "
          f"(header {cur.get('device_token_header', DEVICE_TOKEN_HEADER)}; every ft HTTP call sends it)")
    if cur.get("advertised_core_url"):
        print(f"devices are told to dial {cur['advertised_core_url']} (SATELLITE_ADOPTION_ADVERTISE_URL)")
    net = cur.get("internet")
    if net:
        print(f"internet answer {net.get('answer') or 'unset'} ({net.get('how')}"
              + ("; pinned" if net.get("pinned") else "; `ft.py internet on|off` changes it") + ")")
    if cur.get("env_overrides"):
        print(f"env overrides {cur['env_overrides']}")
    if cur.get("skipped_fixtures"):
        print(f"skipped fixtures {cur['skipped_fixtures']}")
    print(f"home {cur['home']}")
    print(f"dashboard {cur['web_url']}/")


def cmd_internet(args) -> None:
    """`ft.py internet on|off|status`: the current run's internet answer,
    changed through the throwaway's own admin config API and read back."""
    cur = load_current()
    if not cur:
        raise SystemExit(f"no recorded run ({CURRENT} missing) - `ft.py up --with-core` first")
    token, core_url = cur.get("admin_token"), cur.get("core_url")
    net = cur.get("internet") or {}
    if args.action == "status":
        if not (token and core_url):
            print(f"internet answer {net.get('answer') or 'unset'} ({net.get('how', 'not recorded')})")
            return
        doc = read_internet(core_url, token, "unset")
        conn = doc.get("connectivity") or {}
        print(f"internet answer {doc.get('answer') or 'unset'}"
              + (f" (locked: {doc.get('answer_source')})" if doc.get("answer_locked") else "")
              + f"; connectivity {conn.get('reason')}; recorded {net.get('answer') or 'unset'}")
        return
    if not (token and core_url):
        raise SystemExit("this run has no core and no admin bearer: its internet answer is fixed for the "
                         "run (`ft.py up --with-core` to change it live)")
    if net.get("pinned"):
        raise SystemExit(f"this run's internet answer is pinned ({net.get('how')}); the core refuses to change it")
    answer = _internet.internet_switch(args.action)
    cur["internet"] = apply_internet(core_url, token, answer)
    CURRENT.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    say(f"internet answer now {cur['internet']['answer']} (read back from {_internet.INTERNET_PATH})")


def cmd_chat_tool(args) -> None:
    """`ft.py chat-tool '{"tool": ..., "args": {...}}'`: what the chat
    agent's proxy tool does, POST /v1/admin/chat-tool with this boot's
    X-Chat-Callback secret. Prints the status and the reply."""
    cur = load_current()
    if not cur or not cur.get("core_url"):
        raise SystemExit(f"no --with-core run recorded ({CURRENT}) - `ft.py up --with-core` first")
    body = _chat_callback.parse_body(args.body)
    status, text = _chat_callback.post_via_relay(cur.get("chat_tool_url"), body, timeout=args.timeout)
    print(f"{status} {text}")
    if status != 200:
        raise SystemExit(1)


def cmd_reset(args) -> None:
    cmd_down(args)
    cmd_up(args)


#: What the core puts before each line of the listener's stderr
#: (domovoi/friend_houses/service.py).
LISTENER_LOG_MARK = "Friend Houses listener: "


def cmd_logs(args) -> None:
    cur = load_current()
    # The Friend Houses listener's container keeps no Docker logs
    # (--log-driver none): the core logs what it says.
    name = "web.out.log" if args.source == "web" else "core.out.log"
    path = (Path(cur["run_dir"]) / "logs" / name) if cur else (LAST_LOGS / name)
    if not path.exists():
        raise SystemExit(f"no log at {path}")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if args.source == "listener":
        lines = [line for line in lines if LISTENER_LOG_MARK in line]
    print("\n".join(lines[-args.tail:]))


def cmd_sql(args) -> None:
    asyncio.run(run_sql(args.query))


# --- seed recipes (SQL on the throwaway DB) ---------------------------------
#
# Each recipe is deterministic (fixed ids, fixed texts, timestamps relative
# to now()) and idempotent: it looks for its own marker row first and does
# nothing when it is already there, so `seed all` twice never duplicates.
# They write straight to the run's Postgres over asyncpg - nothing goes
# through the web or the core, so they work on the stub run AND on
# --with-core (apply `offline-room` AFTER the core is up: the core warms an
# MPD container for every mpd_rooms row it finds at boot).


def _zero_embedding(dim: int = SEED_EMBED_DIM) -> bytes:
    """A serialized float32 vector the identifier can load; all zeros so it
    never matches a real speaker. Only the row's existence matters here."""
    return struct.pack(f"<{dim}f", *([0.0] * dim))


def seed_room_token(room: str) -> str:
    """The RAW pairing token the seeded satellite was 'paired' with (64 hex,
    the shape a Pi stores). `ft.py room --room <room> --token seeded`
    connects as that satellite, which flips it online."""
    return hashlib.sha256(f"ft-seed:{room}".encode()).hexdigest()


async def _person_id(conn, args) -> int:
    pid = getattr(args, "person_id", None)
    if pid:
        return int(pid)
    cur = load_current() or {}
    if cur.get("person_id"):
        return int(cur["person_id"])
    pid = await conn.fetchval("SELECT id FROM people WHERE name = $1 ORDER BY id LIMIT 1", SEED_PERSON)
    if not pid:
        raise SystemExit("no seeded person found; pass --person-id")
    return int(pid)


async def seed_person(conn, args) -> dict:
    """Two sessions + five conversation_log turns for the seeded person in
    --room (People > Sessions/Conversations; the room drawer's tabs)."""
    pid = await _person_id(conn, args)
    room = args.room
    if await conn.fetchval("SELECT 1 FROM sessions WHERE id = $1::uuid", SEED_SESSION_A):
        return {"recipe": "person", "skipped": "sessions already seeded", "person_id": pid, "room": room}
    await conn.execute(
        "INSERT INTO sessions (id, room_id, started_at, last_activity, context) VALUES "
        "($1::uuid, $3, now() - interval '2 hours', now() - interval '110 minutes', $4::jsonb), "
        "($2::uuid, $3, now() - interval '30 minutes', now() - interval '25 minutes', $4::jsonb)",
        SEED_SESSION_A, SEED_SESSION_B, room, json.dumps({"seeded_by": "ft.py seed person"}))
    turns = [
        # (session, minutes ago, user, assistant, handler, path, trigger, latency)
        (SEED_SESSION_A, 120, "what time is it", "It is two o'clock.", "time", "fast", "wake_word", 420),
        (SEED_SESSION_A, 119, "set a timer for five minutes", "Timer set for five minutes.", "timer", "fast", "followup", 380),
        (SEED_SESSION_A, 118, "who am i", f"You are {SEED_PERSON}.", "identity", "fast", "wake_word", 510),
        (SEED_SESSION_B, 30, "play some jazz", "Playing jazz in the kitchen.", "music", "tool", "wake_word", 1840),
        (SEED_SESSION_B, 29, "stop", "Stopped.", "music", "fast", "barge_in", 260),
    ]
    for sid, mins, user, assistant, handler, path, trigger, latency in turns:
        await conn.execute(
            "INSERT INTO conversation_log (session_id, room_id, person_id, user_text, assistant_text, "
            "matched_handler, matched_path, presence_tier, online, latency_ms, at, utterance_trigger) VALUES "
            "($1::uuid, $2, $3, $4, $5, $6, $7, 'high', true, $8, now() - ($9 || ' minutes')::interval, $10)",
            sid, room, pid, user, assistant, handler, path, latency, str(mins), trigger)
    return {"recipe": "person", "person_id": pid, "room": room, "sessions": 2, "conversation_log": len(turns),
            "session_ids": [SEED_SESSION_A, SEED_SESSION_B]}


async def seed_voice_profile(conn, args) -> dict:
    """One voice_profiles row for the seeded person (People > Profile)."""
    pid = await _person_id(conn, args)
    existing = await conn.fetchval(
        "SELECT id FROM voice_profiles WHERE person_id = $1 AND model = $2 AND room_id = $3",
        pid, SEED_MODEL, args.room)
    if existing:
        return {"recipe": "voice-profile", "skipped": f"profile {existing} already seeded", "person_id": pid}
    prof_id = await conn.fetchval(
        "INSERT INTO voice_profiles (person_id, embedding, model, room_id, sample_seconds) "
        "VALUES ($1, $2, $3, $4, 4.5) RETURNING id", pid, _zero_embedding(), SEED_MODEL, args.room)
    return {"recipe": "voice-profile", "person_id": pid, "profile_id": prof_id, "model": SEED_MODEL}


async def seed_denylist(conn, _args) -> dict:
    """One voice_denylist row (People > denylist view)."""
    existing = await conn.fetchval("SELECT id FROM voice_denylist WHERE notes = $1", SEED_TAG)
    if existing:
        return {"recipe": "denylist", "skipped": f"entry {existing} already seeded"}
    entry_id = await conn.fetchval(
        "INSERT INTO voice_denylist (embedding, model, notes) VALUES ($1, $2, $3) RETURNING id",
        _zero_embedding(), SEED_MODEL, SEED_TAG)
    return {"recipe": "denylist", "entry_id": entry_id, "notes": SEED_TAG}


async def seed_offline_room(conn, args) -> dict:
    """A paired-but-offline satellite: rooms + mpd_rooms + satellite_pairings
    + satellites rows for --room (one satellite, its id the room id, as
    migration V073 keys an existing device), plus one voice note and two
    media_plays so the drawer's Notes / Recently-played tabs are non-empty.
    Offline because nothing holds its WS open; `ft.py room --room <room>
    --token seeded` brings it online (the token itself is never printed)."""
    room = args.room
    if await conn.fetchval("SELECT 1 FROM mpd_rooms WHERE room_id = $1", room):
        return {"recipe": "offline-room", "skipped": f"room {room!r} already in mpd_rooms", "room": room,
                "pairing_token": f"seeded (not printed): ft.py room --room {room} --token seeded"}
    raw_token = seed_room_token(room)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    container = f"{MPD_PREFIX}{room}"
    # mpd_rooms.control_port / http_port are UNIQUE: a second seeded room on
    # the same run steps DOWN the band until a free pair is found, staying
    # below the core's MAX+1 allocation.
    ctrl, http = args.ctrl_port, args.http_port
    for _ in range(20):
        taken = await conn.fetchval("SELECT room_id FROM mpd_rooms WHERE control_port = $1 OR http_port = $2", ctrl, http)
        if not taken:
            break
        ctrl, http = ctrl - 1, http - 1
    else:
        raise SystemExit(f"no free mpd port pair below {args.ctrl_port}/{args.http_port}")
    if (ctrl, http) != (args.ctrl_port, args.http_port):
        say(f"offline-room: ports {args.ctrl_port}/{args.http_port} taken by another seeded room; using {ctrl}/{http}")
    # The room always has a display name (--label, "Kitchen" by default), even
    # when a nameless row for it already exists: the dashboard shows the name,
    # and a check that a page names rooms by it (HOME-01) needs one to see.
    await conn.execute(
        "INSERT INTO rooms (room_id, name) VALUES ($1, $2) "
        "ON CONFLICT (room_id) DO UPDATE SET name = EXCLUDED.name "
        "WHERE rooms.name IS NULL OR rooms.name = ''",
        room, args.label)
    await conn.execute(
        "INSERT INTO mpd_rooms (room_id, control_port, http_port, container_name, created_at, last_connected_at) "
        "VALUES ($1, $2, $3, $4, now() - interval '3 days', now() - interval '1 day')",
        room, ctrl, http, container)
    await conn.execute(
        "INSERT INTO satellite_pairings (satellite_id, token_hash, paired_at, last_seen_at) "
        "VALUES ($1, $2, now() - interval '3 days', now() - interval '1 day') ON CONFLICT (satellite_id) DO NOTHING",
        room, token_hash)
    await conn.execute(
        "INSERT INTO satellites (satellite_id, room_id, sat_type, hardware, board, mac, adopted_via, adopted_at) "
        "VALUES ($1, $1, $2, 'Raspberry Pi Zero 2 W Rev 1.0', 'raspberry_pi_zero_2_w', $3, 'manual', "
        "now() - interval '3 days') ON CONFLICT (satellite_id) DO NOTHING",
        room, args.sat_type, args.mac)
    await conn.execute(
        "INSERT INTO voice_notes (room_id, text, created_at) VALUES ($1, $2, now() - interval '1 day')",
        room, f"Buy oat milk ({SEED_TAG})")
    await conn.execute(
        "INSERT INTO media_plays (room_id, source, title, artist, duration_sec, started_at) "
        "VALUES ($1, 'library', 'Seeded Library Song', 'Seeded Artist', 180, now() - interval '1 day')", room)
    await conn.execute(
        "INSERT INTO media_plays (room_id, source, title, channel, video_id, url, duration_sec, started_at) "
        "VALUES ($1, 'ft-external', 'Seeded External Clip', 'Seeded Channel', 'ft-seeded-clip', "
        "'https://example.invalid/clip/ft-seeded-clip', 240, now() - interval '23 hours')", room)
    return {"recipe": "offline-room", "room": room, "control_port": ctrl, "http_port": http,
            "container_name": container, "sat_type": args.sat_type, "room_name": args.label, "mac": args.mac,
            "pairing_token": f"seeded (not printed): ft.py room --room {room} --token seeded", "voice_notes": 1, "media_plays": 2}


async def seed_files_block(conn, args) -> dict:
    """One files_device_blocks row for --device-id and/or --device-name
    (Files write verbs 403 for that device; Settings > Devices lists it)."""
    if not (args.device_id or args.device_name):
        raise SystemExit("files-block needs --device-id and/or --device-name")
    existing = await conn.fetchval(
        "SELECT id FROM files_device_blocks WHERE (device_id = $1 AND $1 IS NOT NULL) "
        "OR (device_name = $2 AND $2 IS NOT NULL)", args.device_id, args.device_name)
    if existing:
        return {"recipe": "files-block", "skipped": f"block {existing} already exists"}
    block_id = await conn.fetchval(
        "INSERT INTO files_device_blocks (device_id, device_name, note) VALUES ($1, $2, $3) RETURNING id",
        args.device_id, args.device_name, SEED_TAG)
    return {"recipe": "files-block", "block_id": block_id, "device_id": args.device_id,
            "device_name": args.device_name}


DEFAULT_PREFERENCES = {
    "language": "en",
    "units": "metric",
    "news_topics": ["tech", "town"],
    "wake_greeting": True,
    "seeded_by": "ft.py seed preferences",
}


async def seed_preferences(conn, args) -> dict:
    """people.preferences JSON for the seeded person (People > preferences
    render + PATCH). --json replaces the default object; keys are MERGED
    into whatever is there (a PATCH from the UI is preserved)."""
    pid = await _person_id(conn, args)
    prefs = json.loads(args.json) if getattr(args, "json", None) else DEFAULT_PREFERENCES
    if not isinstance(prefs, dict):
        raise SystemExit("--json must be a JSON object")
    current = await conn.fetchval("SELECT preferences FROM people WHERE id = $1", pid)
    current = json.loads(current) if isinstance(current, str) else (current or {})
    if all(current.get(k) == v for k, v in prefs.items()):
        return {"recipe": "preferences", "skipped": "already set", "person_id": pid, "preferences": current}
    merged = {**current, **prefs}
    await conn.execute("UPDATE people SET preferences = $2::jsonb WHERE id = $1", pid, json.dumps(merged))
    return {"recipe": "preferences", "person_id": pid, "preferences": merged}


# --- Android pack: library / timer / android ---------------------------------
#
# The phone app's "seeded" state. Everything the web recipes above already
# give is reused with the room 'bench'; on top: the 12-track library pack
# (real mp3s under the run home's Music/), one reminder-style timer for the
# room, one 'pumpkin' turn for a conversation search, two-key preferences,
# and the files_device_blocks row for the emulator's device id
# (auto-detected from `devices` once the app has connected; `--device-id`
# overrides; skipped with a hint otherwise).

ANDROID_ROOM = "bench"
ANDROID_ROOM_LABEL = "Bench Room"
ANDROID_ROOM_MAC = "de:ad:be:ef:00:01"
ANDROID_ROOM_CTRL = SEED_ROOM_CTRL - 1        # one pair below ft-kitchen's, so both rooms
ANDROID_ROOM_HTTP = SEED_ROOM_HTTP - 1        # can be seeded on one run (ports are UNIQUE in mpd_rooms)
ANDROID_PREFERENCES = {"units": "metric", "news_length": "short"}
ANDROID_TIMER = ("bench timer", "tea is ready", 45)                  # (label, message, minutes)
PUMPKIN_TURN = ("what goes in pumpkin soup", "Pumpkin, onion, stock and a little cream.")
LIBRARY_SOURCE_ID_PREFIX = "ft-seed-"


def _run_home(args) -> Path:
    home = getattr(args, "home", None)
    if home:
        return Path(home)
    cur = load_current() or {}
    if cur.get("home"):
        return Path(cur["home"])
    raise SystemExit(f"no run home known ({CURRENT} missing) - pass --home <run>/home")


async def seed_library(conn, args) -> dict:
    """12 library_tracks rows whose file_path points at real mp3s rendered
    into the run home's Music/ (fixtures/build_fixtures.py MUSIC_LIBRARY:
    6 'Hearth Ensemble' / 6 'Cellar Quartet', favorited Hearth Light, Ember
    Waltz, Cellar Door). added_at is staggered oldest-first so sort=added_desc
    lists Stone Floor first and Hearth Light last, every run."""
    from build_fixtures import build_music_library   # fixtures/ is on sys.path

    music_dir = _run_home(args) / "Music"
    tracks = build_music_library(music_dir)
    existing = await conn.fetch(
        "SELECT id, file_path FROM library_tracks WHERE source_id LIKE $1 ORDER BY id",
        f"{LIBRARY_SOURCE_ID_PREFIX}%")
    if len(existing) >= len(tracks):
        return {"recipe": "library", "skipped": f"{len(existing)} pack rows already present",
                "ids": [r["id"] for r in existing], "music_dir": str(music_dir)}
    ids = []
    for i, t in enumerate(tracks):
        row_id = await conn.fetchval(
            "INSERT INTO library_tracks (file_path, title, artist, album, duration_sec, source, source_id, "
            "added_at, added_via, favorited) VALUES ($1, $2, $3, $4, $5, 'indexed', $6, "
            "now() - ($7 || ' minutes')::interval, 'manual', $8) "
            "ON CONFLICT (file_path) DO NOTHING RETURNING id",
            str(Path(t["path"])), t["title"], t["artist"], t["album"], t["duration_sec"],
            f"{LIBRARY_SOURCE_ID_PREFIX}{t['slug']}", str((len(tracks) - i) * 3), t["favorited"])
        if row_id is not None:
            ids.append(row_id)
    return {"recipe": "library", "rows": len(ids), "ids": ids, "music_dir": str(music_dir),
            "titles": [t["title"] for t in tracks], "favorited": [t["title"] for t in tracks if t["favorited"]],
            "bytes": sum(t["size"] for t in tracks)}


async def seed_timer(conn, args) -> dict:
    """One reminder-style timers row for --room (the room drawer's Timers
    tab). Idempotent on (label, room_id)."""
    label, message, minutes = ANDROID_TIMER
    existing = await conn.fetchval("SELECT id FROM timers WHERE label = $1 AND room_id = $2", label, args.room)
    if existing:
        return {"recipe": "timer", "skipped": f"timer {existing} already seeded", "room": args.room}
    timer_id = await conn.fetchval(
        "INSERT INTO timers (label, message, expires_at, room_id) VALUES ($1, $2, now() + ($3 || ' minutes')::interval, $4) "
        "RETURNING id", label, message, str(minutes), args.room)
    return {"recipe": "timer", "timer_id": timer_id, "room": args.room, "label": label, "fires_in_min": minutes}


async def seed_pumpkin_turn(conn, args) -> dict:
    """One extra conversation_log turn containing 'pumpkin' for the seeded
    person (a conversation search target). Needs `person` (session B) first."""
    pid = await _person_id(conn, args)
    if await conn.fetchval("SELECT 1 FROM conversation_log WHERE person_id = $1 AND user_text = $2", pid, PUMPKIN_TURN[0]):
        return {"recipe": "pumpkin-turn", "skipped": "already seeded", "person_id": pid}
    if not await conn.fetchval("SELECT 1 FROM sessions WHERE id = $1::uuid", SEED_SESSION_B):
        raise SystemExit("pumpkin-turn needs `seed person` first (session B missing)")
    await conn.execute(
        "INSERT INTO conversation_log (session_id, room_id, person_id, user_text, assistant_text, matched_handler, "
        "matched_path, presence_tier, online, latency_ms, at, utterance_trigger) VALUES "
        "($1::uuid, $2, $3, $4, $5, 'chat', 'llm', 'high', true, 2300, now() - interval '28 minutes', 'wake_word')",
        SEED_SESSION_B, args.room, pid, PUMPKIN_TURN[0], PUMPKIN_TURN[1])
    return {"recipe": "pumpkin-turn", "person_id": pid, "room": args.room, "user_text": PUMPKIN_TURN[0]}


async def seed_android(conn, args) -> list[dict]:
    """The whole Android 'seeded' pack, in dependency order."""
    results = [
        await seed_library(conn, args),
        await seed_offline_room(conn, args),
        await seed_person(conn, args),
        await seed_pumpkin_turn(conn, args),
        await seed_timer(conn, args),
        await seed_voice_profile(conn, args),
    ]
    prefs_args = argparse.Namespace(**vars(args))
    prefs_args.json = args.json or json.dumps(ANDROID_PREFERENCES)
    results.append(await seed_preferences(conn, prefs_args))
    if not (args.device_id or args.device_name):
        row = await conn.fetchrow(
            "SELECT device_id, name FROM devices WHERE platform = 'android' ORDER BY last_seen_at DESC LIMIT 1")
        if row:
            args.device_id = row["device_id"]
            say(f"files-block: using the most recently seen android device {row['device_id']!r} ({row['name']!r})")
    if args.device_id or args.device_name:
        results.append(await seed_files_block(conn, args))
    else:
        results.append({"recipe": "files-block", "skipped": "no android device has connected yet - connect the app "
                        "(at.py connect), then `ft.py seed android` again or "
                        "`ft.py seed files-block --device-id android-xxxx`"})
    return results


SEED_RECIPES = {
    "person": seed_person,
    "voice-profile": seed_voice_profile,
    "denylist": seed_denylist,
    "offline-room": seed_offline_room,
    "files-block": seed_files_block,
    "preferences": seed_preferences,
    "library": seed_library,
    "timer": seed_timer,
    "android": seed_android,
}
# `all` = everything that needs no per-run input. files-block needs the
# browser's device id, which only exists once a browser has connected.
# library/timer are NOT in `all` (a bare run is expected to have 0 tracks);
# `android` is its own pack.
SEED_ALL = ("offline-room", "person", "voice-profile", "denylist", "preferences")


def resolve_seed_defaults(args) -> None:
    """Per-pack defaults: the android pack uses room 'bench' / 'Bench Room' /
    de:ad:be:ef:00:01; everything else uses ft-kitchen / Kitchen / 02:00:00...:01."""
    android = args.recipe == "android"
    if args.room is None:
        args.room = ANDROID_ROOM if android else SEED_ROOM
    if args.ctrl_port is None:
        args.ctrl_port = ANDROID_ROOM_CTRL if android else SEED_ROOM_CTRL
    if args.http_port is None:
        args.http_port = ANDROID_ROOM_HTTP if android else SEED_ROOM_HTTP
    if args.label is None:
        args.label = ANDROID_ROOM_LABEL if android else "Kitchen"
    if args.mac is None:
        args.mac = ANDROID_ROOM_MAC if android else "02:00:00:f1:00:01"
    _safety.check_ports([args.ctrl_port, args.http_port], "a seeded MPD port")


async def run_seed(args) -> list[dict]:
    names = list(SEED_ALL) if args.recipe == "all" else [args.recipe]
    if getattr(args, "device_id", None) or getattr(args, "device_name", None):
        if args.recipe == "all":
            names.append("files-block")
    conn = await _connect(retries=3)
    results = []
    try:
        for name in names:
            r = await SEED_RECIPES[name](conn, args)
            results.extend(r if isinstance(r, list) else [r])
    finally:
        await conn.close()
    return results


def cmd_seed(args) -> None:
    if not load_current() and not container_state():
        raise SystemExit(f"no run recorded ({CURRENT}) and no {PG_CONTAINER} container - `ft.py up` first")
    resolve_seed_defaults(args)
    results = asyncio.run(run_seed(args))
    for r in results:
        tag = "skipped" if r.get("skipped") else "seeded"
        say(f"{tag} {r['recipe']}: " + json.dumps({k: v for k, v in r.items() if k != 'recipe'}, default=str))
    cur = load_current()
    if cur is not None:
        # What was seeded into this run, append-only.
        seeded = cur.setdefault("seeded", [])
        seeded.append({"at": datetime.now().isoformat(timespec="seconds"), "recipe": args.recipe,
                       "room": args.room, "results": results})
        CURRENT.write_text(json.dumps(cur, indent=2, default=str), encoding="utf-8")


# --- room: a scripted hello-first satellite session on the ft core ----------
#
# Same frame vocabulary as vt.py `listen` (the hello-first protocol), aimed
# at this run's core. Holding a room open is what lets the dashboard's
# "play to room" routes actually reach a satellite: the core provisions an
# MPD instance for the room on `ready`, pushes music_start when playback
# begins, and we ack music_ready exactly like a Pi.


def _hello_frame(room: str, token: str | None, half_duplex: bool, sat_type: str) -> str:
    frame = {"type": "hello", "room_id": room, "wake_word": os.environ.get("FT_WAKE", "hey_jarvis"),
             "synced_sha": None, "supports_full_duplex": not half_duplex, "sat_type": sat_type,
             "mic_enabled": True}
    if token:
        frame["pairing_token"] = token
    return json.dumps(frame)


def _ws_device_kwargs(url: str) -> dict:
    """What a satellite puts on the WS UPGRADE: the household token, which
    `device_token_from_websocket` reads from the header first.
    websockets >= 14 renamed `extra_headers` to `additional_headers`."""
    headers = _device_headers(url)
    if not headers:
        return {}
    import websockets

    try:
        major = int(str(websockets.__version__).split(".")[0])
    except (AttributeError, ValueError):
        major = 14
    return {"additional_headers": headers} if major >= 14 else {"extra_headers": headers}


async def _room_session(room: str, ws_base: str, seconds: float, token: str | None, half_duplex: bool,
                        sat_type: str, events_path: Path | None) -> dict:
    import websockets

    seen: dict = {"room": room, "ws": f"{ws_base}/v1/stream/{room}", "ready": None, "frames": [],
                  "audio_bytes": 0, "closed": None, "started_at": datetime.now().isoformat(timespec="seconds")}
    ev = open(events_path, "a", encoding="utf-8") if events_path else None

    def record(frame: dict) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        print(f"[{room} {stamp}] {json.dumps(frame, ensure_ascii=False)}", flush=True)
        seen["frames"].append(frame)
        if ev:
            ev.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "room": room, **frame},
                                ensure_ascii=False) + "\n")
            ev.flush()

    try:
        async with websockets.connect(seen["ws"], max_size=2**24,
                                      **_ws_device_kwargs(seen["ws"])) as ws:
            await ws.send(_hello_frame(room, token, half_duplex, sat_type))   # hello-first
            # The core may push a side frame (set_wake_word, from its own task)
            # before `ready`: record it and keep reading.
            for _ in range(8):
                first = json.loads(await asyncio.wait_for(ws.recv(), timeout=60.0))
                record(first)
                if first.get("type") == "ready":
                    break
            if first.get("type") != "ready":
                seen["closed"] = f"expected ready, got {first.get('type')}: {first}"
                return seen
            seen["ready"] = first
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
                if t == "response_end" and audio:
                    record({"type": "_audio", "bytes": audio})
                    seen["audio_bytes"] += audio
                    audio = 0
                record(f)
                if t == "music_start":
                    await ws.send(json.dumps({"type": "music_ready"}))   # what a Pi does
                    record({"type": "_sent", "frame": "music_ready"})
                elif t == "ping":
                    await ws.send(json.dumps({"type": "pong"}))
            seen["closed"] = "timeout (clean exit)"
    except Exception as e:  # noqa: BLE001 - a 1008 close on pairing_rejected is a valid outcome
        seen["closed"] = f"{type(e).__name__}: {e}"
        print(f"[{room}] CLOSED: {seen['closed']}", flush=True)
    finally:
        if ev:
            ev.close()
    return seen


def cmd_room(args) -> None:
    cur = load_current()
    ws_base = args.url or (cur or {}).get("core_ws_url") or f"ws://127.0.0.1:{CORE_PORT}"
    _safety.check_url(ws_base, "the room session's core")
    if not args.url and not (cur or {}).get("core_pid"):
        say("WARNING: the current run has no core (no --with-core); dialing "
            f"{ws_base} anyway - pass --url to target something else")
    if args.url and not _is_run_url(ws_base):
        # A foreign throwaway core (vt.py's) has its OWN household token;
        # _device_headers() already scopes the header by origin, so nothing
        # is sent there. Say so, since it changes what the server sees.
        say(f"--url points away from this run's core; not sending {DEVICE_TOKEN_HEADER}")
    if args.events:
        events_path: Path | None = Path(args.events)
    elif cur:
        events_path = Path(cur["run_dir"]) / f"room-{args.room}.jsonl"
    else:
        events_path = None
    say(f"room {args.room!r}: hello-first session on {ws_base}/v1/stream/{args.room} for {args.seconds:.0f}s"
        + (f"; frames -> {events_path}" if events_path else ""))
    token = seed_room_token(args.room) if args.token == "seeded" else args.token
    seen = asyncio.run(_room_session(args.room, ws_base, args.seconds, token, args.half_duplex,
                                     args.sat_type, events_path))
    kinds = [f.get("type") for f in seen["frames"]]
    say(f"room {args.room!r} done: ready={'yes' if seen['ready'] else 'NO'} frames={len(kinds)} "
        f"{kinds[:12]}{'...' if len(kinds) > 12 else ''} audio={seen['audio_bytes']}B closed={seen['closed']}")
    if not seen["ready"]:
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("up", cmd_up), ("reset", cmd_reset)):
        p = sub.add_parser(name)
        p.add_argument("--with-core", action="store_true",
                       help=f"also start a REAL core on this run's database (web unstubbed; port {CORE_PORT}). "
                            f"Both processes advertise ws://<LAN IP>:{CORE_PORT} as the server address "
                            "(SATELLITE_ADOPTION_ADVERTISE_URL), so spare-device commands, room-mode "
                            "QR codes and USB adoption name this throwaway")
        p.add_argument("--plugin", action="append", metavar="ZIP",
                       help="plugin zip to install+enable through the core after boot (repeatable; needs --with-core)")
        p.add_argument("--whisper-model", default="tiny", help="core Whisper model (default tiny: fast boot)")
        p.add_argument("--whisper-device", choices=("cpu", "cuda"), default="cpu")
        p.add_argument("--whisper-compute-type", default=None, help="default int8 on cpu, float16 on cuda")
        # A dead port by default: point a run at a throwaway Ollama explicitly.
        p.add_argument("--ollama-url", default=DEAD_URL,
                       help="Ollama for the core and web (default: a dead port, so the Ollama-down path)")
        p.add_argument("--ollama-model", default="llama3.2:3b")
        p.add_argument("--ollama-tool-model", default="qwen2.5:14b")
        p.add_argument("--env", action="append", metavar="KEY=VAL",
                       help="extra environment for the web AND core processes, applied after ft's own "
                            "sandbox values (repeatable; e.g. SATELLITE_ADOPTION_SCAN_DIRS=/tmp/usb)")
        p.add_argument("--skip-fixture", action="append", metavar="KIND", choices=FIXTURE_KINDS,
                       help="do not generate one fixture group (pictures|videos|documents; repeatable)")
        p.add_argument("--bind", default=CORE_BIND_DEFAULT, metavar="HOST",
                       help="core listen address (needs --with-core; default 127.0.0.1; 0.0.0.0 makes "
                            f"ws://host.docker.internal:{CORE_PORT} reachable from Docker networks)")
        p.add_argument("--usb-gadget", action="store_true",
                       help="write <run>/usb-gadget/device-info.json and point "
                            "SATELLITE_ADOPTION_SCAN_DIRS at it (the USB adoption flow without hardware)")
        p.add_argument("--allow-existing-env", action="store_true",
                       help="boot even though the checkout has a domovoi/.env (the core's settings file; "
                            "this run's saves land in it). Default: refuse and name its keys")
        p.add_argument("--allow-fixed-containers", action="store_true",
                       help="install a plugin whose code fixes a container name (romm's domovoi-romm), or "
                            "turn on a core feature that runs one (--env FRIEND_HOUSES_ENABLED=true, "
                            "WAKE_WORD_TRAINER_ENABLED=true, DOMOVOI_MANAGE_SEARXNG=1). Those names are "
                            "machine-wide: only when no real install runs on this PC. Default: refuse")
        if name == "reset":
            p.add_argument("--clean-env", action=argparse.BooleanOptionalAction, default=True,
                           help="the down half: delete the checkout's domovoi/.env if the old run created it")
        p.add_argument("--internet", choices=_internet.INTERNET_CHOICES, default=_internet.INTERNET_DEFAULT,
                       help="the run's internet answer (default never: no internet). --with-core sets it "
                            "through the admin config API after the admin claim, so `ft.py internet on|off` "
                            "can change it; without a core it rides in the web's environment, fixed for "
                            "the run. unset leaves the question unanswered")
        p.set_defaults(fn=fn)
    p = sub.add_parser("down")
    p.add_argument("--clean-env", action=argparse.BooleanOptionalAction, default=True,
                   help="delete the checkout's domovoi/.env, but only if this run created it "
                        "(never one that was there before `up`)")
    p.set_defaults(fn=cmd_down)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("logs")
    p.add_argument("--tail", type=int, default=60)
    p.add_argument("--from", dest="source", choices=("web", "core", "listener"), default="web",
                   help="whose log: the dashboard's (default), the core's, or the Friend "
                        "Houses listener container's lines")
    p.set_defaults(fn=cmd_logs)
    p = sub.add_parser("sql")
    p.add_argument("query")
    p.set_defaults(fn=cmd_sql)

    p = sub.add_parser("seed", help="apply a deterministic SQL seed recipe to the current run's database",
                       description=(
                           "Recipes: person (2 sessions + 5 conversation_log turns for the seeded person in --room) | "
                           "voice-profile (one voice_profiles row) | denylist (one voice_denylist row) | "
                           "offline-room (rooms + mpd_rooms + satellite_pairings + satellites for --room, plus a "
                           "voice note and two media_plays; connect it with `room --token seeded`) | files-block (needs "
                           "--device-id/--device-name) | preferences (people.preferences JSON) | all (every "
                           "recipe that needs no per-run input, plus files-block when --device-id is given) | "
                           "library (12 library_tracks rows + real mp3s under <home>/Music) | timer (one timers "
                           "row for --room) | android (the phone app's seeded pack: library, offline-room + "
                           "person + pumpkin turn + timer + voice-profile for room 'bench', two-key preferences, "
                           "files-block for the last android device seen). "
                           "Each recipe is idempotent: re-running reports 'skipped'."))
    p.add_argument("recipe", choices=[*SEED_RECIPES, "all"])
    p.add_argument("--room", default=None,
                   help=f"room id every recipe shares (default {SEED_ROOM}; {ANDROID_ROOM} for the android pack)")
    p.add_argument("--person-id", type=int, help="default: the run's seeded person (current.json)")
    p.add_argument("--device-id", help="files-block: the client device id (browser-xxxx / android-xxxx); "
                                       "android pack: default = the last devices row with platform=android")
    p.add_argument("--device-name", help="files-block: match on the device's display name instead / as well")
    p.add_argument("--json", help="preferences: JSON object to merge instead of the default one")
    p.add_argument("--home", help="library: the run home whose Music/ receives the mp3s (default: current.json)")
    p.add_argument("--ctrl-port", type=int, default=None,
                   help=f"offline-room: mpd control port (default {SEED_ROOM_CTRL}; {ANDROID_ROOM_CTRL} for android; "
                        "steps down when taken)")
    p.add_argument("--http-port", type=int, default=None,
                   help=f"offline-room: mpd http port (default {SEED_ROOM_HTTP}; {ANDROID_ROOM_HTTP} for android)")
    p.add_argument("--sat-type", default="voice", choices=["voice", "video"], help="offline-room: satellite type")
    p.add_argument("--label", default=None,
                   help=f"offline-room: the room's name (default Kitchen; {ANDROID_ROOM_LABEL} for the android pack)")
    p.add_argument("--mac", default=None,
                   help=f"offline-room: satellites.mac (default 02:00:00:f1:00:01; {ANDROID_ROOM_MAC} for android)")
    p.set_defaults(fn=cmd_seed)

    p = sub.add_parser("room", help="hold a hello-first satellite WS session open on the --with-core core",
                       description=(
                           f"Connects to ws://127.0.0.1:{CORE_PORT}/v1/stream/<room> as a satellite (hello first, "
                           "waits for ready), prints every inbound frame, acks music_start with music_ready "
                           "and ping with pong, and exits after --seconds. Frames are appended to "
                           "<run>/room-<room>.jsonl. Exit code 2 when ready never arrived (pairing "
                           "rejected, core down). Run it in the background before a play-to-room check."))
    p.add_argument("--room", default="ft-bench", help="room id to connect as (default ft-bench)")
    p.add_argument("--seconds", type=float, default=120.0, help="how long to hold the session (default 120)")
    p.add_argument("--token", help="pairing token to present in hello (64 hex), or `seeded` for the token `seed offline-room` / `seed android` paired the room with")
    p.add_argument("--half-duplex", action="store_true", help="hello with supports_full_duplex=false")
    p.add_argument("--sat-type", default="voice", choices=["voice", "video"])
    p.add_argument("--url", help="WS base to dial instead of the current run's core (e.g. vt.py's ws://127.0.0.1:6392)")
    p.add_argument("--events", help="jsonl path for the frame log (default <run>/room-<room>.jsonl)")
    p.set_defaults(fn=cmd_room)

    p = sub.add_parser("internet", help="turn the current run's internet answer on or off, or show it",
                       description=(
                           "on = always, off = never, through the throwaway core's own admin config API "
                           "(POST /v1/admin/config), read back from GET /v1/admin/internet and recorded "
                           "in current.json. Needs a --with-core run whose answer is not pinned by "
                           "--env INTERNET_ACCESS."))
    p.add_argument("action", choices=("on", "off", "status"))
    p.set_defaults(fn=cmd_internet)

    p = sub.add_parser("chat-tool", help="call POST /v1/admin/chat-tool as the chat agent's proxy tool would",
                       description=(
                           "Posts {\"tool\": NAME, \"args\": {...}} to the --with-core run's "
                           "/v1/admin/chat-tool through the run's loopback relay, which holds the "
                           "X-Chat-Callback secret in memory (current.json chat_tool_url), and prints "
                           "the status and reply."))
    p.add_argument("body", help="""JSON, e.g. '{"tool": "play_music", "args": {"query": "ember waltz"}}'""")
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(fn=cmd_chat_tool)
    return ap


def main() -> None:
    args = build_parser().parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
