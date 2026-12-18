"""The calls library's sources are the ones the published binaries were built
from (R8-CALLSNATIVE-1, Security 2026-12-13).

Both apps pin `domovoi-calls-1.0.3` (android/app/build.gradle.kts
`domovoiCallsRelease`, ios/Vendor/domovoi-calls/Package.swift), built on the
Mac from native/domovoi-calls at the commit that carries the R8-CALLSNATIVE-1
fix (dc_link.c's STUN request is freed only after libuv's name lookup has
called back), the R8M-CALLSNATIVE-1 fix (the idle timer is restarted on
every ordered frame, so a call no longer ends at 2 minutes) and libuv's
Apple patch (no sendmsg_x or recvmsg_x: patches/). The binaries' bytes are held by SHA256SUMS; this holds the
SOURCE to them, so the repository never shows one C file while the apps run
another. Changing any file here means building and publishing a new
`domovoi-calls-<version>`, moving both apps' pins, and updating this table.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FOLDER = REPO / "native/domovoi-calls"

#: DC_VERSION these sources are.
VERSION = "1.0.3"
#: The git blob ids of the sources domovoi-calls-1.0.3 was built from.
SOURCES = {
    "include/domovoi_calls.h": "2f78656bdd781c2f8102ec9dae3e3d9d9b2a852d",
    "include/module.modulemap": "9d8882cca5cf33066c166317073516cfd0e97f7c",
    "src/dc_call.c": "027903d54011980a9b5c543f281aeea23d981ab2",
    "src/dc_crypto.c": "8484d60cb6787b38f06a98f4968324362123706a",
    "src/dc_internal.h": "974a2ecdf8dba85559ff3e5647cc57ca94e5f75d",
    "src/dc_jni.c": "4802a4e1bb50dd9c229b027817db4f23ec927e18",
    "src/dc_link.c": "7dd4d32c8a3076abcfacdf4a02cd5df798571578",   # R8-CALLSNATIVE-1, R8M-CALLSNATIVE-1 and the sign-compare cast
    "src/dc_opus.c": "7a7dfe78f01b3dedf2edbb02c50ed868fdb590c6",
}
#: The patches the Apple builds apply to a pinned library (sources.sh checks the
#: file before and after by blob id as well).
PATCHES = {
    "patches/libuv-darwin-no-sendmsg_x.patch": "c5f780c7dd3c9235f00b7a2c6599f680c3bfb5f5",
}


def _blob(path: Path) -> str:
    """git's blob id of the file as committed (LF: the repo stores it so)."""
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def test_the_sources_are_the_ones_the_pinned_binaries_were_built_from() -> None:
    sources = re.search(r"^DC_VERSION=(\S+)$", (FOLDER / "sources.sh").read_text(encoding="utf-8"), re.M)
    assert sources and sources.group(1) == VERSION, "a new DC_VERSION: update this table with its sources"
    on_disk = {p.relative_to(FOLDER).as_posix() for d in ("src", "include") for p in (FOLDER / d).rglob("*")
               if p.is_file()}
    assert on_disk == set(SOURCES), "a source file was added or removed: build a new version"
    changed = {rel: _blob(FOLDER / rel) for rel, want in SOURCES.items() if _blob(FOLDER / rel) != want}
    assert changed == {}, (
        f"these differ from what domovoi-calls-{VERSION} was built from: build and publish a new version, "
        f"move both apps' pins, and update this table: {sorted(changed)}")


def test_the_libuv_patch_is_the_one_the_pinned_binaries_were_built_with() -> None:
    on_disk = {p.relative_to(FOLDER).as_posix() for p in (FOLDER / "patches").rglob("*") if p.is_file()}
    assert on_disk == set(PATCHES), "a patch was added or removed: build a new version"
    changed = {rel: _blob(FOLDER / rel) for rel, want in PATCHES.items() if _blob(FOLDER / rel) != want}
    assert changed == {}, f"a patch differs from the one domovoi-calls-{VERSION} was built with: {sorted(changed)}"
    sources = (FOLDER / "sources.sh").read_text(encoding="utf-8")
    assert "DC_UDP_C_PRISTINE=c4a3559d61e350d492b38089042407e836fa71ca" in sources
    assert "DC_UDP_C_PATCHED=071b095d72c6bcd5fb259eb110f8517e497eba32" in sources
    # the point of it: nothing in the patched copy names Apple's undeclared batched calls
    patch = (FOLDER / "patches/libuv-darwin-no-sendmsg_x.patch").read_text(encoding="utf-8")
    assert not [l for l in patch.splitlines() if l.startswith("+") and ("sendmsg_x" in l or "recvmsg_x" in l)]


def test_both_apps_pin_that_version() -> None:
    gradle = (REPO / "android/app/build.gradle.kts").read_text(encoding="utf-8")
    assert f'"domovoi-calls-{VERSION}"' in gradle
    swift = (REPO / "ios/Vendor/domovoi-calls/Package.swift").read_text(encoding="utf-8")
    assert f"domovoi-calls-{VERSION}" in swift
