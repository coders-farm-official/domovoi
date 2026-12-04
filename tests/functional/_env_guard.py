"""The checkout's settings file, for the throwaway tools.

The core's Settings ``env_file`` is fixed to ``<checkout>/domovoi/.env``
(``domovoi/config.py``, ``_ENV_FILE``) and every dashboard or admin save
writes there. A throwaway therefore writes into the checkout it boots
from, and several throwaways on one checkout leak settings into each
other. So:

* ``up`` refuses to start when that file exists, naming its keys (never
  its values), unless ``--allow-existing-env``;
* ``down`` warns when the run created the file, and deletes it only with
  ``--clean-env`` and only when this run created it (or, after the run is
  gone, when the file still matches what the run left).

Nothing here ever edits a ``.env`` it did not see created by a run:
``DOMOVOI_REPO`` may name a developer checkout with a real one.

Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

#: The marker a run leaves in its runs folder when `down` kept a .env it created.
CREATED_ENV_MARKER = "created-env.json"


def repo_env_file(repo: Path) -> Path:
    """``<checkout>/domovoi/.env``: the file the core's Settings read and write."""
    return Path(repo) / "domovoi" / ".env"


def env_file_keys(path: Path) -> list[str]:
    """The keys an env file sets, sorted. Values are never returned, and
    never read past the ``=``."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    keys: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, _ = line.partition("=")
        key = key.strip()
        if sep and key:
            keys.add(key)
    return sorted(keys)


def file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _keys_text(keys: list[str]) -> str:
    return ", ".join(keys) if keys else "no keys"


def _read_marker(marker: Path) -> dict | None:
    try:
        return json.loads(Path(marker).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def check_env_at_up(repo: Path, allow_existing: bool, tool: str, runs: Path | None = None) -> dict:
    """The settings-file record for current.json, or a refusal when the
    checkout already has a ``domovoi/.env`` and ``allow_existing`` is off.
    Never touches the file."""
    path = repo_env_file(repo)
    existed = path.exists()
    record = {"path": str(path), "existed_at_up": existed, "sha256_at_up": None, "keys_at_up": []}
    if not existed:
        return record
    keys = env_file_keys(path)
    if not allow_existing:
        hint = ""
        marker = _read_marker(Path(runs) / CREATED_ENV_MARKER) if runs is not None else None
        if marker and marker.get("path") == str(path) and marker.get("sha256") == file_sha256(path):
            hint = (f" An earlier run ({marker.get('stamp')}) created it and left it: "
                    f"`{tool} down --clean-env` removes it.")
        raise SystemExit(
            f"{path} already exists (keys: {_keys_text(keys)}). The throwaway core reads its settings "
            "from that file and every dashboard or admin save writes into it, so its values would "
            "leak into this run and this run's saves would leak into the checkout (and into the next "
            "throwaway that boots from it). Use a checkout without domovoi/.env - one checkout per "
            f"concurrent throwaway - or pass --allow-existing-env to run with it anyway.{hint} "
            f"{tool} never edits or deletes a .env it did not see a run create.")
    record.update({"sha256_at_up": file_sha256(path), "keys_at_up": keys})
    return record


def check_env_at_down(record: dict | None, repo: Path, runs: Path, clean: bool, tool: str,
                      stamp: str | None = None) -> list[str]:
    """What `down` says about the checkout's ``domovoi/.env``. Deletes it only
    when ``clean`` and this run created it (``record`` says it was absent at
    `up`), or, with no run recorded, when the marker an earlier `down` left
    still matches the file byte for byte."""
    marker_path = Path(runs) / CREATED_ENV_MARKER
    notes: list[str] = []
    if record is None:
        marker = _read_marker(marker_path)
        if not marker:
            return notes
        path = Path(marker.get("path") or "")
        if not path.exists():
            marker_path.unlink(missing_ok=True)
            return notes
        if file_sha256(path) != marker.get("sha256"):
            notes.append(f"{path} changed since run {marker.get('stamp')} left it; not deleting it "
                         f"(keys now: {_keys_text(env_file_keys(path))})")
            marker_path.unlink(missing_ok=True)
            return notes
        if clean:
            path.unlink()
            marker_path.unlink(missing_ok=True)
            notes.append(f"deleted {path} (created by run {marker.get('stamp')})")
        else:
            notes.append(f"WARNING: {path} was created by run {marker.get('stamp')} "
                         f"(keys: {_keys_text(marker.get('keys') or [])}); `{tool} down --clean-env` deletes it")
        return notes

    path = Path(record.get("path") or repo_env_file(repo))
    if not path.exists():
        return notes
    keys = env_file_keys(path)
    if record.get("existed_at_up"):
        if file_sha256(path) != record.get("sha256_at_up"):
            added = sorted(set(keys) - set(record.get("keys_at_up") or []))
            notes.append(f"WARNING: this run changed the existing {path} (it was there before `up`; "
                         f"keys now: {_keys_text(keys)}"
                         + (f"; added: {', '.join(added)}" if added else "")
                         + "). Left as it is: check it by hand.")
        return notes
    if clean:
        path.unlink()
        marker_path.unlink(missing_ok=True)
        notes.append(f"deleted {path}: this run created it (keys: {_keys_text(keys)})")
        return notes
    try:
        Path(runs).mkdir(parents=True, exist_ok=True)
        marker_path.write_text(json.dumps({"path": str(path), "sha256": file_sha256(path),
                                           "keys": keys, "stamp": stamp}, indent=2), encoding="utf-8")
    except OSError:
        pass
    notes.append(f"WARNING: this run created {path} (keys: {_keys_text(keys)}). The next `up` from this "
                 f"checkout will refuse to start until it is gone: `{tool} down --clean-env` deletes it.")
    return notes
