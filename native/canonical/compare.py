"""Check canonical builds of the phone's native libraries (README.md beside this file).

    python3 native/canonical/compare.py OUT [OUT ...]

Each OUT is a build.sh output folder (``tor/jniLibs/<abi>/libdomovoi_tor.so``
and ``calls/jniLibs/<abi>/libdomovoi_calls.so``). Every library in each OUT
must have exactly the SHA-256 that the repository records for it
(``android/native/domovoi-tor/SHA256SUMS``, ``android/native/domovoi-calls/SHA256SUMS``),
and with more than one OUT, the builds must be byte-identical to each other.

Fails closed: a missing library, a missing or extra line in a SHA256SUMS, a
malformed line, an ABI or library missing from a build, or any difference
is a failure (exit 1), never a skip. Reads files only; imports nothing from
the repository.
"""

from __future__ import annotations

import hashlib
import re
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LIBS = ("tor", "calls")
ABIS = ("arm64-v8a", "armeabi-v7a", "x86_64", "x86")
LINE = re.compile(r"^([0-9a-f]{64})  jniLibs/([A-Za-z0-9_-]+)/(libdomovoi_[a-z]+\.so)$")

CLANG21 = ("Android (13989888, +pgo, +bolt, +lto, +mlgo, based on r563880c) clang version 21.0.0 "
           "(https://android.googlesource.com/toolchain/llvm-project 5e96669f06077099aa41290cdb4c5e6fa0f59349)")
LLD21 = ("Linker: LLD 21.0.0 (/mnt/disks/build-disk/src/googleplex-android/llvm-r563880-release/out/llvm-project/llvm "
         "5e96669f06077099aa41290cdb4c5e6fa0f59349)")
RUSTC = "rustc version 1.100.1 (20ddd0171 2026-11-25)"
#: NDK r26's clang: what built Rust's own prebuilt std objects for armv7
#: (rust-std's compiler-builtins), seen there only (2026-12-18 diagnostic).
CLANG17_STD = ("Android (11349228, +pgo, +bolt, +lto, -mlgo, based on r487747e) clang version 17.0.2 "
               "(https://android.googlesource.com/toolchain/llvm-project d9f89f4d16663d5012e5c09495f3b30ece3d2362)")

#: Security condition 2: the toolchain idents each canonical library's
#: ``.comment`` may hold, by (library, ABI), and no other: the pinned NDK r29
#: clang and LLD (Google's linux-x86_64 build), the pinned rustc, and r26's
#: clang only where Rust's std brings it. Another ident means another
#: compiler took part (the Mac's NDK clang names itself "-bolt ... -mlgo"; a
#: runner's own cc or another NDK on it would name itself too).
#: ``REQUIRED_IDENTS``: what must be there, so that a change to stripping
#: can't switch the guard off. The calls library is stripped of .comment
#: (llvm-strip --remove-section=.comment): the guard checks nothing there;
#: two unlike hosts making the same bytes is what covers it.
ALLOWED_IDENTS = {
    ("tor", abi): frozenset({CLANG21, LLD21, RUSTC} | ({CLANG17_STD} if abi == "armeabi-v7a" else set()))
    for abi in ABIS
} | {("calls", abi): frozenset() for abi in ABIS}
REQUIRED_IDENTS = {("tor", abi): frozenset({CLANG21, RUSTC, LLD21}) for abi in ABIS} | {
    ("calls", abi): frozenset() for abi in ABIS}


def comment_idents(data: bytes) -> list[str] | None:
    """The NUL-separated strings of an ELF file's ``.comment`` section; None
    when it has none; raises ValueError for a file that isn't ELF."""
    if data[:4] != b"\x7fELF":
        raise ValueError("not an ELF file")
    is64 = data[4] == 2
    end = "<" if data[5] == 1 else ">"
    if is64:
        shoff, = struct.unpack_from(end + "Q", data, 0x28)
        shentsize, shnum, shstrndx = struct.unpack_from(end + "HHH", data, 0x3A)
    else:
        shoff, = struct.unpack_from(end + "I", data, 0x20)
        shentsize, shnum, shstrndx = struct.unpack_from(end + "HHH", data, 0x2E)

    def section(i: int) -> tuple[int, int, int]:
        base = shoff + i * shentsize
        if is64:
            name, = struct.unpack_from(end + "I", data, base)
            off, size = struct.unpack_from(end + "QQ", data, base + 0x18)
        else:
            name, = struct.unpack_from(end + "I", data, base)
            off, size = struct.unpack_from(end + "II", data, base + 0x10)
        return name, off, size

    _n, stroff, _s = section(shstrndx)
    for i in range(shnum):
        name, off, size = section(i)
        label = data[stroff + name:data.index(b"\0", stroff + name)]
        if label == b".comment":
            return [x.decode("utf-8", "replace") for x in data[off:off + size].split(b"\0") if x]
    return None


def expected(repo: Path = REPO) -> tuple[dict[tuple[str, str], str], list[str]]:
    """``(lib, abi) -> sha256`` from the repository's records, and problems."""
    want: dict[tuple[str, str], str] = {}
    problems: list[str] = []
    for lib in LIBS:
        path = repo / "android" / "native" / f"domovoi-{lib}" / "SHA256SUMS"
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            problems.append(f"{path.relative_to(repo)}: unreadable ({e.strerror})")
            continue
        seen: set[str] = set()
        for n, raw in enumerate(text.splitlines(), 1):
            if not raw.strip():
                continue
            m = LINE.match(raw)
            if not m or m.group(3) != f"libdomovoi_{lib}.so":
                problems.append(f"{path.relative_to(repo)}:{n}: not a line for libdomovoi_{lib}.so: {raw!r}")
                continue
            sha, abi = m.group(1), m.group(2)
            if abi not in ABIS:
                problems.append(f"{path.relative_to(repo)}:{n}: unknown ABI {abi}")
            elif abi in seen:
                problems.append(f"{path.relative_to(repo)}:{n}: {abi} twice")
            else:
                seen.add(abi)
                want[(lib, abi)] = sha
        for abi in ABIS:
            if abi not in seen:
                problems.append(f"{path.relative_to(repo)}: no line for {abi}")
    return want, problems


def built(out: Path) -> tuple[dict[tuple[str, str], str], list[str]]:
    got: dict[tuple[str, str], str] = {}
    problems: list[str] = []
    for lib in LIBS:
        for abi in ABIS:
            f = out / lib / "jniLibs" / abi / f"libdomovoi_{lib}.so"
            try:
                got[(lib, abi)] = hashlib.sha256(f.read_bytes()).hexdigest()
            except OSError:
                problems.append(f"{out}: no {lib} library for {abi}")
    return got, problems


def check(outs: list[Path], repo: Path = REPO) -> list[str]:
    """Every problem; empty means all builds equal the records and each other."""
    if not outs:
        return ["no build to check"]
    want, problems = expected(repo)
    builds = []
    for out in outs:
        got, p = built(out)
        problems += p
        # Security condition 2 (M1): the toolchain came from the release
        # manifest pins.sh pins; build.sh says so, or says UNPINNED.
        try:
            info = (out / "BUILD-INFO.txt").read_text(encoding="utf-8")
        except OSError:
            problems.append(f"{out}: no BUILD-INFO.txt")
        else:
            if not re.search(r"^rust manifest: [0-9a-f]{64} \(pinned\)$", info, re.M):
                problems.append(f"{out}: built with a Rust release manifest that isn't pinned (pins.sh RUST_MANIFEST_SHA256)")
        builds.append((out, got))
        for lib in LIBS:
            for abi in ABIS:
                f = out / lib / "jniLibs" / abi / f"libdomovoi_{lib}.so"
                try:
                    idents = comment_idents(f.read_bytes())
                except OSError:
                    continue  # said above
                except (ValueError, IndexError, struct.error) as e:
                    problems.append(f"{out}: {lib} {abi} can't be read as ELF: {e}")
                    continue
                for ident in idents or []:
                    if ident not in ALLOWED_IDENTS[(lib, abi)]:
                        problems.append(f"{out}: {lib} {abi} was built in part by a toolchain that isn't pinned: {ident!r}")
                for ident in sorted(REQUIRED_IDENTS[(lib, abi)] - set(idents or [])):
                    problems.append(f"{out}: {lib} {abi} doesn't name {ident!r} in its .comment "
                                    "(was it stripped? the toolchain guard needs it)")
        for key, sha in sorted(got.items()):
            if key in want and want[key] != sha:
                problems.append(f"{out}: {key[0]} {key[1]} is {sha}, the repository records {want[key]}")
    first_out, first = builds[0]
    for out, got in builds[1:]:
        for key in sorted(set(first) | set(got)):
            if first.get(key) != got.get(key):
                problems.append(f"{key[0]} {key[1]}: {first_out} has {first.get(key)}, {out} has {got.get(key)}")
    return problems


def main(argv: list[str]) -> int:
    outs = [Path(a) for a in argv]
    problems = check(outs)
    for out in outs:
        got, _ = built(out)
        for (lib, abi), sha in sorted(got.items()):
            print(f"{sha}  {out.name}/{lib}/{abi}")
    if problems:
        for p in problems:
            print(f"FAIL: {p}")
        return 1
    print(f"OK: {len(outs)} build(s), {len(LIBS) * len(ABIS)} libraries each, all equal to the repository's SHA256SUMS")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
