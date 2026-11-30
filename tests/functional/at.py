"""Android functional testing harness for Domovoi.

Drives the real debug APK on an emulator (or a test phone over adb) the way
a browser tool drives ft.py's dashboard: build, install, launch, read the
accessibility tree, tap by text, type, screenshot, logcat. Every action is
appended to android-runs/actions.jsonl and screenshots land in
android-runs/evidence/, so a run's evidence survives the emulator being
torn down. Run it on demand, against ft.py's throwaway server only.

    python at.py boot [--window]              # start the AVD if needed, wait for boot
    python at.py build                        # gradlew :app:assembleDebug
    python at.py install [--build]            # install -r the debug APK + grant runtime perms
    python at.py launch [--clear]             # cold start (--clear wipes app data first)
    python at.py status
    python at.py tree [--all]                 # labelled nodes (text / desc / id / clickable)
    python at.py find "text" [--desc|--id|--cls]   # nodes whose text/desc/id/class contains it
    python at.py tap "text" [--desc|--id|--cls] [--index N] | --xy X Y
    python at.py type "hello world" [--clear] [--done]   # into the focused field; --done hides the keyboard
    python at.py hide-keyboard
    python at.py key back|home|enter|tab|<KEYCODE_*>
    python at.py wait "text" [--timeout 10] [--gone]
    python at.py shot [label]                 # android-runs/evidence/<stamp>-<label>.png
    python at.py logcat [--n 100] [--clear] [--all]
    python at.py connect [HOST:PORT]          # drive the server picker (default: ft.py's throwaway)
    python at.py pair [--token T] [--server URL] [--via auto|datastore|ui]
    python at.py stop                         # kill the emulator
    python at.py swipe up|down|left|right [--on "text" [--desc]] [--at X Y] [--dist PX] [--ms 300]
    python at.py swipe --xy X0 Y0 X1 Y1 [--ms 300]          # raw `input swipe`
    python at.py notif open|close|list|media                # shade + dumpsys media_session
    python at.py notif tap "Pause" [--desc|--text] [--collapse]   # tap a notification action
    python at.py notif dismiss "Ember Waltz" [--collapse]   # swipe a notification away
    python at.py push <file> [--to /sdcard/Download] [--name x] [--no-scan]
    python at.py push --fixture hearth_02|txt|png|jpg|mp4 [--to /sdcard/Music]   # generate + push

Targets seen from inside the emulator: the host is 10.0.2.2, so ft.py's
throwaway web backend (127.0.0.1:6390, or 6690 with FT_LANE=mobile) is
http://10.0.2.2:6390. Connecting registers this install as a device on that
server. A server on a live-house port is refused (_safety.py).

Compose text and contentDescription are visible to uiautomator; resource
ids are empty unless the app sets testTagsAsResourceId. Match by text.

Environment:
  DOMOVOI_REPO                 the checkout whose android/ is built (default: this repo)
  ANDROID_HOME / ANDROID_SDK_ROOT   the Android SDK (default: the SDK's usual per-user location)
  AT_AVD                       the emulator image name (default domovoi-api35)
  AT_SERIAL                    the adb serial (default emulator-5554)
  AT_RUNS_DIR                  where actions, evidence and caches go (default: <here>/android-runs)
  FT_LANE / FT_RUNS_DIR        which ft.py run's device token and port to use
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _safety  # noqa: E402
from ft import CURRENT as FT_CURRENT, WEB_PORT as FT_WEB_PORT  # noqa: E402

# DOMOVOI_REPO lets a build use another checkout (an integration worktree),
# the same override ft.py and vt.py honour.
REPO = Path(os.environ.get("DOMOVOI_REPO") or Path(__file__).resolve().parents[2]).resolve()
ANDROID = REPO / "android"
APK = ANDROID / "app" / "build" / "outputs" / "apk" / "debug" / "app-debug.apk"
RUNS = Path(os.environ.get("AT_RUNS_DIR") or (HERE / "android-runs")).resolve()
EVIDENCE = RUNS / "evidence"
ACTIONS = RUNS / "actions.jsonl"
EMU_LOG = RUNS / "emulator.log"


def _default_sdk() -> Path:
    """The SDK's usual per-user location on this OS (the Android tools' own default)."""
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Android" / "sdk"
    return Path.home() / "Android" / "Sdk"


SDK = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or _default_sdk())
_EXE = ".exe" if os.name == "nt" else ""
ADB = SDK / "platform-tools" / f"adb{_EXE}"
EMULATOR = SDK / "emulator" / f"emulator{_EXE}"
AVD = os.environ.get("AT_AVD", "domovoi-api35")
SERIAL = os.environ.get("AT_SERIAL", "emulator-5554")

PKG = "com.domovoi.app"
ACTIVITY = f"{PKG}/.MainActivity"
PERMS = [
    "android.permission.POST_NOTIFICATIONS",
    "android.permission.READ_MEDIA_AUDIO",
    "android.permission.READ_MEDIA_VIDEO",
    "android.permission.RECORD_AUDIO",
]
# ft.py's throwaway web, as seen from the emulator (the host is 10.0.2.2).
THROWAWAY = f"10.0.2.2:{FT_WEB_PORT}"

# ── the household device token ──
# The app presents `X-Device-Token` on every request (DeviceAuthInterceptor)
# and shows PairingScreen instead of the workspace when a server refuses one
# (AppShell.ShellContent). The value lives per server URL in the app's own
# DataStore: file below, key `device_tokens`, a JSON object {serverUrl: token}
# (data/ServerCredentials.kt). `trusted_servers` is the JSON array the
# "trust this server?" dialog writes.
DATASTORE_REL = "files/datastore/domovoi.preferences_pb"
DATASTORE_ABS = f"/data/data/com.domovoi.app/{DATASTORE_REL}"
PREF_DEVICE_TOKENS = "device_tokens"
PREF_TRUSTED = "trusted_servers"
PREF_SERVER = "server_url"
# FT_CURRENT (imported from ft.py) is where ft.py records the throwaway run's
# device token.

KEYCODES = {
    "back": "KEYCODE_BACK", "home": "KEYCODE_HOME", "enter": "KEYCODE_ENTER",
    "tab": "KEYCODE_TAB", "del": "KEYCODE_DEL", "esc": "KEYCODE_ESCAPE",
}


# ---------------------------------------------------------------------------
# plumbing
# ---------------------------------------------------------------------------

def say(msg: str) -> None:
    print(msg, flush=True)


# The Windows console defaults to cp1252; Compose labels carry arrows and
# dashes, so print UTF-8 (replace anything the terminal still can't show).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def log_action(cmd: str, **data) -> None:
    RUNS.mkdir(parents=True, exist_ok=True)
    rec = {"ts": datetime.now().isoformat(timespec="seconds"), "serial": SERIAL, "cmd": cmd, **data}
    with ACTIONS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def adb(*args: str, check: bool = True, binary: bool = False, timeout: float = 120) -> subprocess.CompletedProcess:
    """Run adb against SERIAL. MSYS path mangling doesn't apply: no shell."""
    cmd = [str(ADB), "-s", SERIAL, *args]
    return subprocess.run(
        cmd, check=check, timeout=timeout,
        capture_output=True, text=not binary,
        encoding=None if binary else "utf-8", errors=None if binary else "replace",
    )


def shell(*args: str, check: bool = True, timeout: float = 60) -> str:
    return adb("shell", *args, check=check, timeout=timeout).stdout.strip()


def device_present() -> bool:
    out = subprocess.run([str(ADB), "devices"], capture_output=True, text=True).stdout
    return any(line.split("\t")[:2] == [SERIAL, "device"] for line in out.splitlines())


def booted() -> bool:
    try:
        return shell("getprop", "sys.boot_completed", check=False, timeout=10) == "1"
    except subprocess.TimeoutExpired:
        return False


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


# ---------------------------------------------------------------------------
# accessibility tree
# ---------------------------------------------------------------------------

@dataclass
class Node:
    cls: str
    text: str
    desc: str
    rid: str
    clickable: bool
    bounds: tuple[int, int, int, int]

    @property
    def center(self) -> tuple[int, int]:
        x0, y0, x1, y1 = self.bounds
        return (x0 + x1) // 2, (y0 + y1) // 2

    def label(self) -> str:
        return self.text or self.desc or self.rid

    def __str__(self) -> str:
        parts = [self.cls.rsplit(".", 1)[-1].ljust(12), "click" if self.clickable else "     "]
        if self.text:
            parts.append(f"text={self.text!r}")
        if self.desc:
            parts.append(f"desc={self.desc!r}")
        if self.rid:
            parts.append(f"id={self.rid!r}")
        parts.append(f"@{self.center[0]},{self.center[1]}")
        return " ".join(parts)


LAST_DUMP_ERROR = ""      # why the last dump_tree() came back empty ("" = it did not)


def dump_busy() -> bool:
    """True when the last dump failed on idle (UI busy), not because the
    screen was empty."""
    return "idle" in LAST_DUMP_ERROR.lower()


def dump_tree() -> list[Node]:
    # Remove the previous dump first: while the shade or a dialog animates,
    # `uiautomator dump` can fail ("could not get idle state") and the stale
    # file would be read back as if it were current (seen with the
    # notification shade). A failed dump now yields [] and callers retry.
    global LAST_DUMP_ERROR
    shell("rm", "-f", "/sdcard/at-ui.xml", check=False)
    r = adb("shell", "uiautomator", "dump", "/sdcard/at-ui.xml", check=False)
    xml = adb("exec-out", "cat", "/sdcard/at-ui.xml", check=False).stdout
    if "<node" not in xml:
        # "ERROR: could not get idle state." = something on screen never
        # stops emitting accessibility events (the shade's media player
        # seekbar while PLAYING); the dump gives up after ~10 s.
        LAST_DUMP_ERROR = (r.stdout + r.stderr).strip()[-200:] or "empty dump"
        return []
    LAST_DUMP_ERROR = ""
    root = ET.fromstring(xml[xml.index("<?xml") if "<?xml" in xml else xml.index("<hierarchy"):])
    nodes: list[Node] = []
    for n in root.iter("node"):
        b = re.findall(r"\d+", n.get("bounds", "[0,0][0,0]"))
        nodes.append(Node(
            cls=n.get("class", ""), text=n.get("text", ""), desc=n.get("content-desc", ""),
            rid=n.get("resource-id", ""), clickable=n.get("clickable") == "true",
            bounds=tuple(int(v) for v in b[:4]) if len(b) >= 4 else (0, 0, 0, 0),
        ))
    return nodes


def match(nodes: list[Node], query: str, kind: str = "any") -> list[Node]:
    """Exact (case-insensitive) matches first, then substring matches."""
    q = query.strip().lower()

    def fields(n: Node) -> list[str]:
        if kind == "desc":
            return [n.desc]
        if kind == "id":
            return [n.rid]
        if kind == "text":
            return [n.text]
        if kind == "cls":
            return [n.cls.rsplit(".", 1)[-1]]
        return [n.text, n.desc, n.rid]

    exact = [n for n in nodes if any(f.strip().lower() == q for f in fields(n) if f)]
    partial = [n for n in nodes if n not in exact and any(q in f.lower() for f in fields(n) if f)]
    return exact + partial


def tap_xy(x: int, y: int) -> None:
    shell("input", "tap", str(x), str(y))


def ime_shown() -> bool:
    return "mInputShown=true" in shell("dumpsys", "input_method", check=False)


def hide_ime() -> bool:
    """Dismiss the soft keyboard if it is up. BACK only closes the IME when
    one is showing, so this never pops the app's own back stack."""
    if not ime_shown():
        return False
    shell("input", "keyevent", "KEYCODE_BACK")
    time.sleep(0.5)
    return True


def ime_nodes(nodes: list[Node]) -> list[Node]:
    return [n for n in nodes if "inputmethod" in n.rid]


def occluded_by_ime(n: Node, nodes: list[Node]) -> bool:
    """uiautomator reports app nodes under the keyboard as if visible; a tap
    there lands on the keyboard instead."""
    ime = ime_nodes(nodes)
    if not ime:
        return False
    top = min(k.bounds[1] for k in ime if k.bounds[3] > k.bounds[1])
    return n.center[1] >= top


def tap_match(query: str, kind: str = "any", index: int = 0) -> Node | None:
    """Find + tap, hiding the keyboard first when the hit sits under it."""
    nodes = dump_tree()
    hits = match(nodes, query, kind)
    if len(hits) <= index:
        return None
    n = hits[index]
    if occluded_by_ime(n, nodes) and hide_ime():
        nodes = dump_tree()
        hits = match(nodes, query, kind)
        if len(hits) <= index:
            return None
        n = hits[index]
    tap_xy(*n.center)
    return n


def device_sq(arg: str) -> str:
    """POSIX single-quote for the DEVICE shell.

    `adb shell a b c` hands ONE command line to the shell on the device, so
    every metacharacter in an argument is the device shell's syntax unless
    it is quoted. The old escaper listed characters to backslash and missed
    `* ? [ ] { } ~ # !` — and it was not even injective, because it rendered
    a space and a literal `%s` identically. Single-quoting covers every
    character in one rule; `'` itself is closed, escaped and reopened."""
    return "'" + arg.replace("'", "'\\''") + "'"


def input_text(text: str) -> None:
    """`input text` with the whole argument single-quoted.

    Android's `input text` substitutes a space for the two characters `%s`
    and has no escape for a literal `%` (`%%s` comes out as `% `), so a
    string containing `%` cannot be typed faithfully by ANY quoting. That
    is refused loudly rather than typed wrongly — `at.py pair --via
    datastore`, the default, carries any printable-ASCII token because it
    base64s the whole DataStore blob and never puts the token on a command
    line at all."""
    if "%" in text:
        raise SystemExit(
            "`adb shell input text` cannot carry a literal '%' (it is the "
            "escape for a space and has no escape of its own). Use "
            "`at.py pair --via datastore`, which writes the token straight "
            "into the app's DataStore."
        )
    adb("shell", "input text " + device_sq(text.replace(" ", "%s")))


def wait_for(query: str, timeout: float, kind: str = "any", gone: bool = False) -> bool:
    deadline = time.time() + timeout
    while True:
        hits = match(dump_tree(), query, kind)
        if bool(hits) != gone:
            return True
        if time.time() > deadline:
            return False
        time.sleep(0.7)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_boot(args) -> None:
    if device_present() and booted():
        say(f"{SERIAL} already booted")
        return
    if not device_present():
        RUNS.mkdir(parents=True, exist_ok=True)
        port = SERIAL.rsplit("-", 1)[-1]
        cmd = [str(EMULATOR), "-avd", AVD, "-no-audio", "-no-boot-anim", "-no-snapshot", "-port", port]
        if not args.window:
            cmd += ["-no-window", "-gpu", "swiftshader_indirect"]
        kw: dict = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0)
        else:
            kw["start_new_session"] = True
        with EMU_LOG.open("ab") as log:
            subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, **kw)
        say(f"starting {AVD} (log: {EMU_LOG})")
    t0 = time.time()
    while time.time() - t0 < 240:
        if device_present() and booted():
            say(f"booted in {int(time.time() - t0)}s")
            log_action("boot", seconds=int(time.time() - t0))
            return
        time.sleep(3)
    sys.exit("emulator did not boot within 240s")


def cmd_stop(_args) -> None:
    adb("emu", "kill", check=False)
    log_action("stop")
    say("emulator kill sent")


def cmd_build(_args) -> None:
    gradlew = ANDROID / ("gradlew.bat" if os.name == "nt" else "gradlew")
    r = subprocess.run([str(gradlew), ":app:assembleDebug", "--console=plain", "-q"], cwd=ANDROID)
    if r.returncode != 0:
        sys.exit("build failed")
    say(f"built {APK} ({APK.stat().st_size // 1024} KB)")
    log_action("build", apk_bytes=APK.stat().st_size)


def grant_perms() -> None:
    for p in PERMS:
        shell("pm", "grant", PKG, p, check=False)


def cmd_install(args) -> None:
    if args.build:
        cmd_build(args)
    if not APK.exists():
        sys.exit(f"no APK at {APK}; run `at.py build`")
    r = adb("install", "-r", str(APK), timeout=300)
    say(r.stdout.strip().splitlines()[-1])
    grant_perms()
    ver = shell("dumpsys", "package", PKG, check=False)
    m = re.search(r"versionName=(\S+)", ver)
    log_action("install", version=m.group(1) if m else None, apk_bytes=APK.stat().st_size)


def cmd_launch(args) -> None:
    shell("am", "force-stop", PKG, check=False)
    if args.clear:
        shell("pm", "clear", PKG, check=False)
        grant_perms()
    out = shell("am", "start", "-W", "-n", ACTIVITY)
    status = re.search(r"Status: (\w+)", out)
    say(f"launch {status.group(1) if status else '?'}")
    time.sleep(2.5)
    log_action("launch", clear=args.clear, status=status.group(1) if status else None)


def cmd_status(_args) -> None:
    say(f"device   {SERIAL}: {'present' if device_present() else 'absent'}"
        + (f", booted={booted()}" if device_present() else ""))
    if not device_present():
        return
    say(f"android  {shell('getprop', 'ro.build.version.release', check=False)} "
        f"({shell('getprop', 'ro.product.model', check=False)})")
    pkg = shell("dumpsys", "package", PKG, check=False)
    m = re.search(r"versionName=(\S+)", pkg)
    say(f"app      {'installed ' + m.group(1) if m else 'not installed'}")
    top = shell("dumpsys", "activity", "top", check=False)
    act = re.findall(r"ACTIVITY (\S+)", top)
    say(f"top      {act[-1] if act else '-'}")
    say(f"apk      {APK} " + (f"{APK.stat().st_size // 1024} KB, {datetime.fromtimestamp(APK.stat().st_mtime):%Y-%m-%d %H:%M}" if APK.exists() else "missing"))


def cmd_tree(args) -> None:
    nodes = dump_tree()
    shown = 0
    for n in nodes:
        if args.all or n.text or n.desc or n.rid or n.clickable:
            say(str(n))
            shown += 1
    say(f"-- {shown}/{len(nodes)} nodes")


def selector_kind(args) -> str:
    for k in ("desc", "id", "text", "cls"):
        if getattr(args, k, False):
            return k
    return "any"


def cmd_find(args) -> None:
    hits = match(dump_tree(), args.query, selector_kind(args))
    for i, n in enumerate(hits):
        say(f"[{i}] {n}")
    if not hits:
        say("no match")
        sys.exit(1)


def cmd_tap(args) -> None:
    if args.xy:
        x, y = args.xy
        tap_xy(x, y)
        log_action("tap", xy=[x, y])
        say(f"tapped {x},{y}")
        return
    n = tap_match(args.query, selector_kind(args), args.index)
    if n is None:
        say(f"no match for {args.query!r} (index {args.index})")
        log_action("tap", query=args.query, ok=False)
        sys.exit(1)
    log_action("tap", query=args.query, hit=n.label(), xy=list(n.center))
    say(f"tapped {n}")
    time.sleep(0.6)


def cmd_type(args) -> None:
    if args.clear:
        shell("input", "keycombination", "113", "29")   # ctrl+a
        shell("input", "keyevent", "KEYCODE_DEL")
    input_text(args.text)
    if args.done:
        hide_ime()
    log_action("type", text=args.text, clear=args.clear)
    say(f"typed {args.text!r}")


def cmd_hide_keyboard(_args) -> None:
    say("keyboard hidden" if hide_ime() else "keyboard was not showing")


def cmd_key(args) -> None:
    code = KEYCODES.get(args.key.lower(), args.key)
    shell("input", "keyevent", code)
    log_action("key", key=code)
    time.sleep(0.4)


def cmd_wait(args) -> None:
    ok = wait_for(args.query, args.timeout, selector_kind(args), gone=args.gone)
    log_action("wait", query=args.query, gone=args.gone, ok=ok)
    say(("gone" if args.gone else "present") if ok else f"timeout after {args.timeout}s waiting for {args.query!r}")
    if not ok:
        sys.exit(1)


def cmd_shot(args) -> Path:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    label = re.sub(r"[^A-Za-z0-9_-]+", "-", args.label or "shot").strip("-")
    path = EVIDENCE / f"{stamp()}-{label}.png"
    png = adb("exec-out", "screencap", "-p", binary=True).stdout
    path.write_bytes(png)
    log_action("shot", path=str(path.relative_to(HERE)))
    say(str(path))
    return path


def cmd_logcat(args) -> None:
    if args.clear:
        adb("logcat", "-c", check=False)
        say("logcat cleared")
        return
    pid = shell("pidof", PKG, check=False)
    filt = [] if args.all or not pid else ["--pid", pid]
    out = adb("logcat", "-d", "-v", "time", *filt, check=False).stdout.splitlines()
    for line in out[-args.n:]:
        say(line)


# ---------------------------------------------------------------------------
# the household device token (pairing)
# ---------------------------------------------------------------------------
#
# Preferences DataStore serializes to protobuf:
#
#   message PreferenceMap { map<string, Value> preferences = 1; }
#   message Value { oneof { bool 1; float 2; int32 3; int64 4; string 5;
#                           StringSet 6; double 7; bytes 8; } }
#
# A map entry is field 1 (wire type 2) holding key=field 1 (string) and
# value=field 2 (message). Everything the app stores under the keys this
# harness touches is a plain string, so patching one entry is: decode the
# top-level entries, swap the payload of the one whose key matches, re-encode.
# The app caches the file in memory at start, so a write is only safe with the
# app force-stopped — cmd_pair does that and relaunches.


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _read_varint(data: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        b = data[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7


def _pb_fields(data: bytes) -> list[tuple[int, int, bytes]]:
    """[(field_number, wire_type, payload)] — payload is the bytes for wire
    type 2, the raw varint/fixed value otherwise."""
    out, i = [], 0
    while i < len(data):
        key, i = _read_varint(data, i)
        fno, wt = key >> 3, key & 7
        if wt == 0:
            v, j = _read_varint(data, i)
            out.append((fno, wt, _varint(v)))
            i = j
        elif wt == 2:
            ln, i = _read_varint(data, i)
            out.append((fno, wt, data[i:i + ln]))
            i += ln
        elif wt == 5:
            out.append((fno, wt, data[i:i + 4])); i += 4
        elif wt == 1:
            out.append((fno, wt, data[i:i + 8])); i += 8
        else:
            raise ValueError(f"unsupported protobuf wire type {wt}")
    return out


def _pb_encode(fields: list[tuple[int, int, bytes]]) -> bytes:
    out = bytearray()
    for fno, wt, payload in fields:
        out += _varint((fno << 3) | wt)
        if wt == 2:
            out += _varint(len(payload))
        out += payload
    return bytes(out)


def _pb_string(fno: int, value: str) -> bytes:
    raw = value.encode("utf-8")
    return _varint((fno << 3) | 2) + _varint(len(raw)) + raw


def prefs_decode(blob: bytes) -> "dict[str, str]":
    """{key: string value} for every STRING preference in the blob. Entries
    holding another Value type are reported as None so a caller can tell
    "absent" from "not a string"."""
    out: dict[str, str] = {}
    for fno, wt, payload in _pb_fields(blob):
        if fno != 1 or wt != 2:
            continue
        key = value = None
        for ifno, iwt, ipayload in _pb_fields(payload):
            if ifno == 1 and iwt == 2:
                key = ipayload.decode("utf-8", "replace")
            elif ifno == 2 and iwt == 2:
                for vfno, vwt, vpayload in _pb_fields(ipayload):
                    if vfno == 5 and vwt == 2:
                        value = vpayload.decode("utf-8", "replace")
        if key is not None:
            out[key] = value
    return out


def prefs_patch(blob: bytes, updates: "dict[str, str]") -> bytes:
    """Return `blob` with each `updates` key set to that STRING value,
    replacing an existing entry in place and appending a new one."""
    entries = _pb_fields(blob)
    remaining = dict(updates)
    rebuilt: list[tuple[int, int, bytes]] = []
    for fno, wt, payload in entries:
        if fno == 1 and wt == 2:
            key = None
            for ifno, iwt, ipayload in _pb_fields(payload):
                if ifno == 1 and iwt == 2:
                    key = ipayload.decode("utf-8", "replace")
            if key in remaining:
                new_value = remaining.pop(key)
                payload = _pb_string(1, key) + _varint((2 << 3) | 2) + _varint(
                    len(_pb_string(5, new_value))) + _pb_string(5, new_value)
        rebuilt.append((fno, wt, payload))
    for key, value in remaining.items():
        inner = _pb_string(5, value)
        payload = _pb_string(1, key) + _varint((2 << 3) | 2) + _varint(len(inner)) + inner
        rebuilt.append((1, 2, payload))
    return _pb_encode(rebuilt)


def datastore_read() -> bytes | None:
    """The app's preferences blob, or None when it has never written one.
    `run-as` works because every APK at.py installs is a DEBUG build."""
    probe = adb("shell", "run-as", PKG, "ls", DATASTORE_REL, check=False).stdout
    if "No such file" in probe or "not debuggable" in probe or "unknown package" in probe:
        if "not debuggable" in probe or "unknown package" in probe:
            raise SystemExit(f"run-as {PKG} refused: {probe.strip()} (release build?)")
        return None
    r = adb("shell", "run-as", PKG, "base64", DATASTORE_REL, check=False)
    text = (r.stdout or "").strip()
    if not text or "not found" in text.lower():
        raise SystemExit(f"could not base64 {DATASTORE_REL}: {text[:200]!r}")
    return base64.b64decode("".join(text.split()))


def datastore_write(blob: bytes) -> None:
    """Overwrite the preferences file as the app's own uid. The app must be
    force-stopped first: DataStore holds the value in memory and would write
    its stale copy back over this one."""
    b64 = base64.b64encode(blob).decode("ascii")
    # `adb shell a b c` hands the device shell ONE command line, so a pipe or
    # a redirect written as separate argv entries is interpreted by the OUTER
    # shell (cwd /), not by the inner `sh -c`. Quote the inner command, and use
    # the absolute path so cwd never matters.
    r = adb("shell", f"run-as {PKG} sh -c 'echo {b64} | base64 -d > {DATASTORE_ABS}'", check=False)
    if r.returncode != 0 or (r.stdout or "").strip():
        raise SystemExit(f"writing {DATASTORE_ABS} failed: {r.stdout!r} {r.stderr!r}")
    back = datastore_read()
    if back != blob:
        raise SystemExit(f"{DATASTORE_REL} did not read back byte-identical "
                         f"({len(blob)} written, {0 if back is None else len(back)} read)")


def normalize_url(url: str) -> str:
    """ServerCredentials.normalize: trailing slashes and whitespace are not
    part of a server's identity."""
    return url.strip().rstrip("/")


def app_server_url() -> str | None:
    blob = datastore_read()
    return prefs_decode(blob).get(PREF_SERVER) if blob else None


def ft_device_token() -> str | None:
    """The throwaway run's household token, as ft.py recorded it AFTER its
    admin claim (runs/current.json → device_token)."""
    try:
        return (json.loads(FT_CURRENT.read_text(encoding="utf-8")) or {}).get("device_token")
    except (OSError, ValueError):
        return None


def app_device_token(server: str) -> str | None:
    """The token the app currently holds for `server`, read straight out of
    its DataStore. What it STORED is the only honest answer — the pairing
    field on screen shows what was typed, not what was kept."""
    blob = datastore_read()
    if not blob:
        return None
    tokens = json.loads(prefs_decode(blob).get(PREF_DEVICE_TOKENS) or "{}")
    return tokens.get(normalize_url(server))


def app_paired(server: str) -> bool:
    return bool(app_device_token(server))


def pair_via_datastore(server: str, token: str, relaunch: bool = True) -> None:
    """Write the token straight into the app's DataStore (force-stop → patch
    → relaunch). Three orders of magnitude more reliable than driving the
    pairing screen, and it is exactly what the screen writes."""
    shell("am", "force-stop", PKG, check=False)
    time.sleep(0.8)
    blob = datastore_read() or b""
    current = prefs_decode(blob)
    tokens = json.loads(current.get(PREF_DEVICE_TOKENS) or "{}")
    trusted = json.loads(current.get(PREF_TRUSTED) or "[]")
    clean = normalize_url(server)
    tokens[clean] = token
    if clean not in trusted:
        trusted.append(clean)
    datastore_write(prefs_patch(blob, {
        PREF_DEVICE_TOKENS: json.dumps(tokens, separators=(",", ":")),
        PREF_TRUSTED: json.dumps(trusted, separators=(",", ":")),
    }))
    say(f"datastore: {PREF_DEVICE_TOKENS}[{clean}] set  ({len(tokens)} server(s) paired)")
    if relaunch:
        shell("am", "start", "-W", "-n", ACTIVITY)
        time.sleep(1.5)


def pair_via_ui(token: str, server: str | None = None, timeout: float = 20.0) -> bool:
    """Paste into whichever pairing surface is on screen: the full-screen
    PairingScreen the shell raises when the server asks to be paired, or
    Settings → Connection → Household token. Returns False when neither is
    reachable (the caller decides whether that is fatal).

    Success is confirmed against the DataStore, not the screen: the
    Connection panel keeps its "Household token" heading after a successful
    pair, so a disappearing-node check would read as a failure there."""
    if not match(dump_tree(), "household token") and not wait_for("household token", 4):
        say("no pairing field on screen (drive to Settings > Connection, or let "
            "the server refuse a request, first)")
        return False
    fields = [n for n in dump_tree() if n.cls.endswith("EditText")]
    target = None
    for n in fields:
        if "household token" in (n.text or "").lower() or not (n.text or "").strip():
            target = n
    if target is None:
        say("no household-token field found")
        return False
    tap_xy(*target.center)
    time.sleep(0.4)
    input_text(token)
    time.sleep(0.3)
    hide_ime()
    if tap_match("pair", "text") is None:
        say("no 'pair' button")
        return False
    server = server or app_server_url()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server and app_paired(server):
            # Confirm what LANDED, not merely that something did: a soft
            # keyboard or `input text` can alter a token that carries
            # capitals or punctuation, and a non-empty value looks like
            # success right up until every request 401s.
            stored = app_device_token(server)
            if stored != token:
                say(f"paired, but the app stored {stored!r}, not the token given "
                    f"— use `pair --via datastore`")
                return False
            return True
        if not server and match(dump_tree(), "household token") == []:
            return True
        time.sleep(0.8)
    return False


def cmd_pair(args) -> None:
    token = args.token or ft_device_token()
    if not token:
        sys.exit("no token: pass --token, or run `ft.py up --with-core` so "
                 f"{FT_CURRENT} carries device_token")
    server = args.server or app_server_url() or f"http://{THROWAWAY}"
    if not server.startswith("http"):
        server = f"http://{server}"
    _safety.check_url(server, "the server to pair with")
    via = args.via
    if via in ("auto", "datastore"):
        try:
            pair_via_datastore(server, token, relaunch=not args.no_launch)
            log_action("pair", server=normalize_url(server), via="datastore", ok=True)
            say(f"paired {normalize_url(server)} via the datastore")
            return
        except SystemExit as e:
            if via == "datastore":
                raise
            say(f"datastore pairing unavailable ({e}); falling back to the UI")
    ok = pair_via_ui(token, server)
    log_action("pair", server=normalize_url(server), via="ui", ok=ok)
    if not ok:
        sys.exit("UI pairing did not complete")
    say(f"paired {normalize_url(server)} through the pairing screen")


def trust_if_asked(timeout: float = 8.0) -> bool:
    """The app asks "trust this server?" before it writes anything about a
    server picked in the switcher (ui/shell/ServerTrust.kt). Tolerant of an
    older APK that has no such dialog."""
    if not wait_for("trust this server", timeout):
        return False
    if tap_match("trust this server", "text") is None:
        return False
    say("confirmed the 'trust this server?' dialog")
    return True


def cmd_connect(args) -> None:
    hostport = args.url or THROWAWAY
    hostport = hostport.replace("http://", "").replace("https://", "").rstrip("/")
    _safety.check_url(hostport, "the server to connect to")
    nodes = dump_tree()
    if match(nodes, "add manually"):
        pass                                                         # picker already open
    elif match(nodes, "connect", "desc"):
        tap_xy(*match(nodes, "connect", "desc")[0].center)          # offline shell → connection dialog
    elif match(nodes, "switch server", "desc"):
        tap_xy(*match(nodes, "switch server", "desc")[0].center)    # topbar → connection dialog
    else:
        sys.exit("neither the picker, the offline 'connect' pill nor the topbar server switch is on screen")
    if not wait_for("add manually", 8):
        sys.exit("server picker did not open")
    fields = [n for n in dump_tree() if n.cls.endswith("EditText")]
    if not fields:
        sys.exit("no manual-entry field in the picker")
    tap_xy(*fields[-1].center)
    time.sleep(0.4)
    input_text(hostport)
    time.sleep(0.3)
    hide_ime()                      # the add button sits under the keyboard
    if tap_match("add", "text") is None:
        sys.exit("no 'add' button")
    # B1: the app now asks "trust this server?" and writes NOTHING until the
    # answer is yes. Tolerant of an older APK that never shows the dialog.
    trusted = trust_if_asked(8.0)
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        nodes = dump_tree()
        if match(nodes, "switch server", "desc") and not match(nodes, "add manually"):
            log_action("connect", target=hostport, ok=True, trusted=trusted)
            say(f"connected to {hostport}" + ("  (trusted)" if trusted else ""))
            _connect_pair(args, hostport)
            return
        err = [n for n in nodes if "couldn't reach" in n.text]
        if err:
            log_action("connect", target=hostport, ok=False, error=err[0].text)
            sys.exit(err[0].text)
        time.sleep(0.8)
    log_action("connect", target=hostport, ok=False, error="timeout")
    sys.exit(f"connect to {hostport} did not complete in {args.timeout}s")


def _connect_pair(args, hostport: str) -> None:
    """`connect` ends with the app able to LOAD data, which since the device
    tier landed means paired. `--no-pair` leaves the phone unpaired (to
    check the pairing screen); `--token` overrides the value ft.py
    recorded."""
    if getattr(args, "no_pair", False):
        return
    server = f"http://{hostport}"
    token = getattr(args, "token", None) or (ft_device_token() if hostport == THROWAWAY else None)
    if not token:
        say(f"not pairing: no device token for {hostport} "
            "(pass --token, or run ft.py up --with-core; --no-pair silences this)")
        return
    if app_paired(server):
        say(f"already paired with {normalize_url(server)}")
        return
    pair_via_datastore(server, token)
    log_action("pair", server=normalize_url(server), via="datastore", ok=True, during="connect")
    say(f"paired {normalize_url(server)} (device token from ft.py or --token)")


# ---------------------------------------------------------------------------
# swipe / notification shade / push
# ---------------------------------------------------------------------------

FIXTURE_DIR = RUNS / "fixtures"          # cached push fixtures (deterministic, tiny)
DEVICE_ROOTS = ("/sdcard/", "/storage/", "/data/", "/mnt/")


def screen_size() -> tuple[int, int]:
    """`wm size` → (w, h); the override wins when `wm size WxH` was used."""
    out = shell("wm", "size", check=False)
    m = re.search(r"Override size: (\d+)x(\d+)", out) or re.search(r"Physical size: (\d+)x(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else (1080, 2400)


def swipe_xy(x0: int, y0: int, x1: int, y1: int, ms: int = 300) -> None:
    shell("input", "swipe", str(x0), str(y0), str(x1), str(y1), str(ms))


def swipe_dir(direction: str, start: tuple[int, int] | None = None, dist: int | None = None,
              ms: int = 300) -> tuple[int, int, int, int]:
    """A swipe in the FINGER's travel direction (`up` = finger moves up =
    content scrolls forward). Without --at/--on the start point sits in
    the lower/upper third (or at the side edge), so a bare `swipe up`
    pages a list."""
    w, h = screen_size()
    if dist is None:
        dist = int(h * 0.375) if direction in ("up", "down") else int(w * 0.65)
    if start is None:
        start = {"up": (w // 2, int(h * 0.70)), "down": (w // 2, int(h * 0.33)),
                 "left": (int(w * 0.85), h // 2), "right": (int(w * 0.15), h // 2)}[direction]
    dx, dy = {"up": (0, -dist), "down": (0, dist), "left": (-dist, 0), "right": (dist, 0)}[direction]
    x0, y0 = start
    x1 = min(max(x0 + dx, 8), w - 8)
    y1 = min(max(y0 + dy, 8), h - 8)
    swipe_xy(x0, y0, x1, y1, ms)
    return x0, y0, x1, y1


def device_path(p: str) -> str:
    """Repair a device path that Git Bash rewrote (`/sdcard/x` →
    `C:/Program Files/Git/sdcard/x`) before python ever saw it, and accept
    a bare folder name (`Download` → `/sdcard/Download`). Run under
    MSYS_NO_PATHCONV=1 to avoid the rewrite in the first place; at.py
    itself calls adb without a shell, so nothing downstream mangles it."""
    p = p.replace("\\", "/")
    for root in DEVICE_ROOTS:
        i = p.find(root)
        if i > 0:
            p = p[i:]
            break
    if not p.startswith("/"):
        p = "/sdcard/" + p.strip("/")
    return p.rstrip("/") or "/sdcard"


def storage_path(p: str) -> str:
    """MediaStore stores /storage/emulated/0/…, not the /sdcard symlink."""
    return re.sub(r"^/sdcard/", "/storage/emulated/0/", p)


def media_scan(remote: str) -> dict:
    """Ask MediaStore to index `remote`: the legacy MEDIA_SCANNER_SCAN_FILE
    broadcast first (still honoured on the API 35
    emulator), then the MediaProvider `scan_file` call as a fallback, and
    report whether a files row exists afterwards."""
    stored = storage_path(remote)
    res: dict = {"broadcast": None, "scan_file": None, "indexed": False}
    r = adb("shell", "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
            "-d", f"file://{remote}", check=False)
    res["broadcast"] = (r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr).strip() else "?"
    for attempt in range(2):
        time.sleep(0.8)
        q = adb("shell", "content", "query", "--uri", "content://media/external/file",
                "--projection", "_id:_data", "--where", f"\"_data='{stored}'\"", check=False).stdout
        if "_data=" in q:
            res["indexed"] = True
            res["row"] = q.strip().splitlines()[0]
            break
        if attempt == 0:
            r2 = adb("shell", "content", "call", "--uri", "content://media/", "--method", "scan_file",
                     "--arg", stored, check=False)
            res["scan_file"] = (r2.stdout or r2.stderr).strip()[:200]
    return res


def cmd_swipe(args) -> None:
    if args.xy:
        x0, y0, x1, y1 = args.xy
        swipe_xy(x0, y0, x1, y1, args.ms)
    else:
        if not args.direction:
            sys.exit("swipe needs a direction (up|down|left|right) or --xy X0 Y0 X1 Y1")
        start = None
        if args.on:
            hits = match(dump_tree(), args.on, selector_kind(args))
            if not hits:
                sys.exit(f"no node matches {args.on!r}")
            start = hits[0].center
        elif args.at:
            start = tuple(args.at)
        x0, y0, x1, y1 = swipe_dir(args.direction, start, args.dist, args.ms)
    log_action("swipe", frm=[x0, y0], to=[x1, y1], ms=args.ms, on=args.on, direction=args.direction)
    say(f"swiped {x0},{y0} -> {x1},{y1} ({args.ms} ms)")
    time.sleep(0.6)


def shade_open(nodes: list[Node] | None = None) -> bool:
    """The shade's systemui window is in the uiautomator dump only while it
    is up (notification_panel / notification_stack_scroller ids)."""
    return any("com.android.systemui:id/notification" in n.rid for n in (nodes if nodes is not None else dump_tree()))


def shade_state() -> str:
    """'open' (shade in the dump), 'closed' (dump fine, no shade) or 'busy'
    (the dump failed on idle — on API 35 the shade's media player seekbar
    keeps the UI non-idle while PLAYING, so the shade cannot be read at all
    until playback pauses; the shade itself is most likely open)."""
    nodes = dump_tree()
    if not nodes and dump_busy():
        return "busy"
    return "open" if shade_open(nodes) else "closed"


def shade_expand(timeout: float = 12.0) -> str:
    """`cmd statusbar expand-notifications`, then poll until the shade is
    really in the tree (it lands 1–3 s later on the API 35 emulator; a
    fixed sleep raced it). Returns shade_state(): 'open', 'busy' (expanded
    but unreadable while media plays — `notif tap` then uses cached
    positions) or 'closed' (never appeared). Leaves the app hidden until
    shade_collapse() — an open shade also hides the app from `at.py wait`."""
    st = shade_state()
    if st != "closed":
        return st
    shell("cmd", "statusbar", "expand-notifications", check=False)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.5)
        st = shade_state()
        if st != "closed":
            return st
    return "closed"


def shade_collapse(timeout: float = 4.0) -> bool:
    shell("cmd", "statusbar", "collapse", check=False)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.4)
        st = shade_state()
        if st == "closed":
            return True
        if st == "busy":
            # The app itself dumps fine while playing; a busy dump right after
            # a collapse means the shade is still animating away.
            continue
    return False


def shade_nodes() -> list[Node]:
    """Labelled nodes while the shade is open: the media player (API 35:
    header_title / header_artist, actionPlayPause desc Play|Pause,
    actionPrev 'Previous track', actionNext 'Next track', a SeekBar),
    notification rows and the quick-settings tiles. Every successful read
    refreshes the position cache used while the shade is busy."""
    full = dump_tree()
    nodes = [n for n in full if (n.text or n.desc) and "inputmethod" not in n.rid]
    if nodes and shade_open(full):
        shade_cache_update(nodes)
    return nodes


# ── position cache: the shade cannot be dumped while media PLAYS (seekbar
# keeps the UI busy), but the media player's layout does not move between
# paused and playing, so positions read while paused are reused for
# `notif tap Pause` / `Next track` during playback.
SHADE_CACHE = RUNS / "shade-cache.json"
MEDIA_ALIASES = {
    "actionPlayPause": ("pause", "play", "play/pause", "playpause", "toggle"),
    "actionNext": ("next", "next track", "skip"),
    "actionPrev": ("previous", "prev", "previous track"),
    "header_title": ("title", "media title"),
}


def shade_cache_update(nodes: list[Node]) -> None:
    entries = {}
    for n in nodes:
        if "com.android.systemui:id/" not in n.rid or not (n.text or n.desc or n.clickable):
            continue
        tail = n.rid.rsplit("/", 1)[-1]
        if tail in entries:
            continue
        entries[tail] = {"x": n.center[0], "y": n.center[1], "text": n.text, "desc": n.desc}
    if entries:
        RUNS.mkdir(parents=True, exist_ok=True)
        SHADE_CACHE.write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds"),
                                           "serial": SERIAL, "entries": entries}, indent=1), encoding="utf-8")


def shade_cache_lookup(query: str) -> tuple[str, dict, str] | None:
    """(rid tail, entry, cached-at) for a query matched against the cached
    text / desc / rid tail / media aliases."""
    if not SHADE_CACHE.exists():
        return None
    doc = json.loads(SHADE_CACHE.read_text(encoding="utf-8"))
    q = query.strip().lower()
    entries = doc.get("entries", {})
    for tail, e in entries.items():
        if q in (e.get("text", "").lower(), e.get("desc", "").lower(), tail.lower()):
            return tail, e, doc.get("at", "?")
    for tail, aliases in MEDIA_ALIASES.items():
        if q in aliases and tail in entries:
            return tail, entries[tail], doc.get("at", "?")
    return None


STATE_NAMES = {0: "none", 1: "stopped", 2: "paused", 3: "playing", 6: "buffering", 7: "error", 8: "connecting"}


def media_session_state() -> dict:
    """dumpsys media_session → every session owned by the app from the
    'Sessions Stack' section: active flag + PlaybackState (`STOPPED(1)`,
    `PAUSED(2)`, `PLAYING(3)`, …) + position. A session whose track ended
    reads STOPPED and its media notification is already gone."""
    out = shell("dumpsys", "media_session", check=False)
    res = {"pkg": PKG, "sessions": []}
    cur: dict | None = None
    for line in out.splitlines():
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if indent == 4 and f"{PKG}/" in stripped and "userId" in stripped and not stripped.startswith("Media button"):
            cur = {"head": stripped[:120], "state": None, "state_name": "?", "active": None, "position_ms": None}
            res["sessions"].append(cur)
            continue
        if cur is None:
            continue
        if indent <= 4:
            cur = None
            continue
        m = re.search(r"state=PlaybackState \{state=([A-Z_]+)\((\d+)\)", stripped)
        if m:
            cur["state"] = int(m.group(2))
            cur["state_name"] = STATE_NAMES.get(cur["state"], m.group(1).lower())
            pos = re.search(r"position=(-?\d+)", stripped)
            cur["position_ms"] = int(pos.group(1)) if pos else None
        elif stripped.startswith("active="):
            cur["active"] = stripped.split("=", 1)[1]
    return res


def cmd_notif(args) -> None:
    verb = args.verb
    if verb == "open":
        st = shade_expand()
        log_action("notif", verb="open", state=st)
        say({"open": "shade expanded", "busy": "shade expanded (unreadable while media plays: dump busy)",
             "closed": "expand sent but the shade never appeared in the tree"}[st])
        sys.exit(0 if st != "closed" else 1)
    if verb == "close":
        ok = shade_collapse()
        log_action("notif", verb="close", ok=ok)
        say("shade collapsed" if ok else "collapse sent but systemui nodes are still in the tree")
        return
    if verb == "media":
        st = media_session_state()
        log_action("notif", verb="media", sessions=st["sessions"])
        if not st["sessions"]:
            say(f"no media session for {PKG}")
            sys.exit(1)
        for s in st["sessions"]:
            say(f"{PKG}: state={s['state']} ({s['state_name']}) active={s['active']} "
                f"position={s['position_ms']} ms  [{s['head']}]")
        return
    if verb == "list":
        st = shade_expand()
        if st == "closed":
            sys.exit("the shade never appeared in the tree")
        if st == "busy":
            say("shade is open but cannot be dumped while media plays (uiautomator: could not get idle state)")
            cached = json.loads(SHADE_CACHE.read_text(encoding="utf-8")) if SHADE_CACHE.exists() else None
            if cached:
                say(f"cached positions from {cached['at']}:")
                for tail, e in cached["entries"].items():
                    if e.get("text") or e.get("desc"):
                        say(f"  {tail:24} text={e['text']!r} desc={e['desc']!r} @{e['x']},{e['y']}")
            log_action("notif", verb="list", state="busy", cached=bool(cached))
            sys.exit(2)
        nodes = shade_nodes()
        for n in nodes:
            say(str(n))
        say(f"-- {len(nodes)} labelled nodes in the shade (`at.py notif close` before driving the app again)")
        log_action("notif", verb="list", count=len(nodes))
        return
    if verb in ("tap", "dismiss"):
        if not args.query:
            sys.exit(f"notif {verb} needs the text / contentDescription to look for")
        st = shade_expand()
        if st == "closed":
            sys.exit("the shade never appeared in the tree")
        kind = selector_kind(args)
        hits = match(shade_nodes(), args.query, kind) if st == "open" else []
        source = "live"
        if hits:
            n = hits[args.index] if len(hits) > args.index else hits[0]
            x, y, label = n.center[0], n.center[1], str(n)
        else:
            found = shade_cache_lookup(args.query)
            if not found:
                log_action("notif", verb=verb, query=args.query, ok=False, state=st)
                say(f"no notification node matches {args.query!r}"
                    + (" and nothing cached for it (read the shade once while paused: `at.py notif list`)"
                       if st == "busy" else "; `at.py notif list` shows what is there"))
                sys.exit(1)
            tail, e, at_ = found
            x, y, label = e["x"], e["y"], f"{tail} (cached {at_}; text={e['text']!r} desc={e['desc']!r})"
            source = "cache"
            say(f"shade busy (media playing): using the cached position of {tail}")
        if verb == "tap":
            tap_xy(x, y)
            say(f"tapped {label}")
        else:
            w, _ = screen_size()
            swipe_xy(int(w * 0.12), y, int(w * 0.95), y, 200)
            say(f"dismissed (swiped right at y={y}) {label}")
        time.sleep(0.8)
        log_action("notif", verb=verb, query=args.query, hit=label, xy=[x, y], ok=True, source=source)
        if args.collapse:
            shade_collapse()
        return
    sys.exit(f"unknown notif verb {verb!r}")


def cmd_push(args) -> None:
    if args.fixture:
        sys.path.insert(0, str(HERE / "fixtures"))
        from build_fixtures import build_push_fixture   # noqa: E402

        local = build_push_fixture(args.fixture, FIXTURE_DIR)
    elif args.file:
        local = Path(args.file).resolve()
    else:
        sys.exit("push needs a local file or --fixture <kind>")
    if not local.is_file():
        sys.exit(f"no such file: {local}")
    remote_dir = device_path(args.to)
    remote = f"{remote_dir}/{args.name or local.name}"
    shell("mkdir", "-p", remote_dir, check=False)
    r = adb("push", str(local), remote, check=False, timeout=300)
    if r.returncode != 0:
        sys.exit(f"adb push failed: {(r.stdout + r.stderr).strip()[-400:]}")
    scan = None if args.no_scan else media_scan(remote)
    size = shell("stat", "-c", "%s", remote, check=False)
    log_action("push", local=str(local), remote=remote, bytes=int(size) if size.isdigit() else None,
               scan=scan, fixture=args.fixture)
    say(f"pushed {local.name} ({local.stat().st_size} B) -> {remote}"
        + ("" if scan is None else f"; media scan: {'indexed' if scan['indexed'] else 'NOT indexed'}"
           + (f" ({scan['row']})" if scan.get("row") else "")))
    if scan is not None and not scan["indexed"]:
        say(f"  broadcast: {scan['broadcast']}; scan_file: {scan['scan_file']}")


# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("boot"); p.add_argument("--window", action="store_true"); p.set_defaults(fn=cmd_boot)
    sub.add_parser("stop").set_defaults(fn=cmd_stop)
    sub.add_parser("build").set_defaults(fn=cmd_build)
    p = sub.add_parser("install"); p.add_argument("--build", action="store_true"); p.set_defaults(fn=cmd_install)
    p = sub.add_parser("launch"); p.add_argument("--clear", action="store_true"); p.set_defaults(fn=cmd_launch)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("tree"); p.add_argument("--all", action="store_true"); p.set_defaults(fn=cmd_tree)

    def selector(p, optional_query=False):
        p.add_argument("query", **({"nargs": "?", "default": ""} if optional_query else {}))
        g = p.add_mutually_exclusive_group()
        for k in ("desc", "id", "text", "cls"):
            g.add_argument(f"--{k}", action="store_true")

    p = sub.add_parser("find"); selector(p); p.set_defaults(fn=cmd_find)
    p = sub.add_parser("tap"); selector(p, optional_query=True)
    p.add_argument("--index", type=int, default=0); p.add_argument("--xy", type=int, nargs=2); p.set_defaults(fn=cmd_tap)
    p = sub.add_parser("type"); p.add_argument("text"); p.add_argument("--clear", action="store_true")
    p.add_argument("--done", action="store_true", help="hide the keyboard afterwards"); p.set_defaults(fn=cmd_type)
    sub.add_parser("hide-keyboard").set_defaults(fn=cmd_hide_keyboard)
    p = sub.add_parser("key"); p.add_argument("key"); p.set_defaults(fn=cmd_key)
    p = sub.add_parser("wait"); selector(p); p.add_argument("--timeout", type=float, default=10); p.add_argument("--gone", action="store_true"); p.set_defaults(fn=cmd_wait)
    p = sub.add_parser("shot"); p.add_argument("label", nargs="?"); p.set_defaults(fn=cmd_shot)
    p = sub.add_parser("logcat"); p.add_argument("--n", type=int, default=100); p.add_argument("--clear", action="store_true"); p.add_argument("--all", action="store_true"); p.set_defaults(fn=cmd_logcat)
    p = sub.add_parser("connect", help="pick a server in the switcher, confirm the trust dialog "
                                       "and (unless --no-pair) pair the app with its device token")
    p.add_argument("url", nargs="?", help="HOST:PORT as the emulator sees it (default: ft.py's throwaway)")
    p.add_argument("--timeout", type=float, default=20)
    p.add_argument("--no-pair", action="store_true",
                   help="stop after connecting: leave the phone UNPAIRED (to check the "
                        "pairing screen). Default: pair with ft.py's current.json device_token.")
    p.add_argument("--token", help="household device token to pair with (default: ft.py's current.json)")
    p.set_defaults(fn=cmd_connect)

    p = sub.add_parser("pair", help="give the installed app a household device token without "
                                    "hand-driving the pairing screen",
                       description=(
                           "Writes device_tokens[<server>] into the app's own DataStore "
                           "(force-stop -> patch the preferences protobuf as the app's uid via "
                           "run-as -> relaunch), which is exactly what the pairing screen writes. "
                           "--via ui pastes into the on-screen pairing field instead (the "
                           "flow a person uses); --via auto falls back to it."))
    p.add_argument("--token", help="the household token (default: ft.py's current.json device_token)")
    p.add_argument("--server", help="server URL the token belongs to (default: the app's current server)")
    p.add_argument("--via", choices=["auto", "datastore", "ui"], default="auto")
    p.add_argument("--no-launch", action="store_true", help="datastore: do not relaunch the app afterwards")
    p.set_defaults(fn=cmd_pair)

    p = sub.add_parser("swipe", help="input swipe in the finger's direction, or raw --xy")
    p.add_argument("direction", nargs="?", choices=["up", "down", "left", "right"])
    p.add_argument("--on", metavar="TEXT", help="start on the node matching TEXT (see --desc/--text/--cls)")
    g = p.add_mutually_exclusive_group()
    for k in ("desc", "id", "text", "cls"):
        g.add_argument(f"--{k}", action="store_true")
    p.add_argument("--at", type=int, nargs=2, metavar=("X", "Y"), help="start point (default: lower/upper third)")
    p.add_argument("--dist", type=int, help="travel in px (default 37.5%% of height / 65%% of width)")
    p.add_argument("--xy", type=int, nargs=4, metavar=("X0", "Y0", "X1", "Y1"), help="raw swipe, ignores direction")
    p.add_argument("--ms", type=int, default=300)
    p.set_defaults(fn=cmd_swipe)

    p = sub.add_parser("notif", help="notification shade: open|close|list|media|tap TEXT|dismiss TEXT")
    p.add_argument("verb", choices=["open", "close", "list", "media", "tap", "dismiss"])
    p.add_argument("query", nargs="?", default="")
    g = p.add_mutually_exclusive_group()
    for k in ("desc", "id", "text", "cls"):
        g.add_argument(f"--{k}", action="store_true")
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--collapse", action="store_true", help="collapse the shade afterwards (tap/dismiss)")
    p.set_defaults(fn=cmd_notif)

    p = sub.add_parser("push", help="adb push a file to the device and index it in MediaStore")
    p.add_argument("file", nargs="?", help="local file (or use --fixture)")
    p.add_argument("--fixture", help="generate + push a tiny fixture: hearth_01..06 / cellar_01..06 (tagged mp3), txt, png, jpg, mp4")
    p.add_argument("--to", default="/sdcard/Download", help="device folder (default /sdcard/Download; Music, Movies, DCIM/Camera…)")
    p.add_argument("--name", help="remote file name (default: the local name)")
    p.add_argument("--no-scan", action="store_true", help="skip the MEDIA_SCANNER broadcast / scan_file call")
    p.set_defaults(fn=cmd_push)

    args = ap.parse_args()
    if args.cmd not in ("boot", "build", "status") and not device_present():
        sys.exit(f"{SERIAL} not attached; run `at.py boot`")
    args.fn(args)


if __name__ == "__main__":
    main()
