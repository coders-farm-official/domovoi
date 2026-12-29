"""A release must ship the calls library its sources are (R8M-CALLSNATIVE-1).

native/domovoi-calls/sources.sh ``DC_VERSION`` names the version the tree's C
sources are. A version may be STAGED there (its sources in, not published
yet) while both apps still pin the published one: fine on a branch, never
in a release, or the apps ship a library whose sources the release does not
hold (1.0.2 staged with the apps on 1.0.1 is the build where calls from away
end at two minutes). So both apps' pins (android/app/build.gradle.kts
``domovoiCallsRelease``; ios/Vendor/domovoi-calls/Package.swift ``release``)
must name ``domovoi-calls-<DC_VERSION>`` (Android's may add ``-linux<N>``: the
canonical Linux build of the same sources, native/canonical/README.md; the iPhone's may add ``-apple<N>``:
the Apple build of the same sources, native/domovoi-calls/README.md), and the iPhone's package must use
it (``let published = true``; false builds the app with an empty stand-in and
no calls library at all).

    python3 scripts/release/check_calls_pin.py          # exit 1 and say why

Reads files only; imports nothing from the repo (a release job runs it
before anything is installed).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

SOURCES = "native/domovoi-calls/sources.sh"
#: Each app: the file holding its pin and how to read the version from it.
PINS = {
    "android": ("android/app/build.gradle.kts",
                re.compile(r'^\s*val\s+domovoiCallsRelease\s*:\s*String\?\s*=\s*"domovoi-calls-([^"]+?)(?:-linux[0-9]+)?"', re.M)),
    "iphone": ("ios/Vendor/domovoi-calls/Package.swift",
               re.compile(r'^\s*let\s+release\s*=\s*"[^"]*/domovoi-calls-([^"/]+?)(?:-apple[0-9]+)?"', re.M)),
}


#: The iPhone package's switch: false builds the empty stand-in module.
PUBLISHED = re.compile(r"^\s*let\s+published\s*=\s*true\s*$", re.M)


def problems(repo: Path = REPO) -> list[str]:
    try:
        text = (repo / SOURCES).read_text(encoding="utf-8")
    except OSError as e:
        return [f"{SOURCES} can't be read: {e}"]
    m = re.search(r"^DC_VERSION=(\S+)$", text, re.M)
    if not m:
        return [f"{SOURCES} names no DC_VERSION"]
    want = m.group(1)
    out: list[str] = []
    for app, (rel, rx) in PINS.items():
        try:
            pinned = rx.search((repo / rel).read_text(encoding="utf-8"))
        except OSError as e:
            out.append(f"{app}: {rel} can't be read: {e}")
            continue
        if pinned is None:
            out.append(f"{app}: {rel} pins no published domovoi-calls release")
        elif pinned.group(1) != want:
            out.append(f"{app} pins domovoi-calls-{pinned.group(1)} ({rel}) but the calls sources are "
                       f"{want} ({SOURCES}): publish {want} and move the pin, or the release ships a "
                       "library whose sources it does not hold")
    ios_rel = PINS["iphone"][0]
    try:
        ios_text = (repo / ios_rel).read_text(encoding="utf-8")
    except OSError:
        ios_text = None                     # said above
    if ios_text is not None and not PUBLISHED.search(ios_text):
        out.append(f"iphone: {ios_rel} does not say `let published = true`, so the app would be built with "
                   "the empty stand-in and no calls library")
    return out


def main() -> int:
    found = problems()
    for line in found:
        print(f"::error::{line}" if "GITHUB_ACTIONS" in os.environ else line)
    if not found:
        print("calls pin: both apps pin the calls library the sources are")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
