"""Somebody else's zip can't make Domovoi hold more than it declares.

zipfile inflates a whole BZip2 or LZMA block (before CPython's own fix in
later patch releases; and, read whole, a whole Deflate stream) before trimming to the declared size, so the size and
zip-bomb limits alone didn't bound memory: a few hundred bytes took
hundreds of MiB. Each path that opens such a zip is measured here.
"""

from __future__ import annotations

import io
import os
import random
import struct
import tracemalloc
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException

from domovoi.doc_extract import safe, sheets
from domovoi.friend_houses import file_flags
from domovoi.plugins_runtime import installer
from web.backend.api import documents, files_archive

#: What a bomb inflates to, and the most any path may hold while meeting it.
BOMB = 128 * 1024 * 1024
CEILING = 16 * 1024 * 1024
UNBOUNDED = [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA]


@contextmanager
def bounded(limit: int = CEILING):
    tracemalloc.start()
    try:
        yield
    finally:
        _now, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert peak < limit, f"peak {peak / 2**20:.0f} MiB"


def _lie(raw: bytes, name: str, *, size: int | None = None, packed: int | None = None) -> bytes:
    """``raw`` with member ``name``'s declared sizes rewritten."""
    out = bytearray(raw)
    n = name.encode()
    for sig, name_len_at, name_at, packed_at, size_at in (
            (b"PK\x03\x04", 26, 30, 18, 22), (b"PK\x01\x02", 28, 46, 20, 24)):
        i = out.find(sig)
        while i >= 0:
            ln, = struct.unpack_from("<H", out, i + name_len_at)
            if out[i + name_at:i + name_at + ln] == n:
                if size is not None:
                    struct.pack_into("<I", out, i + size_at, size)
                if packed is not None:
                    struct.pack_into("<I", out, i + packed_at, packed)
            i = out.find(sig, i + 4)
    return bytes(out)


def _bomb(path: Path, method: int, name: str = "a.txt", *, onto: bytes = b"") -> Path:
    """A zip whose member ``name`` inflates to :data:`BOMB` and says 10."""
    buf = io.BytesIO(onto)
    with zipfile.ZipFile(buf, "a" if onto else "w") as z:
        zi = zipfile.ZipInfo(name)
        zi.compress_type = method
        with z.open(zi, "w") as f:
            for _ in range(BOMB // (1 << 20)):
                f.write(bytes(1 << 20))
    path.write_bytes(_lie(buf.getvalue(), name, size=10))
    return path


@pytest.fixture(scope="module")
def bombs(tmp_path_factory) -> dict[int, Path]:
    d = tmp_path_factory.mktemp("bombs")
    return {m: _bomb(d / f"b{m}.zip", m) for m in (*UNBOUNDED, zipfile.ZIP_DEFLATED)}


def test_the_measure_sees_a_bomb(bombs):
    """The positive control: zipfile alone, reading a part whole (Deflate:
    unbounded on every Python; BZip2 and LZMA only on the older ones)."""
    with pytest.raises(AssertionError, match="peak"):
        with bounded(), zipfile.ZipFile(bombs[zipfile.ZIP_DEFLATED]) as z:
            z.read("a.txt")


@pytest.mark.parametrize("method", UNBOUNDED)
def test_safezip_refuses_an_unbounded_method(bombs, method):
    with bounded():
        for limits in (None, safe.EXTRACT_LIMITS):
            with pytest.raises(safe.UnsupportedCompression, match="compressed in a way"):
                safe.SafeZip(bombs[method], limits=limits, allow_encrypted=True)
        with safe.SafeZip(bombs[method], any_method=True) as z:
            with pytest.raises(safe.UnsupportedCompression):
                b"".join(z.stream(z.zf.infolist()[0]))
            with pytest.raises(safe.UnsupportedCompression):
                z.read("a.txt")


@pytest.mark.parametrize("method", UNBOUNDED)
def test_extract_here_says_why_and_leaves_nothing(tmp_path, bombs, method):
    src = tmp_path / "x.zip"
    src.write_bytes(bombs[method].read_bytes())
    with bounded():
        with pytest.raises(safe.Refused, match="compressed in a way"):
            files_archive._extract(src, tmp_path, None)
    assert [p.name for p in tmp_path.iterdir()] == ["x.zip"]


def test_an_aes_part_is_judged_by_the_method_inside(tmp_path):
    zi = zipfile.ZipInfo("a.txt")
    zi.flag_bits, zi.compress_type = 1, 99
    zi.extra = struct.pack("<HHH2sBH", 0x9901, 7, 2, b"AE", 3, zipfile.ZIP_BZIP2)
    assert not safe.bounded_method(zi)
    zi.extra = struct.pack("<HHH2sBH", 0x9901, 7, 2, b"AE", 3, zipfile.ZIP_DEFLATED)
    assert safe.bounded_method(zi)
    zi.flag_bits = 0
    assert not safe.bounded_method(zi)


@pytest.mark.parametrize("method", [*UNBOUNDED, zipfile.ZIP_DEFLATED])
def test_the_friend_file_check_stays_small(bombs, method):
    with bounded():
        flag = file_flags.of_file(bombs[method])
    # A Deflate part that lies fails its CRC: can't be checked either.
    assert flag == "nested"


def test_an_unbounded_part_does_not_hide_a_program_name(tmp_path):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("readme.txt", b"hello", compress_type=zipfile.ZIP_BZIP2)
        z.writestr("setup.exe", b"MZ....", compress_type=zipfile.ZIP_DEFLATED)
    assert file_flags.of_file(path) == "program"


def _workbook() -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.append(["name", "amount"])
    wb.active.append(["milk", 3])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_an_ordinary_workbook_still_opens(tmp_path):
    path = tmp_path / "ok.xlsx"
    path.write_bytes(_workbook())
    safe.check_for_library(path, "workbook")
    documents._assert_xlsx_fits(path)
    assert sheets.extract_xlsx(path)["parts"]


@pytest.mark.parametrize("method", [*UNBOUNDED, zipfile.ZIP_DEFLATED])
def test_openpyxl_is_never_handed_a_bomb(tmp_path, method):
    """openpyxl reads parts whole, so a Deflate part that lies matters too."""
    path = _bomb(tmp_path / "x.xlsx", method, "xl/extra.bin", onto=_workbook())
    with bounded():
        with pytest.raises(safe.Refused):
            sheets.extract_xlsx(path)
        with pytest.raises(HTTPException) as e:
            documents._assert_xlsx_fits(path)
    assert e.value.status_code == 422


def test_a_packed_size_past_the_end_of_the_file_is_refused(tmp_path):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("a.txt", b"abc")
    path.write_bytes(_lie(path.read_bytes(), "a.txt", packed=2_000_000_000))
    with bounded():
        with pytest.raises(safe.Refused, match="damaged"):
            safe.check_for_library(path)


def test_a_forged_part_count_does_not_skip_the_sheet_check(tmp_path):
    """The precheck refuses the count, zipfile ignores it: openpyxl would
    have opened the file unchecked."""
    path = _bomb(tmp_path / "x.xlsx", zipfile.ZIP_BZIP2, "docProps/core2.xml", onto=_workbook())
    raw = bytearray(path.read_bytes())
    end = raw.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", raw, end + 8, 4000, 4000)
    path.write_bytes(bytes(raw))
    with bounded():
        with pytest.raises(HTTPException) as e:
            documents._assert_xlsx_fits(path)
    assert e.value.status_code == 422


def test_a_file_that_is_no_zip_is_left_to_the_caller(tmp_path):
    path = tmp_path / "x.xlsx"
    path.write_bytes(b"not a zip at all")
    documents._assert_xlsx_fits(path)


@pytest.mark.parametrize("check", [documents._assert_xlsx_fits, documents._assert_sheet_save_fits])
def test_the_sheet_checks_do_not_ask_is_zipfile(tmp_path, monkeypatch, check):
    """Python 3.14's is_zipfile says no to a disk number zipfile ignores."""
    path = tmp_path / "x.xlsx"
    path.write_bytes(_workbook())
    raw = bytearray(path.read_bytes())
    end = raw.rfind(b"PK\x05\x06")
    struct.pack_into("<H", raw, end + 4, 1)
    struct.pack_into("<HH", raw, end + 8, 5000, 5000)
    path.write_bytes(bytes(raw))
    monkeypatch.setattr(zipfile, "is_zipfile", lambda _p: False)
    with zipfile.ZipFile(path) as z:        # openpyxl would open it
        assert z.namelist()
    with pytest.raises(HTTPException) as e:
        check(path)
    assert e.value.status_code == 422


def _workbook_with(path: Path, data: bytes) -> Path:
    buf = io.BytesIO(_workbook())
    with zipfile.ZipFile(buf, "a", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/extra.bin", data)
    path.write_bytes(buf.getvalue())
    return path


def test_an_honest_bomb_is_refused_by_its_ratio(tmp_path):
    path = _workbook_with(tmp_path / "x.xlsx", bytes(4 * 1024 * 1024))
    with bounded():
        with pytest.raises(safe.Refused, match="zip bomb"):
            safe.check_for_library(path, "workbook")


@pytest.mark.parametrize("cap", ["LIBRARY_MAX_PART", "LIBRARY_MAX_UNZIPPED"])
def test_a_library_is_handed_no_part_or_total_over_its_cap(tmp_path, monkeypatch, cap):
    # Incompressible, the same every run, and plainly not XML: a part that
    # starts like XML and doesn't parse is refused, and fresh random bytes
    # started with "<" about once in 250 runs.
    path = _workbook_with(tmp_path / "x.xlsx", b"\x89PNG" + random.Random(1).randbytes(300_000))
    safe.check_for_library(path, "workbook")
    monkeypatch.setattr(safe, cap, 200_000)
    with pytest.raises(safe.Refused, match="more than Domovoi will open"):
        safe.check_for_library(path, "workbook")


@pytest.mark.parametrize("data", [b"<\x9a\x01\xfe", b" \r\n<\x00\xff", b"\x00" * 2048],
                         ids=["angle", "spaces-then-angle", "nothing-but-zeros"])
def test_a_part_that_starts_like_xml_and_is_not_is_refused(tmp_path, data):
    """A DTD could hide in it from this parser and not from openpyxl's."""
    path = _workbook_with(tmp_path / "x.xlsx", data + b"\x8f" * 100)
    with pytest.raises(safe.Refused, match="damaged"):
        safe.check_for_library(path, "workbook")


@pytest.mark.parametrize("start", [b"MZ\x90\x00", b"\x7fELF\x02\x01", b"#!/bin/sh\n"])
@pytest.mark.parametrize("method", UNBOUNDED)
def test_a_program_with_a_harmless_name_is_still_a_program(tmp_path, method, start):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("holiday", start + os.urandom(2000), compress_type=method)
    assert file_flags.of_file(path) == "program"


@pytest.mark.parametrize("method", UNBOUNDED)
def test_an_unreadable_part_says_it_cannot_be_checked(tmp_path, method):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("notes", b"hello " * 100, compress_type=method)
    assert file_flags.of_file(path) == "nested"
    raw = bytearray(path.read_bytes())
    start = 30 + len("notes")
    raw[start:start + 12] = b"\xff" * 12
    path.write_bytes(bytes(raw))
    assert file_flags.of_file(path) == "nested"
    assert file_flags.lines(["nested"])[0].startswith("Can't be fully checked")


def test_a_zstandard_program_is_still_a_program(tmp_path):
    pytest.importorskip("compression.zstd")          # Python 3.14
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("holiday", b"MZ" + os.urandom(2000), compress_type=zipfile.ZIP_ZSTANDARD)
    assert file_flags.of_file(path) == "program"


def test_parts_that_share_their_bytes_are_refused(tmp_path):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.txt", b"abc" * 100)
        z.writestr("b.txt", b"abc" * 100)
    raw = bytearray(path.read_bytes())
    second = raw.rfind(b"PK\x01\x02")
    struct.pack_into("<I", raw, second + 42, 0)     # b.txt points at a.txt
    path.write_bytes(bytes(raw))
    with pytest.raises(safe.Refused, match="damaged"):
        safe.check_for_library(path)


@pytest.mark.parametrize("method", [*UNBOUNDED, zipfile.ZIP_DEFLATED])
def test_read_member_the_music_uploads_reader(bombs, method):
    """Refused for BZip2 and LZMA; a lying Deflate part fails its CRC."""
    with zipfile.ZipFile(bombs[method]) as z:
        with bounded():
            with pytest.raises((safe.Refused, zipfile.BadZipFile)):
                safe.read_member(z, z.infolist()[0], 1024)


@pytest.mark.parametrize("method", UNBOUNDED)
def test_a_plugin_zip_may_not_use_an_unbounded_method(bombs, method):
    with zipfile.ZipFile(bombs[method]) as z:
        with pytest.raises(installer.InstallError) as e:
            installer.validate_zip_safety(z)
    assert e.value.code == "zip_compression"
