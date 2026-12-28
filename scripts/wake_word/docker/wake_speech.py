#!/usr/bin/env python3
"""The false-wake half of the wake-word test: hours of people reading aloud
that no wake word was trained on (LibriSpeech test-clean and test-other,
CC BY 4.0, https://www.openslr.org/12/).

Two steps. :func:`download` runs where there is a network (turning training
on, a training); it never raises, so a failed download fails nothing.
:func:`build_features` runs in the test, which has no network: it turns the
audio into openWakeWord's streaming features, one frame per 80 ms chunk, as
a room computes them. The features don't depend on the word, so they are
computed once per server and the audio is deleted. Both steps resume where
they stopped. :func:`score` runs a word's small model over the features.

Standard library and numpy; reading FLAC, the feature model and the word's
model are handed in as functions, so CI runs this with fakes.
"""

from __future__ import annotations

import errno
import hashlib
import json
import shutil
import tarfile
import time
import urllib.request
from pathlib import Path

import numpy as np

SOURCE = "librispeech-test"
BASE_URL = "https://www.openslr.org/resources/12/"
#: name, size in bytes (openslr's), SHA-256 (as torchaudio pins them in
#: torchaudio/datasets/librispeech.py).
ARCHIVES = (
    ("test-clean", 346_663_984,
     "39fde525e59672dc6d1551919b1478f724438a95aa55f874b576be21967e6c23"),
    ("test-other", 328_757_843,
     "d09c181bba5cf717b3dee7d4d592af11a3ee3a09e08ae025c5506f6ebe961c29"),
)
FRAME = 1280
CHUNK_SEC = 0.08
PART_FILES = 200                  # recordings per saved part
MAX_MEMBER_BYTES = 6 * 1024 * 1024
#: Only chunks over this can be part of a wake at any sensitivity the test
#: counts (the gate's floor is never below it).
RUN_FLOOR = 300                   # thousandths
DOWNLOAD_BUDGET_SEC = 600.0
#: Left free after the download: a training needs room for its own files.
DISK_HEADROOM = 3_000_000_000
#: Scoring ready features takes a minute or so; it gets this even when
#: preparing them used the budget.
SCORE_GRACE_SEC = 240.0


def folder(cache: Path) -> Path:
    return Path(cache) / "speech1"


def _done(cache: Path, name: str) -> Path:
    return folder(cache) / f"{name}.done.json"


def ready(cache: Path) -> bool:
    """Every archive's features are there."""
    return all(_done(cache, name).is_file() for name, _s, _h in ARCHIVES)


def downloaded(cache: Path) -> bool:
    """Every archive is either turned into features or on disk."""
    return all(_done(cache, name).is_file() or (folder(cache) / f"{name}.tar.gz").is_file()
               for name, _s, _h in ARCHIVES)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(cache: Path, *, say=lambda line: None, opener=urllib.request.urlopen,
             budget: float = DOWNLOAD_BUDGET_SEC, clock=time.monotonic,
             free=shutil.disk_usage) -> bool:
    """Fetch what is missing, checked against its pin. A part-fetched file is
    kept and continued next time. False when something is still missing;
    never raises."""
    deadline = clock() + budget
    try:
        folder(cache).mkdir(parents=True, exist_ok=True)
        for name, size, digest in ARCHIVES:
            dest = folder(cache) / f"{name}.tar.gz"
            if _done(cache, name).is_file() or dest.is_file():
                continue
            part = dest.with_suffix(".part")
            have = part.stat().st_size if part.is_file() else 0
            if have > size:
                part.unlink()
                have = 0
            if have < size:
                if free(folder(cache)).free < size - have + DISK_HEADROOM:
                    say("speech: not enough free disk; false wakes won't be tested")
                    return False
                say(f"speech: fetching {name} ({size / 1e6:.0f} MB, once)")
                request = urllib.request.Request(BASE_URL + f"{name}.tar.gz")
                if have:
                    request.add_header("Range", f"bytes={have}-")
                with opener(request, timeout=60) as response:
                    # A server that ignores the range sends the whole file.
                    mode = "ab" if have and getattr(response, "status", 200) == 206 else "wb"
                    have = have if mode == "ab" else 0
                    with open(part, mode) as f:
                        while have <= size:
                            if clock() > deadline:
                                say("speech: out of time; the download continues next time")
                                return False
                            # What has arrived, so a trickle can't outlast
                            # the budget.
                            chunk = getattr(response, "read1", response.read)(1 << 20)
                            if not chunk:
                                break
                            f.write(chunk)
                            have += len(chunk)
            if have < size:
                return False
            if have != size or _sha256(part) != digest:
                say(f"speech: {name} isn't the pinned file: removed")
                part.unlink()
                return False
            part.replace(dest)
    except Exception as e:  # noqa: BLE001 - never fails a training or a setup
        if isinstance(e, OSError) and e.errno == errno.ENOSPC:
            for left in folder(cache).glob("*.part"):
                left.unlink(missing_ok=True)      # the training needs the room
        say(f"speech: not downloaded ({e})")
        return False
    return True


def _write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _progress(cache: Path, name: str) -> dict:
    try:
        data = json.loads((folder(cache) / f"{name}.progress.json").read_text("utf-8"))
        if type(data["files"]) is int and type(data["parts"]) is int:
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"files": 0, "parts": 0}


def _save_part(cache: Path, name: str, frames: list, files: int, parts: int) -> int:
    """Write the frames gathered and how far the archive got; returns the
    number of parts."""
    if frames:
        tmp = folder(cache) / f"{name}.{parts:04d}.tmp"
        with open(tmp, "wb") as f:
            np.save(f, np.asarray(frames, dtype=np.float32), allow_pickle=False)
        tmp.replace(folder(cache) / f"{name}.{parts:04d}.npy")
        parts += 1
    _write(folder(cache) / f"{name}.progress.json",
           json.dumps({"files": files, "parts": parts}).encode())
    return parts


def build_features(cache: Path, *, embed, decode, deadline: float, say=lambda line: None,
                   clock=time.monotonic) -> bool:
    """Turn downloaded archives into features. ``decode(bytes)`` gives a
    recording as int16 16 kHz; ``embed(chunk)`` the feature frame of the
    next 80 ms. Stops at ``deadline`` with what it has saved; True when
    everything is done. The audio is read from the archive as it streams:
    nothing is unpacked to disk."""
    for name, _size, _digest in ARCHIVES:
        if _done(cache, name).is_file():
            continue
        archive = folder(cache) / f"{name}.tar.gz"
        if not archive.is_file():
            return False
        at = _progress(cache, name)
        files, parts = at["files"], at["parts"]
        seen = 0
        frames: list = []
        rest = np.zeros(0, dtype=np.int16)
        with tarfile.open(archive, mode="r|gz") as tar:
            for member in tar:
                if not (member.isfile() and member.name.endswith(".flac")
                        and member.size <= MAX_MEMBER_BYTES):
                    continue
                seen += 1
                if seen <= files:
                    continue
                audio = np.concatenate([rest, decode(tar.extractfile(member).read())])
                whole = len(audio) // FRAME * FRAME
                for i in range(0, whole, FRAME):
                    frames.append(embed(audio[i:i + FRAME]))
                rest = audio[whole:]
                files = seen
                late = clock() > deadline
                if late or files % PART_FILES == 0:
                    parts = _save_part(cache, name, frames, files, parts)
                    frames = []
                    say(f"speech: {name}: {files} recordings prepared")
                    if late:
                        return False
        parts = _save_part(cache, name, frames, files, parts)
        _write(_done(cache, name), json.dumps({"parts": parts}).encode())
        archive.unlink()
    return True


def discard(cache: Path) -> None:
    """Drop damaged features: the next download fetches the speech again."""
    for name, _size, _digest in ARCHIVES:
        for path in folder(cache).glob(f"{name}.*"):
            path.unlink(missing_ok=True)


def score(cache: Path, *, head, frames: int, deadline: float,
          clock=time.monotonic) -> dict | None:
    """The word's model over every chunk of the features: how many chunks,
    and the runs of chunks over :data:`RUN_FLOOR` as ``[start, [scores]]``.
    ``head(window)`` scores ``frames`` feature frames. None when not ready
    or out of time."""
    if not ready(cache):
        return None
    window = None
    index = 0
    runs: list = []
    running = False
    for name, _size, _digest in ARCHIVES:
        try:
            parts = json.loads(_done(cache, name).read_text("utf-8"))["parts"]
            blocks = [folder(cache) / f"{name}.{k:04d}.npy" for k in range(parts)]
            if not all(b.is_file() for b in blocks):
                raise ValueError("a part of the speech features is missing")
            for b in blocks:                    # a cut-off part fails here
                np.load(b, allow_pickle=False, mmap_mode="r")
        except (OSError, ValueError, KeyError, TypeError, EOFError):
            discard(cache)
            raise
        for path in blocks:
            block = np.load(path, allow_pickle=False)
            joined = block if window is None else np.concatenate([window, block])
            first = len(joined) - len(block)
            for i in range(len(block)):
                end = first + i + 1
                value = 0
                if end >= frames:
                    got = float(head(joined[end - frames:end]))
                    value = int(round(min(1.0, max(0.0, got)) * 1000)) if got == got else 0
                if value > RUN_FLOOR:
                    if not running:
                        runs.append([index, []])
                        running = True
                    runs[-1][1].append(value)
                else:
                    running = False
                index += 1
            window = joined[-(frames - 1):] if frames > 1 else joined[:0]
            if clock() > deadline:
                return None
    return {"chunks": index, "runs": runs}
