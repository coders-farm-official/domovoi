"""A release must ship the Tor library its sources are (R8M-CALLSNATIVE-1's twin).

Both apps fetch away chat's Tor from a coders-farm-official/domovoi-models
release named ``domovoi-tor-arti-<arti version>-<tag>``: Android in
android/app/build.gradle.kts (``domovoiTorRelease``), the iPhone in
ios/Vendor/domovoi-tor/Package.swift (``let release``). From app 1.6.1 the
Android files are the canonical Linux builds (native/canonical/README.md),
published under the iPhone's release name plus ``-linux<N>``. So:

* both apps pin the same release, the Android one with or without a
  ``-linux<N>`` suffix (never staged: one app on a newer source than the
  other);
* the release names the arti-client version native/domovoi-tor/Cargo.lock
  resolves (never a library from other sources than the tree's).

    python3 scripts/release/check_tor_pin.py          # exit 1 and say why

Reads files only; imports nothing from the repo (a release job runs it
before anything is installed).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

LOCK = "native/domovoi-tor/Cargo.lock"
#: Each app: the file holding its pin and how to read the release from it
#: (group 1: what follows ``domovoi-tor-arti-``, without Android's
#: ``-linux<N>``).
PINS = {
    "android": ("android/app/build.gradle.kts",
                re.compile(r'^\s*val\s+domovoiTorRelease\s*=\s*"domovoi-tor-arti-([^"]+?)(?:-linux[0-9]+)?"', re.M)),
    "iphone": ("ios/Vendor/domovoi-tor/Package.swift",
               re.compile(r'^\s*let\s+release\s*=\s*"[^"]*/domovoi-tor-arti-([^"/]+)"', re.M)),
}
ARTI = re.compile(r'^name = "arti-client"\nversion = "([^"]+)"$', re.M)


def problems(repo: Path = REPO) -> list[str]:
    try:
        lock = (repo / LOCK).read_text(encoding="utf-8")
    except OSError as e:
        return [f"{LOCK} can't be read: {e}"]
    m = ARTI.search(lock)
    if not m:
        return [f"{LOCK} resolves no arti-client"]
    arti = m.group(1)
    out: list[str] = []
    pinned: dict[str, str] = {}
    for app, (rel, rx) in PINS.items():
        try:
            found = rx.search((repo / rel).read_text(encoding="utf-8"))
        except OSError as e:
            out.append(f"{app}: {rel} can't be read: {e}")
            continue
        if found is None:
            out.append(f"{app}: {rel} pins no published domovoi-tor-arti release")
            continue
        pinned[app] = found.group(1)
        if not (found.group(1) == arti or found.group(1).startswith(arti + "-")):
            out.append(f"{app} pins domovoi-tor-arti-{found.group(1)} ({rel}) but {LOCK} resolves arti-client "
                       f"{arti}: publish a library of these sources and move the pin")
    if len(pinned) == 2 and pinned["android"] != pinned["iphone"]:
        out.append(f"android pins domovoi-tor-arti-{pinned['android']}, the iPhone domovoi-tor-arti-"
                   f"{pinned['iphone']}: both apps ship the Tor library of one source")
    return out


def main() -> int:
    found = problems()
    for line in found:
        print(f"::error::{line}" if "GITHUB_ACTIONS" in os.environ else line)
    if not found:
        print("tor pin: both apps pin the Tor library the sources are")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
