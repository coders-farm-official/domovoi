#!/usr/bin/env python3
"""What training holds back so the wake-word test has something new to hear.

Standard library only: the image imports it from inside the voice generator
(the Dockerfile patches the generator's speaker walk to call
:func:`allowed_ids`), and CI imports it directly.

Two things are held back:

* **100 voices** (50 women's, 50 men's) of the generator's 904, listed in
  ``voices.json``. While ``WAKE_HOLDOUT=1`` the walk skips them; without it,
  or when the table can't be read or doesn't match the generator, the walk
  is exactly upstream's.
* **a tenth of the background clips and room impulse responses**, chosen by
  a hash of the file name and hard-linked into ``train`` and ``heldout``
  folders. Nothing is moved or deleted: the cache volume is shared between
  houses, and a house on an older image still reads the original folders.

Nothing here may stop a training: every failure means "nothing held out".
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

#: The number of the split. It goes into the spoken fingerprint (so cached
#: clips are made again) and into the ``.split`` file beside a model.
SPLIT = 1
TEST_VOICES_PER_TYPE = 50
#: Test voices have indexes from here up: the generator's walk takes its
#: first speaker from the lowest ones.
LOWEST_TEST_VOICE = 200
ENV = "WAKE_HOLDOUT"


def load_voices(path: Path | None = None) -> dict | None:
    """``voices.json``, checked; None when it can't be used."""
    path = Path(path) if path else Path(__file__).with_name("voices.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        n = data["num_speakers"]
        types = data["types"]
        test = data["test_voices"]
        if data["schema"] != 1 or len(types) != n or set(types) - {"f", "m"}:
            return None
        if len(set(test)) != len(test) or not all(
                type(v) is int and LOWEST_TEST_VOICE <= v < n for v in test):
            return None
        for t in ("f", "m"):
            if sum(1 for v in test if types[v] == t) != TEST_VOICES_PER_TYPE:
                return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return data


def test_voices(table: dict) -> list[tuple[int, str]]:
    """(voice index, "f" or "m"), women and men taking turns."""
    women = sorted(v for v in table["test_voices"] if table["types"][v] == "f")
    men = sorted(v for v in table["test_voices"] if table["types"][v] == "m")
    out: list[tuple[int, str]] = []
    for w, m in zip(women, men):
        out += [(w, "f"), (m, "m")]
    return out


def allowed_ids(num_speakers: int, env=None, path: Path | None = None) -> list[int]:
    """The speaker indexes the generator's walk may use."""
    everyone = list(range(num_speakers))
    env = os.environ if env is None else env
    if env.get(ENV) != "1":
        return everyone
    table = load_voices(path)
    if table is None or table["num_speakers"] != num_speakers:
        return everyone
    held = set(table["test_voices"])
    return [i for i in everyone if i not in held]


def is_held_out(name: str) -> bool:
    """A tenth of all file names, the same ones on every house."""
    return int(hashlib.sha256(name.encode("utf-8")).hexdigest()[:8], 16) % 10 == 0


def split_folder(src: Path, dst: Path) -> tuple[Path, Path] | None:
    """Hard-link ``src``'s WAVs into ``dst/train`` and ``dst/heldout``.
    Returns the two folders, or None when the links can't be made (or a
    side would be empty). Safe to run again, and beside another run."""
    train, heldout = Path(dst) / "train", Path(dst) / "heldout"
    try:
        names = sorted(p.name for p in Path(src).glob("*.wav"))
        held = [n for n in names if is_held_out(n)]
        if not held or len(held) == len(names):
            return None
        train.mkdir(parents=True, exist_ok=True)
        heldout.mkdir(parents=True, exist_ok=True)
        for name in names:
            target = (heldout if is_held_out(name) else train) / name
            try:
                os.link(Path(src) / name, target)
            except FileExistsError:
                pass
    except OSError:
        return None
    return train, heldout
