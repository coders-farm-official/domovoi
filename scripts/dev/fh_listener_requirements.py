"""Write (or check) domovoi/fh-listener-requirements.txt from the Linux lock.

The Friend Houses listener container installs ``cryptography`` (and what it
needs: ``cffi``, ``pycparser``) from these exact, hash-locked pins instead of
Debian's python3-cryptography, which is too old for ML-KEM (design note
PQ-HYBRID 6.1). The pins are copied from requirements-linux-py314.lock, so
the container runs the same release the core does.

    python scripts/dev/fh_listener_requirements.py          # write it
    python scripts/dev/fh_listener_requirements.py --check  # exit 1 if stale
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "requirements-linux-py314.lock"
OUT = ROOT / "domovoi" / "fh-listener-requirements.txt"
PACKAGES = ("cffi", "cryptography", "pycparser")

HEADER = """\
# The Friend Houses listener container's Python packages (domovoi/Dockerfile.fh-listener),
# installed with pip --require-hashes --no-deps. Generated from
# requirements-linux-py314.lock by scripts/dev/fh_listener_requirements.py: do not edit.
# cryptography >= 48 (with its own OpenSSL >= 3.5) is what has ML-KEM-768 (PQ-HYBRID 6.1).
"""


def blocks(lock_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    current: str | None = None
    lines: list[str] = []
    for line in lock_text.splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-]+)==", line)
        if m:
            if current is not None:
                out[current] = "\n".join(lines)
            current, lines = m.group(1).lower(), [line]
        elif current is not None and line.startswith("    --hash="):
            lines.append(line)
        elif current is not None:
            out[current] = "\n".join(lines)
            current, lines = None, []
    if current is not None:
        out[current] = "\n".join(lines)
    return out


def render() -> str:
    found = blocks(LOCK.read_text(encoding="utf-8"))
    missing = [p for p in PACKAGES if p not in found]
    if missing:
        raise SystemExit(f"not in the lock: {missing}")
    body = "\n".join(found[p].rstrip(" \\") for p in PACKAGES)
    return HEADER + body + "\n"


def main(argv: list[str]) -> int:
    text = render()
    if argv[1:] == ["--check"]:
        if OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT} is out of date: run python scripts/dev/fh_listener_requirements.py")
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
