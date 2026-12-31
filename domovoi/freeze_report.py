"""The freezes and forced restarts of this box, read for the dashboard.

The loop watchdog (:mod:`domovoi.loop_watchdog`) keeps a retained log of
every report (``core-watchdog.log`` and one older ``.1`` copy) and a note of
the last one (``core-watchdog-last.json``, overwritten by the next). This
module turns those into a short list of events, matched by time, for Settings
→ System → Health (``GET /v1/admin/health/freezes``) and the house check.

Nothing from the files is passed on as it is. A stack line is rebuilt from
its parts (a path inside this install or a library, a line number, a function
name); any line that isn't one of those is dropped, and every string that is
passed on has credentials and home folders blanked. Missing, huge or garbled
files give an empty or shorter answer, never an error.

Sync, and it reads disk: call it in a worker thread.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from domovoi import disk_activity, loop_watchdog
from domovoi.log_privacy import scrub

WEEK_SEC = 7 * 24 * 3600
#: The most events returned.
MAX_EVENTS = 20
#: The most read from each log file (it is rotated at 1 MB).
MAX_READ_BYTES = 4 * 1024 * 1024
MAX_NOTE_BYTES = 64 * 1024
#: Frames of one stack that are returned (the innermost ones).
MAX_FRAMES = 14
MAX_TEXT = 200
#: A note and a report this close in time are the same freeze.
NOTE_MATCH_SEC = 60.0
#: A faulthandler dump this close to a report is the same freeze.
DUMP_MATCH_SEC = 30.0
#: A disk record closed for a restart is the freeze's whose report falls
#: between a little before the record began and this long after it ended.
DISK_BEFORE_SEC = 60.0
DISK_AFTER_SEC = 180.0
#: Stalls without a restart that are returned.
MAX_STALLS = 10

_INSTALL_ROOT = str(Path(__file__).resolve().parents[1]).replace("\\", "/").rstrip("/") + "/"

_HEADER = re.compile(r"^===== (\d{4}-\d\d-\d\dT[0-9:.+\-Z]{1,30})(?: \(faulthandler: (.*)\))? =====\r?$",
                     re.MULTILINE)
_REASON = re.compile(r"ERROR \S+: (.*?); exiting with status \d+")
_FRAME = re.compile(r'^\s*File "(.+)", line (\d{1,7}),? in (.{1,200}?)\s*\Z')
_FAULT_THREAD = re.compile(r"^(?:Current thread|Thread) 0x[0-9a-fA-F]+")
_SECONDS = re.compile(r"(?:for|within|after) (\d{1,6}) s\b")
#: What the watchdog adds to a reason when it held the restart first.
_WAITED = re.compile(r"\(waited (\d{1,6}) s for a stalled disk before restarting\)")
_HOMES = re.compile(r"(?i)(?:[A-Z]:)?[\\/]+(?:home|users)[\\/]+[^\\/\s\"']+|/root(?=[/\s\"']|\Z)")


def _clean(text: str, limit: int = MAX_TEXT) -> str:
    """``text`` fit to show: one line, no credentials, no home folders."""
    text = "".join(c if c.isprintable() else " " for c in text[: limit * 4])
    return _HOMES.sub("~", scrub(text)).strip()[:limit]


def short_path(path: str) -> str:
    """A stack frame's file without the folders above the install, the
    library or the plugin: never an account's name."""
    p = path.replace("\\", "/")
    for anchor in ("/site-packages/", "/dist-packages/", "/.domovoi/plugins/"):
        if anchor in p:
            rest = p.rsplit(anchor, 1)[1]
            return _clean(("plugins/" if "plugins" in anchor else "") + rest)
    if p.startswith(_INSTALL_ROOT):
        return _clean(p[len(_INSTALL_ROOT):])
    found = re.search(r"/(?:python3\.\d+|Python3\d+/Lib)/(.+)\Z", p)
    if found:
        return _clean(found.group(1))
    return _clean(p.rsplit("/", 1)[-1])


def _when(value: Any) -> float | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _kind(reason: str) -> str:
    r = reason.lower()
    if r.startswith("the event loop has not run") or "stayed frozen" in r:
        return "frozen"
    if r.startswith(loop_watchdog.SPEECH_RESTART_PREFIX):
        return "speech"
    if r.startswith("startup has not finished"):
        return "startup"
    if "database probes" in r:
        return "database"
    if r.startswith("the dashboard restarted"):
        return "dashboard"
    if r.startswith("the core crashed") or "sigabrt" in r:
        return "crash"
    return "other"


def title_for(kind: str, seconds: int | None) -> str:
    """The plain sentence for one event."""
    lasted = f" for {seconds} seconds" if seconds else ""
    return {
        "frozen": f"Domovoi stopped responding{lasted} and restarted itself.",
        "speech": "Speech recognition got stuck, so Domovoi restarted itself.",
        "startup": "Domovoi didn't finish starting, so it restarted itself.",
        "database": "Domovoi couldn't get answers from its database, so it restarted itself.",
        "dashboard": f"Domovoi didn't answer{lasted}, so the dashboard restarted it.",
        "crash": "Domovoi crashed or was stopped by the system, then started again.",
    }.get(kind, "Domovoi restarted itself.")


def _event(at: str, stamp: float, reason: str) -> dict[str, Any]:
    reason = _clean(reason, 300)
    kind = _kind(reason)
    found = _SECONDS.search(reason) if kind in ("frozen", "dashboard") else None
    seconds = int(found.group(1)) if found else None
    title = title_for(kind, seconds)
    held = _WAITED.search(reason)
    waited = int(held.group(1)) if held else None
    if waited:
        title += f" It waited {waited} seconds for a stalled disk before restarting."
    return {"at": at, "stamp": stamp, "kind": kind, "seconds": seconds, "title": title,
            "waited_sec": waited, "reason": reason, "stack": [], "stack_of": None, "machine": []}


def _frames(lines: list[str], *, newest_first: bool) -> list[dict[str, str]]:
    """The stack in ``lines`` as ``{where, code}``, the innermost first."""
    out: list[dict[str, str]] = []
    i = 0
    while i < len(lines):
        m = _FRAME.match(lines[i].rstrip("\r"))
        i += 1
        if m is None:
            continue
        code = ""
        if i < len(lines) and lines[i].startswith("    ") and not _FRAME.match(lines[i]):
            code = _clean(lines[i])
            i += 1
        out.append({"where": f"{short_path(m.group(1))}:{m.group(2)} in {_clean(m.group(3), 100)}",
                    "code": code})
    if not newest_first:
        out.reverse()
    return out[:MAX_FRAMES]


def _from_report(event: dict[str, Any], body: str) -> None:
    """The event loop's stack and the machine lines of a watchdog report."""
    lines = body.split("\n")
    loop_lines: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("--- "):
            inside = line.rstrip().endswith("(the event loop)")
            continue
        if inside:
            # format_stack gives a frame and its source as one string, so
            # both arrive here as lines of their own.
            loop_lines.append(line)
        elif line.startswith(("  thread pools: ", "  io pressure: ", "  memory pressure: ",
                              "  load average: ")) and len(event["machine"]) < 4:
            event["machine"].append(_clean(line, 300))
    event["stack"] = _frames(loop_lines, newest_first=False)
    if event["stack"]:
        event["stack_of"] = "the part of Domovoi that froze"


def _from_dump(event: dict[str, Any], body: str) -> None:
    """A faulthandler dump: its last thread is the main one, newest first."""
    block: list[str] = []
    for line in body.split("\n"):
        if _FAULT_THREAD.match(line):
            block = []
        else:
            block.append(line)
    event["stack"] = _frames(block, newest_first=True)
    if event["stack"]:
        event["stack_of"] = "Domovoi's main thread"


def _tail(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - MAX_READ_BYTES))
            return f.read(MAX_READ_BYTES).decode("utf-8", "replace")
    except OSError:
        return ""


def _from_log(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(watchdog reports, faulthandler dumps that ended the core)."""
    reports: list[dict[str, Any]] = []
    dumps: list[dict[str, Any]] = []
    headers = list(_HEADER.finditer(text))
    for n, head in enumerate(headers):
        at, dump_kind = head.group(1), head.group(2)
        stamp = _when(at)
        if stamp is None:
            continue
        body = text[head.end():headers[n + 1].start() if n + 1 < len(headers) else len(text)]
        if dump_kind is None:
            found = _REASON.search(body[:2000])
            event = _event(at, stamp, found.group(1) if found else "")
            _from_report(event, body)
            reports.append(event)
        elif not dump_kind.startswith("a stack dump on request"):
            event = _event(at, stamp, dump_kind)
            _from_dump(event, body)
            dumps.append(event)
    return reports, dumps


def _note(path: Path) -> dict[str, Any] | None:
    try:
        with open(path, "rb") as f:
            data = json.loads(f.read(MAX_NOTE_BYTES).decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    stamp = _when(data.get("at"))
    if stamp is None:
        return None
    return _event(data["at"], stamp, str(data.get("reason") or "")[:600])


def events(*, report: Path | None = None, last: Path | None = None) -> list[dict[str, Any]]:
    """Every freeze or forced restart still on record, newest first."""
    report = report or loop_watchdog.report_path()
    reports, dumps = _from_log(_tail(report.with_name(report.name + ".1")) + "\n" + _tail(report))
    found = list(reports)
    for d in dumps:
        if not any(abs(d["stamp"] - e["stamp"]) <= DUMP_MATCH_SEC for e in reports):
            found.append(d)
    note = _note(last or loop_watchdog.last_stall_path())
    if note is not None and not any(abs(note["stamp"] - e["stamp"]) <= NOTE_MATCH_SEC for e in found):
        found.append(note)
    found.sort(key=lambda e: e["stamp"], reverse=True)
    return found


def week_count(found: list[dict[str, Any]], now: float | None = None) -> int:
    t = time.time() if now is None else now
    return sum(1 for e in found if 0 <= t - e["stamp"] <= WEEK_SEC)


def _whole(value: Any) -> int:
    return value if isinstance(value, int) else 0


def _disk(found: list[dict[str, Any]], path: Path | None) -> list[dict[str, Any]]:
    """Give each freeze that restarted Domovoi its disk record (``disk``:
    plain lines), and return the other records, as stalls. Only a record the
    watchdog closed for a restart is a restart's: one that ran its course, or
    that began after the restart, is its own event."""
    stalls: list[dict[str, Any]] = []
    for record in reversed(disk_activity.load(path)):
        began = _when(record.get("at"))
        if began is None:
            continue
        lines = [_clean(line, 400) for line in disk_activity.describe(record)]
        froze, lasted = _whole(record.get("froze_sec")), _whole(record.get("lasted_sec"))
        busy = _whole(record.get("busy_sec")) or lasted
        restarted = record.get("ended") == "restarted"
        if restarted:
            end = began + lasted
            near = [e for e in found if "disk" not in e
                    and began - DISK_BEFORE_SEC <= e["stamp"] <= end + DISK_AFTER_SEC]
            if near:
                min(near, key=lambda e: abs(e["stamp"] - end))["disk"] = lines
                continue
            title = "The disk was busy when Domovoi restarted."
        elif record.get("open"):
            title = ("Domovoi stopped answering for a while. This record isn't finished." if froze
                     else "The disk was very busy. This record isn't finished.")
        elif froze:
            title = f"Domovoi stopped answering for about {froze} seconds, then carried on."
        elif record.get("watched") is False:
            title = f"The disk was very busy for about {busy} seconds while Domovoi was starting."
        else:
            title = f"The disk was very busy for about {busy} seconds. Domovoi kept answering."
        stalls.append({"at": record["at"], "kind": "stall", "seconds": froze or busy, "title": title,
                       "waited_sec": None, "reason": "", "stack": [], "stack_of": None, "machine": [],
                       "disk": lines})
    return stalls[:MAX_STALLS]


def payload(*, report: Path | None = None, last: Path | None = None,
            now: float | None = None, disk: Path | None = None) -> dict[str, Any]:
    """``{week_count, total, freezes: [{at, kind, seconds, title, waited_sec,
    reason, stack: [{where, code}], stack_of, machine}]}``, newest first, at most
    :data:`MAX_EVENTS`."""
    found = events(report=report, last=last)
    stalls = _disk(found, disk)
    return {
        "week_count": week_count(found, now),
        "total": len(found),
        "stalls": stalls,
        "freezes": [{k: v for k, v in e.items() if k != "stamp"} for e in found[:MAX_EVENTS]],
    }
