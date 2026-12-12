"""A release must not ship a phone app that carries the future-proof away
chat handshake (DAC2) under the version the house treats as its first DAC2
release (R8-DAC2-2).

The house (domovoi/away/wire.py ``DAC2_FIRST_VERSION``) refuses a classical
(DAC1) hello from an app at or above that version, and pins it. An app that
speaks DAC2 but still reports an older version would never be pinned, so a
man in the middle could push it down to DAC1 on its first contact. So: for
each app whose source carries the handshake, its own version
(android/app/build.gradle.kts ``versionName``; ios/project.yml
``MARKETING_VERSION``) must be at or above its floor.

    python3 scripts/release/check_dac2_floor.py          # exit 1 and say why

Reads files only; imports nothing from the repo (a release job runs it
before anything is installed).
"""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

#: Each app: where its version is, how to read it, and a file only an app
#: carrying the DAC2 handshake has.
APPS = {
    "android": (
        "android/app/build.gradle.kts",
        re.compile(r'^\s*versionName\s*=\s*"([^"]+)"\s*$', re.M),
        "android/app/src/main/java/com/domovoi/app/away/HybridKem.kt",
    ),
    "iphone": (
        "ios/project.yml",
        re.compile(r'^\s*MARKETING_VERSION:\s*"?([^"\s]+)"?\s*$', re.M),
        "ios/Packages/DomovoiKit/Sources/DomovoiKit/AwayHybrid.swift",
    ),
}


def version_tuple(text: str) -> tuple[int, int, int] | None:
    """major.minor.patch as numbers, any -suffix or +build ignored (as the
    house reads an app's version, wire.speaks_dac2)."""
    m = re.match(r"^(\d{1,6})(?:\.(\d{1,6}))?(?:\.(\d{1,6}))?", text.strip())
    if m is None:
        return None
    return tuple(int(g) if g else 0 for g in m.groups())  # type: ignore[return-value]


def floors(repo: Path = REPO) -> dict[str, str | None]:
    """``wire.DAC2_FIRST_VERSION``, read from the source (not imported)."""
    tree = ast.parse((repo / "domovoi/away/wire.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        target = node.target if isinstance(node, ast.AnnAssign) else (
            node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else None)
        if isinstance(target, ast.Name) and target.id == "DAC2_FIRST_VERSION":
            value = ast.literal_eval(node.value)
            return {str(k): (None if v is None else str(v)) for k, v in value.items()}
    raise SystemExit("domovoi/away/wire.py has no DAC2_FIRST_VERSION")


def problems(repo: Path = REPO) -> list[str]:
    out: list[str] = []
    floor_of = floors(repo)
    for app, (path, pattern, marker) in APPS.items():
        if not (repo / marker).exists():
            continue                                  # this app doesn't carry DAC2
        floor = floor_of.get(app)
        if floor is None:
            out.append(f"{app}: its source carries the DAC2 handshake ({marker}) but "
                       "domovoi/away/wire.py DAC2_FIRST_VERSION has no floor for it")
            continue
        found = pattern.findall((repo / path).read_text(encoding="utf-8"))
        if len(found) != 1:
            out.append(f"{app}: expected one version in {path}, found {len(found)}")
            continue
        have, need = version_tuple(found[0]), version_tuple(floor)
        if have is None or need is None or have < need:
            out.append(f"{app} is version {found[0]} ({path}) but carries the DAC2 handshake, whose "
                       f"first release is {floor} (domovoi/away/wire.py DAC2_FIRST_VERSION): bump "
                       "the app's version before releasing it, or the house never pins it")
    return out


def main() -> int:
    found = problems()
    for line in found:
        print(f"::error::{line}" if "GITHUB_ACTIONS" in os.environ else line)
    if not found:
        print("DAC2 floors: every app carrying the handshake is at or above its first version")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
