"""What was using the disk when the house stalled (domovoi/disk_activity.py).

``/proc`` and the control groups are folders of small files here, so a stall
is made by writing them.
"""

from __future__ import annotations

import json
from pathlib import Path

from domovoi import disk_activity, freeze_report


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _machine(root: Path, *, full10: float, sectors: int, rbytes: int, refaults: int, state: str) -> None:
    proc, cg = root / "proc", root / "cgroup"
    _write(proc / "pressure" / "io",
           f"some avg10={full10} avg60=5.00 avg300=1.00 total=1\nfull avg10={full10} avg60=4.00 total=1\n")
    _write(proc / "pressure" / "memory", "some avg10=1.00 avg60=1.00 total=1\nfull avg10=0.50 avg60=0.1\n")
    _write(proc / "meminfo", "MemTotal: 16000000 kB\nMemAvailable: 800000 kB\nSwapTotal: 4000000 kB\n"
                             "SwapFree: 1000000 kB\n")
    _write(proc / "vmstat", f"pswpin 10\npswpout 10\npgmajfault {refaults}\nworkingset_refault_file {refaults}\n")
    _write(proc / "diskstats", f"   8 0 sda 1 0 {sectors} 0 1 0 2048 0 0 0 0\n"
                               f"   8 1 sda1 1 0 {sectors} 0 1 0 2048 0 0 0 0\n"
                               "   7 0 loop0 1 0 999999 0 1 0 999999 0 0 0 0\n")
    _write(cg / "domovoi.slice" / "ollama.service" / "io.stat", f"8:0 rbytes={rbytes} wbytes=0 rios=1\n")
    _write(cg / "domovoi.slice" / "ollama.service" / "memory.stat", f"workingset_refault_file {refaults}\n")
    _write(proc / "4321" / "stat", f"4321 (postgres) {state} 1 1 1 0")


def _recorder(root: Path, clock: dict, age: dict) -> disk_activity.Recorder:
    return disk_activity.Recorder(loop_age=lambda: age["s"], proc=root / "proc", cgroup=root / "cgroup",
                                  out=root / "records.json", clock=lambda: clock["t"])


def _finish(rec: disk_activity.Recorder) -> list:
    rec.wait_written()
    return disk_activity.load(rec._out)


GB = 1024 ** 3


def test_a_freeze_that_ends_by_itself_leaves_a_record(tmp_path: Path) -> None:
    clock, age = {"t": 1000.0}, {"s": 0.5}
    _machine(tmp_path, full10=0.0, sectors=1000, rbytes=0, refaults=0, state="S")
    rec = _recorder(tmp_path, clock, age)
    rec.tick()                                        # the baseline
    clock["t"] += 20.0
    age["s"] = 15.0                                   # the loop froze
    _machine(tmp_path, full10=95.0, sectors=1000 + GB // 512, rbytes=GB, refaults=50_000, state="D")
    with disk_activity.job("lyrics_scan"):
        rec.tick()
    clock["t"] += 25.0
    age["s"] = 40.0
    rec.tick()
    age["s"] = 0.5                                    # and came back
    _machine(tmp_path, full10=0.0, sectors=1000 + GB // 512, rbytes=GB, refaults=50_000, state="S")
    for _ in range(8):
        clock["t"] += 2.0
        rec.tick()
    records = _finish(rec)
    assert len(records) == 1
    one = records[0]
    assert one["froze_sec"] == 40 and one["ended"] is None
    assert one["disk"] == [GB, 0]                     # the whole disk, not its partition or a loop
    assert one["groups"]["the AI engine (Ollama)"]["rbytes"] == GB
    assert one["waiting"] == ["postgres"] and "lyrics_scan" in one["jobs"]
    words = "\n".join(disk_activity.describe(one))
    assert "Read most: the AI engine (Ollama) 1.0 GB" in words
    assert "Waiting on the disk: postgres" in words and "lyrics_scan" in words
    assert "95%" in words


def test_a_busy_disk_needs_two_looks_and_a_restart_closes_the_record(tmp_path: Path) -> None:
    clock, age = {"t": 1000.0}, {"s": 0.5}
    _machine(tmp_path, full10=0.0, sectors=0, rbytes=0, refaults=0, state="S")
    rec = _recorder(tmp_path, clock, age)
    rec.tick()
    _machine(tmp_path, full10=80.0, sectors=0, rbytes=0, refaults=0, state="D")
    clock["t"] += 2.0
    rec.tick()
    assert rec._episode is None                       # one look could be a burst
    clock["t"] += 2.0
    rec.tick()
    assert rec._episode is not None
    rec.finalize("restarted")
    assert [r["ended"] for r in _finish(rec)] == ["restarted"]


def test_only_the_last_records_are_kept_and_a_bad_file_is_empty(tmp_path: Path) -> None:
    out = tmp_path / "records.json"
    out.write_text("not json", encoding="utf-8")
    assert disk_activity.load(out) == []
    rec = disk_activity.Recorder(out=out)
    for n in range(disk_activity.MAX_RECORDS + 5):
        rec._write({"at": "2026-12-30T00:00:00+00:00", "n": n})
        rec.wait_written()
    kept = disk_activity.load(out)
    assert len(kept) == disk_activity.MAX_RECORDS and kept[-1]["n"] == disk_activity.MAX_RECORDS + 4
    assert disk_activity.describe({"pressure": 3})     # never an error


def test_a_machine_without_these_files_records_nothing_wrong(tmp_path: Path) -> None:
    got = disk_activity.sample(tmp_path / "no-proc", tmp_path / "no-cgroup")
    assert got["disk"] is None and got["groups"] == {} and got["io"] == {}
    assert disk_activity.waiting_on_disk(tmp_path / "no-proc") == []


def test_health_shows_a_record_with_its_freeze_or_on_its_own(tmp_path: Path) -> None:
    report = tmp_path / "core-watchdog.log"
    report.write_text("", encoding="utf-8")
    last = tmp_path / "core-watchdog-last.json"
    last.write_text(json.dumps({"at": "2026-12-30T10:00:40+00:00",
                                "reason": "the event loop has not run for 35 s"}), encoding="utf-8")
    records = tmp_path / "records.json"
    records.write_text(json.dumps([
        {"at": "2026-12-30T10:00:00+00:00", "froze_sec": 35, "lasted_sec": 40, "ended": "restarted"},
        # Opened by the disk still being busy after that restart.
        {"at": "2026-12-30T10:00:55+00:00", "froze_sec": 0, "lasted_sec": 30, "watched": False},
        {"at": "2026-12-30T12:00:00+00:00", "froze_sec": 0, "lasted_sec": 50, "busy_sec": 40},
    ]), encoding="utf-8")
    doc = freeze_report.payload(report=report, last=last, disk=records)
    assert doc["total"] == 1 and doc["freezes"][0]["disk"]
    assert [s["title"] for s in doc["stalls"]] == [
        "The disk was very busy for about 40 seconds. Domovoi kept answering.",
        "The disk was very busy for about 30 seconds while Domovoi was starting."]


def test_a_record_is_on_file_while_it_lasts_and_is_replaced_at_the_end(tmp_path: Path) -> None:
    clock, age = {"t": 1000.0}, {"s": 0.5}
    _machine(tmp_path, full10=0.0, sectors=0, rbytes=0, refaults=0, state="S")
    rec = _recorder(tmp_path, clock, age)
    rec.tick()
    age["s"] = 20.0
    for _ in range(2):
        clock["t"] += 2.0
        rec.tick()
    assert [r.get("open") for r in _finish(rec)] == [True]
    age["s"] = 0.5
    for _ in range(8):
        clock["t"] += 2.0
        rec.tick()
    assert [r.get("open") for r in _finish(rec)] == [None]


def test_services_that_are_not_counted_are_named(tmp_path: Path) -> None:
    proc, cg = tmp_path / "proc", tmp_path / "cgroup"
    _write(cg / "domovoi.slice" / "domovoi-core.service" / "memory.stat", "pgmajfault 1\n")
    _write(cg / "system.slice" / "docker-abc.scope" / "io.stat", "8:0 rbytes=1 wbytes=0\n")
    _write(cg / "system.slice" / "syncthing@alice.service" / "io.stat", "")
    got = disk_activity.changes(disk_activity.sample(proc, cg), disk_activity.sample(proc, cg))
    assert got["uncounted"] == ["Domovoi"] and got["counted_any"]
    assert "Disk reads aren't counted for: Domovoi" in disk_activity.describe(got)
    assert "syncthing" in disk_activity.sample(proc, cg)["groups"]


def test_the_services_are_counted_on_an_installed_house() -> None:
    script = Path(disk_activity.__file__).resolve().parents[1] / "scripts" / "linux" / "memory-limits.sh"
    assert "IOAccounting=yes" in script.read_text(encoding="utf-8")


def test_a_short_spike_leaves_no_record(tmp_path: Path) -> None:
    clock, age = {"t": 1000.0}, {"s": 0.5}
    _machine(tmp_path, full10=0.0, sectors=0, rbytes=0, refaults=0, state="S")
    rec = _recorder(tmp_path, clock, age)
    rec.tick()
    _machine(tmp_path, full10=80.0, sectors=0, rbytes=0, refaults=0, state="D")
    for _ in range(2):
        clock["t"] += 2.0
        rec.tick()
    assert rec._episode is not None
    _machine(tmp_path, full10=0.0, sectors=0, rbytes=0, refaults=0, state="S")
    for _ in range(10):
        clock["t"] += 2.0
        rec.tick()
    assert rec._episode is None and _finish(rec) == []
