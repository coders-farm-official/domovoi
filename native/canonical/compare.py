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
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LIBS = ("tor", "calls")
ABIS = ("arm64-v8a", "armeabi-v7a", "x86_64", "x86")
LINE = re.compile(r"^([0-9a-f]{64})  jniLibs/([A-Za-z0-9_-]+)/(libdomovoi_[a-z]+\.so)$")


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
        builds.append((out, got))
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
