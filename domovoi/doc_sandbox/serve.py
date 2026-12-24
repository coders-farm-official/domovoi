"""One job inside ``domovoi-docworker@.service``: ``python -m domovoi.doc_sandbox.serve``.

systemd accepts the connection and hands it to this process on standard
input, as a throwaway user with no network and the household's folders
hidden (scripts/linux/units/domovoi-docworker@.service). It first looks
that the lock is really on and says so; only then does the caller send
anything. The worker itself runs in a forked child, ended when the caller hangs
up.

Standard library only: this is what stands between the socket and the
worker.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import select
import signal
import socket
import struct
import sys
import tempfile
from pathlib import Path

#: The workers that can be asked for, and the result files each may leave.
WORKERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "read": ("domovoi.doc_extract.worker", ("result.json",)),
    "draw": ("domovoi.printing.render_worker", ("result.json", "doc.pdf", "out.bin")),
    "scanpage": ("domovoi.scan_reader.page_worker", ("result.json", "page.png")),
    "docx": ("domovoi.richdoc.worker", ("out.docx", "error.json")),
}
#: The exit code of a worker that could not even load.
NOT_STARTED = 71
#: Signals that mean the unit is being stopped, not that a document broke its
#: worker: no answer is given, so the caller tries again.
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT) + ((signal.SIGHUP,) if hasattr(signal, "SIGHUP") else ())
#: The forked worker's pid while there is one (for :func:`_stopped`).
_worker: list[int] = []

NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}\Z")
CHUNK = 1024 * 1024


def set_undumpable() -> None:
    """Another job runs as the same throwaway user: keep it out of this
    one's memory and folders (/proc/PID/root)."""
    if sys.platform.startswith("linux"):
        import ctypes

        ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE


def not_locked_down(peer_uid: int, env_file: Path, net_dev: Path = Path("/proc/net/dev"),
                    hidden: tuple[Path, ...] = ()) -> str:
    """Why this process is not isolated, or "" when it is."""
    if os.getuid() in (0, peer_uid):
        return "it runs as the service user"
    try:
        lines = net_dev.read_text().splitlines()[2:]
        others = [n for n in (line.split(":")[0].strip() for line in lines) if n != "lo"]
    except OSError:
        return "its network could not be checked"
    if others:
        return "it can reach the network"
    # Only the unit's mounts hide these (permissions alone would not).
    for path in hidden:
        if os.path.lexists(path):
            return "it can see files and sockets outside its lock"
    try:
        with open(env_file, "rb") as f:
            if f.read(1):
                return "it can read the settings file"
    except OSError:
        pass
    return ""


def _peer_uid(sock: socket.socket) -> int:
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


def _say(out, doc: dict) -> None:
    out.write(json.dumps(doc).encode("utf-8") + b"\n")
    out.flush()


def receive(rfile, head: dict, d: Path) -> None:
    for name, size in head.get("files") or []:
        if not NAME.match(str(name)):
            raise ValueError("bad file name")
        with open(d / name, "xb") as f:
            left = int(size)
            while left > 0:
                chunk = rfile.read(min(CHUNK, left))
                if not chunk:
                    raise ValueError("short file")
                left -= len(chunk)
                f.write(chunk)
    bind = head.get("bind") or {}
    if bind:
        request = json.loads((d / "request.json").read_text(encoding="utf-8"))
        for key, name in bind.items():
            if not NAME.match(str(name)):
                raise ValueError("bad file name")
            request[str(key)] = str(d / name)
        (d / "request.json").write_text(json.dumps(request), encoding="utf-8")


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.lstat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def answer(out, rc: int, d: Path, names: tuple[str, ...], before: dict) -> None:
    """The result files the worker made or changed (regular files only)."""
    made = [(n, (d / n).lstat().st_size) for n in names
            if _stamp(d / n) not in (None, before.get(n)) and (d / n).is_file() and not (d / n).is_symlink()]
    _say(out, {"rc": rc, "files": made})
    for name, size in made:
        with open(d / name, "rb") as f:
            left = size
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    return
                left -= len(chunk)
                out.write(chunk)
    out.flush()


def _stopped(_signum=None, _frame=None) -> None:
    """The unit is being stopped: end the worker and hang up without a word.
    With PrivatePIDs= this process is PID 1, which ignores a signal it has no
    handler for, and would otherwise answer for the worker that died."""
    for pid in _worker:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    os._exit(1)


def _child(sock: socket.socket, module: str, d: Path) -> None:
    """The worker, in the forked child; never returns."""
    rc = NOT_STARTED
    try:
        for sig in STOP_SIGNALS:
            signal.signal(sig, signal.SIG_DFL)
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):  # a library's own error text could quote the file
            os.dup2(null, fd)
        os.close(sock.fileno())
        loaded = importlib.import_module(module)
        rc = 1
        rc = loaded.main([module, str(d)])
    finally:
        os._exit(rc)


def work(sock: socket.socket, module: str, d: Path) -> int:
    """Run the worker, ending it if the caller goes away. Forked, not
    started afresh: a new program is open to another process of this user
    until it has closed itself again (:func:`set_undumpable`)."""
    pid = os.fork()
    if pid == 0:
        _child(sock, module, d)
    _worker[:] = [pid]
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            _worker.clear()
            rc = os.waitstatus_to_exitcode(status)
            if -rc in STOP_SIGNALS:  # the stop reached the worker first
                _stopped()
            return rc
        readable, _w, _x = select.select([sock], [], [], 0.1)
        if readable and not sock.recv(1, socket.MSG_PEEK):
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            raise SystemExit(0)


def main() -> int:
    set_undumpable()
    for sig in STOP_SIGNALS:
        signal.signal(sig, _stopped)
    sock = socket.socket(fileno=os.dup(0))
    rfile, out = sock.makefile("rb"), sock.makefile("wb")
    package = Path(__file__).resolve().parents[1]
    why = not_locked_down(
        _peer_uid(sock), package / ".env",
        hidden=(package.parent / "pyproject.toml", Path("/run/dbus"), Path("/run/systemd/resolve")))
    if why:
        _say(out, {"ready": False, "why": why})
        return 0
    _say(out, {"ready": True})
    line = rfile.readline(64 * 1024)
    if not line:
        return 0
    head = json.loads(line)
    module, names = WORKERS[head["worker"]]
    # The unit's own /var/tmp (PrivateTmp=): on disk, where /tmp is often in
    # memory and a large print job would count against MemoryMax=.
    spool = "/var/tmp" if os.path.isdir("/var/tmp") else None
    with tempfile.TemporaryDirectory(prefix="domovoi-job-", dir=spool) as tmp:
        d = Path(tmp)
        receive(rfile, head, d)
        before = {n: _stamp(d / n) for n in names}
        rc = work(sock, module, d)
        answer(out, rc, d, names, before)
    return 0


if __name__ == "__main__":
    sys.exit(main())
