"""One job inside ``domovoi-docworker@.service``: ``python -m domovoi.doc_sandbox.serve``.

systemd accepts the connection and hands it to this process on standard
input, as a throwaway user with no network and the household's folders
hidden (scripts/linux/units/domovoi-docworker@.service). It first looks
that the lock is really on and says so; only then does the caller send
anything. The worker itself runs as a child, ended when the caller hangs up.

Standard library only: this is what stands between the socket and the
worker.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import select
import socket
import struct
import subprocess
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
#: What the workers load, imported by the installer's check.
CHECK_IMPORTS = (
    "pypdfium2", "PIL.Image", "openpyxl", "docx", "reportlab",
    "domovoi.doc_extract.pdf", "domovoi.doc_extract.word", "domovoi.doc_extract.sheets",
    "domovoi.printing.templates", "domovoi.printing.options", "domovoi.richdoc.word",
)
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


def work(sock: socket.socket, module: str, d: Path) -> int:
    """Run the worker, ending it if the caller goes away."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "domovoi.doc_sandbox.child", module, str(d)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while True:
        try:
            return proc.wait(timeout=0.05)
        except subprocess.TimeoutExpired:
            pass
        readable, _w, _x = select.select([sock], [], [], 0.15)
        if readable and not sock.recv(1, socket.MSG_PEEK):
            proc.kill()
            proc.wait()
            raise SystemExit(0)


def main() -> int:
    set_undumpable()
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
    if head.get("worker") == "check":
        for name in CHECK_IMPORTS:
            importlib.import_module(name)
        _say(out, {"rc": 0, "files": []})
        return 0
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
