"""What was using the disk when the house stalled.

The house's disk goes busy for half a minute and everything waits; nobody
can see which part of the house is reading (on a Windows PC Domovoi runs in
a private Linux system nobody can open a terminal in). So the server notes it
itself.

A thread of its own (never the event loop, never a subprocess) takes a light
sample every :data:`SAMPLE_SEC` and looks every :data:`TICK_SEC` for trouble:
the loop's heartbeat :data:`FREEZE_SEC` late, or the disk's I/O pressure at
:data:`STALL_PRESSURE` or more. When trouble starts it samples again, notes
who is waiting for the disk, and when it ends (or the watchdog is about to
restart the core) writes one record: what changed since the sample before.
The Health page shows it with the freeze details (:mod:`domovoi.freeze_report`).

Everything read is a file the kernel keeps in memory (``/proc``,
``/sys/fs/cgroup``), readable without root, so sampling never waits on the
disk. Writing the record does, on a third thread. Where a file is missing or
refused (not Linux, no cgroup v2, no accounting) that part is left out.

A record holds counts and program, service and job names: no file names, no
people.
"""

from __future__ import annotations

import collections
import contextlib
import functools
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

log = logging.getLogger(__name__)

#: The baseline sample's period.
SAMPLE_SEC = 30.0
#: How often trouble is looked for (one small read).
TICK_SEC = 2.0
#: The loop's heartbeat this late is a freeze worth a record.
FREEZE_SEC = 10.0
#: I/O pressure ("full" over 10 s) this high, twice running, is a disk stall.
STALL_PRESSURE = 40.0
#: Trouble gone this long ends the record.
CLEAR_SEC = 10.0
#: A record is closed after this long even if the trouble goes on.
MAX_EPISODE_SEC = 600.0
#: A busy disk shorter than this, with no freeze, isn't worth a record.
MIN_BUSY_SEC = 10.0
#: Records kept.
MAX_RECORDS = 20
#: Control groups read per sample.
MAX_GROUPS = 96
#: Threads looked at for who is waiting on the disk.
MAX_THREADS = 4000
#: The most read from the record file.
MAX_FILE_BYTES = 512 * 1024


def records_path() -> Path:
    return Path.home() / ".domovoi" / "logs" / "disk-activity.json"


# ─── what Domovoi itself is doing ────────────────────────────────────────

_jobs: dict[str, str] = {}
_jobs_lock = threading.Lock()


def set_job(key: str, words: str | None) -> None:
    """``words`` (a job's name; never a file or a person) is what ``key``
    is doing now; None: nothing."""
    with _jobs_lock:
        if words is None:
            _jobs.pop(key, None)
        else:
            _jobs[key] = words[:120]


@contextlib.contextmanager
def job(name: str) -> Iterator[None]:
    """A background job runs for the length of this block."""
    set_job(name, name)
    try:
        yield
    finally:
        set_job(name, None)


def noted(name: str) -> Callable:
    """An ``async def`` that is a background job called ``name``."""
    def wrap(fn: Callable) -> Callable:
        @functools.wraps(fn)
        async def run(*args: Any, **kwargs: Any) -> Any:
            with job(name):
                return await fn(*args, **kwargs)
        return run

    return wrap


def running_jobs() -> list[str]:
    with _jobs_lock:
        out = sorted(_jobs.values())
    # Jobs that keep their own state, asked only when they are loaded.
    for module, words in (("domovoi.house_backup.jobs", "a house backup or restore"),
                          ("domovoi.kit_builder.jobs", "building an offline kit")):
        busy = getattr(sys.modules.get(module), "busy", None)
        with contextlib.suppress(Exception):
            if busy is not None and busy():
                out.append(words)
    return out[:30]


# ─── reading ─────────────────────────────────────────────────────────────


def _read(path: Path, limit: int = 65536) -> str:
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def _numbers(text: str) -> dict[str, int]:
    """``name value`` lines (vmstat, memory.stat) and ``Name: value kB``."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.replace(":", " ").split()
        if len(parts) >= 2 and parts[1].isdigit():
            out[parts[0]] = int(parts[1])
    return out


def pressure(proc: Path, what: str) -> dict[str, float]:
    """``{"some10", "some60", "full10", "full60"}`` from PSI, or ``{}``."""
    out: dict[str, float] = {}
    for line in _read(proc / "pressure" / what).splitlines():
        parts = line.split()
        if not parts or parts[0] not in ("some", "full"):
            continue
        for part in parts[1:]:
            name, _, value = part.partition("=")
            if name in ("avg10", "avg60"):
                with contextlib.suppress(ValueError):
                    out[parts[0] + name[3:]] = float(value)
    return out


def _disk_bytes(proc: Path) -> tuple[int, int] | None:
    """Bytes (read, written) by the whole disks, partitions left out."""
    read = written = 0
    seen: list[str] = []
    for line in _read(proc / "diskstats").splitlines():
        parts = line.split()
        if len(parts) < 10:
            continue
        name = parts[2]
        if name.startswith(("loop", "ram", "zram", "dm-", "sr", "fd")) or any(
                name.startswith(whole) for whole in seen):
            continue
        with contextlib.suppress(ValueError):
            read += int(parts[5]) * 512
            written += int(parts[9]) * 512
            seen.append(name)
    return (read, written) if seen else None


_UNITS = {
    "domovoi-core.service": "Domovoi",
    "domovoi-web.service": "the dashboard",
    "ollama.service": "the AI engine (Ollama)",
    "docker.service": "Docker itself",
    "containerd.service": "Docker itself",
    "systemd-journald.service": "the system log",
}
_PROGRAMS = {"postgres": "the database", "mpd": "a music player", "tor": "Tor"}
#: Domovoi's own, named in the record when the system doesn't count them.
_OURS = ("Domovoi", "the dashboard", "the AI engine (Ollama)", "the database")


def _group_name(entry: Path, proc: Path) -> str:
    name = entry.name
    if name in _UNITS:
        return _UNITS[name]
    if name.startswith("docker-") or entry.parent.name == "docker":
        for pid in _read(entry / "cgroup.procs", 4096).split()[:5]:
            comm = _read(proc / pid / "comm", 64).strip()
            if comm:
                return _PROGRAMS.get(comm, f"a container ({comm})")
        return "a container"
    # "syncthing@alice.service": the part after "@" can be an account's name.
    return name.removesuffix(".service").removesuffix(".scope").split("@")[0][:60]


def _group_dirs(cgroup: Path) -> list[Path]:
    """Services and containers. ``domovoi.slice`` first: the core, the
    dashboard and the AI engine are put there (scripts/linux/memory-limits.sh),
    so the cap never cuts them."""
    found: list[Path] = []

    def scan(parent: Path, depth: int) -> None:
        try:
            with os.scandir(parent) as entries:
                dirs = sorted((e.name, e.path) for e in entries if e.is_dir())
        except OSError:
            return
        for name, path in dirs:
            if name.endswith((".service", ".scope")) or parent.name == "docker":
                found.append(Path(path))
            elif name.endswith(".slice") and depth < 2:
                scan(Path(path), depth + 1)

    for top in ("domovoi.slice", "docker", "system.slice"):
        scan(cgroup / top, 0)
    return found[:MAX_GROUPS]


def _groups(cgroup: Path, proc: Path) -> dict[str, dict[str, int]]:
    """Per service and container: bytes read and written (where the kernel
    counts them; ``uncounted`` says for how many it doesn't) and pages of
    files read again after being dropped."""
    out: dict[str, dict[str, int]] = {}
    for entry in _group_dirs(cgroup):
        got: collections.Counter[str] = collections.Counter()
        counted = False
        try:
            text = (entry / "io.stat").read_text(encoding="utf-8", errors="replace")
            counted = True       # an empty file: counted, and nothing yet
        except OSError:
            text = ""
        if counted:
            got["rbytes"] += 0
            got["wbytes"] += 0
        for line in text.splitlines():
            for part in line.split()[1:]:
                key, _, value = part.partition("=")
                if key in ("rbytes", "wbytes") and value.isdigit():
                    got[key] += int(value)
        stat = _numbers(_read(entry / "memory.stat"))
        for key in ("workingset_refault_file", "pgmajfault"):
            if key in stat:
                got[key] = stat[key]
        total = out.setdefault(_group_name(entry, proc), {})
        for key, value in got.items():
            total[key] = total.get(key, 0) + value
        if not counted:
            total["uncounted"] = total.get("uncounted", 0) + 1
    return out


def _own_io(proc: Path) -> dict[str, dict[str, int]]:
    """This process and its helpers (their counts are readable to us)."""
    pids = [str(os.getpid())]
    try:
        with os.scandir(proc / "self" / "task") as tasks:
            for task in tasks:
                pids += _read(Path(task.path) / "children", 4096).split()
    except OSError:
        pass
    out: dict[str, dict[str, int]] = {}
    for n, pid in enumerate(pids[:40]):
        io = _numbers(_read(proc / pid / "io", 4096))
        if "read_bytes" not in io:
            continue
        name = "Domovoi itself" if n == 0 else (_read(proc / pid / "comm", 64).strip() or "a helper")
        out[f"{pid} {name}"] = {"rbytes": io["read_bytes"], "wbytes": io.get("write_bytes", 0)}
    return out


def waiting_on_disk(proc: Path) -> list[str]:
    """Programs with a thread in uninterruptible wait (state D): almost
    always the disk."""
    found: collections.Counter[str] = collections.Counter()
    looked = 0
    try:
        with os.scandir(proc) as entries:
            pids = [e.path for e in entries if e.name.isdigit()]
    except OSError:
        return []
    for pid in pids:
        try:
            with os.scandir(Path(pid) / "task") as tasks:
                stats = [Path(t.path) / "stat" for t in tasks]
        except OSError:
            stats = [Path(pid) / "stat"]
        name = ""
        for path in stats:
            looked += 1
            if looked > MAX_THREADS:
                break
            head, _, tail = _read(path, 512).rpartition(")")
            if tail.split()[:1] != ["D"]:
                continue
            # The program's name, not the thread's.
            name = name or _read(Path(pid) / "comm", 64).strip() or head.partition("(")[2]
            if name and not name.startswith("kworker"):
                found[name] += 1
        if looked > MAX_THREADS:
            break
    return [f"{name} x{count}" if count > 1 else name for name, count in found.most_common(12)]


def sample(proc: Path, cgroup: Path) -> dict[str, Any]:
    mem = _numbers(_read(proc / "meminfo"))
    vm = _numbers(_read(proc / "vmstat"))
    return {
        "io": pressure(proc, "io"),
        "memory": pressure(proc, "memory"),
        "mem_kb": {k: mem[k] for k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree") if k in mem},
        "vm": {k: vm[k] for k in ("pswpin", "pswpout", "pgmajfault", "workingset_refault_file") if k in vm},
        "disk": _disk_bytes(proc),
        "groups": _groups(cgroup, proc),
        "own": _own_io(proc),
    }


def _delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    return {k: max(0, after[k] - before.get(k, 0)) for k in after}


def changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What happened between two samples."""
    disk = None
    if before.get("disk") and after.get("disk"):
        disk = [max(0, a - b) for b, a in zip(before["disk"], after["disk"])]
    out: dict[str, Any] = {"mem_kb": after.get("mem_kb", {}), "disk": disk,
                           "vm": _delta(before.get("vm", {}), after.get("vm", {}))}
    out["uncounted"] = sorted(n for n, c in after.get("groups", {}).items() if c.get("uncounted"))
    out["counted_any"] = any("rbytes" in c for c in after.get("groups", {}).values())
    for key in ("groups", "own"):
        rows: dict[str, dict[str, int]] = {}
        for name, counts in after.get(key, {}).items():
            # A helper that started in between counts from nothing.
            moved = _delta(before.get(key, {}).get(name, {}), counts)
            # "own" is keyed by "pid name": helpers of one name are added up.
            total = rows.setdefault(name.split(" ", 1)[1] if key == "own" else name, {})
            for k, v in moved.items():
                if v and k != "uncounted":
                    total[k] = total.get(k, 0) + v
        out[key] = {n: c for n, c in rows.items() if c}
    return out


# ─── the recorder ────────────────────────────────────────────────────────


class Recorder:
    """:meth:`tick` is one look (the thread calls it); the clock and every
    path are injectable."""

    def __init__(self, *, loop_age: Callable[[], float | None] = lambda: None,
                 proc: Path = Path("/proc"), cgroup: Path = Path("/sys/fs/cgroup"),
                 out: Path | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._loop_age = loop_age
        self._proc = proc
        self._cgroup = cgroup
        self._out = out
        self._clock = clock
        self._lock = threading.RLock()
        self._base: tuple[float, dict[str, Any]] | None = None
        self._episode: dict[str, Any] | None = None
        self._busy_looks = 0
        self._stop = threading.Event()
        self._writer: threading.Thread | None = None
        self._pending: list[dict[str, Any]] = []
        self._pending_lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._run, name="disk-activity", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 — the recorder must not die
                log.debug("disk activity: %s", type(e).__name__)
            if self._stop.wait(TICK_SEC):
                return

    def tick(self) -> None:
        with self._lock:
            now = self._clock()
            age = self._loop_age()
            frozen = age is not None and age >= FREEZE_SEC
            io = pressure(self._proc, "io")
            self._busy_looks = self._busy_looks + 1 if io.get("full10", 0.0) >= STALL_PRESSURE else 0
            stalled = self._busy_looks >= 2
            if self._episode is None:
                if frozen or stalled:
                    self._open(now, age if frozen else None)
                elif self._base is None or now - self._base[0] >= SAMPLE_SEC:
                    self._base = (now, sample(self._proc, self._cgroup))
                return
            e = self._episode
            self._note_memory(e, _numbers(_read(self._proc / "meminfo")))
            e["peak_io_full10"] = max(e["peak_io_full10"], io.get("full10", 0.0))
            if frozen:
                e["froze_sec"] = max(e["froze_sec"], int(age))
            if frozen or io.get("full10", 0.0) >= STALL_PRESSURE:
                e["clear_at"] = None
                self._note_waiting(e)
            elif e["clear_at"] is None:
                e["clear_at"] = now
            if ((e["clear_at"] is not None and now - e["clear_at"] >= CLEAR_SEC)
                    or now - e["began"] >= MAX_EPISODE_SEC):
                self._close(now, None)
            elif not e["saved"] and (e["froze_sec"] or (
                    (e["clear_at"] if e["clear_at"] is not None else now) - e["began"] >= MIN_BUSY_SEC)):
                # On file while it lasts: a kill or a dashboard restart
                # would otherwise lose it.
                e["saved"] = True
                self._write({**self._record(now, None), "open": True})

    def _note_memory(self, e: dict[str, Any], mem: dict[str, int]) -> None:
        """The lowest free memory and swap of the whole spell: by the end it
        may look healthy again."""
        for key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            if key in mem:
                e["mem_kb"][key] = min(mem[key], e["mem_kb"].get(key, mem[key]))

    def _note_waiting(self, e: dict[str, Any]) -> None:
        for name in waiting_on_disk(self._proc):
            if name not in e["waiting"] and len(e["waiting"]) < 20:
                e["waiting"].append(name)

    def _open(self, now: float, age: float | None) -> None:
        at = time.time() - (age or 0.0)
        first = sample(self._proc, self._cgroup)
        base = self._base or (now, first)
        self._episode = {
            "at": datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds"),
            "began": now - (age or 0.0), "base": base, "clear_at": None, "waiting": [],
            "froze_sec": int(age or 0), "peak_io_full10": first["io"].get("full10", 0.0),
            "jobs": running_jobs(), "first": first, "mem_kb": {}, "saved": False,
            # False: the loop isn't watched yet, so this is during startup.
            "watched": self._loop_age() is not None,
        }
        self._note_memory(self._episode, first["mem_kb"])
        self._note_waiting(self._episode)

    def _record(self, now: float, ended: str | None) -> dict[str, Any]:
        e = self._episode
        assert e is not None
        last = sample(self._proc, self._cgroup)
        over = e["clear_at"] if e["clear_at"] is not None else now
        record = {
            "at": e["at"], "lasted_sec": int(now - e["began"]), "busy_sec": int(over - e["began"]),
            "froze_sec": e["froze_sec"], "watched": e["watched"],
            "ended": ended, "window_sec": int(now - e["base"][0]),
            "peak_io_full10": e["peak_io_full10"],
            "pressure": {"io": e["first"]["io"], "memory": e["first"]["memory"]},
            "waiting": e["waiting"], "jobs": sorted(set(e["jobs"]) | set(running_jobs())),
            **changes(e["base"][1], last),
        }
        record["mem_kb"] = dict(e["mem_kb"])
        return record

    def _close(self, now: float, ended: str | None) -> None:
        e = self._episode
        assert e is not None
        over = e["clear_at"] if e["clear_at"] is not None else now
        brief = (not e["froze_sec"] and not e["saved"] and ended is None
                 and over - e["began"] < MIN_BUSY_SEC)
        record = None if brief else self._record(now, ended)
        self._episode = None
        self._base = None
        if record is not None:
            self._write(record)

    def finalize(self, ended: str, wait_sec: float = 2.0) -> None:
        """The core is about to be ended: write what is known. The caller
        (the watchdog) waits at most ``wait_sec`` for the whole of it: the
        sampling and the write are on other threads. Never raises."""
        def end() -> None:
            with self._lock:
                if self._episode is None:
                    return
                self._close(self._clock(), ended)
                writer = self._writer
            if writer is not None:
                writer.join()

        try:
            helper = threading.Thread(target=end, name="disk-activity-final", daemon=True)
            helper.start()
            helper.join(wait_sec)
        except Exception:  # noqa: BLE001
            pass

    def _write(self, record: dict[str, Any]) -> None:
        with self._pending_lock:
            self._pending.append(record)
            if self._writer is None:
                self._writer = threading.Thread(target=self._write_pending, name="disk-activity-write",
                                                daemon=True)
                self._writer.start()

    def _write_pending(self) -> None:
        while True:
            with self._pending_lock:
                if not self._pending:
                    self._writer = None
                    return
                batch, self._pending = self._pending, []
            path = self._out or records_path()
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                kept = load(path)
                for record in batch:
                    # The finished record replaces the one written while open.
                    kept = [r for r in kept if not (r.get("open") and r.get("at") == record.get("at"))]
                    kept.append(record)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(json.dumps(_trim(kept)), encoding="utf-8")
                os.replace(tmp, path)
            except OSError as e:
                log.debug("disk activity: not written: %s", type(e).__name__)

    def wait_written(self, timeout: float = 10.0) -> None:
        writer = self._writer
        if writer is not None:
            writer.join(timeout)


def _trim(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """At most :data:`MAX_RECORDS`: the oldest busy spell with no freeze
    goes before any freeze does."""
    while len(records) > MAX_RECORDS:
        spare = next((i for i, r in enumerate(records[:-1])
                      if not r.get("froze_sec") and not r.get("ended")), 0)
        records.pop(spare)
    return records


def load(path: Path | None = None) -> list[dict[str, Any]]:
    """The records on file, oldest first; ``[]`` for none or a bad file."""
    try:
        with open(path or records_path(), "rb") as f:
            data = json.loads(f.read(MAX_FILE_BYTES).decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return []
    return [r for r in data if isinstance(r, dict)][-MAX_RECORDS:] if isinstance(data, list) else []


# ─── in words ────────────────────────────────────────────────────────────


def _size(count: float) -> str:
    for unit in ("bytes", "KB", "MB"):
        if count < 1024:
            return f"{count:.0f} {unit}"
        count /= 1024
    return f"{count:.1f} GB"


def _top(rows: dict[str, Any], key: str, scale: int = 1) -> list[tuple[str, int]]:
    found = [(str(n), int(c.get(key, 0)) * scale) for n, c in rows.items() if isinstance(c, dict)]
    return sorted([f for f in found if f[1] >= 1024 * 1024], key=lambda f: -f[1])[:6]


def describe(record: dict[str, Any]) -> list[str]:
    """One record as plain lines for the Health page. A bad record gives
    what it can, never an error."""
    lines: list[str] = []
    try:
        io = record.get("pressure", {}).get("io", {})
        if io:
            lines.append(
                f"Disk busy: tasks were all waiting on it {record.get('peak_io_full10', 0):.0f}% of the "
                f"time at worst ({io.get('full60', 0):.0f}% over the minute before)")
        memory = record.get("pressure", {}).get("memory", {})
        if memory:
            lines.append(f"Waiting for memory: {memory.get('full10', 0):.0f}% of the time when it began")
        mem = record.get("mem_kb", {})
        if "MemAvailable" in mem:
            lines.append(
                f"Memory at its lowest: {_size(mem['MemAvailable'] * 1024)} free to use of "
                f"{_size(mem.get('MemTotal', 0) * 1024)}; swap {_size(mem.get('SwapFree', 0) * 1024)} free of "
                f"{_size(mem.get('SwapTotal', 0) * 1024)}")
        window = record.get("window_sec", 0)
        if record.get("disk"):
            read, written = record["disk"]
            lines.append(f"Over {window} s the disk read {_size(read)} and wrote {_size(written)}")
        page = _page_size()
        vm = record.get("vm", {})
        if vm:
            lines.append(
                f"Swapped in {_size(vm.get('pswpin', 0) * page)}, out {_size(vm.get('pswpout', 0) * page)}; "
                f"read back {_size(vm.get('workingset_refault_file', 0) * page)} of files that had been "
                f"dropped from memory; {vm.get('pgmajfault', 0)} waits for a page from disk")
        groups = record.get("groups", {})
        for key, words, scale in (("rbytes", "Read most", 1), ("wbytes", "Wrote most", 1),
                                  ("workingset_refault_file", "Re-read dropped files most", page)):
            top = _top(groups, key, scale)
            if top:
                lines.append(f"{words}: " + ", ".join(f"{n} {_size(v)}" for n, v in top))
        uncounted = [str(n) for n in record.get("uncounted", [])]
        ours = [n for n in uncounted if n in _OURS]
        if not record.get("counted_any"):
            lines.append("This system doesn't count disk reads per service")
        elif ours:
            lines.append("Disk reads aren't counted for: " + ", ".join(ours))
        if not record.get("counted_any") or "Domovoi" in ours:
            own = _top(record.get("own", {}), "rbytes")
            if own:
                lines.append("Domovoi and its helper programs read: "
                             + ", ".join(f"{n} {_size(v)}" for n, v in own))
        if record.get("waiting"):
            lines.append("Waiting on the disk: " + ", ".join(str(w) for w in record["waiting"]))
        lines.append("Domovoi's own background work: "
                     + (", ".join(str(j) for j in record.get("jobs", [])) or "none noted"))
    except (AttributeError, TypeError, ValueError, KeyError, OverflowError):
        lines.append("The rest of this record couldn't be read.")
    return lines


def _page_size() -> int:
    try:
        return os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return 4096


# ─── the process-wide recorder ───────────────────────────────────────────

_ACTIVE: Recorder | None = None


def install(loop_age: Callable[[], float | None]) -> Recorder | None:
    """Start recording (the real server). Nothing on a system without
    ``/proc``."""
    global _ACTIVE
    if _ACTIVE is None and Path("/proc/meminfo").exists():
        _ACTIVE = Recorder(loop_age=loop_age)
        _ACTIVE.start()
    return _ACTIVE


def finalize(ended: str) -> None:
    if _ACTIVE is not None:
        _ACTIVE.finalize(ended)
