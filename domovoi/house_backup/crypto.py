"""Optional password encryption for a whole-house backup (1.6.0).

Never forced (owner, 2026-12-02). With a password, the archive's tar
stream is sealed in chunks:

* key: scrypt(password, salt 16 B, n=2^17, r=8, p=1) -> 32 bytes;
* each 1 MiB chunk: AES-256-GCM, nonce = 7-byte random prefix + 4-byte
  chunk counter + a last-chunk flag byte (the STREAM construction), the
  file's header as associated data of every chunk.

So a wrong password, an edited byte, a reordered, missing or added chunk,
and a cut-off file (no chunk flagged last) all fail to open. Everything is
``cryptography`` (Apache-2.0 OR BSD-3-Clause), already a core dependency.

The password is only ever an argument here: never logged, stored, or kept
on an object past the key derivation. A lost password is a lost backup:
there is no other way in.

File: ``MAGIC`` (19 B) + version, log2(n), r, p, 0 (5 B) + salt (16 B) +
nonce prefix (7 B), then a 16-byte password check (the GCM tag of nothing
under a nonce no chunk uses, flag byte 2), then the chunks (each its
plaintext length + 16). The check tells a wrong password from a damaged
file.
"""

from __future__ import annotations

import secrets
import struct
from typing import BinaryIO

MAGIC = b"DOMOVOI-BACKUP-ENC\x00"
VERSION = 1
CHUNK = 1 << 20
TAG = 16
SALT = 16
PREFIX = 7
LOG2_N = 17
R = 8
P = 1
HEADER_LEN = len(MAGIC) + 5 + SALT + PREFIX
#: Accepted when reading (a file can't ask for a KDF that eats the server).
MAX_LOG2_N = 20
MAX_PASSWORD = 1024


class WrongPassword(Exception):
    """The password doesn't open this backup (or its first chunk is damaged)."""


class Damaged(Exception):
    """The encrypted backup was changed or cut short."""


def is_encrypted(head: bytes) -> bool:
    return head.startswith(MAGIC)


def _derive(password: str, salt: bytes, log2n: int, r: int, p: int) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    return Scrypt(salt=salt, length=32, n=1 << log2n, r=r, p=p).derive(password.encode("utf-8"))


def _nonce(prefix: bytes, counter: int, last: bool) -> bytes:
    if counter >= (1 << 32) - 1:
        raise Damaged("the backup is too large for its format")
    return prefix + counter.to_bytes(4, "big") + (b"\x01" if last else b"\x00")


def _check_nonce(prefix: bytes) -> bytes:
    """The password check's nonce: a counter and flag no chunk uses."""
    return prefix + b"\xff\xff\xff\xff\x02"


class EncryptingWriter:
    """A write-only file object that seals what is written to ``raw``.
    :meth:`close` writes the last chunk; nothing is valid before it."""

    def __init__(self, raw: BinaryIO, password: str) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if not password or len(password) > MAX_PASSWORD:
            raise ValueError("password length")
        salt = secrets.token_bytes(SALT)
        self._prefix = secrets.token_bytes(PREFIX)
        self._header = MAGIC + struct.pack(">BBBBB", VERSION, LOG2_N, R, P, 0) + salt + self._prefix
        self._aead = AESGCM(_derive(password, salt, LOG2_N, R, P))
        self._raw = raw
        self._buf = bytearray()
        self._n = 0
        self._closed = False
        raw.write(self._header)
        raw.write(self._aead.encrypt(_check_nonce(self._prefix), b"", self._header))

    def write(self, data: bytes) -> int:
        self._buf += data
        while len(self._buf) > CHUNK:
            self._emit(bytes(self._buf[:CHUNK]), last=False)
            del self._buf[:CHUNK]
        return len(data)

    def _emit(self, plain: bytes, *, last: bool) -> None:
        self._raw.write(self._aead.encrypt(_nonce(self._prefix, self._n, last), plain, self._header))
        self._n += 1

    def flush(self) -> None:
        self._raw.flush()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._emit(bytes(self._buf), last=True)
        self._buf = bytearray()
        self._raw.flush()


class DecryptingReader:
    """A read-only file object over an encrypted backup. Raises
    :class:`WrongPassword` when the first chunk won't open,
    :class:`Damaged` for any later fault."""

    def __init__(self, raw: BinaryIO, password: str) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        header = raw.read(HEADER_LEN)
        if len(header) != HEADER_LEN or not header.startswith(MAGIC):
            raise Damaged("not an encrypted Domovoi backup")
        version, log2n, r, p, _ = struct.unpack(">BBBBB", header[len(MAGIC):len(MAGIC) + 5])
        if version != VERSION or not (10 <= log2n <= MAX_LOG2_N) or not (1 <= r <= 16) or not (1 <= p <= 4):
            raise Damaged("this encrypted backup uses a format this Domovoi doesn't know")
        if not password or len(password) > MAX_PASSWORD:
            raise WrongPassword("a password is needed")
        off = len(MAGIC) + 5
        salt = header[off:off + SALT]
        self._prefix = header[off + SALT:off + SALT + PREFIX]
        self._header = header
        self._aead = AESGCM(_derive(password, salt, log2n, r, p))
        from cryptography.exceptions import InvalidTag

        check = raw.read(TAG)
        try:
            self._aead.decrypt(_check_nonce(self._prefix), check, header)
        except InvalidTag:
            raise WrongPassword("that password doesn't open this backup") from None
        self._raw = raw
        self._n = 0
        self._buf = b""
        self._pos = 0
        self._done = False
        self._pending = raw.read(1)

    def _next_chunk(self) -> None:
        from cryptography.exceptions import InvalidTag

        body = self._pending + self._raw.read(CHUNK + TAG - len(self._pending))
        if len(body) < TAG:
            raise Damaged("the backup is cut short")
        self._pending = self._raw.read(1)
        last = self._pending == b""
        try:
            plain = self._aead.decrypt(_nonce(self._prefix, self._n, last), body, self._header)
        except InvalidTag:
            raise Damaged("the backup was changed or is cut short") from None
        self._n += 1
        self._buf = self._buf[self._pos:] + plain if self._pos < len(self._buf) else plain
        self._pos = 0
        if last:
            self._done = True

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            while not self._done:
                self._next_chunk()
            out = self._buf[self._pos:]
            self._buf, self._pos = b"", 0
            return out
        while len(self._buf) - self._pos < n and not self._done:
            self._next_chunk()
        out = self._buf[self._pos:self._pos + n]
        self._pos += len(out)
        return out

    def close(self) -> None:
        pass
