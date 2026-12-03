"""Small secrets sealed at rest in the database (1.6.0, the guest Wi-Fi
password first).

A value is sealed with AES-256-GCM (``cryptography``, already a core
dependency: Apache-2.0 OR BSD-3-Clause) under a key that lives in a file
of its own, ``~/.domovoi/secret-box.key`` (32 random bytes, mode 0600,
made once on first use). The database holds only the sealed bytes, so a
database dump, a rolled-back copy or a stolen backup of Postgres alone
doesn't give the value away; the key file has to come with it. Moving a
house means copying ``~/.domovoi`` as well (it always did).

Each value is bound to its purpose (the GCM associated data), so a sealed
value can't be moved from one column to another and still open.

Format: ``b"S1" + nonce (12) + ciphertext and tag``. Nothing here logs a
value, sealed or open.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path

KEY_FILE = "secret-box.key"
KEY_BYTES = 32
_MAGIC = b"S1"
_NONCE = 12


class SecretBoxError(Exception):
    """A sealed value that can't be opened (another key, damaged)."""


def key_path() -> Path:
    from domovoi import admin_auth

    return Path(admin_auth.CONFIG_DIR) / KEY_FILE


def _create_once(path: Path, data: bytes) -> bytes:
    """Write ``data`` to ``path`` unless a file is there already (exclusive,
    0600, through a temp name so no reader sees half a key); return what
    the file holds either way (the same pattern as domovoi/away/keys.py)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(tmp, flags, 0o600)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.link(tmp, path)  # fails if another process made it first
        except FileExistsError:
            pass
        except OSError:
            if not path.exists():
                os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return path.read_bytes()


def _key(*, create: bool) -> bytes | None:
    path = key_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        if not create:
            return None
        raw = _create_once(path, secrets.token_bytes(KEY_BYTES))
    if len(raw) != KEY_BYTES:
        raise SecretBoxError("the secret key file is damaged")
    return raw


def seal(value: str, purpose: str) -> bytes:
    """``value`` sealed for ``purpose`` (made with a fresh nonce each time)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _key(create=True)
    assert key is not None
    nonce = secrets.token_bytes(_NONCE)
    return _MAGIC + nonce + AESGCM(key).encrypt(nonce, value.encode("utf-8"), purpose.encode("utf-8"))


def open_sealed(blob: bytes | memoryview | None, purpose: str) -> str | None:
    """The value sealed in ``blob`` for ``purpose``; None for no blob.
    Raises :class:`SecretBoxError` when it can't be opened."""
    if blob is None:
        return None
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    data = bytes(blob)
    if len(data) < len(_MAGIC) + _NONCE + 16 or not data.startswith(_MAGIC):
        raise SecretBoxError("not a sealed value")
    key = _key(create=False)
    if key is None:
        raise SecretBoxError("the secret key file is missing")
    nonce = data[len(_MAGIC):len(_MAGIC) + _NONCE]
    try:
        plain = AESGCM(key).decrypt(nonce, data[len(_MAGIC) + _NONCE:], purpose.encode("utf-8"))
    except InvalidTag as e:
        raise SecretBoxError("the sealed value doesn't open with this key") from e
    return plain.decode("utf-8")
