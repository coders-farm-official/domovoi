"""native/domovoi-calls's sources as git submodules (calls from away, 1.6.0):
third_party/<name> is each library libdomovoi_calls builds in, pinned to
exactly the commit sources.sh builds (DC_PINS), from the same repository.

The pins are read from the tree (`git ls-tree`: a submodule is a gitlink
there, whether or not it is checked out), so this runs on a clone without
--recursive too. And the versions are the house's: libudx and libsodium the
commits the fast-transfer helper's udx-native and sodium-native build
(domovoi/fh_direct/package-lock.json), libopus the release the helper's
codec is (scripts/dev/fh_direct_opus.sh).
"""

from __future__ import annotations

import configparser
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FOLDER = "native/domovoi-calls"
SOURCES = REPO / FOLDER / "sources.sh"

needs_git = pytest.mark.skipif(shutil.which("git") is None or not (REPO / ".git").exists(), reason="needs git and a checkout")


def _pins() -> dict[str, tuple[str, str]]:
    """name -> (repository, commit), as sources.sh's DC_PINS has them."""
    text = SOURCES.read_text(encoding="utf-8")
    block = text[text.index("DC_PINS=(") : text.index("\n)\n", text.index("DC_PINS=("))]
    pins = {}
    for name, url, commit, _what in re.findall(r'"([^|"]+)\|([^|"]+)\|([0-9a-f]{40})\|([^"]*)"', block):
        pins[name] = (url, commit)
    assert set(pins) == {"libsodium", "opus", "libuv", "libudx"}
    return pins


@needs_git
def test_each_submodule_is_at_sources_shs_pin() -> None:
    tree = subprocess.run(["git", "-C", str(REPO), "ls-tree", "-r", "HEAD", "--", FOLDER],
                          check=True, capture_output=True, text=True).stdout
    links = {}
    for line in tree.splitlines():
        meta, path = line.split("\t", 1)
        mode, kind, sha = meta.split()
        if kind == "commit":
            assert mode == "160000"
            links[path] = sha
    assert links == {f"{FOLDER}/third_party/{n}": c for n, (_u, c) in _pins().items()}


def test_gitmodules_names_the_same_repositories() -> None:
    cp = configparser.ConfigParser()
    cp.read(REPO / ".gitmodules", encoding="utf-8")
    got = {cp[s]["path"]: cp[s]["url"] for s in cp.sections() if cp[s]["path"].startswith(FOLDER + "/")}
    assert got == {f"{FOLDER}/third_party/{n}": u for n, (u, _c) in _pins().items()}
    for s in cp.sections():
        assert "branch" not in cp[s] and "update" not in cp[s], s


def test_the_versions_are_the_houses() -> None:
    """The phone's libudx and libsodium are the commits the helper's
    udx-native and sodium-native build, so the wire is the house's."""
    lock = json.loads((REPO / "domovoi/fh_direct/package-lock.json").read_text(encoding="utf-8"))
    packages = lock["packages"]
    assert packages["node_modules/udx-native"]["version"] == "1.22.2"
    assert packages["node_modules/sodium-native"]["version"] == "5.2.2"
    assert packages["node_modules/@hyperswarm/secret-stream"]["version"] == "6.9.2"
    pins = _pins()
    assert pins['opus'][0] == 'https://github.com/xiph/opus'
    # udx-native 1.22.2's CMakeLists.txt: fetch_package("github:holepunchto/libudx#040a316")
    assert pins["libudx"][1].startswith("040a316")
    # sodium-native 5.2.2's: fetch_package("github:jedisct1/libsodium#79a59b7")
    assert pins["libsodium"][1].startswith("79a59b7")
    opus_script = (REPO / "scripts/dev/fh_direct_opus.sh").read_text(encoding="utf-8")
    assert "OPUS_VERSION=1.5.2" in opus_script
    assert '"opus|https://github.com/xiph/opus|' in SOURCES.read_text(encoding="utf-8")
    assert "libopus 1.5.2 (BSD-3-Clause), tag v1.5.2" in SOURCES.read_text(encoding="utf-8")


def test_the_records_name_the_pins() -> None:
    """BUILD-INFO.txt on both platforms says the commits it was built from."""
    for record in ("android/native/domovoi-calls/BUILD-INFO.txt", "ios/Vendor/domovoi-calls/BUILD-INFO.txt"):
        text = (REPO / record).read_text(encoding="utf-8")
        for name, (_u, commit) in _pins().items():
            assert f"{name}: {commit}" in text, (record, name)


def test_the_jni_calls_are_the_kotlin_ones() -> None:
    """src/dc_jni.c exports exactly the `external fun`s NativeCalls.kt declares."""
    c = (REPO / FOLDER / "src/dc_jni.c").read_text(encoding="utf-8")
    kt = (REPO / "android/app/src/main/java/com/domovoi/app/calls/direct/NativeCalls.kt").read_text(encoding="utf-8")
    exported = set(re.findall(r"^FN\(\w+, (native\w+)\)", c, re.M))
    declared = set(re.findall(r"external fun (native\w+)\(", kt))
    assert exported and exported == declared
    assert "package com.domovoi.app.calls.direct" in kt
    assert "Java_com_domovoi_app_calls_direct_NativeCalls_##name" in c


def test_both_apps_fetch_the_same_published_release() -> None:
    """The apps fetch one published release: Android's domovoiCallsRelease
    names it, the iPhone's Package.swift fetches the same release (published =
    true), and Package.swift's checksum is SHA256SUMS's line for the zip.
    sources.sh's DC_VERSION may be newer (a staged, unpublished release:
    it moves the apps' pins only once it is published), never older."""
    version = re.search(r'^DC_VERSION="?([0-9.]+)"?', (REPO / FOLDER / "sources.sh").read_text(encoding="utf-8"), re.M)
    assert version, "sources.sh has no DC_VERSION"
    gradle = (REPO / "android/app/build.gradle.kts").read_text(encoding="utf-8")
    # Android may pin the canonical Linux build of the same release,
    # domovoi-calls-<version>-linux<N> (native/canonical/README.md).
    pinned = re.search(r'^val domovoiCallsRelease: String\? = "domovoi-calls-([0-9.]+)(?:-linux[0-9]+)?"', gradle, re.M)
    assert pinned, "build.gradle.kts pins no calls release"

    def key(v: str) -> tuple[int, ...]:
        return tuple(int(x) for x in v.split("."))

    assert key(version.group(1)) >= key(pinned.group(1)), "the apps pin a release newer than the sources"
    package = (REPO / "ios/Vendor/domovoi-calls/Package.swift").read_text(encoding="utf-8")
    assert re.search(r"^let published = true$", package, re.M)
    # The iPhone may pin the Apple build of the same sources, -apple<N> (native/domovoi-calls/README.md).
    assert re.search(
        rf'^let release = "https://github.com/coders-farm-official/domovoi-models/releases/download/domovoi-calls-{re.escape(pinned.group(1))}(-apple[0-9]+)?"$',
        package, re.M)
    checksum = re.search(r'^let checksum = "([0-9a-f]{64})"$', package, re.M)
    sums = (REPO / "ios/Vendor/domovoi-calls/SHA256SUMS").read_text(encoding="utf-8").splitlines()
    zip_line = [line.split()[0] for line in sums if line.endswith("  DomovoiCalls.xcframework.zip")]
    assert checksum and zip_line == [checksum.group(1)]
