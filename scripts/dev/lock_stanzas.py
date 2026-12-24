"""Print some packages' entries (the pin and its hashes) from a hash-pinned
lock, as a requirements file of their own.

    python scripts/dev/lock_stanzas.py requirements.lock pytest pluggy

CI's pytest shards install the shipped lock (requirements-linux-py314.lock)
and take the test runner from requirements.lock with this, so no version is
written down twice. A name the lock doesn't hold is an error.

Standard library only.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==")


def _key(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def stanzas(lock: str, names: list[str]) -> str:
    """The entries of ``names`` in ``lock`` (the file's text), in its order."""
    wanted = {_key(n) for n in names}
    found: set[str] = set()
    out: list[str] = []
    keep = False
    for line in lock.splitlines():
        m = PIN.match(line)
        if m:
            keep = _key(m.group(1)) in wanted
            if keep:
                found.add(_key(m.group(1)))
        elif not line[:1].isspace():
            keep = False
        if keep and not line.lstrip().startswith("#"):
            out.append(line)
    if wanted - found:
        raise ValueError("not in the lock: " + ", ".join(sorted(wanted - found)))
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        sys.stdout.write(stanzas(Path(argv[0]).read_text(encoding="utf-8"), argv[1:]))
    except ValueError as e:
        print(f"lock_stanzas: {argv[0]}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
