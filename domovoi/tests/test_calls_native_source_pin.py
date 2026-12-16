"""The calls library's sources are the ones the published binaries were built
from (R8-CALLSNATIVE-1, Security 2026-12-13).

Both apps pin `domovoi-calls-1.0.1` (android/app/build.gradle.kts
`domovoiCallsRelease`, ios/Vendor/domovoi-calls/Package.swift), built on the
Mac from native/domovoi-calls at the commit that carries the R8-CALLSNATIVE-1
fix (dc_link.c's STUN request is freed only after libuv's name lookup has
called back). The binaries' bytes are held by SHA256SUMS; this holds the
SOURCE to them, so the repository never shows one C file while the apps run
another. Changing any file here means building and publishing a new
`domovoi-calls-<version>`, moving both apps' pins, and updating this table.

A version may be STAGED first (R8M-CALLSNATIVE-1, 1.0.2: the idle timer):
its sources are in the tree, written down here by blob, while both apps still
pin the published version, whose sources are kept in the table above it.
Every file is then one of two known sets, never a third. When the staged
version is published and the pins move, it becomes VERSION and STAGED goes.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FOLDER = REPO / "native/domovoi-calls"

#: DC_VERSION these sources are.
VERSION = "1.0.1"
#: The git blob ids of the sources domovoi-calls-1.0.1 was built from.
SOURCES_1_0_1 = {
    "include/domovoi_calls.h": "2f78656bdd781c2f8102ec9dae3e3d9d9b2a852d",
    "include/module.modulemap": "9d8882cca5cf33066c166317073516cfd0e97f7c",
    "src/dc_call.c": "027903d54011980a9b5c543f281aeea23d981ab2",
    "src/dc_crypto.c": "8484d60cb6787b38f06a98f4968324362123706a",
    "src/dc_internal.h": "4b193ce036cb551ee4844a25ab2ed4a37cda1417",
    "src/dc_jni.c": "4802a4e1bb50dd9c229b027817db4f23ec927e18",
    "src/dc_link.c": "456c773900e82ef090ca75a3c4b32f8e986a79d8",   # the Mac's R8-CALLSNATIVE-1 fix
    "src/dc_opus.c": "7a7dfe78f01b3dedf2edbb02c50ed868fdb590c6",
}

#: A version whose sources are in the tree ahead of its publishing (or None).
STAGED = "1.0.2"
#: The git blob ids of domovoi-calls-1.0.2: 1.0.1 with the idle-timer fix
#: (dc_link.c, dc_internal.h).
SOURCES_STAGED = {
    **SOURCES_1_0_1,
    "src/dc_internal.h": "df6cf966a849d2ab670051637da972c773f0780d",
    "src/dc_link.c": "f3b91c2c89c5a0e2e0301b5243f81904f052ebaf",
}


def _blob(path: Path) -> str:
    """git's blob id of the file as committed (LF: the repo stores it so)."""
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def test_the_sources_are_the_ones_the_pinned_binaries_were_built_from() -> None:
    sources = re.search(r"^DC_VERSION=(\S+)$", (FOLDER / "sources.sh").read_text(encoding="utf-8"), re.M)
    assert sources and sources.group(1) in {VERSION, STAGED}, \
        "a new DC_VERSION: update this table with its sources"
    table = SOURCES_STAGED if sources.group(1) == STAGED else SOURCES_1_0_1
    on_disk = {p.relative_to(FOLDER).as_posix() for d in ("src", "include") for p in (FOLDER / d).rglob("*")
               if p.is_file()}
    assert on_disk == set(table), "a source file was added or removed: build a new version"
    changed = {rel: _blob(FOLDER / rel) for rel, want in table.items() if _blob(FOLDER / rel) != want}
    assert changed == {}, (
        f"these differ from what domovoi-calls-{sources.group(1)} is: build and publish a new version, "
        f"move both apps' pins, and update this table: {sorted(changed)}")


def test_both_apps_pin_that_version() -> None:
    gradle = (REPO / "android/app/build.gradle.kts").read_text(encoding="utf-8")
    assert f'"domovoi-calls-{VERSION}"' in gradle
    swift = (REPO / "ios/Vendor/domovoi-calls/Package.swift").read_text(encoding="utf-8")
    assert f"domovoi-calls-{VERSION}" in swift
