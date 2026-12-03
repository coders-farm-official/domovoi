"""Check the fast-transfer helper's lockfile (domovoi/fh_direct/package-lock.json).

Faster direct connections between friend houses run a small JavaScript
helper. Only its connection and encryption layer ships; the packages that
carry a public DHT, its bootstrap node list or a relay must never come in
with a dependency update (TRANSPORT.md 1.2). This fails when:

* a banned package is anywhere in the tree;
* a package's licence isn't on the permissive list (MIT, ISC, BSD,
  Apache-2.0; no GPL, no LGPL, nothing unknown);
* a package isn't pinned to the npm registry with a sha512 integrity hash;
* a direct dependency isn't pinned to one exact version.

Run by CI (the fh-direct job) and by domovoi/tests/test_fh_direct_lockfile.py.
Standard library only. Usage: python scripts/dev/fh_direct_lockcheck.py [lockfile]
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LOCK = REPO / "domovoi" / "fh_direct" / "package-lock.json"

#: Never shipped, at any depth (TRANSPORT.md 0.3).
BANNED = frozenset({"hyperswarm", "hyperdht", "dht-rpc", "blind-relay", "@hyperswarm/dht"})
PERMISSIVE = frozenset({"MIT", "ISC", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "0BSD"})
REGISTRY = "https://registry.npmjs.org/"
EXACT = re.compile(r"^\d+\.\d+\.\d+\Z")


def problems(lock: dict) -> list[str]:
    out: list[str] = []
    if lock.get("lockfileVersion") != 3:
        out.append("lockfileVersion must be 3")
    packages = lock.get("packages")
    if not isinstance(packages, dict) or "" not in packages:
        return out + ["no packages in the lockfile"]
    root = packages[""]
    for name, spec in sorted((root.get("dependencies") or {}).items()):
        if not EXACT.match(str(spec)):
            out.append(f"{name}: the direct dependency must be one exact version, not {spec!r}")
    for path, meta in sorted(packages.items()):
        if not path:
            continue
        name = path.rsplit("node_modules/", 1)[-1]
        if name in BANNED:
            out.append(f"{name}: banned (it carries the public DHT, its bootstrap nodes or a relay)")
        if not isinstance(meta, dict):
            out.append(f"{name}: unreadable entry")
            continue
        licence = meta.get("license")
        if licence not in PERMISSIVE:
            out.append(f"{name}: licence {licence!r} is not on the permissive list")
        if not str(meta.get("resolved", "")).startswith(REGISTRY):
            out.append(f"{name}: not resolved from the npm registry")
        if not str(meta.get("integrity", "")).startswith("sha512-"):
            out.append(f"{name}: no sha512 integrity hash")
        if meta.get("hasInstallScript"):
            out.append(f"{name}: has an install script (the image never runs them)")
    return out


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else LOCK
    found = problems(json.loads(path.read_text(encoding="utf-8")))
    for p in found:
        print(f"fh-direct lockfile: {p}")
    if not found:
        count = len(json.loads(path.read_text(encoding="utf-8"))["packages"]) - 1
        print(f"fh-direct lockfile: {count} packages, all permissive, none banned")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
