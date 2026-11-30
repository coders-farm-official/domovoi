"""Domovoi's Ollama answers-at-once helper: set OLLAMA_NUM_PARALLEL when the core asks.

Run as root by domovoi-ollama-parallel.service, which
domovoi-ollama-parallel.path starts whenever the core rewrites its request
file (docs/LINUX_HOST.md, "How many answers at once"). Installed
root-owned as /usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py by
scripts/linux/provision.sh (ollama step) and scripts/linux/apply-update.sh
(reconcile_ollama_parallel, so an existing install gets it with its next
core update); never run from the checkout, which the service user can
edit. Started as ``python3 -I -S``: no site-packages, no environment, no
current folder on the import path; the standard library only.

Why: Ollama reads how many requests it answers at once
(``OLLAMA_NUM_PARALLEL``) only when it starts, from its unit. The core
measures the house's headroom while it runs (free memory against the
loaded models and one more context window per extra slot; docs/CPU_HOST.md,
"Answers at once") and decides 1 to 4; the unit is root's, so this helper
is the one thing that writes the number there. The core decides WHEN: it
writes the request only while no model request is open, so the restart
below cuts nothing off.

What one run does:

1. Reads the request, /var/lib/domovoi-ollama-parallel/request/parallel
   (its folder is the service user's; the core writes the file in place).
   Defensively: never through a link (O_NOFOLLOW), never blocking on a
   pipe (O_NONBLOCK), a regular file only, at most 16 bytes, and the whole
   of it one digit 1-4 with an optional newline. Anything else changes
   nothing; the state says the request was refused, never what it held.
2. Reads /etc/systemd/system/ollama.service and refuses any unit that
   isn't Domovoi's own (no ``ExecStart=/usr/local/bin/ollama serve``
   line): an Ollama the household set up itself is theirs.
3. Takes out every ``Environment=OLLAMA_NUM_PARALLEL=`` line and, for more
   than 1, puts ``Environment=OLLAMA_NUM_PARALLEL=<n>`` right after the
   ExecStart= line: the exact text provision.sh's ollama_unit_text writes
   for that number, so the next provision run finds it in place.
4. Only when the text changed: writes the unit (a temporary file beside
   it, then a rename; root's, 0644), ``systemctl daemon-reload`` and
   ``systemctl restart ollama.service``.
5. Writes what it found and did to
   /var/lib/domovoi-ollama-parallel/applied.json (root's, 0644, by
   rename): ``requested``, ``applied`` (the number now in the unit, also
   when nothing needed changing; null for a refused or missing request,
   which must never read as the core's choice), ``restarted``, ``at`` and
   ``error``. The
   core reads it to know the number took; provision.sh reads it to leave
   the number to the core from then on.

The unit's start limit (6 runs in 10 minutes) keeps a core gone wrong
from restarting Ollama over and over.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import stat
import subprocess
import sys
import time
from typing import Callable

REQUEST_FILE = "/var/lib/domovoi-ollama-parallel/request/parallel"
STATE_FILE = "/var/lib/domovoi-ollama-parallel/applied.json"
UNIT_FILE = "/etc/systemd/system/ollama.service"
SYSTEMCTL = "/usr/bin/systemctl"
OLLAMA_UNIT = "ollama.service"

#: The line that makes the unit Domovoi's own (provision.sh ollama_unit_text).
EXEC_LINE = "ExecStart=/usr/local/bin/ollama serve"
ENV_PREFIX = "Environment=OLLAMA_NUM_PARALLEL="
REQUEST_MAX_BYTES = 16
_REQUEST_RE = re.compile(r"[1-4]\n?\Z")
UNIT_MAX_BYTES = 64 * 1024
#: Never through a link, never waiting on a pipe (O_BINARY: the bytes as
#: they are, for the tests on a Windows box).
_READ_FLAGS = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
               | getattr(os, "O_BINARY", 0))

Runner = Callable[[list[str]], int]


def log(msg: str) -> None:
    print(f"ollama-parallel: {msg}", flush=True)


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


# ─── The request ──────────────────────────────────────────────────────────


def read_request(path: str) -> tuple[int | None, str | None]:
    """``(n, None)`` for a good request, ``(None, why)`` otherwise. ``why``
    never quotes the file: it is the service user's to write."""
    flags = _READ_FLAGS
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, "no request"
    except OSError as e:
        if e.errno == errno.ELOOP:
            return None, "the request is a link"
        return None, "the request can't be read"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "the request is not a plain file"
        if st.st_size > REQUEST_MAX_BYTES:
            return None, "the request is too long"
        data = os.read(fd, REQUEST_MAX_BYTES + 1)
    except OSError:
        return None, "the request can't be read"
    finally:
        os.close(fd)
    if len(data) > REQUEST_MAX_BYTES:
        return None, "the request is too long"
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        return None, "the request is not a number from 1 to 4"
    if not _REQUEST_RE.match(text):
        return None, "the request is not a number from 1 to 4"
    return int(text[0]), None


# ─── Ollama's unit ────────────────────────────────────────────────────────


def is_domovois_unit(text: str) -> bool:
    return EXEC_LINE in text.split("\n")


def unit_parallel(text: str) -> int:
    """The number the unit gives Ollama (no line: 1)."""
    n = 1
    for line in text.split("\n"):
        if line.startswith(ENV_PREFIX):
            v = line[len(ENV_PREFIX):]
            if re.fullmatch(r"[0-9]+\Z", v):
                n = int(v)
    return n


def set_parallel(text: str, n: int) -> str:
    """``text`` with every OLLAMA_NUM_PARALLEL line out, and for ``n`` over
    1 one line right after ExecStart=, as provision.sh writes it."""
    out: list[str] = []
    for line in text.split("\n"):
        if line.startswith(ENV_PREFIX):
            continue
        out.append(line)
        if n > 1 and line == EXEC_LINE:
            out.append(f"{ENV_PREFIX}{n}")
    return "\n".join(out)


def read_unit(path: str) -> str | None:
    try:
        fd = os.open(path, _READ_FLAGS)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > UNIT_MAX_BYTES:
            return None
        data = os.read(fd, UNIT_MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def write_atomic(path: str, text: str, *, chown_root: bool) -> None:
    """``text`` into ``path`` by a temporary file beside it and a rename,
    0644 (root's when ``chown_root``)."""
    d = os.path.dirname(path)
    tmp = os.path.join(d, "." + os.path.basename(path) + ".new")
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.chmod(tmp, 0o644)
    if chown_root and hasattr(os, "chown"):
        os.chown(tmp, 0, 0)
    os.replace(tmp, path)


def write_state(path: str, doc: dict[str, object]) -> None:
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    write_atomic(path, json.dumps(doc, indent=1, sort_keys=True) + "\n", chown_root=False)


def systemctl_runner(systemctl: str = SYSTEMCTL) -> Runner:
    def run(args: list[str]) -> int:
        try:
            return subprocess.run([systemctl, *args], capture_output=True, timeout=120, check=False).returncode
        except (OSError, subprocess.TimeoutExpired):
            return 1
    return run


# ─── One run ──────────────────────────────────────────────────────────────


def apply(*, request_path: str = REQUEST_FILE, state_path: str = STATE_FILE, unit_path: str = UNIT_FILE,
          run: Runner | None = None, chown_root: bool = True, now: float | None = None) -> dict[str, object]:
    """One run (the module docstring); returns the state it wrote."""
    run = run if run is not None else systemctl_runner()
    t = time.time() if now is None else now
    doc: dict[str, object] = {"requested": None, "applied": None, "restarted": False, "at": iso(t), "error": None}

    # ``applied`` is written only for a request taken (below): provision.sh
    # reads a number there as "the core owns this", which a refused or
    # missing request must never claim.
    unit = read_unit(unit_path)

    n, why = read_request(request_path)
    if n is None:
        doc["error"] = why
        log(f"nothing changed: {why}")
        write_state(state_path, doc)
        return doc
    doc["requested"] = n

    if unit is None:
        doc["error"] = "no ollama.service to change"
        log("nothing changed: no ollama.service to change")
        write_state(state_path, doc)
        return doc
    if not is_domovois_unit(unit):
        doc["error"] = "not Domovoi's ollama.service"
        log("nothing changed: not Domovoi's ollama.service")
        write_state(state_path, doc)
        return doc

    new = set_parallel(unit, n)
    if new == unit:
        doc["applied"] = n
        write_state(state_path, doc)
        return doc

    try:
        write_atomic(unit_path, new, chown_root=chown_root)
    except OSError as e:
        doc["error"] = f"ollama.service could not be written ({type(e).__name__})"
        log(str(doc["error"]))
        write_state(state_path, doc)
        return doc
    doc["applied"] = n
    if run(["daemon-reload"]) != 0:
        doc["error"] = "systemctl daemon-reload failed"
    elif run(["restart", OLLAMA_UNIT]) != 0:
        doc["error"] = "ollama.service did not restart"
    else:
        doc["restarted"] = True
    log(f"Ollama answers {n} at once now" + ("" if doc["restarted"] else f" ({doc['error']})"))
    write_state(state_path, doc)
    return doc


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Set Ollama's OLLAMA_NUM_PARALLEL from Domovoi's request.")
    p.parse_args(argv)
    euid = getattr(os, "geteuid", lambda: 0)()
    if euid != 0:
        log("run as root (domovoi-ollama-parallel.service)")
        return 2
    apply()
    return 0


if __name__ == "__main__":
    sys.exit(main())
