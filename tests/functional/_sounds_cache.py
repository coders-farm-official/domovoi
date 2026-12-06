"""A per-user cache of the core's rendered sound clips (ft.py, vt.py).

On a fresh run home the core's first boot renders every canned clip,
the sample, the greeting bank and the setup lines in the run's Piper voice
(``domovoi/canned_sounds.py``): about 150 clips, before ``/v1/health``
answers. That can take longer than the whole health wait.

So the harness keeps the clips a finished boot rendered in
``%USERPROFILE%\\.domovoi-ft-cache\\sounds-<key>`` and seeds each new run's
``SOUNDS_DIR`` from it. ``<key>`` hashes what changes the clips:

* ``domovoi/canned_sounds.py`` (the canned lines, the sample line, the
  setup lines and the render rules);
* ``domovoi/phonemizer/`` (the "say it like" entries are part of each
  clip's sidecar hash);
* the migrations that seed the voice registry or the greeting bank;
* the Piper voice files (by SHA-256) and the clip-relevant environment
  (``BOT_NAME``, ``TTS_ENGINE``, ``TTS_PIPER_VOICE``).

A stale cache is still safe: the core checks every clip's sidecar (voice
and text hash) and re-renders only clips that disagree. The cache only
saves the renders that would come out the same.

``FT_CACHE_DIR`` moves the cache root. A cache is written once, whole
(copied to a temporary folder, then renamed), so parallel lanes never see
half a cache.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Iterable, Mapping

#: Environment keys whose value changes what a clip says or sounds like.
CLIP_ENV_KEYS = ("BOT_NAME", "TTS_ENGINE", "TTS_PIPER_VOICE")
_COMPLETE = ".ft-cache-complete"
_SEED_MIGRATION_WORDS = ("greeting", "voices")


def cache_root() -> Path:
    explicit = os.environ.get("FT_CACHE_DIR")
    if explicit:
        return Path(explicit)
    return Path(os.environ.get("USERPROFILE") or Path.home()) / ".domovoi-ft-cache"


def _files(paths: Iterable[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out.extend(f for f in sorted(p.rglob("*")) if f.is_file() and "__pycache__" not in f.parts)
        elif p.is_file():
            out.append(p)
    return out


def clip_inputs(repo: Path) -> list[Path]:
    """The repo files whose content changes the rendered clips."""
    dom = repo / "domovoi"
    migrations = []
    for f in sorted((dom / "db" / "migrations").glob("V*.sql")):
        text = f.read_text(encoding="utf-8", errors="replace").lower()
        if any(word in text for word in _SEED_MIGRATION_WORDS):
            migrations.append(f)
    return _files([dom / "canned_sounds.py", dom / "phonemizer", *migrations])


def cache_key(repo: Path, voice_files: Mapping[str, str], env: Mapping[str, str]) -> str:
    """16 hex characters naming one cache: see the module docstring."""
    h = hashlib.sha256()
    for f in clip_inputs(repo):
        h.update(f.relative_to(repo).as_posix().encode("utf-8") + b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    for name, sha in sorted(voice_files.items()):
        h.update(f"voice:{name}={sha}\0".encode("utf-8"))
    for key in CLIP_ENV_KEYS:
        h.update(f"env:{key}={env.get(key, '')}\0".encode("utf-8"))
    return h.hexdigest()[:16]


def cache_dir(key: str) -> Path:
    return cache_root() / f"sounds-{key}"


def clip_count(sounds_dir: Path) -> int:
    """Rendered clips under a sounds dir (``.mp3`` and ``.wav``)."""
    try:
        return sum(1 for f in sounds_dir.rglob("*") if f.suffix in (".mp3", ".wav"))
    except OSError:
        return 0


def seed(sounds_dir: Path, key: str) -> int:
    """Copy a complete cache into ``sounds_dir``. Returns the clip count
    copied (0 when there is no complete cache for ``key``)."""
    src = cache_dir(key)
    if not (src / _COMPLETE).is_file():
        return 0
    sounds_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, sounds_dir, dirs_exist_ok=True, ignore=shutil.ignore_patterns(_COMPLETE))
    return clip_count(sounds_dir)


def save(sounds_dir: Path, key: str) -> bool:
    """Keep what a finished boot rendered, once per key: copied whole to a
    temporary folder, then renamed into place. False when a complete cache
    already exists, there is nothing to keep, or another run got there
    first."""
    dest = cache_dir(key)
    if (dest / _COMPLETE).is_file() or clip_count(sounds_dir) == 0:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f"{dest.name}.tmp-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(sounds_dir, tmp)
    (tmp / _COMPLETE).write_text("ok\n", encoding="utf-8")
    if dest.exists():
        # A half-written cache from a crashed run (no marker): replace it.
        shutil.rmtree(dest, ignore_errors=True)
    try:
        os.replace(tmp, dest)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        return False
    return True
