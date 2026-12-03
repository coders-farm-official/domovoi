"""Password zips: WinZip AES (AE-2, AES-256) to write, and AE-1/AE-2 and
the old ZipCrypto to read (1.6.0, Files → Compress to .zip / Extract here).

No new dependency: the AES and the key derivation are ``cryptography``'s
(already a core dependency: Apache-2.0 OR BSD-3-Clause), the container is
written here and read with the standard library's ``zipfile`` directory
parser. pyzipper (MIT) with pycryptodomex (BSD-2-Clause and public
domain) would do the same; one less package to ship and keep patched won.

The format, from WinZip's published "AES Encryption Information" note,
which 7-Zip, Windows Explorer (11, 23H2 and later), macOS Archive Utility
and Info-ZIP's successors follow:

* compression method 99, with an extra field 0x9901 holding the vendor
  version (2: AE-2, whose CRC is left 0), ``"AE"``, the strength (3:
  AES-256) and the real method (8 deflate, 0 stored);
* the general-purpose flag's bit 0 (encrypted) set;
* the member's data: a 16-byte salt, a 2-byte password check value, the
  encrypted data, a 10-byte authentication code;
* keys: PBKDF2-HMAC-SHA1(password, salt, 1000 rounds) gives 66 bytes: the
  AES key (32), the HMAC-SHA1 key (32), the check value (2);
* AES in counter mode with a 16-byte LITTLE-endian counter starting at 1
  (not the big-endian counter of NIST CTR, so the keystream is made here
  from AES-ECB over the counter blocks);
* the code: HMAC-SHA1 over the encrypted data, its first 10 bytes.

A password is used for the one archive and dropped: never logged, never
stored, never part of an error.
"""

from __future__ import annotations

import hmac
import os
import struct
import time
import zipfile
import zlib
from hashlib import pbkdf2_hmac, sha1
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator

AES_METHOD = 99
AES_EXTRA_ID = 0x9901
_SALT = {1: 8, 2: 12, 3: 16}
_KEY = {1: 16, 2: 24, 3: 32}
_PWV = 2
_MAC = 10
_ROUNDS = 1000
CHUNK = 1024 * 1024
#: Past this a member gets Zip64 sizes (a margin under 4 GiB for deflate's
#: worst case and the AES overhead).
_ZIP64_AT = 0xFFFFFFFF - 64 * 1024 * 1024


class WrongPassword(Exception):
    """The password doesn't open this archive."""


class Damaged(Exception):
    """The archive's data doesn't check out."""


def _keys(password: bytes, salt: bytes, strength: int) -> tuple[bytes, bytes, bytes]:
    n = _KEY[strength]
    dk = pbkdf2_hmac("sha1", password, salt, _ROUNDS, 2 * n + _PWV)
    return dk[:n], dk[n:2 * n], dk[2 * n:]


class _Ctr:
    """WinZip's AES-CTR: a little-endian 128-bit counter from 1."""

    def __init__(self, key: bytes) -> None:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        self._ecb = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
        self._n = 1
        self._left = b""

    def _stream(self, n: int) -> bytes:
        out = self._left
        if len(out) < n:
            blocks = (n - len(out) + 15) // 16
            start = self._n
            ctr = b"".join((start + i).to_bytes(16, "little") for i in range(blocks))
            self._n += blocks
            out += self._ecb.update(ctr)
        self._left = out[n:]
        return out[:n]

    def xor(self, data: bytes) -> bytes:
        if not data:
            return b""
        ks = self._stream(len(data))
        return (int.from_bytes(data, "little") ^ int.from_bytes(ks, "little")).to_bytes(len(data), "little")


# ─── writing ─────────────────────────────────────────────────────────────


def _dos_time(mtime: float) -> tuple[int, int]:
    t = time.localtime(mtime)
    year = min(max(t.tm_year, 1980), 2107)
    if t.tm_year < 1980:
        return (0 << 11) | (0 << 5), ((year - 1980) << 9) | (1 << 5) | 1
    return (t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2), ((year - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday


class AesZipWriter:
    """Write an AE-2 AES-256 zip to a seekable file, one member at a time
    (each streamed: about one chunk in memory however big the file)."""

    def __init__(self, fp: BinaryIO, password: str) -> None:
        if not password:
            raise ValueError("a password is needed")
        self.fp = fp
        self._pw = password.encode("utf-8")
        self._entries: list[dict] = []

    def add_file(self, path: Path, arcname: str, *, deflate: bool = True) -> int:
        """Add ``path`` as ``arcname``; the bytes read (the file's size)."""
        st = os.stat(path)
        with open(path, "rb") as src:
            return self._add(src, arcname, st.st_mtime, st.st_size, deflate)

    def add_bytes(self, data: bytes, arcname: str, *, deflate: bool = True, mtime: float | None = None) -> int:
        import io

        return self._add(io.BytesIO(data), arcname, time.time() if mtime is None else mtime, len(data), deflate)

    def _add(self, src: BinaryIO, arcname: str, mtime: float, size_hint: int, deflate: bool) -> int:
        name = arcname.encode("utf-8")
        utf8 = any(b > 127 for b in name)
        flags = 0x1 | (0x800 if utf8 else 0)
        method = 8 if deflate else 0
        zip64 = size_hint >= _ZIP64_AT
        dtime, ddate = _dos_time(mtime)
        aes_extra = struct.pack("<HHH2sBH", AES_EXTRA_ID, 7, 2, b"AE", 3, method)
        z64_local = struct.pack("<HHQQ", 0x0001, 16, 0, 0) if zip64 else b""
        offset = self.fp.tell()
        header = struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 51, flags, AES_METHOD, dtime, ddate, 0,
                             0xFFFFFFFF if zip64 else 0, 0xFFFFFFFF if zip64 else 0, len(name),
                             len(z64_local) + len(aes_extra))
        self.fp.write(header + name + z64_local + aes_extra)
        salt = os.urandom(_SALT[3])
        ek, mk, pwv = _keys(self._pw, salt, 3)
        self.fp.write(salt + pwv)
        ctr = _Ctr(ek)
        mac = hmac.new(mk, digestmod=sha1)
        comp = zlib.compressobj(6, zlib.DEFLATED, -15) if deflate else None
        written = 0
        read = 0

        def put(plain: bytes) -> None:
            nonlocal written
            if plain:
                enc = ctr.xor(plain)
                mac.update(enc)
                self.fp.write(enc)
                written += len(enc)

        while chunk := src.read(CHUNK):
            read += len(chunk)
            put(comp.compress(chunk) if comp else chunk)
        if comp:
            put(comp.flush())
        self.fp.write(mac.digest()[:_MAC])
        csize = _SALT[3] + _PWV + written + _MAC
        if not zip64 and (csize >= 0xFFFFFFFF or read >= 0xFFFFFFFF):
            raise ValueError("a file grew past 4 GB while it was being added")
        end = self.fp.tell()
        # The sizes, now known, into the local header (AE-2: CRC stays 0).
        if zip64:
            self.fp.seek(offset + 30 + len(name) + 4)
            self.fp.write(struct.pack("<QQ", read, csize))
        else:
            self.fp.seek(offset + 18)
            self.fp.write(struct.pack("<II", csize, read))
        self.fp.seek(end)
        self._entries.append({"name": name, "flags": flags, "dtime": dtime, "ddate": ddate, "csize": csize,
                              "size": read, "offset": offset, "aes_extra": aes_extra})
        return read

    def close(self) -> None:
        cd_start = self.fp.tell()
        for e in self._entries:
            big = e["csize"] >= 0xFFFFFFFF or e["size"] >= 0xFFFFFFFF or e["offset"] >= 0xFFFFFFFF
            z64 = b""
            if big:
                z64 = struct.pack("<HHQQQ", 0x0001, 24, e["size"], e["csize"], e["offset"])
            extra = z64 + e["aes_extra"]
            self.fp.write(struct.pack(
                "<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 0x033F, 51, e["flags"], AES_METHOD, e["dtime"], e["ddate"],
                0, 0xFFFFFFFF if big else e["csize"], 0xFFFFFFFF if big else e["size"], len(e["name"]),
                len(extra), 0, 0, 0, 0o100644 << 16, 0xFFFFFFFF if big else e["offset"]))
            self.fp.write(e["name"] + extra)
        cd_end = self.fp.tell()
        n = len(self._entries)
        cd_size = cd_end - cd_start
        if n >= 0xFFFF or cd_start >= 0xFFFFFFFF or cd_size >= 0xFFFFFFFF:
            self.fp.write(struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, n, n, cd_size, cd_start))
            self.fp.write(struct.pack("<4sIQI", b"PK\x06\x07", 0, cd_end, 1))
            self.fp.write(struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF,
                                      0xFFFFFFFF, 0))
        else:
            self.fp.write(struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, n, n, cd_size, cd_start, 0))
        self.fp.flush()


# ─── reading ─────────────────────────────────────────────────────────────


def aes_info(zi: zipfile.ZipInfo) -> tuple[int, int, int] | None:
    """``(vendor version, strength, real method)`` of a WinZip AES member,
    from its extra field; None for any other member."""
    if zi.compress_type != AES_METHOD:
        return None
    extra = zi.extra or b""
    i = 0
    while i + 4 <= len(extra):
        hid, size = struct.unpack_from("<HH", extra, i)
        if hid == AES_EXTRA_ID and size >= 7 and i + 4 + 7 <= len(extra):
            version, vendor, strength, method = struct.unpack_from("<H2sBH", extra, i + 4)
            if vendor != b"AE" or strength not in _KEY or version not in (1, 2):
                raise Damaged("an encrypted part of this zip isn't in a form Domovoi reads")
            return version, strength, method
        i += 4 + size
    raise Damaged("an encrypted part of this zip isn't in a form Domovoi reads")


def is_encrypted(zi: zipfile.ZipInfo) -> bool:
    return bool(zi.flag_bits & 0x1)


def _data_start(fp: BinaryIO, zi: zipfile.ZipInfo) -> int:
    fp.seek(zi.header_offset)
    head = fp.read(30)
    if len(head) != 30 or head[:4] != b"PK\x03\x04":
        raise Damaged("this zip is damaged")
    n, m = struct.unpack_from("<HH", head, 26)
    return zi.header_offset + 30 + n + m


def iter_aes_member(path: Path | str, zi: zipfile.ZipInfo, password: str, *, cap: int) -> Iterator[bytes]:
    """The member's bytes, decrypted and inflated, a chunk at a time.
    Stops with :class:`Damaged` past ``cap`` bytes (a size that lied), and
    checks the authentication code (and, for AE-1, the CRC) at the end:
    the caller throws away what it wrote unless the iterator finishes."""
    info = aes_info(zi)
    assert info is not None
    version, strength, method = info
    if method not in (0, 8):
        raise Damaged("this zip uses a kind of compression Domovoi doesn't read")
    salt_n = _SALT[strength]
    body = zi.compress_size - salt_n - _PWV - _MAC
    if body < 0:
        raise Damaged("this zip is damaged")
    with open(path, "rb") as fp:
        fp.seek(_data_start(fp, zi))
        salt = fp.read(salt_n)
        pwv = fp.read(_PWV)
        ek, mk, want = _keys(password.encode("utf-8"), salt, strength)
        if not hmac.compare_digest(pwv, want):
            raise WrongPassword()
        ctr = _Ctr(ek)
        mac = hmac.new(mk, digestmod=sha1)
        dec = zlib.decompressobj(-15) if method == 8 else None
        out = 0
        crc = 0
        left = body
        while left > 0:
            enc = fp.read(min(CHUNK, left))
            if not enc:
                raise Damaged("this zip is cut short")
            left -= len(enc)
            mac.update(enc)
            data = ctr.xor(enc)
            # Inflated a bounded piece at a time: a bomb's one chunk can't
            # become gigabytes in memory before the cap is looked at.
            while data:
                if dec is not None:
                    try:
                        piece = dec.decompress(data, CHUNK)
                    except zlib.error as e:
                        raise Damaged("this zip is damaged") from e
                    data = dec.unconsumed_tail
                else:
                    piece, data = data, b""
                out += len(piece)
                if out > cap:
                    raise Damaged("a part of this zip unpacks to more than it says")
                crc = zlib.crc32(piece, crc)
                if piece:
                    yield piece
                if dec is not None and not piece and data:
                    raise Damaged("this zip is damaged")
        if dec is not None:
            tail = dec.flush()
            out += len(tail)
            if out > cap:
                raise Damaged("a part of this zip unpacks to more than it says")
            crc = zlib.crc32(tail, crc)
            if tail:
                yield tail
        code = fp.read(_MAC)
    if not hmac.compare_digest(code, mac.digest()[:_MAC]):
        raise Damaged("this zip's contents don't match their check (damaged, or changed)")
    if version == 1 and crc != zi.CRC:
        raise Damaged("this zip's contents don't match their check (damaged, or changed)")


def write_plain_zip(fp: BinaryIO, members: Iterable[tuple[Path, str]]) -> int:
    """A zip with no password (deflated), streamed member by member. The
    bytes read."""
    total = 0
    with zipfile.ZipFile(fp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for path, arcname in members:
            try:
                info = zipfile.ZipInfo.from_file(path, arcname)
                src = open(path, "rb")
            except OSError:
                continue
            info.compress_type = zipfile.ZIP_DEFLATED
            with src, z.open(info, "w", force_zip64=info.file_size >= _ZIP64_AT) as dst:
                while chunk := src.read(CHUNK):
                    dst.write(chunk)
                    total += len(chunk)
    return total
