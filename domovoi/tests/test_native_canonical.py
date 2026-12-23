"""The canonical build of the phone's native libraries (native/canonical/README.md).

compare.py is the gate: it must fail closed on a wrong hash, a missing line,
a missing library and two builds that disagree. The pins must be the ones
the per-library build scripts check. The workflows must run both builders,
the second with the network off, and "ci passed" must need them whenever
the sources, the records or the gates change.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CANON = REPO / "native" / "canonical"
WF = REPO / ".github" / "workflows"


def _compare():
    spec = importlib.util.spec_from_file_location("canonical_compare", CANON / "compare.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(mod)
    return mod


compare = _compare()


def _elf(tag: str, comments: list[str] | None = None) -> bytes:
    """A minimal 64-bit little-endian ELF with a .comment section (or none)."""
    import struct
    shstr = b"\0.comment\0.shstrtab\0"
    junk = tag.encode()
    body = b"\0".join(c.encode() for c in comments) + b"\0" if comments else b""
    off_shstr = 64
    off_junk = off_shstr + len(shstr)
    off_comment = off_junk + len(junk)
    off_sh = off_comment + len(body)
    sections = [(0, 0, 0)]
    if comments is not None:
        sections.append((1, off_comment, len(body)))
    sections.append((10, off_shstr, len(shstr)))
    hdr = bytearray(64)
    hdr[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<Q", hdr, 0x28, off_sh)
    struct.pack_into("<HHH", hdr, 0x3A, 64, len(sections), len(sections) - 1)
    shdrs = b""
    for name, off, size in sections:
        sh = bytearray(64)
        struct.pack_into("<I", sh, 0, name)
        struct.pack_into("<QQ", sh, 0x18, off, size)
        shdrs += bytes(sh)
    return bytes(hdr) + shstr + junk + body + shdrs


RUSTC = "rustc version 1.100.1 (20ddd0171 2026-11-25)"


def _fake(tmp: Path, *, tamper: str | None = None, drop_line: str | None = None,
          drop_file: str | None = None) -> tuple[Path, Path]:
    """A repository with records and a build that matches them."""
    repo, out = tmp / "repo", tmp / "out"
    for lib in compare.LIBS:
        lines = []
        for abi in compare.ABIS:
            data = _elf(f"{lib}-{abi}", [compare.CLANG21, RUSTC, compare.LLD21] if lib == "tor" else None)
            f = out / lib / "jniLibs" / abi / f"libdomovoi_{lib}.so"
            f.parent.mkdir(parents=True, exist_ok=True)
            if drop_file != f"{lib}/{abi}":
                f.write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            if tamper == f"{lib}/{abi}":
                sha = "0" * 64
            if drop_line != f"{lib}/{abi}":
                lines.append(f"{sha}  jniLibs/{abi}/libdomovoi_{lib}.so")
        (out / "BUILD-INFO.txt").write_text(f"rust manifest: {'a' * 64} (pinned)\n", encoding="utf-8")
        rec = repo / "android" / "native" / f"domovoi-{lib}" / "SHA256SUMS"
        rec.parent.mkdir(parents=True, exist_ok=True)
        rec.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return repo, out


def test_a_build_equal_to_the_records_passes(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    assert compare.check([out], repo) == []


def test_a_wrong_hash_fails(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path, tamper="tor/arm64-v8a")
    problems = compare.check([out], repo)
    assert any("tor arm64-v8a" in p and "records" in p for p in problems), problems


def test_a_missing_record_line_fails(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path, drop_line="calls/x86")
    assert any("no line for x86" in p for p in compare.check([out], repo))


def test_a_missing_library_fails(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path, drop_file="calls/armeabi-v7a")
    assert any("no calls library for armeabi-v7a" in p for p in compare.check([out], repo))


def test_a_missing_record_file_fails(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    (repo / "android" / "native" / "domovoi-tor" / "SHA256SUMS").unlink()
    assert any("unreadable" in p for p in compare.check([out], repo))


def test_a_malformed_or_extra_line_fails(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    rec = repo / "android" / "native" / "domovoi-calls" / "SHA256SUMS"
    rec.write_text(rec.read_text() + "deadbeef  jniLibs/arm64-v8a/libdomovoi_calls.so\n")
    assert any("not a line" in p for p in compare.check([out], repo))


def test_two_builds_that_differ_fail_even_if_one_matches(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    other = tmp_path / "other"
    import shutil
    shutil.copytree(out, other)
    (other / "tor" / "jniLibs" / "x86" / "libdomovoi_tor.so").write_bytes(b"something else")
    problems = compare.check([out, other], repo)
    assert any("tor x86:" in p for p in problems), problems


def test_no_build_fails() -> None:
    assert compare.check([], REPO)


def test_the_repository_records_are_well_formed() -> None:
    want, problems = compare.expected(REPO)
    assert problems == []
    assert len(want) == len(compare.LIBS) * len(compare.ABIS)


def _sh_var(path: Path, name: str) -> str:
    m = re.search(rf"^{name}=([^\s#]+)", path.read_text(encoding="utf-8"), re.M)
    assert m, f"{name} in {path}"
    return m.group(1)


def test_the_pins_are_the_build_scripts_pins() -> None:
    pins = CANON / "pins.sh"
    tor = REPO / "native" / "domovoi-tor" / "build-android.sh"
    calls = REPO / "native" / "domovoi-calls" / "build-android.sh"
    sherpa = REPO / "android" / "native" / "sherpa-onnx" / "build-native.sh"
    assert _sh_var(pins, "RUST_VERSION") == _sh_var(tor, "RUST_VERSION")
    assert _sh_var(pins, "CARGO_NDK_VERSION") == _sh_var(tor, "CARGO_NDK_VERSION")
    for script in (tor, calls, sherpa):
        assert _sh_var(pins, "NDK_REVISION") == _sh_var(script, "NDK_REVISION"), script
    assert _sh_var(pins, "NDK_ZIP") == _sh_var(sherpa, "NDK_ZIP")
    assert _sh_var(pins, "NDK_SHA256") == _sh_var(sherpa, "NDK_SHA256")
    assert re.fullmatch(r"[0-9a-f]{40}", _sh_var(pins, "RUST_COMMIT"))


def test_the_build_checks_the_compiler_and_goes_offline() -> None:
    text = (CANON / "build.sh").read_text(encoding="utf-8")
    assert "commit-hash: $RUST_COMMIT" in text
    assert "sha256sum -c" in text and "$NDK_SHA256" in text
    assert "cargo fetch --locked" in text
    assert "CARGO_NET_OFFLINE=true" in text and "DC_NO_FETCH=1" in text
    assert 'uname -s)" = Linux' in text


def test_the_container_is_pinned_by_digest() -> None:
    text = (CANON / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM debian@sha256:[0-9a-f]{64}$", text, re.M)
    assert re.search(r"snapshot\.debian\.org/archive/debian/\d{8}T\d{6}Z", text)


def _wf(name: str) -> dict:
    return yaml.safe_load((WF / name).read_text(encoding="utf-8"))


def test_both_builders_and_the_comparison_run() -> None:
    doc = _wf("native-libs.yml")
    jobs = doc["jobs"]
    assert set(jobs) == {"runner", "container", "agree"}
    assert set(jobs["agree"]["needs"]) == {"runner", "container"}
    steps = str(jobs["container"]["steps"])
    assert "--network none" in steps and "build.sh build" in steps
    assert "compare.py" in str(jobs["agree"]["steps"])
    assert doc["permissions"] == {"contents": "read"}
    on = doc.get("on") or doc.get(True)
    assert {"workflow_call", "workflow_dispatch", "schedule"} <= set(on)


def test_ci_passed_needs_the_native_libraries_when_they_change() -> None:
    doc = _wf("ci.yml")
    job = doc["jobs"]["native-libs"]
    assert job["uses"] == "./.github/workflows/native-libs.yml"
    assert job["if"] == "needs.changes.outputs.native_libs == 'true'"
    assert "native-libs" in doc["jobs"]["ci-ok"]["needs"]
    text = (WF / "ci.yml").read_text(encoding="utf-8")
    m = re.search(r'echo "native_libs=\$\(has \'([^\']+)\'\)"', text)
    assert m, "the native_libs filter"
    rx = re.compile(m.group(1))
    for path in ("native/domovoi-tor/Cargo.lock", "native/domovoi-calls/third_party/opus", ".gitmodules",
                 "android/native/domovoi-tor/SHA256SUMS", "android/build-env/Dockerfile",
                 "native/canonical/pins.sh", ".github/workflows/native-libs.yml", ".github/workflows/release.yml",
                 ".github/workflows/ci.yml"):
        assert rx.search(path), path
    assert not rx.search("domovoi/main.py")


def test_publishing_attests_on_main_only_and_holds_no_secret() -> None:
    doc = _wf("native-libs-publish.yml")
    on = doc.get("on") or doc.get(True)
    assert set(on) == {"workflow_dispatch"}
    assert doc["jobs"]["build"]["uses"] == "./.github/workflows/native-libs.yml"
    prov = doc["jobs"]["provenance"]
    assert "environment" not in prov and "secrets." not in str(prov)
    attest = [s for s in prov["steps"] if "attest-build-provenance" in str(s.get("uses", ""))]
    assert attest and attest[0]["if"] == "github.ref == 'refs/heads/main'"


@pytest.mark.parametrize("lib", ["tor", "calls"])
def test_the_build_script_takes_an_output_folder(lib: str) -> None:
    text = (REPO / "native" / f"domovoi-{lib}" / "build-android.sh").read_text(encoding="utf-8")
    assert f"DOMOVOI_{lib.upper()}_OUT" in text


def test_a_release_rebuilds_the_libraries_before_signing() -> None:
    doc = _wf("release.yml")
    job = doc["jobs"]["native-libs"]
    assert job["uses"] == "./.github/workflows/native-libs.yml"
    assert job["permissions"] == {"contents": "read"}
    assert "sign_app == 'true'" in job["if"]
    rel = doc["jobs"]["sign-app"]
    assert "native-libs" in rel["needs"]
    # Signing the app needs the rebuild to have passed; the job runs only
    # when the app changed, when the rebuild isn't skipped.
    assert "needs.native-libs.result == 'success'" in rel["if"]
    assert "needs.plan.outputs.sign_app == 'true'" in rel["if"]
    assert "native-libs.result == 'skipped'" not in rel["if"]


def test_a_library_built_in_part_by_another_compiler_fails(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    mac = ("Android (13989888, +pgo, -bolt, +lto, -mlgo, based on r563880c) clang version 21.0.0 "
           "(https://android.googlesource.com/toolchain/llvm-project 5e96669f06077099aa41290cdb4c5e6fa0f59349)")
    f = out / "tor" / "jniLibs" / "arm64-v8a" / "libdomovoi_tor.so"
    f.write_bytes(_elf("tor-arm64-v8a", [compare.CLANG21, RUSTC, mac]))
    problems = compare.check([out], repo)
    assert any("isn't pinned" in p and "-mlgo" in p for p in problems), problems


def test_the_pinned_idents_and_no_comment_pass(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    assert compare.check([out], repo) == []
    assert compare.comment_idents(_elf("x")) is None
    assert compare.comment_idents(_elf("x", [RUSTC])) == [RUSTC]


def test_a_file_that_is_not_elf_fails(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    (out / "calls" / "jniLibs" / "x86" / "libdomovoi_calls.so").write_bytes(b"not an elf")
    assert any("can't be read as ELF" in p for p in compare.check([out], repo))


def test_a_build_with_an_unpinned_rust_fails(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    (out / "BUILD-INFO.txt").write_text(f"rust manifest: {'a' * 64} (UNPINNED)\n", encoding="utf-8")
    assert any("isn't pinned" in p and "manifest" in p for p in compare.check([out], repo))


def test_the_build_pins_rust_by_its_manifest() -> None:
    text = (CANON / "build.sh").read_text(encoding="utf-8")
    assert "multirust-channel-manifest.toml" in text and "$RUST_MANIFEST_SHA256" in text
    pin = _sh_var(CANON / "pins.sh", "RUST_MANIFEST_SHA256")
    assert pin == "unpinned" or re.fullmatch(r"[0-9a-f]{64}", pin)


def test_the_build_stops_on_a_failing_library_script() -> None:
    text = (CANON / "build.sh").read_text(encoding="utf-8")
    assert "DOMOVOI_NO_COMPARE=1" in text and 'die "build-android.sh ($lib) failed"' in text
    for lib in ("tor", "calls"):
        script = (REPO / "native" / f"domovoi-{lib}" / "build-android.sh").read_text(encoding="utf-8")
        assert 'DOMOVOI_NO_COMPARE:-0}" = 1' in script and '"$out/BUILD-INFO.txt"' in script


def _trees(info: str) -> str:
    """The source part of a BUILD-INFO source line: the tree and file
    hashes, without the commit (each platform builds a different commit of
    the same sources)."""
    m = re.search(r"^source: domovoi-[a-z]+ at commit [0-9a-f]{40} \((.+)\)$", info, re.M)
    assert m, info
    return m.group(1)


@pytest.mark.parametrize("lib,parts", [
    ("tor", ["src", "include", "vendor", "Cargo.toml", "Cargo.lock"]),
    ("calls", ["src", "include"]),
])
def test_both_platforms_record_this_trees_sources(lib: str, parts: list[str]) -> None:
    """Security M6: the Android record and the iPhone record name the same
    source trees, and they are this commit's (no library of other sources
    ships)."""
    import subprocess
    record = (REPO / "android" / "native" / f"domovoi-{lib}" / "BUILD-INFO.txt").read_text(encoding="utf-8")
    assert "local changes" not in record, "a record of a build with local changes"
    android = _trees(record)
    iphone = _trees((REPO / "ios" / "Vendor" / f"domovoi-{lib}" / "BUILD-INFO.txt").read_text(encoding="utf-8"))
    assert android == iphone
    for part in parts:
        tree = subprocess.run(["git", "-C", str(REPO), "rev-parse", f"HEAD:native/domovoi-{lib}/{part}"],
                              capture_output=True, text=True, check=True).stdout.strip()
        assert tree in android, f"{lib} {part}: this commit's {tree} isn't in the records ({android})"


def test_an_apk_built_from_source_must_equal_the_published_one() -> None:
    """Security condition 6: the APK with the canonical build's libraries
    (from source, as F-Droid builds it) is held byte for byte to leg a."""
    doc = _wf("ci.yml")
    src = doc["jobs"]["android-repro-source"]
    assert set(src["needs"]) == {"changes", "native-libs"}
    assert "native_libs == 'true'" in src["if"] and "needs.native-libs.result == 'success'" in src["if"]
    steps = str(src["steps"])
    assert "native-libs-runner" in steps and "DOMOVOI_NATIVE_FROM=/native" in steps
    cmp_job = doc["jobs"]["android-repro-compare"]
    assert "android-repro-source" in cmp_job["needs"]
    assert "others+=(source)" in str(cmp_job["steps"]) and "SOURCE_RESULT" in str(cmp_job["steps"])
    assert "android-repro-source" in doc["jobs"]["ci-ok"]["needs"]
    apks = (REPO / "android" / "build-env" / "build-apks.sh").read_text(encoding="utf-8")
    assert "-Pdomovoi.tor.fromSource=$DOMOVOI_NATIVE_FROM/tor" in apks
    assert "-Pdomovoi.calls.fromSource=$DOMOVOI_NATIVE_FROM/calls" in apks


def test_rust_stds_clang_17_is_allowed_on_armv7_only(tmp_path: Path) -> None:
    repo, out = _fake(tmp_path)
    for abi, ok in (("armeabi-v7a", True), ("arm64-v8a", False)):
        f = out / "tor" / "jniLibs" / abi / "libdomovoi_tor.so"
        f.write_bytes(_elf(f"tor-{abi}", [compare.CLANG21, RUSTC, compare.CLANG17_STD]))
    problems = compare.check([out], repo)
    assert any("arm64-v8a" in p and "17.0.2" in p for p in problems)
    assert not any("armeabi-v7a" in p and "17.0.2" in p for p in problems)


def test_a_tor_library_without_its_idents_fails(tmp_path: Path) -> None:
    """A change to stripping must not switch the guard off."""
    repo, out = _fake(tmp_path)
    (out / "tor" / "jniLibs" / "x86" / "libdomovoi_tor.so").write_bytes(_elf("tor-x86"))
    problems = compare.check([out], repo)
    assert any("tor x86 doesn't name" in p and "rustc" in p for p in problems), problems


@pytest.mark.parametrize("cut", [10, 40, 70])
def test_a_cut_short_file_fails_cleanly(tmp_path: Path, cut: int) -> None:
    repo, out = _fake(tmp_path)
    f = out / "tor" / "jniLibs" / "x86_64" / "libdomovoi_tor.so"
    f.write_bytes(f.read_bytes()[:cut])
    problems = compare.check([out], repo)
    assert any("can't be read as ELF" in p for p in problems), problems


def test_a_canonical_build_is_of_a_clean_commit() -> None:
    text = (CANON / "build.sh").read_text(encoding="utf-8")
    assert "is not a git checkout" in text and "status --porcelain --untracked-files=no" in text
    # The pin is checked before the toolchain runs.
    body = text[text.index("check_rust() {"):]
    assert body.index("rust_manifest_line") < body.index("rustc -vV")


def _components(tmp: Path, manifest: str) -> tuple[int, str]:
    """build.sh's manifest_components on a manifest text: (exit code, output)."""
    import shutil
    import subprocess
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("no bash")
    f = tmp / "manifest.toml"
    f.write_text(manifest, encoding="utf-8", newline="\n")
    script = (CANON / "build.sh").read_text(encoding="utf-8")
    body = script[script.index("MANIFEST_LINE="):]
    body = body[:body.index("\n}\n") + 3]
    prog = 'die() { echo "DIE: $*"; exit 1; }\n' + body + 'manifest_components "$1"\n'
    r = subprocess.run([bash, "-c", prog, "x", f.as_posix()], capture_output=True, text=True)
    return r.returncode, r.stdout


HONEST = """manifest-version = "2"
[pkg.cargo.target.x86_64-unknown-linux-gnu]
available = true
hash = "aa11"
xz_hash = "bb22"
"""


def test_the_rust_digest_takes_every_hash_kind(tmp_path: Path) -> None:
    rc, base = _components(tmp_path, HONEST)
    assert rc == 0 and "xz_hash bb22" in base
    rc, more = _components(tmp_path, HONEST + 'zst_hash = "cc33"\n')
    assert rc == 0 and "zst_hash cc33" in more and more != base


@pytest.mark.parametrize("bad", [
    'hash="aa11"\n',                        # not how rustup writes it
    'xz_hash = """\nbb22"""\n',             # a multi-line string
    "note = '''hash = \"aa11\"'''\n",
])
def test_the_rust_digest_refuses_a_file_rustup_did_not_write(tmp_path: Path, bad: str) -> None:
    rc, out = _components(tmp_path, "[pkg.cargo.target.x86_64-unknown-linux-gnu]\n" + bad)
    assert rc != 0 and "DIE" in out


def test_the_rust_digest_reads_rustups_star_target(tmp_path: Path) -> None:
    rc, out = _components(tmp_path, '[pkg.rust-src.target."*"]\nhash = "aa11"\n')
    assert rc == 0 and out.strip() == "rust-src * hash aa11"


@pytest.mark.parametrize("header", [
    "[pkg.rust-src.target.'*']",                          # single quotes
    '[pkg.rustc."target".x86_64-unknown-linux-gnu]',      # a quoted segment
    "[ pkg.rustc.target.x86_64-unknown-linux-gnu ]",      # spaces
    "[pkg.rustc.target.'x86_64\"-unknown-linux-gnu']",   # a quote inside
])
def test_the_rust_digest_refuses_a_header_rustup_does_not_write(tmp_path: Path, header: str) -> None:
    rc, out = _components(tmp_path, header + '\nhash = "aa11"\n')
    assert rc != 0 and "lines rustup doesn't write" in out


def test_rustups_own_headers_pass(tmp_path: Path) -> None:
    rc, _out = _components(tmp_path, '[pkg.rust-std]\n[[artifacts.x]]\n[pkg.rust-std.target.aarch64-linux-android]\n'
                                     'hash = "aa11"\n[renames.rls]\n[profiles]\n')
    assert rc == 0


def test_rustups_quoted_dotted_target_passes(tmp_path: Path) -> None:
    """rustup puts a target with a dot in its name in double quotes (Security
    ran a real 1.29.3 manifest: 9 such headers)."""
    rc, out = _components(tmp_path, '[pkg.rust-std.target."thumbv8m.base-none-eabi"]\navailable = true\n'
                                     'url = "https://x/a.tar.gz"\nhash = "aa11"\ncomponents = ["a", "b"]\n')
    assert rc == 0 and out.strip() == "rust-std thumbv8m.base-none-eabi hash aa11"


@pytest.mark.parametrize("line", [
    '  hash = "aa11"',                 # indented
    '"hash" = "aa11"',                 # a quoted key
    'h\\u0061sh = "aa11"',            # an escaped key
    'x = { hash = "aa11" }',           # an inline table
    'hash = "AA11"',                   # not lowercase hex
])
def test_any_line_rustup_does_not_write_stops_the_build(tmp_path: Path, line: str) -> None:
    rc, out = _components(tmp_path, "[pkg.cargo.target.x86_64-unknown-linux-gnu]\n" + line + "\n")
    assert rc != 0 and "DIE" in out
