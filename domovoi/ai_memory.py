"""May this computer run the AI models? The one memory rule (owner,
2026-12-24): AI chat and questions need a computer with at least N GB, and
below that they are not turned on.

The number is written once, in ``scripts/linux/provision.sh``
(``AI_MIN_MEM=GB:MiB``), which the Linux installer uses; this module reads the
same line. It is asked when AI is being turned ON (Settings); an AI that is
already on stays on.

The memory compared is ``MemTotal`` from ``/proc/meminfo``. On WSL and in
the Mac installer's VM it is the VM's cap, not the computer's memory, and
Windows Setup and the Mac installer have already refused a computer under
16 GB, so nothing is refused there. Nothing to read: unknown, not refused.

Never refused when the models run on another computer (``OLLAMA_URL``), or
with ``AI_ANY_MEMORY=true`` (``provision.sh --ai-any-memory``).

Stdlib only at import time, so the web process can import it.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from domovoi import llm_endpoint
from domovoi import config_env_writer

#: Where the number is written.
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "linux" / "provision.sh"
MEMINFO = Path("/proc/meminfo")

_LINE = re.compile(r"^AI_MIN_MEM=(\d{1,4}):(\d{1,7})$", re.M)
_THIS_COMPUTER = frozenset({"", "localhost", "::1", "0.0.0.0"})


def threshold() -> tuple[int, int] | None:
    """(GB to tell people, cut-off in MiB), or None when the script can't be
    read (then nothing is refused)."""
    try:
        found = _LINE.search(SCRIPT.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    return (int(found.group(1)), int(found.group(2))) if found else None


def _value(key: str) -> str | None:
    raw = os.environ.get(key)
    if raw is not None:
        return raw
    path = Path(config_env_writer._ENV_FILE)
    try:
        if not path.is_file():
            return None
        from dotenv import dotenv_values

        return dotenv_values(path).get(key)
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _in_a_vm() -> bool:
    try:
        from domovoi import host_kind

        return host_kind.host_kind() in ("wsl", "mac")
    except Exception:  # noqa: BLE001 - unknown host: treat as plain Linux
        return False


def _meminfo_mib() -> int | None:
    try:
        for line in MEMINFO.read_text(encoding="ascii", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def computer_memory_mib() -> int | None:
    """The computer's memory in MiB, or None when it can't be known."""
    return None if _in_a_vm() else _meminfo_mib()


def models_elsewhere(ollama_url: str) -> bool:
    """Whether the models run on another computer than this one."""
    try:
        host = (urlsplit(str(ollama_url or "")).hostname or "").lower()
    except ValueError:
        return False
    return not (host in _THIS_COMPUTER or host.startswith("127."))


def refusal(ollama_url: str) -> str | None:
    """The plain sentence why AI can't be turned on here, or None when it
    can."""
    line = threshold()
    if llm_endpoint.active():
        ollama_url = llm_endpoint.current().url
    if line is None or models_elsewhere(ollama_url):
        return None
    if (_value("AI_ANY_MEMORY") or "").strip().lower() in ("1", "true", "yes", "on"):
        return None
    have = computer_memory_mib()
    gb, cut = line
    if have is None or have >= cut:
        return None
    return (f"AI chat and questions need a computer with at least {gb} GB of memory. "
            f"This one has about {-(-have // 1024)} GB.")
