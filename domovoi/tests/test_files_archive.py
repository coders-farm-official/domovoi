"""Files → Compress to .zip / Extract here (1.6.0): web/backend/api/files_archive.py,
domovoi/zip_aes.py and the SafeZip checks extraction goes through
(domovoi/doc_extract/safe.py).

The extract side gets the extra care: a name that climbs out of the folder
(``..``, absolute, a drive letter, a backslash), a link, a device, a
secret-shaped or unstorable name, a zip bomb by ratio and by total, a size
that lies, too many parts, too little disk, a wrong password (WinZip AES
and the old ZipCrypto), a tampered AES part. Every refusal leaves nothing
behind: no new folder, no hidden staging folder.

DB-free: the Files registry is stubbed to tmp roots and the auth gates to a
fresh install (pre-setup grace), as test_files_api.py does.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import zipfile
import zlib
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import web.backend.api.files as files_api
from domovoi import zip_aes
from domovoi.doc_extract import safe
from domovoi.tests.auth_testkit import install_fake_db
from web.backend.api import files_archive
from web.backend.api.files_security import MediaLibrary
from web.backend.main import app

PW = "correct horse battery"


# ─── zip makers ──────────────────────────────────────────────────────────


def _plain(path: Path, members: dict[str, bytes], *, modes: dict[str, int] | None = None) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            zi = zipfile.ZipInfo(name)
            zi.compress_type = zipfile.ZIP_DEFLATED
            if modes and name in modes:
                zi.external_attr = modes[name] << 16
            z.writestr(zi, data)
    return path


def _aes(path: Path, members: dict[str, bytes], password: str = PW) -> Path:
    with open(path, "wb") as f:
        w = zip_aes.AesZipWriter(f, password)
        for name, data in members.items():
            w.add_bytes(data, name)
        w.close()
    return path


class _ZipCrypto:
    """The traditional PKWARE encryption, to make a ZipCrypto test zip (the
    standard library only decrypts it)."""

    def __init__(self, pw: bytes) -> None:
        self.k = [0x12345678, 0x23456789, 0x34567890]
        for b in pw:
            self._update(b)

    @staticmethod
    def _crc(c: int, b: int) -> int:
        return zlib.crc32(bytes([b]), c ^ 0xFFFFFFFF) ^ 0xFFFFFFFF

    def _update(self, b: int) -> None:
        k = self.k
        k[0] = self._crc(k[0], b)
        k[1] = (k[1] + (k[0] & 0xFF)) & 0xFFFFFFFF
        k[1] = (k[1] * 134775813 + 1) & 0xFFFFFFFF
        k[2] = self._crc(k[2], (k[1] >> 24) & 0xFF)

    def enc(self, data: bytes) -> bytes:
        out = bytearray()
        for b in data:
            t = (self.k[2] | 2) & 0xFFFF
            out.append(b ^ (((t * (t ^ 1)) >> 8) & 0xFF))
            self._update(b)
        return bytes(out)


def _compressed(data: bytes, method: int) -> bytes:
    if method == zipfile.ZIP_STORED:
        return data
    comp = zipfile._get_compressor(method)
    return comp.compress(data) + comp.flush()


def _zipcrypto(path: Path, name: str, data: bytes, password: str = PW, *,
               method: int = zipfile.ZIP_DEFLATED, more: dict[str, bytes] | None = None,
               damage: str = "", encrypt: bool = True) -> Path:
    """A ZipCrypto zip of ``name`` and then ``more``. The 11 "random" header
    bytes are fixed, so which wrong passwords pass the check is too. Member
    ``damage`` has its compressed bytes overwritten before encryption."""
    blob = cd = b""
    members = {name: data, **(more or {})}
    for member, plain in members.items():
        crc = zlib.crc32(plain)
        body = _compressed(plain, method)
        if member == damage:
            body = b"\xff" * len(body)
        if encrypt:
            header12 = bytes(range(1, 12)) + bytes([(crc >> 24) & 0xFF])
            body = _ZipCrypto(password.encode()).enc(header12 + body)
        n = member.encode()
        flag = 1 if encrypt else 0
        cd += struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, flag, method, 0, 0x21, crc, len(body),
                          len(plain), len(n), 0, 0, 0, 0, 0, len(blob)) + n
        blob += struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, flag, method, 0, 0x21, crc, len(body),
                            len(plain), len(n), 0) + n + body
    eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, len(members), len(members), len(cd), len(blob), 0)
    path.write_bytes(blob + cd + eocd)
    return path


def _wrong_passwords_that_pass_the_check(path: Path, count: int) -> list[str]:
    """Wrong passwords that get past ZipCrypto's one-byte check (about 1 in
    256 does): zipfile opens the first member with them."""
    found: list[str] = []
    with zipfile.ZipFile(path) as z:
        zi = z.infolist()[0]
        for i in range(100_000):
            try:
                z.open(zi, pwd=f"wrong {i}".encode()).close()
            except RuntimeError:
                continue
            found.append(f"wrong {i}")
            if len(found) == count:
                return found
    raise AssertionError("no wrong password passed the check byte")


def _lie_about_size(path: Path, name: str, declared: int) -> None:
    """Rewrite member ``name``'s uncompressed size in both headers."""
    raw = bytearray(path.read_bytes())
    n = name.encode()
    i = raw.find(b"PK\x03\x04" + b"")
    while i >= 0:
        ln, = struct.unpack_from("<H", raw, i + 26)
        if raw[i + 30:i + 30 + ln] == n:
            struct.pack_into("<I", raw, i + 22, declared)
        i = raw.find(b"PK\x03\x04", i + 4)
    j = raw.find(b"PK\x01\x02")
    while j >= 0:
        ln, = struct.unpack_from("<H", raw, j + 28)
        if raw[j + 46:j + 46 + ln] == n:
            struct.pack_into("<I", raw, j + 24, declared)
        j = raw.find(b"PK\x01\x02", j + 4)
    path.write_bytes(bytes(raw))


def _leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.startswith(".domovoi-"))


# ─── WinZip AES: our writer and reader ───────────────────────────────────


def test_aes_round_trip_and_the_format(tmp_path):
    data = {"a.txt": b"hello " * 5000, "sub/b.bin": os.urandom(70_000), "empty.txt": b"",
            "naïve.txt": b"x"}
    z = _aes(tmp_path / "x.zip", data)
    with zipfile.ZipFile(z) as zf:
        infos = zf.infolist()
        assert all(zi.flag_bits & 0x1 for zi in infos)
        assert all(zi.compress_type == zip_aes.AES_METHOD for zi in infos)
        assert {zip_aes.aes_info(zi) for zi in infos} == {(2, 3, 8)}
        for zi in infos:
            assert zi.CRC == 0          # AE-2: the CRC isn't kept
            got = b"".join(zip_aes.iter_aes_member(z, zi, PW, cap=zi.file_size))
            assert got == data[zi.filename]
    # The password is nowhere in the file.
    assert PW.encode() not in z.read_bytes()


def test_aes_wrong_password_is_told_at_once(tmp_path):
    z = _aes(tmp_path / "x.zip", {"a.txt": b"secret"})
    zi = zipfile.ZipFile(z).infolist()[0]
    with pytest.raises(zip_aes.WrongPassword):
        list(zip_aes.iter_aes_member(z, zi, "nope", cap=100))


def test_aes_tampered_data_fails_its_check(tmp_path):
    z = _aes(tmp_path / "x.zip", {"a.txt": os.urandom(4000)})
    zi = zipfile.ZipFile(z).infolist()[0]
    raw = bytearray(z.read_bytes())
    start = zi.header_offset + 30 + len(zi.filename) + 11 + 16 + 2   # past header, AES extra, salt, check
    raw[start + 100] ^= 0x01
    z.write_bytes(bytes(raw))
    with pytest.raises(zip_aes.Damaged):
        list(zip_aes.iter_aes_member(z, zi, PW, cap=10_000))


def test_aes_a_size_that_lies_stops_at_the_cap(tmp_path):
    z = _aes(tmp_path / "x.zip", {"a.txt": b"\0" * 2_000_000})
    zi = zipfile.ZipFile(z).infolist()[0]
    with pytest.raises(zip_aes.Damaged, match="more than it says"):
        list(zip_aes.iter_aes_member(z, zi, PW, cap=1000))


def test_aes_zip64_sizes_are_written_for_a_big_member(tmp_path, monkeypatch):
    """Zip64 kicks in by size; the threshold is lowered so the test stays small."""
    monkeypatch.setattr(zip_aes, "_ZIP64_AT", 1000)
    data = os.urandom(5000)
    src = tmp_path / "big.bin"
    src.write_bytes(data)
    z = tmp_path / "x.zip"
    with open(z, "wb") as f:
        w = zip_aes.AesZipWriter(f, PW)
        w.add_file(src, "big.bin")
        w.close()
    zi = zipfile.ZipFile(z).infolist()[0]
    assert zi.file_size == 5000
    assert b"".join(zip_aes.iter_aes_member(z, zi, PW, cap=5000)) == data


SEVEN = shutil.which("7z") or shutil.which("7za") or (
    r"C:\Program Files\7-Zip\7z.exe" if Path(r"C:\Program Files\7-Zip\7z.exe").is_file() else None)


@pytest.mark.skipif(SEVEN is None, reason="7-Zip isn't installed here")
def test_seven_zip_reads_ours_and_we_read_seven_zips(tmp_path):
    data = os.urandom(50_000)
    ours = _aes(tmp_path / "ours.zip", {"f.bin": data})
    out = tmp_path / "out"
    r = subprocess.run([SEVEN, "x", f"-p{PW}", f"-o{out}", str(ours), "-y"], capture_output=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (out / "f.bin").read_bytes() == data
    src = tmp_path / "src"
    src.mkdir()
    (src / "g.txt").write_bytes(b"seven " * 1000)
    theirs = tmp_path / "theirs.zip"
    r = subprocess.run([SEVEN, "a", "-tzip", "-mem=AES256", f"-p{PW}", str(theirs), str(src / "g.txt")],
                       capture_output=True, timeout=60)
    assert r.returncode == 0
    zi = zipfile.ZipFile(theirs).infolist()[0]
    assert b"".join(zip_aes.iter_aes_member(theirs, zi, PW, cap=zi.file_size)) == b"seven " * 1000


# ─── SafeZip: the checks extraction goes through ─────────────────────────


def test_documents_still_refuse_an_encrypted_zip(tmp_path):
    z = _aes(tmp_path / "x.zip", {"word/document.xml": b"<x/>"})
    with pytest.raises(safe.Refused, match="encrypted"):
        safe.SafeZip(z)


@pytest.mark.parametrize("name", [
    "../evil.txt", "a/../../evil.txt", "/etc/evil", "C:/evil.txt", "c:evil.txt", "..\\evil.txt",
    "a\\..\\..\\evil.txt", "//server/share/x",
])
def test_a_name_that_climbs_out_refuses_the_whole_zip(tmp_path, name):
    z = _plain(tmp_path / "x.zip", {"ok.txt": b"ok", name: b"evil"})
    with safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True) as sz:
        with pytest.raises(safe.Refused, match="outside the folder"):
            for zi in sz.zf.infolist():
                sz.member_path(zi)


def test_links_devices_and_folders_are_skipped(tmp_path):
    z = _plain(tmp_path / "x.zip", {"link": b"/etc/passwd", "fifo": b"", "dir/": b"", "dir/f.txt": b"f"},
               modes={"link": 0o120777, "fifo": 0o010644})
    with safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS) as sz:
        got = {zi.filename: sz.member_path(zi) for zi in sz.zf.infolist()}
    assert got["link"] is None and got["fifo"] is None and got["dir/"] is None
    assert str(got["dir/f.txt"]) == "dir/f.txt"


def test_a_bomb_by_ratio_and_by_total_is_refused_before_reading(tmp_path):
    z = _plain(tmp_path / "x.zip", {"zeros": b"\0" * 100_000})
    _lie_about_size(z, "zeros", 4_000_000_000)
    with pytest.raises(safe.Refused, match="zip bomb"):
        safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True)
    many = tmp_path / "many.zip"
    with zipfile.ZipFile(many, "w") as zf:
        for i in range(safe.EXTRACT_LIMITS.max_members + 1):
            zf.writestr(f"f{i}", b"")
    with pytest.raises(safe.Refused, match="too many parts"):
        safe.SafeZip(many, "zip", limits=safe.EXTRACT_LIMITS)


def test_a_size_that_lies_is_caught_as_it_inflates(tmp_path):
    z = _plain(tmp_path / "x.zip", {"a.txt": b"a" * 50_000})
    _lie_about_size(z, "a.txt", 10)
    with safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS) as sz:
        with pytest.raises(safe.Refused):
            b"".join(sz.stream(sz.zf.infolist()[0]))


def test_zipcrypto_right_and_wrong_password(tmp_path):
    z = _zipcrypto(tmp_path / "x.zip", "a.txt", b"zipcrypto " * 300)
    with safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True) as sz:
        assert sz.encrypted
        zi = sz.zf.infolist()[0]
        assert b"".join(sz.stream(zi, PW)) == b"zipcrypto " * 300
        with pytest.raises(safe.WrongPassword):
            b"".join(sz.stream(zi, "wrong password"))
        with pytest.raises(safe.WrongPassword):
            b"".join(sz.stream(zi, None))


def test_strong_encryption_is_refused(tmp_path):
    z = _zipcrypto(tmp_path / "x.zip", "a.txt", b"x")
    raw = bytearray(z.read_bytes())
    j = raw.find(b"PK\x01\x02")
    struct.pack_into("<H", raw, j + 8, 0x41)
    z.write_bytes(bytes(raw))
    with pytest.raises(safe.Refused, match="kind of encryption"):
        safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True)


#: BZip2 and LZMA are refused outright (test_zip_memory.py).
_METHODS = [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED]
_TEXT = b"zipcrypto " * 300


@pytest.mark.parametrize("method", _METHODS)
def test_zipcrypto_wrong_password_past_the_check_byte_is_a_wrong_password(tmp_path, method):
    z = _zipcrypto(tmp_path / "x.zip", "a.txt", _TEXT, method=method)
    with safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True) as sz:
        zi = sz.zf.infolist()[0]
        for pw in _wrong_passwords_that_pass_the_check(z, 8):
            with pytest.raises(safe.WrongPassword):
                b"".join(sz.stream(zi, pw))
        assert b"".join(sz.stream(zi, PW)) == _TEXT


@pytest.mark.parametrize("method", _METHODS[1:])
def test_zipcrypto_damage_is_damage_once_the_password_has_opened_a_part(tmp_path, method):
    z = _zipcrypto(tmp_path / "x.zip", "a.txt", _TEXT, method=method, more={"b.txt": _TEXT[::-1]},
                   damage="b.txt")
    with safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True) as sz:
        good, bad = sz.zf.infolist()
        # Nothing proven yet: damage and a wrong password look the same.
        with pytest.raises(safe.WrongPassword):
            b"".join(sz.stream(bad, PW))
        assert b"".join(sz.stream(good, PW)) == _TEXT
        with pytest.raises(safe.Refused, match="is damaged"):
            b"".join(sz.stream(bad, PW))


def test_zipcrypto_an_empty_part_does_not_prove_a_password(tmp_path):
    z = _zipcrypto(tmp_path / "x.zip", "empty.txt", b"", method=zipfile.ZIP_STORED, more={"b.txt": _TEXT})
    pw = _wrong_passwords_that_pass_the_check(z, 1)[0]
    with safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True) as sz:
        empty, other = sz.zf.infolist()
        assert b"".join(sz.stream(empty, pw)) == b""
        with pytest.raises(safe.WrongPassword):
            b"".join(sz.stream(other, pw))


@pytest.mark.parametrize("method", _METHODS[1:])
def test_damage_in_an_unlocked_zip_is_damage_even_with_a_password(tmp_path, method):
    z = _zipcrypto(tmp_path / "x.zip", "a.txt", _TEXT, method=method, damage="a.txt", encrypt=False)
    with safe.SafeZip(z, "zip", limits=safe.EXTRACT_LIMITS, allow_encrypted=True) as sz:
        for pw in (None, PW):
            with pytest.raises(safe.Refused, match="is damaged"):
                b"".join(sz.stream(sz.zf.infolist()[0], pw))


def test_extract_with_a_wrong_password_past_the_check_byte_leaves_nothing(tmp_path):
    z = _zipcrypto(tmp_path / "x.zip", "a.txt", _TEXT)
    with pytest.raises(safe.WrongPassword):
        files_archive._extract(z, tmp_path, _wrong_passwords_that_pass_the_check(z, 1)[0])
    assert _leftovers(tmp_path) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.zip"]


# ─── _extract end to end (no HTTP) ───────────────────────────────────────


def test_extract_one_top_folder_lands_as_itself(tmp_path):
    z = _plain(tmp_path / "Photos.zip", {"Trip/a.txt": b"a", "Trip/b/c.txt": b"c"})
    final, files, written, skipped = files_archive._extract(z, tmp_path, None)
    assert final == tmp_path / "Trip" and files == 2 and written == 2 and skipped == []
    assert (tmp_path / "Trip" / "b" / "c.txt").read_bytes() == b"c"
    assert _leftovers(tmp_path) == []
    # Again: a new name, never over the first.
    final2, *_ = files_archive._extract(z, tmp_path, None)
    assert final2 == tmp_path / "Trip (1)"


def test_extract_loose_files_go_in_a_folder_named_after_the_zip(tmp_path):
    z = _plain(tmp_path / "Mixed.zip", {"a.txt": b"a", "d/b.txt": b"b"})
    final, files, _w, _s = files_archive._extract(z, tmp_path, None)
    assert final == tmp_path / "Mixed" and files == 2


def test_extract_skips_secret_shaped_and_unstorable_names_and_links(tmp_path):
    z = _plain(tmp_path / "x.zip", {"ok.txt": b"ok", ".ssh/id_rsa": b"key", ".env": b"A=1", "CON.txt": b"c",
                                    "link": b"/etc/passwd", "OK.TXT": b"dup"},
               modes={"link": 0o120777})
    final, files, _w, skipped = files_archive._extract(z, tmp_path, None)
    assert sorted(p.name for p in final.rglob("*")) == ["ok.txt"]
    text = " | ".join(skipped)
    for name in (".ssh/id_rsa", ".env", "CON.txt", "link", "OK.TXT"):
        assert name in text


@pytest.mark.parametrize("name", ["../escape.txt", "/abs.txt", "C:/drive.txt", "..\\back.txt"])
def test_extract_refuses_traversal_and_leaves_nothing(tmp_path, name):
    inside = tmp_path / "lib"
    inside.mkdir()
    z = _plain(inside / "x.zip", {"fine.txt": b"f", name: b"evil"})
    with pytest.raises(safe.Refused):
        files_archive._extract(z, inside, None)
    assert sorted(p.name for p in inside.iterdir()) == ["x.zip"]
    assert not (tmp_path / "escape.txt").exists() and not (tmp_path / "back.txt").exists()


def test_extract_a_lying_size_leaves_nothing(tmp_path):
    z = _plain(tmp_path / "x.zip", {"good.txt": b"g", "a.txt": b"a" * 50_000})
    _lie_about_size(z, "a.txt", 10)
    with pytest.raises(safe.Refused):
        files_archive._extract(z, tmp_path, None)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.zip"]


def test_extract_needs_the_space(tmp_path, monkeypatch):
    z = _plain(tmp_path / "x.zip", {"a.txt": b"a" * 1000})
    monkeypatch.setattr(files_archive.shutil, "disk_usage",
                        lambda p: shutil._ntuple_diskusage(10, 10, 100))
    with pytest.raises(HTTPException) as e:
        files_archive._extract(z, tmp_path, None)
    assert e.value.status_code == 507
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.zip"]


def test_extract_aes_needs_the_right_password_and_leaves_nothing_when_wrong(tmp_path):
    z = _aes(tmp_path / "Locked.zip", {"a.txt": b"one", "b.txt": b"two"})
    with pytest.raises(files_archive._NeedPassword):
        files_archive._extract(z, tmp_path, None)
    with pytest.raises(safe.WrongPassword):
        files_archive._extract(z, tmp_path, "wrong")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Locked.zip"]
    final, files, _w, _s = files_archive._extract(z, tmp_path, PW)
    assert files == 2 and (final / "b.txt").read_bytes() == b"two"


def test_extract_a_tampered_aes_zip_leaves_nothing(tmp_path):
    z = _aes(tmp_path / "x.zip", {"a.txt": b"ok", "b.txt": os.urandom(3000)})
    zi = zipfile.ZipFile(z).infolist()[1]
    raw = bytearray(z.read_bytes())
    raw[zi.header_offset + 30 + len(zi.filename) + 11 + 18 + 50] ^= 0xFF
    z.write_bytes(bytes(raw))
    with pytest.raises(safe.Refused, match="damaged"):
        files_archive._extract(z, tmp_path, PW)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.zip"]


def test_locked_flag_reads_the_directory_only(tmp_path):
    assert files_archive.zip_locked(_aes(tmp_path / "a.zip", {"x": b"x"})) is True
    assert files_archive.zip_locked(_plain(tmp_path / "b.zip", {"x": b"x"})) is False
    (tmp_path / "c.zip").write_bytes(b"not a zip at all")
    assert files_archive.zip_locked(tmp_path / "c.zip") is None


# ─── the end record is read first (R8-FILES-1) ───────────────────────────


def _eocd(count: int, cd_size: int, cd_off: int = 0, comment: bytes = b"") -> bytes:
    return struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, min(count, 0xFFFF), min(count, 0xFFFF),
                       min(cd_size, 0xFFFFFFFF), min(cd_off, 0xFFFFFFFF), len(comment)) + comment


def _zip64_tail(count: int, cd_size: int) -> bytes:
    rec = struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, count, count, cd_size, 0)
    loc = struct.pack("<4sIQI", b"PK\x06\x07", 0, 0, 1)
    return rec + loc + struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)


@pytest.fixture
def no_zipfile(monkeypatch):
    """Any zipfile.ZipFile call fails the test: the refusal must come first."""
    def boom(*a, **k):
        raise AssertionError("zipfile.ZipFile was called on a forged zip")
    monkeypatch.setattr(zipfile, "ZipFile", boom)


def test_forged_count_is_refused_before_the_directory_is_read(tmp_path, no_zipfile):
    p = tmp_path / "bomb.zip"
    p.write_bytes(b"x" * 100 + _eocd(60000, 60000 * 46))
    with pytest.raises(safe.TooManyParts, match="too many parts"):
        safe.SafeZip(p, "zip", limits=safe.EXTRACT_LIMITS)
    with pytest.raises(safe.TooManyParts):
        safe.SafeZip(p)


def test_forged_zip64_record_is_refused_before_the_directory_is_read(tmp_path, no_zipfile):
    p = tmp_path / "bomb64.zip"
    # Refused before the directory is read either way: as too many parts, or,
    # on a Python whose zipfile checks the ZIP64 locator's offset (3.12.11+;
    # this forged locator points at 0), as damaged. The real-figures case is
    # test_a_zip64_record_behind_a_small_classic_record_is_what_is_checked.
    p.write_bytes(b"x" * 100 + _zip64_tail(50_000_000, 50_000_000 * 46))
    with pytest.raises(safe.Refused):
        safe.SafeZip(p, "zip", limits=safe.EXTRACT_LIMITS)
    assert files_archive._scan_locked(p) is None      # the folder listing too
    p.write_bytes(b"x" * 100 + _zip64_tail(10, 2 ** 60))
    with pytest.raises(safe.Refused):
        safe.precheck_zip(p)


def test_a_zip64_record_behind_a_small_classic_record_is_what_is_checked(tmp_path):
    """R8F-FILES-1a: zipfile takes the ZIP64 figures whenever the locator is
    there, even with no marker in the classic end record. A zip whose classic
    record says 1 entry / 46 bytes, with a ZIP64 record naming the real
    directory, is checked by the ZIP64 figures."""
    real = tmp_path / "real.zip"
    with zipfile.ZipFile(real, "w") as z:
        for i in range(60):
            z.writestr(f"f{i}.txt", b"")
    data = real.read_bytes()
    at = data.rfind(b"PK\x05\x06")
    _sig, _d, _dcd, _nh, n, cd_size, cd_off, _c = struct.unpack_from("<4sHHHHIIH", data, at)
    body = data[:at]
    rec = struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, n, n, cd_size, cd_off)
    loc = struct.pack("<4sIQI", b"PK\x06\x07", 0, len(body), 1)
    classic = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, 46, cd_off, 0)
    forged = tmp_path / "forged.zip"
    forged.write_bytes(body + rec + loc + classic)
    # The parser sees all 60 entries in this shape...
    with zipfile.ZipFile(forged) as z:
        assert len(z.infolist()) == 60
    # ...so the check must too: 60 over a limit of 50 is refused.
    with pytest.raises(safe.TooManyParts):
        safe.precheck_zip(forged, "zip", max_members=50)
    assert safe.precheck_zip(forged, "zip", max_members=100)[0] == 60


def test_forged_directory_size_is_refused_before_the_directory_is_read(tmp_path, no_zipfile):
    p = tmp_path / "bigcd.zip"
    p.write_bytes(b"x" * 100 + _eocd(3, 4_000_000_000))
    with pytest.raises(safe.TooManyParts):
        safe.SafeZip(p, "zip", limits=safe.EXTRACT_LIMITS)
    p.write_bytes(b"x" * 100 + _eocd(3, 900_000))          # more than the file holds
    with pytest.raises(safe.Refused, match="damaged"):
        safe.precheck_zip(p)


def test_garbage_and_truncated_files_get_the_normal_refusal(tmp_path):
    p = tmp_path / "g.zip"
    for body in (b"", b"not a zip at all", b"PK\x05\x06" + b"\0" * 5, _eocd(0, 0)[:15]):
        p.write_bytes(body)
        with pytest.raises(safe.Refused, match="damaged"):
            safe.SafeZip(p, "zip")
    with pytest.raises(safe.Refused, match="damaged"):
        safe.SafeZip(tmp_path / "missing.zip", "zip")
    p.write_bytes(b"x" * 10 + _zip64_tail(5, 230)[-22:])          # ZIP64 marker, no record
    # zipfile then takes the marker itself (65,535) as the count: refused
    # before any parse, as too many parts.
    with pytest.raises(safe.Refused):
        safe.precheck_zip(p)


def test_a_normal_zip_still_passes_the_precheck_everywhere(tmp_path):
    p = _plain(tmp_path / "ok.zip", {"a.txt": b"a", "d/b.txt": b"b"})
    assert safe.precheck_zip(p)[0] == 2
    with safe.SafeZip(p, "zip", limits=safe.EXTRACT_LIMITS) as z:
        assert len(z.zf.infolist()) == 2
    assert files_archive.zip_locked(p) is False
    q = tmp_path / "empty.zip"
    zipfile.ZipFile(q, "w").close()
    assert safe.precheck_zip(q) == (0, 0)
    # a real zip with a comment and a 65-thousand-entry-style ZIP64 marker is read by
    # zipfile itself: a small ZIP64 archive (forced) passes too
    z64 = tmp_path / "z64.zip"
    with zipfile.ZipFile(z64, "w") as z:
        with z.open("big.bin", "w", force_zip64=True) as f:
            f.write(b"hi")
    assert safe.precheck_zip(z64)[0] == 1
    assert files_archive._scan_locked(z64) is False


# ─── over HTTP: the Files write rules, compress, extract ─────────────────


@pytest.fixture
def lib(tmp_path, monkeypatch):
    music = tmp_path / "music"
    usb = tmp_path / "usb"
    music.mkdir()
    usb.mkdir()
    libs = [
        MediaLibrary(id="core:music", label="Music", kind="core", icon="music", kind_icon="folder", owner=None,
                     root_path=music, editable=True, importable=True, doc_editing=False, reindex_kind=None,
                     present=True),
        MediaLibrary(id="removable:E", label="USB", kind="removable", icon="hard-drive", kind_icon="hard-drive",
                     owner="/dev/sdb1", root_path=usb, editable=True, importable=False, doc_editing=False,
                     reindex_kind=None, present=True),
    ]

    async def _build():
        return libs

    async def _status(device_id):
        return "Kids tablet isn't allowed to change files" if device_id == "android-kid" else None

    monkeypatch.setattr(files_api, "build_libraries", _build)
    monkeypatch.setattr(files_api, "_block_status", _status)
    install_fake_db(monkeypatch, admin=False)
    return {"music": music, "usb": usb}


def _client() -> TestClient:
    return TestClient(app, headers={"X-Requested-With": "domovoi-tests"})


def test_compress_with_a_password_then_extract_it(lib):
    m = lib["music"]
    (m / "Album").mkdir()
    (m / "Album" / "01.flac").write_bytes(b"one" * 1000)
    (m / "Album" / "cover.jpg").write_bytes(b"jpg")
    (m / "notes.txt").write_bytes(b"notes")
    c = _client()
    r = c.post("/api/files/compress", json={"library_id": "core:music", "paths": ["Album", "notes.txt"],
                                             "password": PW, "device_id": "browser-test"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {"saved": "Archive.zip", "files": 3, "bytes": 3008, "locked": True, "reindex_triggered": False}
    assert PW not in r.text
    assert _leftovers(m) == []
    listing = c.get("/api/files/browse", params={"library_id": "core:music"}).json()["entries"]
    assert next(e for e in listing if e["name"] == "Archive.zip")["locked"] is True
    info = c.get("/api/files/archive-info", params={"library_id": "core:music", "path": "Archive.zip"}).json()
    assert info == {"files": 3, "bytes": 3008, "locked": True, "problem": None}
    no_pw = c.post("/api/files/extract", json={"library_id": "core:music", "path": "Archive.zip",
                                               "device_id": "browser-test"})
    assert no_pw.status_code == 409 and no_pw.json()["detail"]["code"] == "password_needed"
    wrong = c.post("/api/files/extract", json={"library_id": "core:music", "path": "Archive.zip",
                                               "password": "nope", "device_id": "browser-test"})
    assert wrong.status_code == 409 and wrong.json()["detail"]["code"] == "wrong_password"
    ok = c.post("/api/files/extract", json={"library_id": "core:music", "path": "Archive.zip",
                                            "password": PW, "device_id": "browser-test"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["saved"] == "Archive" and ok.json()["files"] == 3
    assert (m / "Archive" / "Album" / "01.flac").read_bytes() == b"one" * 1000
    assert _leftovers(m) == []


def test_compress_one_file_plain_names_it_after_the_file(lib):
    (lib["music"] / "song.flac").write_bytes(b"x" * 100)
    r = _client().post("/api/files/compress", json={"library_id": "core:music", "paths": ["song.flac"],
                                                     "device_id": "browser-test"})
    assert r.status_code == 200, r.text
    assert r.json()["saved"] == "song.zip" and r.json()["locked"] is False
    with zipfile.ZipFile(lib["music"] / "song.zip") as z:
        assert z.read("song.flac") == b"x" * 100


def test_compress_refuses_secret_shaped_paths_and_two_folders(lib):
    m = lib["music"]
    (m / ".ssh").mkdir()
    (m / ".ssh" / "id_rsa").write_bytes(b"k")
    (m / "a").mkdir()
    (m / "a" / "x.txt").write_bytes(b"x")
    (m / "y.txt").write_bytes(b"y")
    c = _client()
    r = c.post("/api/files/compress", json={"library_id": "core:music", "paths": [".ssh/id_rsa"],
                                             "device_id": "browser-test"})
    assert r.status_code in (400, 404)
    r = c.post("/api/files/compress", json={"library_id": "core:music", "paths": ["a/x.txt", "y.txt"],
                                             "device_id": "browser-test"})
    assert r.status_code == 400
    r = c.post("/api/files/compress", json={"library_id": "core:music", "paths": [""],
                                             "device_id": "browser-test"})
    assert r.status_code == 400


def test_a_blocked_device_can_neither_compress_nor_extract(lib):
    (lib["music"] / "a.txt").write_bytes(b"a")
    _plain(lib["music"] / "x.zip", {"f.txt": b"f"})
    c = _client()
    r = c.post("/api/files/compress", json={"library_id": "core:music", "paths": ["a.txt"],
                                             "device_id": "android-kid"})
    assert r.status_code == 403
    r = c.post("/api/files/extract", json={"library_id": "core:music", "path": "x.zip",
                                            "device_id": "android-kid"})
    assert r.status_code == 403
    assert sorted(p.name for p in lib["music"].iterdir()) == ["a.txt", "x.zip"]


def test_a_removable_drive_needs_the_admin(lib, monkeypatch):
    _plain(lib["usb"] / "x.zip", {"f.txt": b"f"})
    install_fake_db(monkeypatch, admin=True, device_token="tok")
    c = TestClient(app, headers={"X-Requested-With": "domovoi-tests", "X-Device-Token": "tok"})
    r = c.post("/api/files/extract", json={"library_id": "removable:E", "path": "x.zip",
                                            "device_id": "browser-test"})
    assert r.status_code == 401
    assert sorted(p.name for p in lib["usb"].iterdir()) == ["x.zip"]


def test_writes_need_a_household_credential_after_setup(lib, monkeypatch):
    (lib["music"] / "a.txt").write_bytes(b"a")
    install_fake_db(monkeypatch, admin=True, device_token="tok")
    r = _client().post("/api/files/compress", json={"library_id": "core:music", "paths": ["a.txt"],
                                                     "device_id": "browser-test"})
    assert r.status_code == 401
    r = _client().get("/api/files/archive-info", params={"library_id": "core:music", "path": "a.zip"})
    assert r.status_code == 401


def test_extract_refuses_a_traversal_zip_over_http(lib):
    _plain(lib["music"] / "x.zip", {"../../escape.txt": b"evil"})
    c = _client()
    info = c.get("/api/files/archive-info", params={"library_id": "core:music", "path": "x.zip"}).json()
    assert "outside the folder" in info["problem"]
    r = c.post("/api/files/extract", json={"library_id": "core:music", "path": "x.zip",
                                            "device_id": "browser-test"})
    assert r.status_code == 422 and "outside the folder" in r.json()["detail"]
    assert sorted(p.name for p in lib["music"].iterdir()) == ["x.zip"]


def test_the_password_is_never_logged(lib, caplog):
    (lib["music"] / "a.txt").write_bytes(b"a")
    caplog.set_level("DEBUG")
    c = _client()
    c.post("/api/files/compress", json={"library_id": "core:music", "paths": ["a.txt"], "password": PW,
                                         "device_id": "browser-test"})
    c.post("/api/files/extract", json={"library_id": "core:music", "path": "a.zip", "password": "wrong-" + PW,
                                        "device_id": "browser-test"})
    assert PW not in caplog.text
